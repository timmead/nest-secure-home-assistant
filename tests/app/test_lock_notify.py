import logging

import pytest

from sac_controller.arm_decision import ArmState
from sac_controller.arm_history import ArmHistory
from sac_controller.disarm_job import DisarmJobs, Unlock
from sac_controller.ha_client import HaError
from sac_controller.lock_notify import Notifier

LOCK = "Front Door Lock"
PHONE = "mobile_app_pixel"


def message(kind="expired", number="m1", lock=LOCK):
    return {"id": number, "kind": kind, "lock_name": lock}


class Jobs:
    def __init__(self, current=None):
        self.current, self.sent = current, []
        self.activity = None

    def take_activity(self):
        activity, self.activity = self.activity, None
        return activity

    def snapshot(self):
        return {"job": None, "last": None,
                "message": None if self.current is None else dict(self.current)}

    def message_sent(self, message_id):
        self.sent.append(message_id)
        if self.current is not None and self.current["id"] == message_id:
            self.current = None


class Links:
    def __init__(self, phone=PHONE):
        self.service = phone

    def phone(self):
        return self.service


class Send:
    """Records every call; `failing` maps a domain to the exception it raises."""

    def __init__(self):
        self.calls, self.failing, self.during = [], {}, None

    def __call__(self, domain, service, data):
        self.calls.append((domain, service, data))
        if self.during:
            during, self.during = self.during, None
            during()
        if domain in self.failing:
            raise self.failing[domain]

    def domains(self):
        return [domain for domain, _, _ in self.calls]

    def texts(self):
        return [data["message"] for _, _, data in self.calls]


class Registry:
    """Home Assistant's lists of entities and devices."""

    def __init__(self):
        self.entities = [
            {"entity_id": "lock.front_door", "platform": "zwave_js", "device_id": "front"},
            {"entity_id": "sensor.guard_battery", "platform": "secure_alarm_companion",
             "device_id": "guard"},
            {"entity_id": "alarm_control_panel.alarmo", "platform": "alarmo"},
            {"entity_id": "alarm_control_panel.hall", "platform": "secure_alarm_companion",
             "device_id": "guard", "name": None, "disabled_by": None}]
        self.devices = [{"id": "front", "name": "Yale"}, {"id": "guard", "name": "Nest Guard"}]

    def panel(self):
        return self.entities[-1]

    def __call__(self, command):
        answer = {"config/entity_registry/list": self.entities,
                  "config/device_registry/list": self.devices}[command]
        if isinstance(answer, Exception):
            raise answer
        return answer


def build(current=None, phone=PHONE, registry=None):
    jobs, links, send = Jobs(current), Links(phone), Send()
    return jobs, links, send, Notifier(jobs, links, send, registry or Registry())


@pytest.mark.parametrize("kind,text", [
    ("still_trying", "Front Door Lock was unlocked, but the Guard isn't disarmed yet. "
                     "Still trying. Use the Guard's keypad if you're there."),
    ("expired", "The Guard could not be disarmed after Front Door Lock was unlocked."),
    ("order_unknown", "Front Door Lock was unlocked, but the Guard may have been armed since, "
                      "so it was left armed."),
    ("armed_again", "The Guard was armed again, so it was left armed."),
    ("disarmed", "The Guard is now disarmed."),
    ("dropped", "The setting for Front Door Lock was turned off, so the app stopped trying."),
])
def test_texts(kind, text):
    jobs, _, send, notifier = build(message(kind))
    notifier.tick()
    assert send.texts() == [text, text]
    assert jobs.sent == ["m1"]


def test_replaces_the_earlier_message():
    jobs, _, send, notifier = build(message("disarmed"))
    notifier.tick()
    assert send.calls == [
        ("persistent_notification", "create",
         {"message": "The Guard is now disarmed.", "notification_id": "sac_lock_link"}),
        ("notify", PHONE,
         {"message": "The Guard is now disarmed.", "data": {"tag": "sac_lock_link"}})]


@pytest.mark.parametrize("error", [HaError("not_reachable"), RuntimeError("boom")])
def test_kept_until_sent(error):
    jobs, _, send, notifier = build(message())
    send.failing["persistent_notification"] = error
    notifier.tick()
    notifier.tick()
    assert send.domains() == ["persistent_notification"] * 2  # never the phone
    assert jobs.sent == [] and jobs.current == message()
    send.failing.clear()
    notifier.tick()
    assert send.domains()[2:] == ["persistent_notification", "notify"]
    assert jobs.sent == ["m1"]


@pytest.mark.parametrize("error,reason", [(HaError("http_400"), "http_400"),
                                          (RuntimeError("secret text"), "RuntimeError")])
def test_phone_failure_does_not_repeat_the_other(caplog, error, reason):
    caplog.set_level(logging.DEBUG)
    jobs, _, send, notifier = build(message())
    send.failing["notify"] = error
    notifier.tick()
    assert jobs.sent == ["m1"]
    notifier.tick()
    assert send.domains() == ["persistent_notification", "notify"]
    assert [reason in r.getMessage() for r in caplog.records] == [True]
    for private in ("secret text", LOCK, PHONE):
        assert private not in caplog.text


def test_every_phone_failure_is_logged(caplog):
    jobs, _, send, notifier = build(message())
    send.failing["notify"] = HaError("http_400")
    notifier.tick()
    jobs.current = message(number="m2")
    notifier.tick()
    assert len(caplog.records) == 2


def test_newer_message_during_a_send():
    jobs, _, send, notifier = build(message("still_trying"))
    send.during = lambda: setattr(jobs, "current", message("disarmed", "m2"))
    notifier.tick()
    assert jobs.current == message("disarmed", "m2")
    assert len(send.calls) == 2  # one message a tick
    notifier.tick()
    assert send.texts()[2:] == ["The Guard is now disarmed."] * 2
    assert jobs.sent == ["m1", "m2"]


def test_phone_is_read_for_each_message():
    jobs, links, send, notifier = build(message())
    for number, phone in (("m1", PHONE), ("m2", "mobile_app_other"), ("m3", None)):
        jobs.current, links.service = message(number=number), phone
        notifier.tick()
    assert [service for _, service, _ in send.calls] == [
        "create", PHONE, "create", "mobile_app_other", "create"]
    assert jobs.sent == ["m1", "m2", "m3"]


def test_nothing_to_send():
    jobs, _, send, notifier = build()
    notifier.tick()
    assert send.calls == [] and jobs.sent == []


def test_an_unknown_kind_does_not_block(caplog):
    jobs, _, send, notifier = build(message("surprise"))
    notifier.tick()
    assert send.calls == [] and jobs.sent == ["m1"]
    assert len(caplog.records) == 1


@pytest.mark.parametrize("error,reason", [(HaError("not_reachable"), "not_reachable"),
                                          (RuntimeError("secret text"), "RuntimeError")])
def test_a_failure_is_logged_once(caplog, error, reason):
    caplog.set_level(logging.DEBUG)
    jobs, _, send, notifier = build(message())
    send.failing["persistent_notification"] = error
    notifier.tick()
    jobs.current = message("dropped", "m2")  # a new message in the same outage
    notifier.tick()
    assert len(caplog.records) == 1
    send.failing.clear()
    notifier.tick()
    send.failing["persistent_notification"] = error
    jobs.current = message(number="m3")
    notifier.tick()
    notifier.tick()
    assert [reason in r.getMessage() for r in caplog.records] == [True, True]
    for private in ("secret text", LOCK, PHONE, "Guard"):
        assert private not in caplog.text


class Stop(BaseException):
    pass


def test_the_loop_survives_any_error(caplog):
    jobs, _, _, notifier = build()
    events = []
    snapshot = jobs.snapshot

    def tick_seen():
        events.append("tick")
        if len(events) == 1:
            raise ValueError("secret text")
        return snapshot()

    def sleep(seconds):
        events.append(seconds)
        if len(events) > 2:
            raise Stop
        jobs.current = message()

    jobs.snapshot = tick_seen
    with pytest.raises(Stop):
        notifier.run_forever(sleep=sleep)
    assert events == ["tick", 1.0, "tick", 1.0]
    assert jobs.sent == ["m1"]
    assert "ValueError" in caplog.text and "secret text" not in caplog.text


def test_with_the_disarm_jobs(tmp_path):
    now = [1000.0]
    history = ArmHistory(tmp_path / "history.json")
    history.observe(ArmState(True, 3, 7, heard_at=990.0), now=900.0)
    jobs = DisarmJobs(tmp_path / "pending-disarm.json", history, None, clock=lambda: now[0])
    send = Send()
    notifier = Notifier(jobs, Links(None), send, Registry())
    jobs.submit(Unlock("front", LOCK, now[0], 2))
    notifier.tick()
    assert send.calls == []
    now[0] += 20  # no step(): a blocked attempt must not delay the message
    send.during = lambda: jobs.drop("front")
    notifier.tick()
    notifier.tick()
    notifier.tick()
    assert send.texts() == [
        "Front Door Lock was unlocked, but the Guard isn't disarmed yet. Still trying. "
        "Use the Guard's keypad if you're there.",
        "The setting for Front Door Lock was turned off, so the app stopped trying."]
    assert jobs.snapshot()["message"] is None


# --- the Activity entry -----------------------------------------------------

def entry(message, name="Nest Guard"):
    return ("logbook", "log", {"name": name, "message": message, "domain": "alarm_control_panel",
                               "entity_id": "alarm_control_panel.hall"})


@pytest.mark.parametrize("slot,inside,text", [
    (1, False, "disarmed by Front Door Lock (code slot 1)"),
    (0, False, "disarmed by Front Door Lock (code slot 0)"),
    (None, False, "disarmed by Front Door Lock"),
    (None, True, "disarmed by Front Door Lock (from inside)")])
def test_activity_entry_on_the_guard(slot, inside, text):
    jobs, _, send, notifier = build()
    jobs.activity = {"lock_name": LOCK, "slot": slot, "inside": inside}
    notifier.tick()
    notifier.tick()
    assert send.calls == [entry(text)]


@pytest.mark.parametrize("panel,device,name", [
    ({"name": "Alarm"}, {"name_by_user": "Hall"}, "Alarm"),
    ({}, {"name_by_user": "Hall"}, "Hall"),
    ({"device_id": None}, {}, "Guard")])
def test_activity_entry_uses_the_guards_name(panel, device, name):
    registry = Registry()
    registry.panel().update(panel)
    registry.devices[1].update(device)
    jobs, _, send, notifier = build(registry=registry)
    jobs.activity = {"lock_name": LOCK, "slot": None, "inside": False}
    notifier.tick()
    assert send.calls == [entry("disarmed by Front Door Lock", name)]


@pytest.mark.parametrize("change", [{"disabled_by": "user"}, {"platform": "other"}])
def test_no_activity_entry_without_the_guards_panel(change):
    registry = Registry()
    registry.panel().update(change)
    jobs, _, send, notifier = build(registry=registry)
    jobs.activity = {"lock_name": LOCK, "slot": 1, "inside": False}
    notifier.tick()
    assert send.calls == []


@pytest.mark.parametrize("where", ["registry", "logbook"])
def test_activity_failure_is_logged_and_not_repeated(caplog, where):
    registry = Registry()
    jobs, _, send, notifier = build(message(), registry=registry)
    if where == "registry":
        registry.entities = RuntimeError("secret text")
    else:
        send.failing["logbook"] = RuntimeError("secret text")
    jobs.activity = {"lock_name": LOCK, "slot": 1, "inside": False}
    notifier.tick()
    notifier.tick()
    assert send.domains()[:2] == ["persistent_notification", "notify"]  # the message goes first
    assert send.domains()[2:] == (["logbook"] if where == "logbook" else [])
    assert [r.getMessage() for r in caplog.records] == [
        "cannot write to the activity log: RuntimeError"]


def test_a_message_that_cannot_be_sent_does_not_hold_back_the_activity_entry():
    jobs, _, send, notifier = build(message())
    send.failing["persistent_notification"] = HaError("http_500")
    jobs.activity = {"lock_name": LOCK, "slot": 1, "inside": False}
    notifier.tick()
    assert send.domains() == ["persistent_notification", "logbook"]
