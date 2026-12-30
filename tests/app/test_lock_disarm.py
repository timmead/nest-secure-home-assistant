import inspect
import json
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from datetime import datetime, timezone

import pytest

from contract.simulator.sim_gateway import SimGateway
from sac_controller import command_retry, lock_disarm
from sac_controller.api_launcher import build_server, install_wrappers
from sac_controller.arm_decision import Action, ArmState, Request, decide
from sac_controller.guard_api import GuardApi, GuardApiError
from sac_controller.init_data import init_data, read_token
from sac_controller.lock_disarm import ArmWatch
from sac_controller.paths import Layout
from tests.app.conftest import ROOT, UPSTREAM_SERVER

OWNER_ID = "18b430000000aa01"
SERVICE_ID = "18b430000000aa02"
OWNER = {"dict_key": 1, "name": "Tim", "role": "Owner", "pin": "5566", "user_id": OWNER_ID}
SERVICE = {"dict_key": 2, "name": "Home Assistant", "role": "Service", "pin": "778899",
           "user_id": SERVICE_ID}


REPORT_TIMES = ("last_notify_utc", "last_keepalive_utc", "subscribed_at_utc")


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
        self.gateway = SimGateway(layout.state_dir, layout.accounts_dir, exit_delay_s=60, counter=7)
        self.serve()

    def serve(self):
        self.server, self.ctx = build_server(self.layout, host="127.0.0.1", port=0,
                                             upstream_dir=UPSTREAM_SERVER / "owner-service",
                                             enrollment_dir=UPSTREAM_SERVER / "enrollment")
        self.api = sys.modules["wyse_guard_api"]
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.token = read_token(self.layout.token_file)
        # shutdown() waits for the next poll: upstream's default 0.5 s would be most of this file.
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02},
                         daemon=True).start()

    def start_gateway(self):
        self.gateway.seed()
        self.gateway.start()
        return self

    def stop_serving(self):
        self.ctx.stop()
        self.server.shutdown()
        self.server.server_close()

    def restart(self):
        """The Guard API stops and starts again over the same files."""
        self.stop_serving()
        self.serve()

    def date_report(self, seconds_ago, keys=REPORT_TIMES):
        """Move the report's times: the simulator's have whole seconds only."""
        at = datetime.fromtimestamp(time.time() - seconds_ago, timezone.utc)
        state = json.loads(self.layout.state_file.read_text())
        state.update(dict.fromkeys(keys, at.strftime("%Y-%m-%dT%H:%M:%SZ")))
        self.layout.state_file.write_text(json.dumps(state))

    def close(self):
        self.stop_serving()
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
def make_app(tmp_path, monkeypatch):
    if not (UPSTREAM_SERVER / "owner-service/wyse_guard_api.py").is_file():
        pytest.skip("upstream not fetched")
    started = []

    def make(name="app"):
        started.append(App(Layout(tmp_path / name)))
        short_retry(monkeypatch, started[-1].api)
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


def short_retry(monkeypatch, api, *, wait_s=0.2, settle_s=0.05):
    """The same resend after a reconnect, without its 20 s and 3 s waits."""
    monkeypatch.setattr(api, "dispatch_guard_command", command_retry.wrap(
        api.sac_dispatch_once, read_arm=command_retry.arm_reader(api), wait_s=wait_s,
        settle_s=settle_s, poll_s=0.02, requests=command_retry.command_requests))


def spy_actors(monkeypatch, api):
    """The user ids in the arguments of each lock disarm sent."""
    real, actors = api.sac_dispatch_once, []

    def spy(*args, **kwargs):
        blob = bytes.fromhex(kwargs["args_tlv_hex"])[12:22]
        actors.append(f"{int.from_bytes(blob[2:], 'little'):016x}")
        return real(*args, **kwargs)

    monkeypatch.setattr(api, "sac_dispatch_once", spy)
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


class Arming:
    """An arm Away through the app that the silent Guard does not answer, on its own thread."""

    def __init__(self, monkeypatch, app, *, timeout_s=0.3, settle_s=1.0):
        self.app, self.answers = app, []
        # As after an earlier connection: the simulator's times have whole seconds only.
        state = json.loads(app.layout.state_file.read_text())
        state["subscribed_at_utc"] = "2020-01-01T00:00:00Z"
        app.layout.state_file.write_text(json.dumps(state))
        app.gateway.set_silent(True)
        short_timeout(monkeypatch, app.api, timeout_s)
        short_retry(monkeypatch, app.api, wait_s=20, settle_s=settle_s)
        self.thread = threading.Thread(target=lambda: self.answers.append(app.app_arm()), daemon=True)
        self.thread.start()
        wait_for(lambda: app.gateway.sent == [3])

    def lost(self):
        """The first send has timed out; a resend waits for a reconnect."""
        wait_for(lambda: self.app.api.sac_arm_watch.last_arm(self.app.ctx.command_file)[1])
        return self

    def status(self):
        self.thread.join(timeout=5)
        return self.answers[0][0]


def test_an_unlock_cancels_the_pending_resend_of_an_older_arm(app, monkeypatch):
    arming = Arming(monkeypatch, app).lost()
    app.gateway.set_silent(False)  # reconnected: the resend is due in a second
    assert app.disarm()["outcome"] == "disarmed"
    assert arming.status() == 502
    assert app.gateway.sent.count(3) == 1 and app.state()["mode"] == 1


def test_an_inside_unlock_leaves_the_pending_resend_of_an_away_arm(app, monkeypatch):
    app.gateway.keypad_arm(2)
    arming = Arming(monkeypatch, app).lost()
    app.gateway.set_silent(False)  # reconnected: the resend is due in a second
    unlock_at = time.time()

    def outcome():
        return app.disarm(unlock_at, baseline=8, inside=True)["outcome"]

    assert outcome() == "waiting"  # at once: the resend holds the lock
    assert app.gateway.sent == [3]
    assert arming.status() == 200
    assert outcome() == "armed_again"
    assert app.gateway.sent == [3, 3] and app.state()["mode"] == 3


@pytest.mark.parametrize("mode, outcome, sent", [(2, "disarmed", [1]), (3, "armed_again", [])])
def test_inside_disarms_home_only(app, mode, outcome, sent):
    app.gateway.keypad_arm(mode)
    assert app.disarm(baseline=8, inside=True)["outcome"] == outcome
    assert app.gateway.sent == sent


def test_an_inside_attempt_never_queues_for_the_lock(app):
    app.gateway.keypad_arm(2)
    unlock_at = time.time()
    with app.ctx._cmd_lock:
        started = time.monotonic()
        assert app.disarm(unlock_at, baseline=8, inside=True)["outcome"] == "waiting"
        assert time.monotonic() - started < 1
    assert app.disarm(unlock_at, baseline=8, inside=True)["outcome"] == "disarmed"
    assert app.gateway.sent == [1]


class Panic:
    """A request on the panic route, on its own thread."""

    def __init__(self, app, **body):
        self.answers = []
        self.thread = threading.Thread(target=lambda: self.answers.append(call(
            app.base + "/api/v1/command/panic", "POST", app.token, body or {"action": "TRIGGER"})),
            daemon=True)
        self.thread.start()

    def answer(self):
        self.thread.join(timeout=5)
        status, answer = self.answers[0]
        return status, answer.get("outcome")


def panics(app):
    """How many panics the app remembers."""
    return len(app.api.sac_arm_watch._panics.get(str(app.ctx.command_file), []))


def age_panics(app, seconds):
    """As if every panic so far had been asked for that much earlier."""
    for panic in app.api.sac_arm_watch._panics[str(app.ctx.command_file)]:
        panic.asked_at -= seconds


@pytest.fixture
def home(app):
    """Armed Home and quiet. The simulator never reports a panic."""
    app.gateway.keypad_arm(2)
    return app


def test_a_panic_in_flight_holds_back_an_inside_disarm(home, monkeypatch):
    home.gateway.set_silent(True)
    short_timeout(monkeypatch, home.api, 1)
    panic = Panic(home)
    wait_for(lambda: home.gateway.panics)  # it now holds the command lock
    unlock_at = time.time()
    assert home.disarm(unlock_at, baseline=8, inside=True)["outcome"] == "waiting"
    home.gateway.set_silent(False)
    assert panic.answer() == (502, "FAILED")  # it got no answer, but may be running
    answer = home.disarm(unlock_at, baseline=8, inside=True)
    assert (answer["outcome"], answer["attempt_at"]) == ("armed_again", None)
    assert home.gateway.sent == []


def test_a_panic_that_waits_for_the_lock_holds_back_an_inside_disarm(home, monkeypatch):
    gate = TurnGate(home.ctx._cmd_lock)
    monkeypatch.setattr(home.ctx, "_cmd_lock", gate)
    panic = Panic(home)
    assert gate.wanted.wait(5)
    assert home.disarm(baseline=8, inside=True)["outcome"] == "armed_again"
    gate.go.set()
    assert panic.answer() == (200, "SUCCESS") and home.gateway.sent == []


@pytest.mark.parametrize("answered", [True, False], ids=["answered", "unanswered"])
def test_an_unreported_panic_holds_back_an_inside_disarm(home, answered):
    home.gateway.fail_panic_commands(None if answered else "timeout")
    assert Panic(home).answer()[0] == (200 if answered else 502)
    assert home.state()["alarm"] is False  # as far as the Guard has said
    assert home.disarm(baseline=8, inside=True)["outcome"] == "armed_again"
    assert home.gateway.sent == []


@pytest.mark.parametrize("detail", ["command_rejected", "guard_not_connected"])
def test_a_panic_refused_or_never_sent_is_forgotten(home, detail):
    home.gateway.fail_panic_commands(detail)
    assert Panic(home).answer() == (502, "FAILED")
    assert home.disarm(baseline=8, inside=True)["outcome"] == "disarmed"
    assert home.gateway.sent == [1]


@pytest.mark.parametrize("age, outcome", [(890, "armed_again"), (900, "disarmed")])
def test_a_panic_counts_for_15_minutes(home, age, outcome):
    Panic(home).answer()
    age_panics(home, age)
    assert home.disarm(baseline=8, inside=True)["outcome"] == outcome


def test_a_panic_asked_for_after_the_unlock_changes_nothing(home):
    unlock_at = time.time()
    Panic(home).answer()
    assert panics(home) == 1
    assert home.disarm(unlock_at, baseline=8, inside=True)["outcome"] == "disarmed"


@pytest.mark.parametrize("refused", [False, True])
def test_a_later_panic_does_not_hide_the_one_before_the_unlock(home, refused):
    Panic(home).answer()
    unlock_at = time.time()
    home.gateway.fail_panic_commands("command_rejected" if refused else None)
    Panic(home).answer()
    assert panics(home) == (1 if refused else 2)
    assert home.disarm(unlock_at, baseline=8, inside=True)["outcome"] == "armed_again"


@pytest.mark.parametrize("body, status", [
    ({"action": "END", "pin": "5566"}, 200), ({"action": "END", "pin": "0000"}, 403),
    ({"action": "other"}, 400)])
def test_the_end_of_a_panic_is_not_a_panic(home, body, status):
    assert Panic(home, **body).answer()[0] == status
    assert panics(home) == 0
    assert home.disarm(baseline=8, inside=True)["outcome"] == "disarmed"


def test_the_end_of_a_panic_does_not_make_the_app_forget_it(home):
    Panic(home).answer()
    assert Panic(home, action="END", pin="5566").answer() == (200, "SUCCESS")
    assert home.disarm(baseline=8, inside=True)["outcome"] == "armed_again"


def test_a_panic_without_the_token_is_not_remembered(home):
    url = home.base + "/api/v1/command/panic"
    assert call(url, "POST", body={"action": "TRIGGER"})[0] == 401
    assert panics(home) == 0


def test_a_code_unlock_waits_for_a_panic_in_flight_and_disarms(home, monkeypatch):
    home.gateway.set_silent(True)
    short_timeout(monkeypatch, home.api, 1)
    panic = Panic(home)
    wait_for(lambda: home.gateway.panics)
    answers = []
    code = threading.Thread(target=lambda: answers.append(home.disarm(baseline=8)), daemon=True)
    code.start()
    time.sleep(0.2)
    assert answers == [] and home.gateway.sent == []  # it queues
    home.gateway.set_silent(False)
    code.join(timeout=5)
    assert answers[0]["outcome"] == "disarmed" and home.gateway.sent == [1]
    assert panic.answer() == (502, "FAILED")  # neither given up nor sent again
    home.gateway.keypad_arm(2)
    assert Panic(home).answer() == (200, "SUCCESS")
    assert home.disarm(baseline=10)["outcome"] == "disarmed"


def test_an_error_during_a_panic_counts_and_one_before_it_does_not():
    now = [50.0]
    api, watch = watched(error=OSError("disk"), clock=lambda: now[0])
    with watch.panic_request("cmd"):
        watch.note_panic()
        now[0] = 60.0  # it waits for the lock
        with pytest.raises(OSError):
            send(api, profile="0x235a0307")
    assert watch.panic_before("cmd", 50.0) and not watch.panic_before("cmd", 49.9)
    assert not watch.panic_before("other", 50.0)
    with pytest.raises(ValueError):
        with watch.panic_request("cmd"):
            watch.note_panic()
            assert watch.panic_before("cmd", 60.0 + 895)
            raise ValueError
    assert not watch.panic_before("cmd", 60.0 + 895)
    watch.note_panic()  # no request on this thread
    assert len(watch._panics["cmd"]) == 1


def test_a_refused_panic_is_forgotten_before_the_lock_is_free():
    api, watch = watched(NO)
    with watch.panic_request("cmd"):
        watch.note_panic()
        send(api, profile="0x235a0307")
        assert watch._panics["cmd"] == []


def test_panics_that_no_unlock_can_need_are_dropped():
    now = [0.0]
    api, watch = watched({"ok": True}, clock=lambda: now[0])
    for now[0] in (1000.0, 2799.0, 2801.0):
        with watch.panic_request("cmd"):
            watch.note_panic()
            send(api, profile="0x235a0307")
    assert [p.asked_at for p in watch._panics["cmd"]] == [2799.0, 2801.0]


def age_arms(app, seconds):
    """As if every arm through the app so far had been that much earlier."""
    watch, key = app.api.sac_arm_watch, str(app.ctx.command_file)
    watch._asked[key] -= seconds
    watch._sent[key] -= seconds
    if key in watch._away:
        sent_at, counter = watch._away[key]
        watch._away[key] = (sent_at - seconds, counter)


def test_an_away_arm_that_is_not_reported_yet_holds_back_an_inside_disarm(app):
    app.gateway.keypad_arm(2)
    old_report = app.layout.state_file.read_bytes()
    assert app.app_arm()[0] == 200
    app.layout.state_file.write_bytes(old_report)  # still Home, and then a sign of life
    age_arms(app, 5)
    app.date_report(1, keys=["last_keepalive_utc"])
    assert app.disarm(baseline=8, inside=True)["outcome"] == "waiting"
    age_arms(app, 60)  # for as long as the counter is the one from before the arm
    assert app.disarm(baseline=8, inside=True)["outcome"] == "waiting"
    assert app.gateway.sent == [3]
    app.gateway.set_guard()  # the report arrives
    assert app.disarm(baseline=8, inside=True)["outcome"] == "armed_again"


def test_an_away_arm_waiting_for_its_turn_holds_back_an_inside_disarm(app, monkeypatch):
    app.gateway.keypad_arm(2)
    gate = TurnGate(app.ctx._cmd_lock)
    monkeypatch.setattr(app.ctx, "_cmd_lock", gate)
    answers = []
    arming = threading.Thread(target=lambda: answers.append(app.app_arm()), daemon=True)
    arming.start()
    assert gate.wanted.wait(5)
    assert app.disarm(baseline=8, inside=True)["outcome"] == "waiting"
    assert app.gateway.sent == []
    gate.go.set()
    arming.join(timeout=5)
    assert answers[0][0] == 200 and app.gateway.sent == [3]


def test_an_old_away_arm_does_not_block_inside_disarms(app):
    app.gateway.keypad_arm(2)
    assert app.app_arm()[0] == 200
    app.gateway.keypad_arm(1)
    app.gateway.keypad_arm(2)
    age_arms(app, 61)
    assert app.disarm(baseline=11, inside=True)["outcome"] == "disarmed"
    assert app.gateway.sent == [3, 1]


def test_a_reported_arm_to_home_does_not_block_an_inside_disarm(app):
    assert app.app_arm("HOME_AND_GUARDING")[0] == 200
    age_arms(app, 5)  # so the report is from after it
    assert app.disarm(baseline=8, inside=True)["outcome"] == "disarmed"
    assert app.gateway.sent == [2, 1]


def test_a_silent_guard_gets_one_inside_disarm(app, monkeypatch):
    app.gateway.keypad_arm(2)
    app.gateway.set_silent(True)
    short_timeout(monkeypatch, app.api)
    unlock_at = time.time()
    first = app.disarm(unlock_at, baseline=8, inside=True)
    assert first["outcome"] == "no_answer"
    second = app.disarm(unlock_at, baseline=8, inside=True,
                        last_unanswered_at=first["attempt_at"])
    assert second["outcome"] == "waiting"
    assert app.gateway.sent == [1]


@pytest.mark.parametrize("value", [1, "true", None])
def test_parse_request_inside(value):
    body = {"unlock_at": 1.0}
    assert lock_disarm.parse_request(body).inside is False
    assert lock_disarm.parse_request({**body, "inside": True}).inside is True
    with pytest.raises(ValueError):
        lock_disarm.parse_request({**body, "inside": value})


def test_an_unlock_during_the_first_send_of_an_arm_cancels_its_resend(app, monkeypatch):
    arming = Arming(monkeypatch, app, timeout_s=0.5)
    unlock_at = time.time()
    assert app.disarm(unlock_at)["outcome"] == "no_answer"
    assert arming.status() == 502
    app.gateway.set_silent(False)
    assert app.disarm(unlock_at)["outcome"] == "disarmed"
    assert app.gateway.sent.count(3) == 1 and app.state()["mode"] == 1


def test_the_job_of_an_older_unlock_leaves_the_resend_of_a_newer_arm(app, monkeypatch):
    unlock_at = time.time()
    arming = Arming(monkeypatch, app).lost()
    app.gateway.set_silent(False)
    assert app.disarm(unlock_at)["outcome"] == "armed_again"
    assert arming.status() == 200
    assert app.gateway.sent == [3, 3] and app.state()["mode"] == 3


def test_a_lock_disarm_is_sent_once_and_answers_in_time(app, monkeypatch):
    app.gateway.keypad_arm(3)
    app.gateway.set_silent(True)
    short_timeout(monkeypatch, app.api)
    short_retry(monkeypatch, app.api, wait_s=20)  # which would outlast every limit
    started = time.monotonic()
    for attempts in (1, 2):
        assert app.disarm(baseline=8)["outcome"] == "no_answer"
        assert app.gateway.sent == [1] * attempts
    assert time.monotonic() - started < 5


def test_an_arm_kept_waiting_since_before_the_unlock_does_not_stop_the_disarm(app):
    with app.ctx._cmd_lock:
        arming = threading.Thread(target=app.app_arm, daemon=True)
        arming.start()
        wait_for(lambda: any(app.api.sac_arm_watch._in_progress.values()))
        unlock_at = time.time()
    arming.join(timeout=5)
    assert app.gateway.sent == [3]
    assert app.disarm(unlock_at, baseline=8)["outcome"] == "disarmed"
    assert app.gateway.sent == [3, 1]


def heard_since(app, at):
    """The Guard keeps reporting; its times have whole seconds only."""
    def heard():
        app.gateway.set_guard()
        return app.state()["heard_at"] > at
    wait_for(heard)


def stuck_arm(app):
    """An arm through the app that gets no answer, while the Guard keeps reporting."""
    app.gateway.fail_arm_commands("timeout")
    assert app.app_arm()[0] == 502
    return time.time()


def test_a_reported_disarmed_is_no_proof_while_an_older_arm_is_stuck(app):
    unlock_at = stuck_arm(app)
    heard_since(app, unlock_at)
    assert app.disarm(unlock_at)["outcome"] == "no_answer"  # stuck as well
    app.gateway.fail_arm_commands(None)
    app.gateway.sent.clear()
    assert app.disarm(unlock_at)["outcome"] == "disarmed"
    assert app.gateway.sent == [1]  # accepted, which ended it
    assert app.disarm(unlock_at)["outcome"] == "disarmed"
    assert app.gateway.sent == [1]  # the Guard has answered: its reports count again


def test_a_reported_disarmed_after_a_reconnect_is_no_proof_either(app, monkeypatch):
    arming = Arming(monkeypatch, app, timeout_s=1.1).lost()  # so the report is from a later second
    app.gateway.set_silent(False)
    answer = app.disarm()
    assert answer["outcome"] == "disarmed" and answer["attempt_at"] is not None
    assert arming.status() == 502
    assert app.gateway.sent == [3, 1] and app.state()["mode"] == 1


def test_a_refused_disarm_does_not_make_an_old_report_count(app, monkeypatch):
    """The link recovers: the Guard carries out the arm, refuses the disarm, reports later."""
    app.set_users(OWNER, SERVICE)
    actors = spy_actors(monkeypatch, app.api)
    unlock_at = stuck_arm(app)
    heard_since(app, unlock_at)
    old_report = app.layout.state_file.read_bytes()  # off, and from after the arm was sent
    app.gateway.keypad_arm(3)
    app.layout.state_file.write_bytes(old_report)
    app.gateway.fail_arm_commands("command_rejected")
    assert app.disarm(unlock_at)["outcome"] == "rejected"
    app.gateway.fail_arm_commands(None)
    answer = app.disarm(unlock_at)
    assert answer["outcome"] == "disarmed" and answer["attempt_at"] is not None
    assert actors == [SERVICE_ID, OWNER_ID] and app.state()["mode"] == 1


def test_an_older_arm_that_lands_after_the_unlock_is_told_to_the_user(app):
    """Or a keypad arm after the unlock: they look the same, so the alarm stays on."""
    unlock_at = stuck_arm(app)
    app.gateway.keypad_arm(3)  # 30 s later on a real Guard
    app.gateway.fail_arm_commands(None)
    app.gateway.sent.clear()
    for _ in range(2):
        answer = app.disarm(unlock_at, baseline_heard_at=unlock_at + 0.001)
        assert answer["outcome"] == "order_unknown"
    assert app.gateway.sent == [] and app.state()["mode"] == 3


@pytest.mark.parametrize("keypad", [False, True], ids=["", "armed at the keypad meanwhile"])
def test_an_unlock_supersedes_an_arm_that_waits_for_the_lock(app, keypad):
    app.gateway.keypad_arm(2)
    requests = command_retry.command_requests
    arms, disarms = [], []
    before = requests.value()
    with app.ctx._cmd_lock:
        arming = threading.Thread(target=lambda: arms.append(app.app_arm()), daemon=True)
        arming.start()
        wait_for(lambda: any(app.api.sac_arm_watch._in_progress.values()))
        assert requests.value() == before + 1
        unlock_at = time.time()
        disarming = threading.Thread(
            target=lambda: disarms.append(app.disarm(unlock_at, baseline=8)), daemon=True)
        disarming.start()
        wait_for(lambda: requests.value() == before + 2)  # both wait for the lock now
        if keypad:
            app.gateway.keypad_arm(3)
    arming.join(timeout=5), disarming.join(timeout=5)
    status, answer = arms[0]
    assert (status, answer["ok"], answer["outcome"]) == (502, False, "FAILED")
    assert disarms[0]["outcome"] == ("order_unknown" if keypad else "disarmed")
    assert app.gateway.sent == ([] if keypad else [1])
    assert app.state()["mode"] == (3 if keypad else 1)


def test_an_older_unlock_does_not_supersede_a_waiting_arm(app, monkeypatch):
    app.gateway.keypad_arm(2)
    monkeypatch.setattr(lock_disarm, "LOCK_WAIT_S", 0.05)
    unlock_at = time.time()
    with app.ctx._cmd_lock:
        arming = threading.Thread(target=app.app_arm, daemon=True)
        arming.start()
        wait_for(lambda: any(app.api.sac_arm_watch._in_progress.values()))
        assert app.disarm(unlock_at, baseline=8)["outcome"] == "waiting"
    arming.join(timeout=5)
    assert app.gateway.sent == [3]
    assert app.disarm(unlock_at, baseline=8)["outcome"] == "armed_again"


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
                      "state": {"ready": False, "mode": None, "counter": None, "heard_at": None,
                                "alarm": None}}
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

    monkeypatch.setattr(app.api, "sac_dispatch_once", broken)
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
                      "state": {"ready": False, "mode": None, "counter": None, "heard_at": None,
                                "alarm": None}}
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


class TurnGate(SignallingLock):
    """Upstream takes the lock with "with": held up there. A lock disarm gets past it."""

    def __init__(self, lock):
        super().__init__(lock)
        self.go = threading.Event()

    def __enter__(self):
        self.wanted.set()
        assert self.go.wait(5)
        self.lock.acquire()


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
                                 (app.api, "sac_dispatch_once", 8)]:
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


def restarted(app):
    """The API starts again and finds a report that says off, heard 30 s ago."""
    app.date_report(30)
    app.restart()


def test_a_report_from_before_a_restart_is_not_believed(app):
    restarted(app)
    assert app.state()["ready"] is False
    answer = app.disarm()
    assert (answer["outcome"], answer["attempt_at"]) == ("waiting", None)
    assert answer["state"]["ready"] is False and app.gateway.sent == []
    app.gateway.set_guard()  # the Guard is heard from
    assert app.state()["ready"] is True
    assert app.disarm()["outcome"] == "disarmed" and app.gateway.sent == []


@pytest.mark.parametrize("key", REPORT_TIMES)
def test_any_new_time_makes_a_new_report_also_an_earlier_one(app, key):
    restarted(app)
    app.date_report(3600, [key])  # the host's clock was set back
    assert app.state()["ready"] is True


def test_another_server_does_not_change_which_report_is_old(make_app):
    one = make_app("one").start_gateway()
    restarted(one)
    two = make_app("two").start_gateway()
    assert (one.state()["ready"], two.state()["ready"]) == (False, True)


def test_a_half_written_file_does_not_make_the_old_report_new(app):
    restarted(app)
    report = app.layout.state_file.read_bytes()
    for content in (report[:len(report) // 2], report):
        app.layout.state_file.write_bytes(content)
        assert app.state()["ready"] is False
        assert app.disarm()["outcome"] == "waiting"


@pytest.mark.parametrize("content", [
    None, b"", b'{"last_notify_utc": "20', b"[]", b"\xff\xfe",
    pytest.param(b"[" * 1_000_000, id="deep-nesting"), "directory"])
def test_an_unreadable_report_at_the_start_does_not_stop_the_api(app, content):
    path = app.layout.state_file
    path.unlink()
    if content == "directory":
        path.mkdir()
    elif content is not None:
        path.write_bytes(content)
    app.restart()
    if content == "directory":
        path.rmdir()
    app.gateway.set_guard()
    assert app.state()["ready"] is True


def test_a_report_without_a_time_is_not_believed(app):
    state = json.loads(app.layout.state_file.read_text())
    state.update(dict.fromkeys(REPORT_TIMES))
    app.layout.state_file.write_text(json.dumps(state))
    assert app.state() == {"ready": False, "mode": 1, "counter": 7, "heard_at": None,
                           "alarm": False}
    assert app.disarm()["outcome"] == "waiting"


def read_fabricated(layout, subscription, fields, alarm=None, panic=None):
    calls = []
    security = {"0x235a0303": {"fields": fields}}
    for profile, trait in (("0x235a0301", alarm), ("0x235a0307", panic)):
        if trait is not None:
            security[profile] = {"fields": trait}

    def read_status(path, **kwargs):
        calls.append((path, kwargs))
        return {"subscription": subscription, "security": security}

    real = pytest.importorskip("guard_alarm")
    api = types.SimpleNamespace(guard_alarm=types.SimpleNamespace(
        read_status=read_status, _parse_utc_timestamp=real._parse_utc_timestamp))
    state = lock_disarm.read_arm_state(api, layout, None)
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


@pytest.mark.parametrize("alarm_fields, panic_fields, expected", [
    ({"field_1": 1}, None, False),
    ({"field_1": 1}, {"field_1": 1}, False),
    ({"field_1": 2}, None, True),
    ({"field_1": 3}, None, True),
    ({"field_1": 1}, {"field_1": 2}, True),
    ({"field_1": 1}, {"field_1": 3}, True),
    (None, {"field_1": 3}, True),
    ({"field_1": 3}, {"field_1": "1"}, True),
    (None, None, None),
    ({}, None, None),
    ({"field_1": "1"}, None, None),
    ({"field_1": True}, None, None),
    ({"field_1": 4}, None, None),
    (None, {"field_1": 1}, None),
    ({"field_1": 1}, {}, None),
    ({"field_1": 1}, {"field_1": 4}, None),
])
def test_alarm_from_fabricated_reports(app, alarm_fields, panic_fields, expected):
    subscription = {"subscribed_at_utc": "1970-01-01T00:01:00Z"}
    state = read_fabricated(app.layout, subscription, {"field_1": 2, "field_2": 41},
                            alarm_fields, panic_fields)
    assert state == ArmState(ready=True, mode=2, counter=41, heard_at=60.0, alarm=expected)


@pytest.mark.parametrize("wire, alarm", [(1, False), (2, True), (3, True)])
def test_arm_state_says_whether_an_alarm_runs(app, wire, alarm):
    app.gateway.set_guard(alarm=wire)
    assert GuardApi(app.base, lambda: app.token).arm_state().alarm is alarm


@pytest.mark.parametrize("error", [RuntimeError, OSError, ValueError])
def test_unreadable_state_is_not_ready(layout, error):
    def read_status(path, **kwargs):
        raise error("no")

    api = types.SimpleNamespace(guard_alarm=types.SimpleNamespace(read_status=read_status))
    assert lock_disarm.read_arm_state(api, layout, None) == ArmState(ready=False)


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
LOST = {"ok": False, "detail": "timeout"}
UNSENT = {"ok": False, "detail": "guard_not_connected"}
NO = {"ok": False, "detail": "command_rejected"}


def watched(result=None, error=None, **watch_kwargs):
    def dispatch(command_file, result_file, **kwargs):
        if error:
            raise error
        return result

    watch = ArmWatch(**watch_kwargs)
    return types.SimpleNamespace(dispatch_guard_command=watch.wrap(dispatch)), watch


def send(api, command_file="cmd", args=ARM, profile="0x235a0303"):
    return api.dispatch_guard_command(command_file, "res", profile_id=profile, args_tlv_hex=args)


@pytest.mark.parametrize("args", [ARM, "1524010235", "junk", "", None])
def test_watch_records_arms_and_anything_it_cannot_read(args):
    result = {"ok": True}
    api, watch = watched(result, clock=lambda: 50.0)
    assert send(api, args=args) is result
    assert watch.last_arm("cmd") == (50.0, 50.0) and watch.last_arm("other") == (None, None)


def test_watch_ignores_disarms_and_other_commands():
    api, watch = watched({"ok": True})
    send(api, args=DISARM)
    send(api, profile="0x235a0307")
    assert watch.last_arm("cmd") == (None, None)


def test_watch_records_a_raising_arm_and_passes_the_error_on():
    error = OSError("disk")
    api, watch = watched(error=error, clock=lambda: 50.0)
    with pytest.raises(OSError) as raised:
        send(api)
    assert raised.value is error and watch.last_arm("cmd") == (50.0, 50.0)


def test_watch_keeps_an_earlier_arm_when_a_later_one_fails():
    results = iter([{"ok": True}, {"ok": False, "detail": "command_rejected"}])
    times = iter([50.0, 60.0])
    watch = ArmWatch(clock=lambda: next(times))
    api = types.SimpleNamespace(dispatch_guard_command=watch.wrap(lambda *a, **k: next(results)))
    send(api), send(api)
    assert watch.last_arm("cmd") == (50.0, 50.0)


def test_an_arm_that_waited_for_the_lock_was_asked_for_when_its_request_came():
    now = [50.0]
    api, watch = watched({"ok": True}, clock=lambda: now[0])
    with watch.request("cmd"):
        now[0] = 60.0
        send(api)
    assert watch.last_arm("cmd") == (50.0, 60.0)
    now[0] = 70.0
    send(api)  # the time of a finished request is not used again
    assert watch.last_arm("cmd") == (70.0, 70.0)


def test_a_finished_request_leaves_nothing_behind_even_after_an_error():
    now = [50.0]
    api, watch = watched({"ok": True}, clock=lambda: now[0])
    with pytest.raises(OSError):
        with watch.request("cmd"):
            raise OSError
    now[0] = 70.0
    assert watch.supersede("cmd", 60.0) is False
    send(api)
    assert watch.last_arm("cmd") == (70.0, 70.0)


def test_supersede_gives_up_the_older_arms_in_progress_only():
    now, sent = [50.0], []
    watch = ArmWatch(clock=lambda: now[0])
    api = types.SimpleNamespace(
        dispatch_guard_command=watch.wrap(lambda *a, **k: sent.append(now[0]) or {"ok": True}))
    entered, go, answers = threading.Event(), threading.Event(), {}

    def older():
        with watch.request("cmd"):
            entered.set()
            go.wait(5)
            answers["older"] = send(api)

    thread = threading.Thread(target=older)
    thread.start()
    assert entered.wait(5)
    assert watch.supersede("other", 90.0) is False and watch.supersede("cmd", 49.0) is False
    now[0] = 60.0
    with watch.request("cmd"):  # on another thread, with a time of its own
        assert watch.supersede("cmd", 55.0) is False  # so that the newer one is not cancelled
        answers["newer"] = send(api)
    assert watch.supersede("cmd", 55.0) is True
    now[0] = 80.0  # not a time that anything was sent
    go.set()
    thread.join(5)
    assert answers == {"newer": {"ok": True}, "older": {"ok": False, "detail": "superseded_by_unlock"}}
    assert sent == [60.0] and watch.last_arm("cmd") == (60.0, 60.0)
    assert "superseded_by_unlock" not in command_retry.RETRYABLE
    assert send(api) == {"ok": True}  # and the mark goes with the request


def test_the_newest_times_are_kept_when_an_older_arm_is_sent_last():
    now = [50.0]
    api, watch = watched({"ok": True}, clock=lambda: now[0])
    entered, go = threading.Event(), threading.Event()

    def older():
        with watch.request("cmd"):
            entered.set()
            go.wait(5)
            send(api)

    thread = threading.Thread(target=older)
    thread.start()
    assert entered.wait(5)
    now[0] = 60.0
    with watch.request("cmd"):
        send(api)
    now[0] = 65.0
    go.set()
    thread.join(5)
    assert watch.last_arm("cmd") == (60.0, 65.0)  # so an unlock at 55 is still answered "armed again"
    now[0] = 40.0  # the clock was set back
    send(api)
    assert watch.last_arm("cmd") == (60.0, 65.0)


@pytest.mark.parametrize("first, refused_at, args, expected", [
    (LOST, 60.0, DISARM, (50.0, 60.0)),
    (LOST, 60.0, ARM, (50.0, 60.0)),
    (LOST, 40.0, DISARM, (50.0, 50.0)),  # the clock was set back
    ({"ok": True}, 60.0, DISARM, (50.0, 50.0)),  # no stuck arm
])
def test_a_refusal_after_a_stuck_arm_makes_older_reports_worthless(first, refused_at, args, expected):
    now, results = [50.0], [first, NO, {"ok": True}]

    def dispatch(*a, **k):
        if len(results) == 2:
            now[0] = refused_at  # the answer took a while
        return results.pop(0)

    watch = ArmWatch(clock=lambda: now[0])
    api = types.SimpleNamespace(dispatch_guard_command=watch.wrap(dispatch))
    send(api), send(api, args=args)
    assert watch.last_arm("cmd") == expected
    now[0] = 70.0
    send(api, args=DISARM)
    assert watch.last_arm("cmd") == expected


def test_an_accepted_disarm_after_a_stuck_arm_keeps_its_time():
    now, results = [50.0], [LOST, {"ok": True}]
    watch = ArmWatch(clock=lambda: now[0])
    api = types.SimpleNamespace(dispatch_guard_command=watch.wrap(lambda *a, **k: results.pop(0)))
    send(api)
    now[0] = 60.0
    send(api, args=DISARM)
    assert watch.last_arm("cmd") == (50.0, 50.0)


@pytest.mark.parametrize("then, args, expected", [
    (None, ARM, (50.0, 50.0)),
    ({"ok": True}, ARM, None),
    ({"ok": True}, DISARM, None),
    ({"ok": False, "detail": "command_rejected"}, ARM, None),
    ({"ok": False, "detail": "command_rejected"}, DISARM, None),
    ({"ok": False, "detail": "timeout"}, DISARM, (50.0, 50.0)),
    ({"ok": False, "detail": "guard_not_connected"}, ARM, (50.0, 50.0)),
    ({"ok": False, "detail": "timeout"}, ARM, (60.0, 60.0)),  # the latest one
])
@pytest.mark.parametrize("lost", [{"ok": False, "detail": "timeout"}, OSError("disk"), None,
                                  {"ok": False, "detail": "gateway_command_timeout"}])
def test_an_unanswered_arm_is_remembered_until_the_guard_answers(lost, then, args, expected):
    results, now = [lost, then], [50.0]

    def dispatch(*a, **k):
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    watch = ArmWatch(clock=lambda: now[0])
    api = types.SimpleNamespace(dispatch_guard_command=watch.wrap(dispatch))
    try:
        send(api)
    except OSError:
        pass
    assert watch.unanswered_arm("cmd") == (50.0, 50.0) and watch.unanswered_arm("other") is None
    if then is not None:
        now[0] = 60.0
        send(api, args=args)
    assert watch.unanswered_arm("cmd") == expected


def arm_with_a_resend(tmp_path, *results):
    """An arm asked for at 100, sent at 101 and, after a reconnect, sent again at 110."""
    now, answers = [100.0], list(results)
    state_file = tmp_path / command_retry.STATE_FILE_NAME

    def subscribe(at):
        state_file.write_text(json.dumps({"subscribed_at_utc": at, "counter_sub_confirmed": True}))

    def sleep(_):
        subscribe("later")
        now[0] = 110.0

    subscribe("before")
    watch = ArmWatch(clock=lambda: now[0])
    dispatch = command_retry.wrap(watch.wrap(lambda *a, **k: answers.pop(0)),
                                  read_arm=lambda _: (1, 7), settle_s=0, clock=lambda: now[0],
                                  sleep=sleep, write=lambda line: None)
    command_file = tmp_path / "cmd"
    with watch.request(command_file):
        now[0] = 101.0
        send(types.SimpleNamespace(dispatch_guard_command=dispatch), command_file)
    assert answers == []
    return watch.last_arm(command_file)


@pytest.mark.parametrize("first, second, expected", [
    (LOST, {"ok": True}, (100.0, 110.0)),
    (LOST, LOST, (100.0, 110.0)),
    (LOST, NO, (100.0, 110.0)),  # the first may still have reached the Guard, up to the refusal
    (LOST, UNSENT, (100.0, 101.0)),
    (UNSENT, LOST, (100.0, 110.0)),
    (UNSENT, NO, (None, None)),
])
def test_each_send_of_an_arm_is_judged_alone(tmp_path, first, second, expected):
    assert arm_with_a_resend(tmp_path, first, second) == expected


def test_a_disarmed_report_from_before_a_lost_resend_is_not_believed(tmp_path):
    asked_at, sent_at = arm_with_a_resend(tmp_path, LOST, LOST)
    reported = ArmState(True, 1, 7, heard_at=105.0)  # at the reconnect, between the two sends
    assert decide(reported, Request(107.0, 7), arm_asked_at=asked_at, arm_sent_at=sent_at,
                  now=112.0) is Action.SEND


@pytest.mark.parametrize("unlock_at, now, cancels", [
    (99.0, 120.0, False),  # that unlock's job must not defeat every newer arm
    (100.0, 120.0, True),  # as decide() orders them
    (101.0, 120.0, True),
    (121.0, 120.0, False),  # the clock was set back: the order is not known
])
def test_an_unlock_gives_up_an_older_arm_before_waiting_for_the_lock(unlock_at, now, cancels):
    requests, seen = command_retry.command_requests, []

    class BusyLock:
        def acquire(self, timeout):
            seen.append(requests.value())
            return False

    ctx = types.SimpleNamespace(_cmd_lock=BusyLock(), command_file="cmd")
    arms = ArmWatch(clock=lambda: 100.0)

    def attempt():
        assert lock_disarm.attempt(None, ctx, None, Request(unlock_at, 7), arms,
                                   clock=lambda: now)["outcome"] == "waiting"

    before = requests.value()
    attempt()  # no arm in progress
    with arms.request("cmd"):
        attempt()
        answer = arms.wrap(lambda *a, **k: {"ok": True})("cmd", "res", profile_id="0x235a0303",
                                                         args_tlv_hex=ARM)
    assert seen == [before, before + cancels] and answer["ok"] is not cancels


def layers(dispatch):
    names = [dispatch.__name__]
    while hasattr(dispatch, "__wrapped__"):
        dispatch = dispatch.__wrapped__
        names.append(dispatch.__name__)
    return names


def test_wrappers_install_once_in_order():
    def dispatch(*args, **kwargs):
        return {"ok": True}

    lines = []
    api = types.SimpleNamespace(
        dispatch_guard_command=dispatch,
        _format_event_record=lambda ev, users: None, _decode_user_id_from_blob=lambda blob: None,
        guard_alarm=types.SimpleNamespace(
            read_status=lambda *a, **k: {}, reconstruct_guard_state=lambda *a, **k: {},
            _apply_data_element=lambda *a: None))
    watch = install_wrappers(api, lines.append)
    outer = api.dispatch_guard_command
    assert install_wrappers(api) is watch and api.dispatch_guard_command is outer
    assert layers(outer) == ["retried", "watched", "logged", "dispatch"]
    assert api.sac_dispatch_once is outer.__wrapped__
    api.sac_dispatch_once("cmd", "res", profile_id="0x235a0303", args_tlv_hex=DISARM)
    assert len(lines) == 1  # a lock disarm is logged


@pytest.mark.parametrize("first", ["app", "simulator"])
def test_app_and_simulator_share_the_wrappers_whichever_comes_first(tmp_path, first):
    """In its own process: upstream's module is loaded once per process."""
    if not (UPSTREAM_SERVER / "owner-service/wyse_guard_api.py").is_file():
        pytest.skip("upstream not fetched")
    code = f"""
import sys
from pathlib import Path
sys.path[:0] = [{str(ROOT)!r}, {str(ROOT / "app/secure_alarm_companion/controller")!r}]
from contract.simulator.harness import load_upstream_api
from sac_controller.api_launcher import build_server
from sac_controller.init_data import init_data
from sac_controller.paths import Layout
from tests.app.test_lock_disarm import UPSTREAM_SERVER, layers

def app():
    layout = Layout(Path({str(tmp_path / "data")!r}))
    init_data(layout)
    server, ctx = build_server(layout, host="127.0.0.1", port=0,
                               upstream_dir=UPSTREAM_SERVER / "owner-service",
                               enrollment_dir=UPSTREAM_SERVER / "enrollment")
    ctx.stop()
    server.server_close()

steps = [app, load_upstream_api]
if {first!r} == "simulator":
    steps.reverse()
for step in steps * 2:
    step()
    api = sys.modules["wyse_guard_api"]
    assert layers(api.dispatch_guard_command) == [
        "retried", "watched", "logged", "dispatch_guard_command"], layers(api.dispatch_guard_command)
    assert api.sac_dispatch_once is api.dispatch_guard_command.__wrapped__
print("same")
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.endswith("same\n"), done.stderr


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


def test_client_says_that_an_unlock_was_from_inside(monkeypatch):
    seen = []
    client = GuardApi("http://127.0.0.1:9", lambda: "t")
    monkeypatch.setattr(client, "_call", lambda *a, **k: seen.append(a[2]))
    client.lock_disarm(Request(1.0, 2, inside=True))
    assert seen[0]["inside"] is True


@pytest.mark.parametrize("result, args, pending", [
    ({"ok": True}, ARM, True), (LOST, ARM, True), ({"ok": True}, "junk", True),
    (NO, ARM, False), (UNSENT, ARM, False),
    ({"ok": True}, "1524010235", False), ({"ok": True}, DISARM, False),  # Home, and off
])
def test_which_arms_are_pending(result, args, pending):
    api, watch = watched(result, clock=lambda: 100.0)
    send(api, args=args)
    assert watch.pending("cmd", ArmState(True, 2, 7, heard_at=99.0), now=101.0) is pending


@pytest.mark.parametrize("before, counter, heard_at, now, pending", [
    (7, 8, 101.0, 159.9, True),   # 60 s whatever the report says
    (7, 8, 101.0, 40.0, True),    # the clock was set back
    (7, 8, 101.0, 160.0, False),
    (7, 7, 900.0, 1000.0, True),  # for as long as the counter has not moved
    (None, 8, 160.0, 1000.0, True),  # no counter: heard from after the 60 s
    (None, 8, 160.1, 1000.0, False),
    (None, 8, None, 1000.0, True),
])
def test_how_long_an_away_arm_is_pending(before, counter, heard_at, now, pending):
    watch = ArmWatch(clock=lambda: 100.0)
    api = types.SimpleNamespace(dispatch_guard_command=watch.wrap(lambda *a, **k: {"ok": True}))
    with watch.request("cmd", counter=lambda: before):
        send(api)
    watch._in_progress.clear()
    assert watch.pending("cmd", ArmState(True, 2, counter, heard_at=heard_at), now=now) is pending
