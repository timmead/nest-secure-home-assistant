import json
import types

import pytest

from sac_controller import command_retry, diag

ARM_AWAY = "15240103..."
TIMEOUT = {"id": "a", "ok": False, "detail": "timeout"}
ACCEPTED = {"id": "b", "ok": True, "detail": "accepted"}


class World:
    """Fake clock, sleep, gateway state file and arm reader driven by timed events."""

    def __init__(self, tmp_path, results, arm=(1, 28), sub=("A", True)):
        self.command_file = tmp_path / "guard-command.json"
        self.result_file = tmp_path / "guard-command-result.json"
        self.state_file = tmp_path / "guard-wdm-state.json"
        self.now = 0.0
        self.arm = arm
        self.arm_reads = []
        self.events = []  # (t, fn), applied once when the clock reaches t
        self.results = list(results)
        self.calls = []
        self.lines = []
        self.requests = command_retry.CommandRequests()
        self.requests.bump()  # the request being sent is counted before the wrapper runs
        self.on_call = []  # callables run after each dispatch (index = call number)
        if sub is not None:
            self.set_sub(*sub)

    def set_sub(self, at, confirmed):
        self.state_file.write_text(json.dumps({"subscribed_at_utc": at, "counter_sub_confirmed": confirmed}))

    def at(self, t, fn):
        self.events.append((t, fn))

    def clock(self):
        return self.now

    def sleep(self, dt):
        self.now += dt
        due = [e for e in self.events if e[0] <= self.now]
        self.events = [e for e in self.events if e[0] > self.now]
        for _, fn in due:
            fn()

    def read_arm(self, state_file):
        self.arm_reads.append(state_file)
        return self.arm

    def dispatch(self, *args, **kwargs):
        self.calls.append((self.now, args, kwargs))
        if len(self.on_call) >= len(self.calls) and self.on_call[len(self.calls) - 1]:
            self.on_call[len(self.calls) - 1]()
        return dict(self.results.pop(0))

    def wrapped(self, **kw):
        return command_retry.wrap(self.dispatch, read_arm=self.read_arm, clock=self.clock,
                                  sleep=self.sleep, write=kw.pop("write", self.lines.append),
                                  requests=self.requests, **kw)

    def send(self, profile_id="0x235a0303", args_tlv_hex=ARM_AWAY):
        return self.wrapped()(self.command_file, self.result_file, profile_id=profile_id,
                              command_type=1, schema_version=5, args_tlv_hex=args_tlv_hex)


def test_success_is_not_retried(tmp_path):
    w = World(tmp_path, [ACCEPTED])
    assert w.send() == ACCEPTED
    assert len(w.calls) == 1 and w.now == 0


def test_rejection_is_not_retried(tmp_path):
    rejected = {"id": "a", "ok": False, "detail": "command_rejected"}
    w = World(tmp_path, [rejected])
    w.at(6, lambda: w.set_sub("B", True))
    assert w.send() == rejected
    assert len(w.calls) == 1 and w.now == 0


def test_timeout_then_resubscribe_resends_once(tmp_path):
    w = World(tmp_path, [TIMEOUT, ACCEPTED])
    w.at(6, lambda: w.set_sub("B", True))
    assert w.send() == ACCEPTED
    assert len(w.calls) == 2
    assert 9 <= w.calls[1][0] < 10  # 3 s settle after the confirmed subscription at t=6
    assert w.calls[1][1:] == w.calls[0][1:]  # identical arguments
    assert any("retry after reconnect" in line and "profile=0x235a0303" in line for line in w.lines)
    assert all("1524" not in line for line in w.lines)  # never the arguments
    assert w.arm_reads[0] == w.state_file


def test_resend_is_never_repeated(tmp_path):
    w = World(tmp_path, [TIMEOUT, TIMEOUT])
    w.at(6, lambda: w.set_sub("B", True))
    w.at(12, lambda: w.set_sub("C", True))
    assert w.send() == TIMEOUT
    assert len(w.calls) == 2


def test_guard_acted_and_mode_matches_returns_success(tmp_path):
    w = World(tmp_path, [TIMEOUT])
    def acted():
        w.arm = (3, 29)
    w.at(4, acted)
    w.at(6, lambda: w.set_sub("B", True))
    res = w.send()
    assert len(w.calls) == 1
    assert res == {**TIMEOUT, "ok": True, "detail": "confirmed_by_state"}
    assert any("confirmed by state" in line and "profile=0x235a0303" in line for line in w.lines)


def test_guard_acted_mode_differs_no_resend(tmp_path):
    w = World(tmp_path, [TIMEOUT, ACCEPTED])
    def keypad_disarm():
        w.arm = (1, 30)
    w.at(4, keypad_disarm)
    w.at(6, lambda: w.set_sub("B", True))
    assert w.send() == TIMEOUT
    assert len(w.calls) == 1


def test_counter_moved_at_the_resubscribe_no_resend(tmp_path):
    w = World(tmp_path, [TIMEOUT, ACCEPTED])
    def resub_with_keypad_disarm():
        w.arm = (1, 30)
        w.set_sub("B", True)
    w.at(6, resub_with_keypad_disarm)
    assert w.send() == TIMEOUT
    assert len(w.calls) == 1


def test_resubscribe_not_yet_confirmed_waits(tmp_path):
    w = World(tmp_path, [TIMEOUT, ACCEPTED])
    w.at(5, lambda: w.set_sub("B", False))
    w.at(8, lambda: w.set_sub("B", True))
    assert w.send() == ACCEPTED
    assert len(w.calls) == 2 and w.calls[1][0] >= 11


def test_timeout_without_reconnect_returns_first_result(tmp_path):
    w = World(tmp_path, [TIMEOUT])
    assert w.send() == TIMEOUT
    assert len(w.calls) == 1
    assert 20 <= w.now < 21


def test_other_profiles_are_not_retried(tmp_path):
    w = World(tmp_path, [TIMEOUT])
    w.at(6, lambda: w.set_sub("B", True))
    assert w.send(profile_id="0x235a0307") == TIMEOUT
    assert len(w.calls) == 1 and w.now == 0 and w.arm_reads == []


@pytest.mark.parametrize("detail", ["timeout", "guard_not_connected", "gateway_command_timeout"])
def test_each_retryable_detail(tmp_path, detail):
    w = World(tmp_path, [{"id": "a", "ok": False, "detail": detail}, ACCEPTED])
    w.at(6, lambda: w.set_sub("B", True))
    assert w.send() == ACCEPTED
    assert len(w.calls) == 2


def test_command_file_as_keyword(tmp_path):
    w = World(tmp_path, [TIMEOUT, ACCEPTED])
    w.at(6, lambda: w.set_sub("B", True))
    res = w.wrapped()(command_file=w.command_file, result_file=w.result_file, profile_id="0x235a0303",
                      command_type=1, schema_version=5, args_tlv_hex=ARM_AWAY)
    assert res == ACCEPTED and len(w.calls) == 2


def test_unreadable_state_or_arm_does_not_raise(tmp_path):
    # missing state file before the send: a later confirmed subscription looks new, the arm is known
    w = World(tmp_path, [TIMEOUT, ACCEPTED], sub=None)
    w.at(6, lambda: w.set_sub("B", True))
    assert w.send() == ACCEPTED

    # invalid JSON in the state file throughout
    w = World(tmp_path, [TIMEOUT])
    w.state_file.write_text("{half")
    assert w.send() == TIMEOUT and len(w.calls) == 1

    # arm unknown before the send: never resend, never confirm by state
    w = World(tmp_path, [TIMEOUT, ACCEPTED], arm=None)
    def later():
        w.arm = (3, 29)
        w.set_sub("B", True)
    w.at(6, later)
    assert w.send() == TIMEOUT
    assert len(w.calls) == 1 and w.now == 0  # returned at once, not held under the command lock

    # empty state file throughout
    w = World(tmp_path, [TIMEOUT])
    w.state_file.write_text("")
    assert w.send() == TIMEOUT and len(w.calls) == 1

    # empty state file before the send, a confirmed subscription later
    w = World(tmp_path, [TIMEOUT, ACCEPTED], sub=None)
    w.state_file.write_text("")
    w.at(6, lambda: w.set_sub("B", True))
    assert w.send() == ACCEPTED and len(w.calls) == 2


def test_another_command_request_during_the_wait_no_resend(tmp_path):
    w = World(tmp_path, [TIMEOUT, ACCEPTED])
    w.at(4, w.requests.bump)  # e.g. a disarm answered ALREADY_APPLIED without reaching the Guard
    w.at(6, lambda: w.set_sub("B", True))
    assert w.send() == TIMEOUT
    assert len(w.calls) == 1 and w.now < 5


def test_another_command_request_during_the_settle_no_resend(tmp_path):
    w = World(tmp_path, [TIMEOUT, ACCEPTED])
    w.at(6, lambda: w.set_sub("B", True))
    w.at(7, w.requests.bump)
    assert w.send() == TIMEOUT
    assert len(w.calls) == 1


def test_another_command_request_blocks_confirm_by_state(tmp_path):
    w = World(tmp_path, [TIMEOUT])
    w.at(4, w.requests.bump)
    def acted():
        w.arm = (3, 29)
    w.at(4, acted)
    assert w.send() == TIMEOUT
    assert len(w.calls) == 1


def test_command_requests_counter_is_thread_safe():
    import threading
    r = command_retry.CommandRequests()
    threads = [threading.Thread(target=lambda: [r.bump() for _ in range(1000)]) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert r.value() == 8000


def test_unconfirmed_subscription_becoming_confirmed_counts_as_new(tmp_path):
    w = World(tmp_path, [{"id": "a", "ok": False, "detail": "guard_not_connected"}, ACCEPTED],
              sub=("B", False))
    w.at(5, lambda: w.set_sub("B", True))
    assert w.send() == ACCEPTED
    assert len(w.calls) == 2 and w.calls[1][0] >= 8


def test_late_delivery_during_settle_confirms_without_resend(tmp_path):
    w = World(tmp_path, [TIMEOUT, ACCEPTED])
    w.at(6, lambda: w.set_sub("B", True))
    def late_delivery():
        w.arm = (3, 29)
    w.at(7.5, late_delivery)
    res = w.send()
    assert len(w.calls) == 1
    assert res["ok"] is True and res["detail"] == "confirmed_by_state"


def test_settle_may_run_past_the_wait_window(tmp_path):
    w = World(tmp_path, [TIMEOUT, ACCEPTED])
    w.at(19, lambda: w.set_sub("B", True))
    assert w.send() == ACCEPTED
    assert len(w.calls) == 2 and 22 <= w.calls[1][0] < 23


def test_failed_resend_rechecks_the_counter_mode_matches(tmp_path):
    w = World(tmp_path, [TIMEOUT, TIMEOUT])
    w.at(6, lambda: w.set_sub("B", True))
    def acted():
        w.arm = (3, 29)
    w.on_call = [None, acted]
    res = w.send()
    assert len(w.calls) == 2
    assert res["ok"] is True and res["detail"] == "confirmed_by_state"


def test_failed_resend_rechecks_the_counter_mode_differs(tmp_path):
    w = World(tmp_path, [TIMEOUT, TIMEOUT])
    w.at(6, lambda: w.set_sub("B", True))
    def keypad_disarm():
        w.arm = (1, 30)
    w.on_call = [None, keypad_disarm]
    assert w.send() == TIMEOUT
    assert len(w.calls) == 2


def test_failed_resend_counter_unchanged_returns_resend_result(tmp_path):
    second = {"id": "c", "ok": False, "detail": "gateway_command_timeout"}
    w = World(tmp_path, [TIMEOUT, second])
    w.at(6, lambda: w.set_sub("B", True))
    assert w.send() == second
    assert len(w.calls) == 2


def test_log_failures_never_change_the_outcome(tmp_path):
    def broken(line):
        raise OSError("stderr closed")
    w = World(tmp_path, [TIMEOUT, ACCEPTED])
    w.at(6, lambda: w.set_sub("B", True))
    res = w.wrapped(write=broken)(w.command_file, w.result_file, profile_id="0x235a0303",
                                  command_type=1, schema_version=5, args_tlv_hex=ARM_AWAY)
    assert res == ACCEPTED and len(w.calls) == 2
    w = World(tmp_path, [TIMEOUT])
    def acted():
        w.arm = (3, 29)
    w.at(4, acted)
    res = w.wrapped(write=broken)(w.command_file, w.result_file, profile_id="0x235a0303",
                                  command_type=1, schema_version=5, args_tlv_hex=ARM_AWAY)
    assert res["detail"] == "confirmed_by_state"


def test_install_reader_catches_read_status_errors(tmp_path):
    def raising(*a, **k):
        raise RuntimeError("Controller is not yet recognized")
    api = types.SimpleNamespace(guard_alarm=types.SimpleNamespace(read_status=raising))
    reader = command_retry.arm_reader(api)
    assert reader(tmp_path / "guard-wdm-state.json") is None
    api.guard_alarm.read_status = lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("x"))
    assert reader(tmp_path / "guard-wdm-state.json") is None
    api.guard_alarm.read_status = lambda *a, **k: {"security": {}}
    assert reader(tmp_path / "guard-wdm-state.json") is None
    seen = []
    def good(state_file, **kw):
        seen.append((state_file, kw))
        return {"security": {"0x235a0303": {"schema_version": 5, "fields": {"field_1": 2, "field_2": 29}}}}
    api.guard_alarm.read_status = good
    assert reader(tmp_path / "s.json") == (2, 29)
    assert seen == [(tmp_path / "s.json", {"include_raw": True, "allow_stale": True})]


def test_requested_mode():
    assert command_retry.requested_mode("15240103...") == 3
    assert command_retry.requested_mode("15240101") == 1
    assert command_retry.requested_mode("152401020350") == 2
    assert command_retry.requested_mode("18") is None
    assert command_retry.requested_mode("1524zz") is None
    assert command_retry.requested_mode("") is None


def test_install_is_idempotent_and_wraps_diag():
    api = types.SimpleNamespace(dispatch_guard_command=lambda *a, **k: {"ok": True},
                                guard_alarm=types.SimpleNamespace(read_status=lambda *a, **k: {}))
    diag.install(api, lambda line: None)
    logged = api.dispatch_guard_command
    command_retry.install(api, write=lambda line: None)
    first = api.dispatch_guard_command
    command_retry.install(api, write=lambda line: None)
    assert api.dispatch_guard_command is first
    assert first.__sac_retry__ is True
    assert first.__wrapped__ is logged
    diag.install(api, lambda line: None)  # diag stays idempotent after the retry wrapper
    assert api.dispatch_guard_command is first


def test_install_gates_on_the_module_request_counter(tmp_path):
    calls = []
    def dispatch(*a, **k):
        calls.append(a)
        return dict(TIMEOUT)
    status = {"security": {"0x235a0303": {"fields": {"field_1": 1, "field_2": 28}}}}
    api = types.SimpleNamespace(dispatch_guard_command=dispatch,
                                guard_alarm=types.SimpleNamespace(read_status=lambda *a, **k: status))
    state = tmp_path / "guard-wdm-state.json"
    state.write_text(json.dumps({"subscribed_at_utc": "A", "counter_sub_confirmed": True}))
    now = [0.0]
    def sleep(dt):
        now[0] += dt
        if now[0] >= 2:
            command_retry.command_requests.bump()  # another request arrives at the API
            state.write_text(json.dumps({"subscribed_at_utc": "B", "counter_sub_confirmed": True}))
    command_retry.install(api, write=lambda line: None, clock=lambda: now[0], sleep=sleep)
    res = api.dispatch_guard_command(tmp_path / "guard-command.json", tmp_path / "r.json",
                                     profile_id="0x235a0303", command_type=1, schema_version=5,
                                     args_tlv_hex=ARM_AWAY)
    assert res == TIMEOUT and len(calls) == 1
