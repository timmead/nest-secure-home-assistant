"""From a lock's event to the simulator disarming: the real launcher and start_lock_link.

Home Assistant is a scripted websocket. A test "restarts the app" by stopping the
parts that start_lock_link started and starting them again over the same files.
"""
import logging
import queue
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from sac_controller import lock_disarm, main
from sac_controller.arm_decision import ArmState
from sac_controller.arm_history import ArmHistory
from sac_controller.guard_api import GuardApi, GuardApiError
from sac_controller.lock_links import LinkStore
from sac_controller.time_window import Window
from tests.app.test_ha_client import TOKEN, FakeSocket, wait_for
from tests.app.test_lock_disarm import App, Arming, call, make_app, short_timeout  # noqa: F401
from tests.app.test_server import serve  # noqa: F401

LOCK = "Front Door Lock"
DEVICE = "front"


class HomeSocket(FakeSocket):
    """Home Assistant with one Z-Wave lock. It waits in real time, unlike its parent."""

    def __init__(self, logbook):
        self.logbook = logbook
        self.subscription = None
        self.pushed, self.taken, self.handled = 0, 0, 0
        super().__init__(time.monotonic, reply=self.answer)

    def answer(self, _, message):
        answers = {
            "config/entity_registry/list": [{"entity_id": "lock.front_door", "platform": "zwave_js",
                                             "device_id": DEVICE, "name": LOCK,
                                             "disabled_by": None},
                                            {"entity_id": "alarm_control_panel.guard",
                                             "platform": "secure_alarm_companion",
                                             "device_id": None, "disabled_by": None}],
            "config/device_registry/list": [], "config/area_registry/list": [],
            "get_services": {"notify": {"mobile_app_phone": {}}},
            "logbook/get_events": self.logbook, "get_config": {"time_zone": "UTC"}}
        if message["type"] == "subscribe_events":
            self.subscription = message["id"]
        if message["type"] not in answers:
            return False
        self.result(message, answers[message["type"]])
        return True

    def push(self, message):
        self.pushed += 1
        super().push(message)

    def recv(self, timeout):
        self.handled = self.taken  # the reader is back: it has dealt with those
        try:
            item = self.inbox.get(timeout=timeout)
        except queue.Empty:
            return None
        self.taken += 1
        if isinstance(item, Exception):
            raise item
        return item

    def event(self, **data):
        """The spec's keypad unlock, now; returns once the app has dealt with it."""
        built = {"domain": "zwave_js", "node_id": 30, "device_id": DEVICE, "command_class": 113,
                 "type": 6, "event": 6, "event_label": "Keypad unlock operation",
                 "parameters": {"userId": 2}, **data}
        self.push({"id": self.subscription, "type": "event", "event": {
            "event_type": "zwave_js_notification", "data": built, "origin": "LOCAL",
            "time_fired": datetime.now(timezone.utc).isoformat()}})
        wanted = self.pushed
        wait_for(lambda: self.handled >= wanted)


    def manual(self):
        """The inside knob, or a key, now."""
        self.event(event=2, event_label="Manual unlock operation", parameters={})


def logbook_unlock():
    return [{"when": time.time(), "name": LOCK, "domain": "zwave_js",
             "message": "fired Notification CC 'notification' event 'Access Control': "
                        "'Keypad unlock operation'"}]


class Running:
    """One run of the app's lock link, over an App's files and Guard API."""

    def __init__(self, app, logbook=()):
        self.app, self.stopping = app, threading.Event()
        self.socket = HomeSocket(list(logbook))
        self.messages = []
        self.notify_rounds = self.observe_rounds = 0
        api = GuardApi(app.base, lambda: app.token)
        before = set(threading.enumerate())
        self.link = main.start_lock_link(
            app.layout, TOKEN, api, connect=lambda: self.socket,
            send=lambda domain, service, data: self.messages.append(data["message"]),
            clock=self.clock, sleep=self.sleep)
        self.threads = [t for t in threading.enumerate()
                        if t not in before and t.name.startswith("lock-")]

    def _check(self):
        if self.stopping.is_set():
            raise SystemExit  # the loops catch Exception only, so their threads end

    def clock(self):
        self._check()
        return time.time()

    def sleep(self, seconds):
        if threading.current_thread().name == "lock-notify":
            self.notify_rounds += 1
        elif threading.current_thread().name == "lock-observe":
            self.observe_rounds += 1
        self.stopping.wait(min(seconds, 0.05))
        self._check()

    def listening(self):
        wait_for(lambda: self.link.status()["listening"] and self.socket.subscription
                 and self.link.status()["time_zone"])
        return self

    def tick(self):
        self.link.update({"device_id": DEVICE, "linked": True})

    def tick_inside(self):
        self.link.update({"device_id": DEVICE, "inside": {
            "days": [1, 2, 3, 4, 5, 6, 7], "start_min": 0, "end_min": 1440}})

    def job(self):
        return self.link.status()["job"]

    def outcome(self):
        wait_for(lambda: self.link.status()["last"] is not None)
        return self.link.status()["last"]["outcome"]

    def stop(self):
        """Every thread that would do more ends; an idle one waits and does nothing."""
        pending = self.job() is not None
        self.stopping.set()
        self.socket.abort()
        ending = {"lock-ha", "lock-observe", "lock-notify"} | ({"lock-disarm"} if pending else set())
        for thread in self.threads:
            if thread.name in ending:
                thread.join(10)
                assert not thread.is_alive(), thread.name


class QuietThread(threading.Thread):
    """Ends quietly when stopped, also after its test has finished."""

    def run(self):
        try:
            super().run()
        except SystemExit:
            pass


@pytest.fixture(autouse=True)
def quiet_thread_exit(monkeypatch):
    monkeypatch.setattr(main, "threading", SimpleNamespace(Thread=QuietThread))


@pytest.fixture
def start(make_app):
    app, running = make_app().start_gateway(), []

    def run(**kwargs):
        running.append(Running(app, **kwargs))
        return running[-1].listening()

    run.app = app
    yield run
    for one in running:
        if not one.stopping.is_set():
            one.stop()


def seen(app, counter):
    """Wait until the app has recorded the Guard's arming counter."""
    wait_for(lambda: ArmHistory(app.layout.arm_history_file).baseline(time.time()) == counter)


def looked(run):
    """Wait until the app has seen the Guard as it is now: it keeps that in memory only."""
    rounds = run.observe_rounds
    wait_for(lambda: run.observe_rounds >= rounds + 2)  # the first may have begun before


def armed_away(app, run):
    """A ticked lock, then the Guard armed Away, which the app has seen."""
    run.tick()
    app.gateway.keypad_arm(3)
    seen(app, 8)


def test_start_runs_one_thread_per_loop(start):
    run = start()
    assert sorted(t.name for t in run.threads) == [
        "lock-catch-up", "lock-disarm", "lock-ha", "lock-notify", "lock-observe"]
    assert all(t.daemon for t in run.threads)


def test_nothing_starts_without_a_supervisor_token(layout):
    before = set(threading.enumerate())
    assert main.start_lock_link(layout, None, object()) is None
    assert set(threading.enumerate()) == before


def test_unlock_disarms(start, serve):
    run = start()
    base = serve(ingress=True, lock_link=run.link)
    assert call(base + "/controller/v1/lock-links", "POST",
                body={"device_id": DEVICE, "linked": True})[0] == 200
    start.app.gateway.keypad_arm(3)
    seen(start.app, 8)
    run.socket.event()
    assert run.outcome() == "disarmed"
    assert start.app.gateway.sent == [1] and start.app.state()["mode"] == 1
    last = call(base + "/controller/v1/lock-links")[1]["last"]
    assert (last["lock_name"], last["slot"], last["outcome"]) == (LOCK, 2, "disarmed")
    wait_for(lambda: run.messages)
    assert run.messages == [f"disarmed by {LOCK} (code slot 2)"]


def test_unlock_with_the_alarm_off_writes_no_activity(start):
    app, run = start.app, start()
    run.tick()
    seen(app, 7)
    run.socket.event()
    assert run.outcome() == "disarmed"
    rounds = run.notify_rounds
    wait_for(lambda: run.notify_rounds >= rounds + 2)  # one whole round since the outcome
    assert run.messages == [] and app.gateway.sent == []


def test_unlock_during_an_outage(start, monkeypatch):
    app, run = start.app, start()
    armed_away(app, run)
    short_timeout(monkeypatch, app.api)
    app.gateway.set_silent(True)
    run.socket.event()
    wait_for(lambda: app.gateway.sent)  # an attempt went to the silent Guard
    assert run.job()["slot"] == 2
    app.gateway.set_silent(False)
    assert run.outcome() == "disarmed"
    assert app.state()["mode"] == 1


def test_unlock_while_the_app_was_down(start):
    app, run = start.app, start()
    armed_away(app, run)
    run.stop()
    again = start(logbook=logbook_unlock())
    assert again.outcome() == "disarmed"
    assert app.gateway.sent == [1]
    assert again.link.status()["last"]["slot"] is None  # the logbook has none
    wait_for(lambda: again.messages)
    assert again.messages == [f"disarmed by {LOCK}"]


def test_armed_again_by_keypad_while_down_stays_armed(start):
    app, run = start.app, start()
    armed_away(app, run)
    run.stop()
    unlock = logbook_unlock()
    app.gateway.keypad_arm(1)
    app.gateway.keypad_arm(3)
    again = start(logbook=unlock)
    assert again.outcome() == "order_unknown"
    assert app.gateway.sent == [] and app.state()["mode"] == 3
    wait_for(lambda: again.messages)
    assert "left armed" in again.messages[0]


def test_a_job_saved_before_a_restart_finishes_after_it(start, monkeypatch):
    app, run = start.app, start()
    armed_away(app, run)
    short_timeout(monkeypatch, app.api)
    app.gateway.set_silent(True)
    run.socket.event()
    wait_for(lambda: app.gateway.sent)
    run.stop()
    assert app.layout.pending_disarm_file.exists()
    app.gateway.set_silent(False)
    assert app.state()["mode"] == 3  # the stopped app did not finish it
    again = start()
    assert again.outcome() == "disarmed"
    assert app.state()["mode"] == 1


@pytest.fixture
def answers(monkeypatch):
    """The outcome of each attempt that the Guard API has answered."""
    real, outcomes = lock_disarm.attempt, []

    def spy(*args, **kwargs):
        answer = real(*args, **kwargs)
        outcomes.append(answer["outcome"])
        return answer

    monkeypatch.setattr(lock_disarm, "attempt", spy)
    return outcomes


def stop_all(app, run):
    """The lock link and the Guard API stop; the report they leave was heard 30 s ago."""
    run.stop()
    app.gateway.set_silent(True)
    app.date_report(30)


@pytest.mark.parametrize("live", [False, True], ids=["unlocked while down", "unlocked after"])
def test_armed_while_the_whole_app_was_down_is_never_taken_for_off(start, answers, live):
    app, run = start.app, start()
    run.tick()
    seen(app, 7)  # off
    stop_all(app, run)
    app.gateway.keypad_arm(3)
    unlock = [] if live else logbook_unlock()
    app.restart()
    again = start(logbook=unlock)
    if live:
        again.socket.event()
    wait_for(lambda: answers)
    assert answers[0] == "waiting"
    assert again.job() is not None and again.link.status()["last"] is None
    app.gateway.set_silent(False)  # the Guard subscribes again
    assert again.outcome() == "order_unknown"
    assert app.gateway.sent == [] and app.state()["mode"] == 3
    wait_for(lambda: again.messages)
    assert "left armed" in again.messages[0]


@pytest.mark.parametrize("reconnected", [False, True],
                         ids=["unlocked before the reconnect", "unlocked after it"])
def test_unlock_after_the_whole_app_restarted(start, answers, reconnected):
    app, run = start.app, start()
    armed_away(app, run)
    stop_all(app, run)
    app.restart()
    again = start()
    if reconnected:
        app.gateway.set_silent(False)
        assert app.state()["ready"] is True
    again.socket.event()
    if not reconnected:
        wait_for(lambda: answers)
        assert answers[0] == "waiting" and app.gateway.sent == []
        app.gateway.set_silent(False)
    assert again.outcome() == "disarmed"
    assert app.gateway.sent == [1] and app.state()["mode"] == 1


def test_manual_unlock_does_nothing(start):
    app, run = start.app, start()
    armed_away(app, run)
    run.socket.manual()
    assert run.job() is None and run.link.status()["last"] is None
    assert not app.layout.pending_disarm_file.exists()
    assert app.gateway.sent == [] and app.state()["mode"] == 3


# --- unlocked from inside -------------------------------------------------------


def nothing_sent(app, run, mode):
    """No job, now or after a round of messages, and the Guard is as it was."""
    rounds = run.notify_rounds
    wait_for(lambda: run.notify_rounds >= rounds + 2)
    assert run.job() is None and run.link.status()["last"] is None
    assert run.messages == [] and app.gateway.sent == [] and app.state()["mode"] == mode


def test_unlock_from_inside_disarms_home(start):
    app, run = start.app, start()
    run.tick_inside()
    app.gateway.keypad_arm(2)
    looked(run)
    run.socket.manual()
    assert run.outcome() == "disarmed"
    assert app.gateway.sent == [1] and app.state()["mode"] == 1
    wait_for(lambda: run.messages)
    assert run.messages == [f"disarmed by {LOCK} (from inside)"]


@pytest.mark.parametrize("exit_delay_s", [0, 60], ids=["armed", "exit delay"])
def test_unlock_from_inside_leaves_away_alone(start, caplog, exit_delay_s):
    caplog.set_level(logging.INFO, logger="sac.disarm_job")
    app, run = start.app, start()
    run.tick_inside()
    app.gateway.exit_delay_s = exit_delay_s
    app.gateway.keypad_arm(3)
    wait_for(lambda: app.gateway._state == (2 if exit_delay_s else 3))
    looked(run)
    run.socket.manual()
    nothing_sent(app, run, mode=3)
    assert "the Guard was not armed Home" in caplog.text


@pytest.mark.parametrize("alarm", [2, 3], ids=["countdown", "alarm"])
def test_unlock_from_inside_does_not_stop_an_alarm(start, caplog, alarm):
    caplog.set_level(logging.INFO, logger="sac.disarm_job")
    app, run = start.app, start()
    run.tick_inside()
    app.gateway.keypad_arm(2)
    app.gateway.set_guard(alarm=alarm)
    looked(run)
    run.socket.manual()
    nothing_sent(app, run, mode=2)
    assert "an alarm was running" in caplog.text


def test_a_countdown_after_the_unlock_does_not_stop_the_disarm(start, monkeypatch):
    app, run = start.app, start()
    run.tick_inside()
    app.gateway.keypad_arm(2)
    looked(run)
    short_timeout(monkeypatch, app.api)
    app.gateway.set_silent(True)
    run.socket.manual()
    wait_for(lambda: app.gateway.sent)
    assert run.job()["inside"] is True
    # Reports have whole seconds: in the next one, a report is later than the attempt.
    time.sleep(1 - time.time() % 1)
    app.gateway.set_guard(alarm=2)  # the door was opened
    app.gateway.set_silent(False)
    assert run.outcome() == "disarmed"
    assert app.gateway.sent == [1, 1] and app.state()["mode"] == 1


def test_a_code_disarms_while_the_knob_waits_for_a_lost_arm(start, monkeypatch):
    """The knob must not keep the only worker busy: the code gives that arm up."""
    app, run = start.app, start()
    run.tick()
    run.tick_inside()
    app.gateway.keypad_arm(2)
    looked(run)
    seen(app, 8)
    attempt, begun = lock_disarm.attempt, []

    def spy(api, ctx, layout, req, arms):
        begun.append(req.inside)
        return attempt(api, ctx, layout, req, arms)

    monkeypatch.setattr(lock_disarm, "attempt", spy)
    arming = Arming(monkeypatch, app, settle_s=3).lost()
    run.socket.manual()
    wait_for(lambda: begun)
    assert begun[0] is True and run.job()["inside"] is True
    app.gateway.set_silent(False)  # reconnected: the resend is due in 3 seconds
    run.socket.event()
    assert run.outcome() == "disarmed"
    assert app.gateway.sent == [3, 1] and app.state()["mode"] == 1
    assert run.link.status()["last"]["slot"] == 2
    assert arming.status() == 502


def test_the_knob_right_after_a_panic_in_flight_leaves_the_alarm_on(start, monkeypatch):
    app, run = start.app, start()
    run.tick_inside()
    app.gateway.keypad_arm(2)
    looked(run)
    short_timeout(monkeypatch, app.api, 1)
    app.gateway.set_silent(True)
    panic = threading.Thread(target=call, daemon=True, args=(
        app.base + "/api/v1/command/panic", "POST", app.token, {"action": "TRIGGER"}))
    panic.start()
    wait_for(lambda: app.gateway.panics)
    run.socket.manual()
    assert run.job()["inside"] is True  # the Guard has not reported the panic
    assert run.outcome() == "armed_again"
    panic.join(5)
    assert app.gateway.sent == [] and app.gateway.panics == 1 and run.messages == []


def test_a_code_does_nothing_with_only_the_inside_setting(start):
    app, run = start.app, start()
    run.tick_inside()
    app.gateway.keypad_arm(2)
    looked(run)
    run.socket.event()
    nothing_sent(app, run, mode=2)


def test_unlock_from_home_assistant_does_nothing(start):
    app, run = start.app, start()
    run.tick()
    run.tick_inside()
    app.gateway.keypad_arm(2)
    looked(run)
    run.socket.event(event=4, event_label="RF unlock operation", parameters={})
    nothing_sent(app, run, mode=2)


def test_a_fault_in_the_lock_link_does_not_stop_the_app(tmp_path, monkeypatch, caplog):
    class Served(Exception):
        pass

    def broken(*args, **kwargs):
        raise ValueError("private detail")

    def make_server(*args, **kwargs):
        served.append(kwargs["lock_link"])
        raise Served  # far enough

    served = []
    monkeypatch.setenv("SAC_OPTIONS_FILE", str(tmp_path / "options.json"))
    monkeypatch.setenv("SAC_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    monkeypatch.setattr(main, "start_lock_link", broken)
    monkeypatch.setattr(main, "make_server", make_server)
    with pytest.raises(Served):
        main.main()
    assert served == [None]
    assert "cannot start the lock link: ValueError" in caplog.text
    assert "private" not in caplog.text


# --- the loop that watches the arm state ---------------------------------------


class Stop(Exception):
    pass


def watch(tmp_path, api, *, linked=True, inside=False, passes=1, clock=None):
    store = LinkStore(tmp_path / "links.json")
    if inside:
        store.set_inside(DEVICE, LOCK, Window((1,), 420, 660), 1.0)
    if linked:
        store.set_linked(DEVICE, LOCK, True, 1.0)
    history = ArmHistory(tmp_path / "history.json")
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == passes:
            raise SystemExit

    with pytest.raises(SystemExit):
        main.observe_arm_state(api, history, store, clock=clock or time.time, sleep=sleep)
    assert waits == [1.0] * passes
    return history


def test_the_arm_state_is_read_only_while_a_lock_is_linked(tmp_path):
    calls = []

    class Api:
        def arm_state(self):
            calls.append(None)
            return ArmState(ready=False)

    watch(tmp_path, Api(), linked=False, passes=3)  # which proves that the loop ran
    assert calls == []
    watch(tmp_path, Api(), linked=False, inside=True, passes=2)
    assert len(calls) == 2


def test_the_clock_is_read_after_the_arm_state(tmp_path):
    now = [100.0]

    class Api:
        def arm_state(self):
            now[0] = 200.0  # the answer took a while
            return ArmState(ready=True, mode=1, counter=5)

    history = watch(tmp_path, Api(), clock=lambda: now[0])
    assert history.baseline(199.0) is None and history.baseline(200.0) == 5


def test_a_lasting_failure_to_watch_is_logged_once(tmp_path, caplog):
    answers = [GuardApiError(0, "private"), GuardApiError(0, "private"),
               ArmState(ready=False), ValueError("private")]

    class Api:
        def arm_state(self):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    watch(tmp_path, Api(), passes=4)
    assert [r.getMessage() for r in caplog.records] == [
        "cannot watch the arm state: GuardApiError", "cannot watch the arm state: ValueError"]
