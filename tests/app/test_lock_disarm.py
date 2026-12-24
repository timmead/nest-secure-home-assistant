import inspect
import json
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from datetime import datetime, timezone

import pytest

from contract.simulator.sim_gateway import SimGateway
from sac_controller import diag, lock_disarm
from sac_controller.api_launcher import build_server
from sac_controller.arm_decision import ArmState, Request
from sac_controller.guard_api import GuardApi, GuardApiError
from sac_controller.init_data import init_data, read_token
from sac_controller.lock_disarm import ArmWatch
from sac_controller.paths import Layout
from tests.app.conftest import UPSTREAM_SERVER

OWNER_ID = "18b430000000aa01"
SERVICE_ID = "18b430000000aa02"
OWNER = {"dict_key": 1, "name": "Tim", "role": "Owner", "pin": "5566", "user_id": OWNER_ID}
SERVICE = {"dict_key": 2, "name": "Home Assistant", "role": "Service", "pin": "778899",
           "user_id": SERVICE_ID}


def call(url, method="GET", token=None, body=None, raw=None):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    req = urllib.request.Request(url, data=data, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as err:
        with err:
            return err.code, json.loads(err.read() or b"null")


class App:
    """One Guard API server with its own simulated gateway."""

    def __init__(self, layout):
        init_data(layout)
        self.layout = layout
        self.server, self.ctx = build_server(layout, host="127.0.0.1", port=0,
                                             upstream_dir=UPSTREAM_SERVER / "owner-service",
                                             enrollment_dir=UPSTREAM_SERVER / "enrollment")
        self.api = sys.modules["wyse_guard_api"]
        self.gateway = SimGateway(layout.state_dir, layout.accounts_dir, exit_delay_s=60, counter=7)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.token = read_token(layout.token_file)
        # shutdown() waits for the next poll: upstream's default 0.5 s would be most of this file.
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02},
                         daemon=True).start()

    def start_gateway(self):
        self.gateway.seed()
        self.gateway.start()
        return self

    def close(self):
        self.ctx.stop()
        self.server.shutdown()
        self.server.server_close()
        if self.gateway._thread.is_alive():
            self.gateway.stop()

    def disarm(self, unlock_at=None, baseline=7, **extra):
        unlock_at = time.time() if unlock_at is None else unlock_at
        body = {"unlock_at": unlock_at, "baseline_counter": baseline,
                "baseline_heard_at": unlock_at - 10, **extra}
        status, answer = call(self.base + "/sac/v1/lock-disarm", "POST", self.token, body)
        assert status == 200, answer
        return answer

    def state(self):
        status, answer = call(self.base + "/sac/v1/arm-state", token=self.token)
        assert status == 200, answer
        return answer

    def app_arm(self, mode="AWAY_AND_GUARDING"):
        return call(self.base + "/api/v1/command/arm", "POST", self.token, {"mode": mode})

    def set_users(self, *users):
        raw = json.loads(self.layout.settings_file.read_text())
        raw.pop("pin")
        raw["users"] = list(users)
        self.layout.settings_file.write_text(json.dumps(raw))


@pytest.fixture
def make_app(tmp_path):
    if not (UPSTREAM_SERVER / "owner-service/wyse_guard_api.py").is_file():
        pytest.skip("upstream not fetched")
    started = []

    def make(name="app"):
        started.append(App(Layout(tmp_path / name)))
        return started[-1]

    yield make
    for app in started:
        app.close()


@pytest.fixture
def app(make_app):
    return make_app().start_gateway()


def short_timeout(monkeypatch, api, seconds=0.5):
    """Shorten upstream's 9 s wait without replacing any wrapper around it."""
    inner = inspect.unwrap(api.dispatch_guard_command)
    monkeypatch.setitem(inner.__kwdefaults__, "timeout_s", seconds)


def spy_actors(monkeypatch, api):
    """The user ids in the arguments of each command sent."""
    real, actors = api.dispatch_guard_command, []

    def spy(*args, **kwargs):
        blob = bytes.fromhex(kwargs["args_tlv_hex"])[12:22]
        actors.append(f"{int.from_bytes(blob[2:], 'little'):016x}")
        return real(*args, **kwargs)

    spy.__wrapped__ = real
    monkeypatch.setattr(api, "dispatch_guard_command", spy)
    return actors


def wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.mark.parametrize("mode", [2, 3])
def test_disarms_home_and_away(app, mode):
    app.gateway.keypad_arm(mode)
    answer = app.disarm(baseline=8)
    assert answer["outcome"] == "disarmed"
    assert answer["state"]["mode"] == mode and answer["state"]["counter"] == 8  # as decided on
    assert abs(answer["attempt_at"] - time.time()) < 5
    assert app.gateway.sent == [1] and app.state()["mode"] == 1


def test_already_disarmed_sends_nothing(app):
    answer = app.disarm()
    assert answer["outcome"] == "disarmed" and answer["attempt_at"] is None
    assert app.gateway.sent == []


def test_works_during_pin_lockout(app):
    url = app.base + "/api/v1/command/disarm"
    codes = [call(url, "POST", app.token, {"pin": "0000"})[0] for _ in range(5)]
    assert codes[-1] == 429
    app.gateway.keypad_arm(3)
    assert call(url, "POST", app.token, {"pin": "5566"})[0] == 429
    assert app.disarm(baseline=8)["outcome"] == "disarmed"
    assert app.gateway.sent == [1]


def test_silent_guard_gives_no_answer(app, monkeypatch):
    app.gateway.keypad_arm(3)
    app.gateway.set_silent(True)
    short_timeout(monkeypatch, app.api)
    before = time.time()
    answer = app.disarm(baseline=8)
    assert answer["outcome"] == "no_answer"
    assert before <= answer["attempt_at"] <= time.time()
    assert app.gateway.sent == [1]


def test_gateway_reporting_a_timeout_gives_no_answer(app):
    app.gateway.keypad_arm(3)
    app.gateway.fail_arm_commands("timeout")
    answer = app.disarm(baseline=8)
    assert answer["outcome"] == "no_answer" and answer["attempt_at"] is not None


def test_keypad_arm_during_outage_is_left_armed(app):
    unlock_at = time.time()
    app.gateway.set_silent(True)
    app.gateway.keypad_arm(3)
    app.gateway.set_silent(False)
    assert app.disarm(unlock_at)["outcome"] == "order_unknown"
    assert app.gateway.sent == []


def test_arm_through_the_app_after_the_unlock_wins(app):
    app.gateway.keypad_arm(2)
    old_state = app.layout.state_file.read_bytes()
    unlock_at = time.time()
    assert app.app_arm()[0] == 200
    app.layout.state_file.write_bytes(old_state)  # the Guard's report has not arrived yet
    answer = app.disarm(unlock_at, baseline=8)
    assert answer["outcome"] == "armed_again" and answer["state"]["counter"] == 8
    assert app.gateway.sent == [3]


def test_arm_in_flight_is_seen_by_a_waiting_disarm(app, monkeypatch):
    app.gateway.keypad_arm(2)
    app.gateway.set_silent(True)
    short_timeout(monkeypatch, app.api, 1.5)
    unlock_at = time.time()
    arming = threading.Thread(target=app.app_arm, daemon=True)
    arming.start()
    wait_for(lambda: app.gateway.sent == [3])  # the arm now holds the command lock
    assert app.disarm(unlock_at, baseline=8)["outcome"] == "armed_again"
    arming.join(timeout=5)
    assert app.gateway.sent == [3]


@pytest.mark.parametrize("detail", ["command_rejected", "guard_not_connected", "command_in_flight",
                                    "send_failed", "build_failed", "invalid_command_json"])
def test_failed_arms_do_not_count(app, detail):
    app.gateway.keypad_arm(2)
    unlock_at = time.time()
    app.gateway.fail_arm_commands(detail)
    assert app.app_arm()[0] == 502
    app.gateway.fail_arm_commands(None)
    assert app.disarm(unlock_at, baseline=8)["outcome"] == "disarmed"


@pytest.mark.parametrize("how", ["silent", "timeout", "something_new"])
def test_unanswered_arms_count(app, monkeypatch, how):
    app.gateway.keypad_arm(2)
    unlock_at = time.time()
    if how == "silent":
        app.gateway.set_silent(True)
        short_timeout(monkeypatch, app.api)
    else:
        app.gateway.fail_arm_commands(how)
    assert app.app_arm()[0] == 502
    app.gateway.set_silent(False)
    app.gateway.fail_arm_commands(None)
    assert app.disarm(unlock_at, baseline=8)["outcome"] == "armed_again"


def test_two_servers_do_not_share_arm_times(make_app):
    one, two = make_app("one").start_gateway(), make_app("two").start_gateway()
    for app in (one, two):
        app.gateway.keypad_arm(2)
    unlock_at = time.time()
    assert one.app_arm()[0] == 200
    assert two.disarm(unlock_at, baseline=8)["outcome"] == "disarmed"
    assert one.disarm(unlock_at, baseline=8)["outcome"] == "armed_again"


def test_missing_state_file_waits(make_app):
    app = make_app()
    app.gateway.seed(empty=True)
    answer = app.disarm()
    assert answer == {"outcome": "waiting", "attempt_at": None,
                      "state": {"ready": False, "mode": None, "counter": None, "heard_at": None}}
    assert not app.layout.command_file.exists()


def test_uncollected_command_is_removed(make_app, monkeypatch):
    app = make_app()
    app.gateway.seed()  # state, but nothing picks commands up
    app.gateway.keypad_arm(3)
    short_timeout(monkeypatch, app.api)
    answer = app.disarm(baseline=8)
    assert answer["outcome"] == "no_answer" and answer["attempt_at"] is not None
    assert not app.layout.command_file.exists()


def test_command_is_removed_when_the_dispatch_raises(make_app, monkeypatch):
    app = make_app()
    app.gateway.seed()
    app.gateway.keypad_arm(3)

    def broken(command_file, result_file, **kwargs):
        command_file.write_text("{}")
        raise OSError("private detail")

    monkeypatch.setattr(app.api, "dispatch_guard_command", broken)
    status, answer = call(app.base + "/sac/v1/lock-disarm", "POST", app.token,
                          {"unlock_at": time.time(), "baseline_counter": 8})
    assert (status, answer) == (500, {"error": "OSError"})
    assert not app.ctx._cmd_lock.locked()
    assert not app.layout.command_file.exists()


@pytest.mark.parametrize("detail", ["guard_not_connected", "command_in_flight", "send_failed",
                                    "build_failed", "invalid_command_json"])
def test_failure_before_sending_waits(app, monkeypatch, detail):
    app.set_users(OWNER, SERVICE)
    app.gateway.keypad_arm(3)
    actors = spy_actors(monkeypatch, app.api)
    app.gateway.fail_arm_commands(detail)
    answer = app.disarm(baseline=8)
    assert answer["outcome"] == "waiting" and answer["attempt_at"] is None
    app.gateway.fail_arm_commands(None)
    assert app.disarm(baseline=8)["outcome"] == "disarmed"
    assert actors == [SERVICE_ID, SERVICE_ID]


@pytest.mark.parametrize("users, expected", [
    ((OWNER, SERVICE), SERVICE_ID),
    (({**SERVICE, "name": "Sam", "role": "Family"}, {**OWNER, "role": "OWNER"}), OWNER_ID),
    (({**SERVICE, "name": "home assistant"}, OWNER), OWNER_ID),  # the name is exact
    (({**OWNER, "name": "Home Assistant", "role": "Family"}, {**SERVICE, "name": "Sam"}), OWNER_ID),
    ((), "18b4300000000001"),
])
def test_actor_is_the_service_user_else_the_owner(app, monkeypatch, users, expected):
    app.set_users(*users)
    app.gateway.keypad_arm(3)
    actors = spy_actors(monkeypatch, app.api)
    assert app.disarm(baseline=8)["outcome"] == "disarmed"
    assert actors == [expected]


def test_refused_service_user_falls_back_to_owner(app, monkeypatch):
    app.set_users(OWNER, SERVICE)
    app.gateway.keypad_arm(3)
    actors = spy_actors(monkeypatch, app.api)
    app.gateway.fail_arm_commands("command_rejected")
    answer = app.disarm(baseline=8)
    assert answer["outcome"] == "rejected" and answer["attempt_at"] is not None
    assert answer["state"]["mode"] == 3
    assert actors == [SERVICE_ID]  # no retry inside the attempt
    app.gateway.fail_arm_commands(None)
    assert app.disarm(baseline=8)["outcome"] == "disarmed"
    assert actors == [SERVICE_ID, OWNER_ID]


@pytest.mark.parametrize("keypad", [None, 3], ids=["really off", "armed at the keypad"])
def test_refused_with_old_state_is_not_disarmed(app, monkeypatch, keypad):
    app.set_users(OWNER, SERVICE)
    actors = spy_actors(monkeypatch, app.api)
    old = datetime.fromtimestamp(time.time() - 200, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = json.loads(app.layout.state_file.read_text())  # mode 1
    state.update(subscribed_at_utc=old, last_notify_utc=old)
    if keypad:
        app.gateway.keypad_arm(keypad)
    app.layout.state_file.write_text(json.dumps(state))  # nothing heard for 200 s
    app.gateway.fail_arm_commands("command_rejected")
    for _ in range(2):
        answer = app.disarm()
        assert answer["outcome"] == "rejected" and answer["attempt_at"] is not None
        assert answer["state"]["mode"] == 1
        assert answer["state"]["heard_at"] < time.time() - 190
    assert actors == [SERVICE_ID, OWNER_ID]
    app.gateway.fail_arm_commands(None)
    if not keypad:
        app.gateway.set_guard()  # the Guard is heard from
        answer = app.disarm()
        assert answer["outcome"] == "disarmed" and answer["attempt_at"] is None
        assert actors == [SERVICE_ID, OWNER_ID]


@pytest.mark.parametrize("arm_first, outcome, sent", [(True, "disarmed", [3, 1]),
                                                       (False, "armed_again", [3])],
                         ids=["armed before the unlock", "armed after the unlock"])
def test_app_arm_not_reported_yet(app, arm_first, outcome, sent):
    old_state = app.layout.state_file.read_bytes()  # mode 1
    unlock_at = time.time()
    assert app.app_arm()[0] == 200
    app.layout.state_file.write_bytes(old_state)  # the Guard's report has not arrived yet
    if arm_first:
        unlock_at = time.time()
    assert app.disarm(unlock_at)["outcome"] == outcome
    assert app.gateway.sent == sent


def test_arm_already_applied_counts(app):
    app.gateway.keypad_arm(3)
    unlock_at = time.time()
    status, answer = app.app_arm()
    assert status == 200 and answer["outcome"] == "ALREADY_APPLIED"
    assert app.disarm(unlock_at, baseline=8)["outcome"] == "armed_again"
    assert app.gateway.sent == []


def test_disarm_already_applied_does_not_count(app):
    unlock_at = time.time()
    status, answer = call(app.base + "/api/v1/command/disarm", "POST", app.token, {"pin": "5566"})
    assert status == 200 and answer["outcome"] == "ALREADY_APPLIED"
    assert app.disarm(unlock_at)["outcome"] == "disarmed"
    assert app.gateway.sent == []


def test_busy_lock_waits(app, monkeypatch):
    app.gateway.keypad_arm(3)
    monkeypatch.setattr(lock_disarm, "LOCK_WAIT_S", 0.1)
    with app.ctx._cmd_lock:
        answer = app.disarm(baseline=8)
    assert answer == {"outcome": "waiting", "attempt_at": None,
                      "state": {"ready": False, "mode": None, "counter": None, "heard_at": None}}
    assert app.gateway.sent == []
    assert app.disarm(baseline=8)["outcome"] == "disarmed"


class SignallingLock:
    """The command lock, telling when somebody has started to take it."""

    def __init__(self, lock):
        self.lock, self.wanted = lock, threading.Event()

    def acquire(self, *args, **kwargs):
        self.wanted.set()
        return self.lock.acquire(*args, **kwargs)

    def release(self):
        self.lock.release()

    def __enter__(self):
        self.acquire()

    def __exit__(self, *exc):
        self.release()


def test_now_is_read_inside_the_lock(app, monkeypatch):
    app.gateway.keypad_arm(3)
    unlock_at = time.time() + 1  # after the Guard was last heard from: blind retries only
    now = [unlock_at + 59]
    held = app.ctx._cmd_lock
    gate = SignallingLock(held)
    monkeypatch.setattr(app.ctx, "_cmd_lock", gate)
    answers = []
    held.acquire()
    waiting = threading.Thread(target=lambda: answers.append(lock_disarm.attempt(
        app.api, app.ctx, app.layout, Request(unlock_at, 8), app.api.sac_arm_watch,
        clock=lambda: now[0])))
    waiting.start()
    assert gate.wanted.wait(5)
    now[0] = unlock_at + 61  # the minute of blind retries ends while it waits
    held.release()
    waiting.join(timeout=5)
    assert [a["outcome"] for a in answers] == ["waiting"]
    assert app.gateway.sent == []


def test_attempt_at_is_just_before_the_send(app, monkeypatch):
    """Time passes at every step, so each reading of the clock shows where it was taken."""
    app.gateway.keypad_arm(3)
    unlock_at = time.time()
    now = [unlock_at]
    caller = threading.current_thread()

    def taking(seconds, function):
        def slow(*args, **kwargs):
            if threading.current_thread() is caller:  # upstream's poller reads the state too
                now[0] += seconds
            return function(*args, **kwargs)

        slow.__wrapped__ = function
        return slow

    lock = SignallingLock(app.ctx._cmd_lock)
    lock.acquire = taking(1, lock.acquire)  # waiting for another command
    monkeypatch.setattr(app.ctx, "_cmd_lock", lock)
    for owner, name, seconds in [(app.api.guard_alarm, "read_status", 2),
                                 (app.api, "_build_arm_command_args_hex", 4),
                                 (app.api, "dispatch_guard_command", 8)]:
        monkeypatch.setattr(owner, name, taking(seconds, getattr(owner, name)))
    decided_at, decide = [], lock_disarm.decide

    def spy(*args, **kwargs):
        decided_at.append(kwargs["now"])
        return decide(*args, **kwargs)

    monkeypatch.setattr(lock_disarm, "decide", spy)
    answer = lock_disarm.attempt(app.api, app.ctx, app.layout, Request(unlock_at, 8),
                                 app.api.sac_arm_watch, clock=lambda: now[0])
    assert answer["outcome"] == "disarmed"
    assert decided_at == [unlock_at + 1 + 2]  # after the lock and the state
    assert answer["attempt_at"] == unlock_at + 1 + 2 + 4  # then only the send is left
    assert now[0] == unlock_at + 1 + 2 + 4 + 8  # every step did take its time


def test_unknown_failure_gives_no_answer(app):
    app.gateway.keypad_arm(3)
    app.gateway.fail_arm_commands("something_new")
    answer = app.disarm(baseline=8)
    assert answer["outcome"] == "no_answer" and answer["attempt_at"] is not None


def test_leftover_command_is_removed_at_start(make_app, tmp_path):
    command_file = Layout(tmp_path / "app").command_file
    command_file.parent.mkdir(parents=True)
    command_file.write_text("{}")
    make_app()
    assert not command_file.exists()


def read_fabricated(layout, subscription, fields):
    calls = []

    def read_status(path, **kwargs):
        calls.append((path, kwargs))
        return {"subscription": subscription,
                "security": {"0x235a0303": {"fields": fields}}}

    real = pytest.importorskip("guard_alarm")
    api = types.SimpleNamespace(guard_alarm=types.SimpleNamespace(
        read_status=read_status, _parse_utc_timestamp=real._parse_utc_timestamp))
    state = lock_disarm.read_arm_state(api, layout)
    assert calls == [(layout.state_file, {"allow_stale": True})]
    return state


def test_heard_at_comes_from_the_same_read_as_the_counter(app):
    # The state file says otherwise: everything must come from the one read.
    state = read_fabricated(app.layout, {"subscribed_at_utc": "1970-01-01T00:01:00Z",
                                         "last_notify_utc": "1970-01-01T00:03:00Z",
                                         "last_keepalive_utc": "1970-01-01T00:02:00Z"},
                            {"field_1": 2, "field_2": 41})
    assert state == ArmState(ready=True, mode=2, counter=41, heard_at=180.0)


@pytest.mark.parametrize("fields, expected", [
    ({"field_1": 2}, ArmState(False, mode=2)),
    ({"field_1": True, "field_2": False}, ArmState(False)),
    ({"field_1": "2", "field_2": 3}, ArmState(False, counter=3)),
    ({}, ArmState(False)),
])
def test_arm_state_needs_integer_mode_and_counter(app, fields, expected):
    subscription = {"last_notify_utc": "junk", "last_keepalive_utc": 5}
    assert read_fabricated(app.layout, subscription, fields) == expected


@pytest.mark.parametrize("error", [RuntimeError, OSError, ValueError])
def test_unreadable_state_is_not_ready(layout, error):
    def read_status(path, **kwargs):
        raise error("no")

    api = types.SimpleNamespace(guard_alarm=types.SimpleNamespace(read_status=read_status))
    assert lock_disarm.read_arm_state(api, layout) == ArmState(ready=False)


def test_needs_token_and_loopback(app, monkeypatch):
    app.gateway.keypad_arm(3)
    body = {"unlock_at": time.time(), "baseline_counter": 8}
    routes = [("GET", "/sac/v1/arm-state", None), ("POST", "/sac/v1/lock-disarm", body)]
    for method, path, sent in routes:
        assert call(app.base + path, method, body=sent)[0] == 401
        assert call(app.base + path, method, "0" * 64, sent)[0] == 401
    accept = app.server.get_request
    monkeypatch.setattr(app.server, "get_request", lambda: (accept()[0], ("10.0.0.5", 40000)))
    for method, path, sent in routes:
        assert call(app.base + path, method, app.token, sent)[0] == 403
        assert call(app.base + path, method, body=sent)[0] == 403  # before the token
    assert app.gateway.sent == []


@pytest.mark.parametrize("raw", [
    b"", b"nope", b"[]", b"1", b"{}",
    b'{"unlock_at": null}', b'{"unlock_at": "1"}', b'{"unlock_at": true}',
    b'{"unlock_at": NaN}', b'{"unlock_at": Infinity}', b'{"unlock_at": 1' + b"0" * 400 + b"}",
    b'{"unlock_at": 1, "baseline_counter": 1.5}', b'{"unlock_at": 1, "baseline_counter": "7"}',
    b'{"unlock_at": 1, "baseline_counter": true}',
    b'{"unlock_at": 1, "baseline_heard_at": "x"}', b'{"unlock_at": 1, "baseline_heard_at": false}',
    b'{"unlock_at": 1, "last_unanswered_at": NaN}', b'{"unlock_at": 1, "last_unanswered_at": []}',
])
def test_bad_body_is_400(app, raw):
    app.gateway.keypad_arm(3)
    status, answer = call(app.base + "/sac/v1/lock-disarm", "POST", app.token, raw=raw)
    assert status == 400 and set(answer) == {"error"}
    assert app.gateway.sent == []


def test_optional_fields_may_be_null_or_missing_and_others_are_ignored(app):
    url = app.base + "/sac/v1/lock-disarm"
    app.gateway.keypad_arm(3)
    status, answer = call(url, "POST", app.token, {"unlock_at": time.time()})
    assert status == 200 and answer["outcome"] == "order_unknown"
    status, answer = call(url, "POST", app.token, {
        "unlock_at": int(time.time()), "baseline_counter": 8, "baseline_heard_at": None,
        "last_unanswered_at": None, "extra": "x"})
    assert status == 200 and answer["outcome"] == "disarmed"


@pytest.mark.parametrize("method, path", [("GET", "/sac/v1/arm-state"),
                                          ("POST", "/sac/v1/lock-disarm")])
def test_unexpected_error_answers_500_with_the_type_only(app, monkeypatch, method, path):
    def broken(*args, **kwargs):
        raise TypeError("private detail")

    monkeypatch.setattr(app.api.guard_alarm, "read_status", broken)
    body = None if method == "GET" else {"unlock_at": 1}
    assert call(app.base + path, method, app.token, body) == (500, {"error": "TypeError"})


def test_polling_arm_state_is_not_logged(app, capsys):
    app.state()
    assert "arm-state" not in capsys.readouterr().err
    call(app.base + "/sac/v1/arm-state")
    assert "GET /sac/v1/arm-state 401" in capsys.readouterr().err
    app.disarm()
    assert "POST /sac/v1/lock-disarm 200" in capsys.readouterr().err


ARM = "1524010335"
DISARM = "1524010135"


def watched(result=None, error=None, **watch_kwargs):
    def dispatch(command_file, result_file, **kwargs):
        if error:
            raise error
        return result

    api = types.SimpleNamespace(dispatch_guard_command=dispatch)
    return api, ArmWatch.install(api, **watch_kwargs)


def send(api, command_file="cmd", args=ARM, profile="0x235a0303"):
    return api.dispatch_guard_command(command_file, "res", profile_id=profile, args_tlv_hex=args)


@pytest.mark.parametrize("args", [ARM, "1524010235", "junk", "", None])
def test_watch_records_arms_and_anything_it_cannot_read(args):
    result = {"ok": True}
    api, watch = watched(result, clock=lambda: 50.0)
    assert send(api, args=args) is result
    assert watch.last_arm_at("cmd") == 50.0 and watch.last_arm_at("other") is None


def test_watch_ignores_disarms_and_other_commands():
    api, watch = watched({"ok": True})
    send(api, args=DISARM)
    send(api, profile="0x235a0307")
    assert watch.last_arm_at("cmd") is None


def test_watch_records_a_raising_arm_and_passes_the_error_on():
    error = OSError("disk")
    api, watch = watched(error=error, clock=lambda: 50.0)
    with pytest.raises(OSError) as raised:
        send(api)
    assert raised.value is error and watch.last_arm_at("cmd") == 50.0


def test_watch_keeps_an_earlier_arm_when_a_later_one_fails():
    results = iter([{"ok": True}, {"ok": False, "detail": "command_rejected"}])
    times = iter([50.0, 60.0])
    api = types.SimpleNamespace(dispatch_guard_command=lambda *a, **k: next(results))
    watch = ArmWatch.install(api, clock=lambda: next(times))
    send(api), send(api)
    assert watch.last_arm_at("cmd") == 50.0


@pytest.mark.parametrize("watch_first", [False, True])
def test_watch_and_diagnostics_install_once_in_either_order(watch_first):
    lines = []
    api = types.SimpleNamespace(
        dispatch_guard_command=lambda *a, **k: {"ok": True, "detail": "command_accepted"},
        guard_alarm=types.SimpleNamespace(read_status=lambda *a, **k: {}))
    steps = [lambda: diag.install(api, lines.append), lambda: ArmWatch.install(api)]
    if watch_first:
        steps.reverse()
    watches = []
    for step in steps + steps:
        watches.append(step())
    assert len({id(w) for w in watches if w is not None}) == 1
    dispatch = api.dispatch_guard_command
    ArmWatch.install(api), diag.install(api, lines.append)
    assert api.dispatch_guard_command is dispatch
    send(api)
    assert len(lines) == 1
    assert next(w for w in watches if w is not None).last_arm_at("cmd") is not None


def test_client_reads_the_arm_state_and_disarms(app):
    client = GuardApi(app.base, lambda: app.token)
    app.gateway.keypad_arm(3)
    state = client.arm_state()
    assert (state.ready, state.mode, state.counter) == (True, 3, 8)
    assert abs(state.heard_at - time.time()) < 5
    answer = client.lock_disarm(Request(unlock_at=time.time(), baseline_counter=8))
    assert answer["outcome"] == "disarmed"
    with pytest.raises(GuardApiError) as err:
        GuardApi(app.base, lambda: "0" * 64).arm_state()
    assert err.value.status == 401


@pytest.mark.parametrize("answer", [
    None, [], {}, {"ready": "yes"}, {"ready": True}, {"ready": True, "mode": 1},
    {"ready": True, "mode": 1, "counter": True}, {"ready": False, "mode": "1"},
    {"ready": True, "mode": 1, "counter": 2, "heard_at": "now"},
    {"ready": True, "mode": 1, "counter": 2, "heard_at": float("nan")},
    {"ready": True, "mode": 1, "counter": 2, "heard_at": 10 ** 400},
])
def test_client_treats_a_malformed_arm_state_as_not_ready(monkeypatch, answer):
    client = GuardApi("http://127.0.0.1:9", lambda: "t")
    monkeypatch.setattr(client, "_call", lambda *a, **k: answer)
    assert client.arm_state() == ArmState(ready=False)


def test_client_allows_for_the_lock_and_the_guard(monkeypatch):
    seen = []
    client = GuardApi("http://127.0.0.1:9", lambda: "t")
    monkeypatch.setattr(client, "_call", lambda *a, **k: seen.append((a, k)) or {"outcome": "waiting"})
    assert client.lock_disarm(Request(1.0, 2, 0.5)) == {"outcome": "waiting"}
    assert seen == [(("POST", "/sac/v1/lock-disarm", {
        "unlock_at": 1.0, "baseline_counter": 2, "baseline_heard_at": 0.5,
        "last_unanswered_at": None}), {"timeout": 25.0})]
