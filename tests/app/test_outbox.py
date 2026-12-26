import copy
import json
import stat

import pytest

from sac_controller import outbox as ob
from sac_controller.arm_decision import ArmState
from sac_controller.guard_api import GuardApiError
from sac_controller.jobs import Hardware
from sac_controller.outbox import Outbox, load_record, make_gate
from sac_controller.provisioning import Provisioning
from sac_controller.settings_groups import CORE_TRAITS, GROUPS

GUARD = Provisioning("18b4300000000001", "0d4f000000000001", "192.168.1.42")
ANN = {"id": "1", "dict_key": 1, "user_id": "18b4300000000001", "name": "Ann", "pin": "424242",
       "role": "Owner", "enabled": True}
BOB = {"id": "2", "dict_key": 2, "user_id": "18b4300000000002", "name": "Bob", "pin": "535353",
       "role": "Guest", "enabled": True}
BASE = {"users": [ANN], "detects": [], "nfc_tokens": [], "fabric_secret_hex": "ab" * 36,
        "timezone_name": "UTC", "utc_offset_minutes": 0, "exit_allowance_sec": 60}
OPTIONAL = [g.name for g in GROUPS[1:]]


class World:
    """An outbox, its saved settings, a clock and a scripted Guard."""

    def __init__(self, layout):
        self.layout, self.t = layout, 1_800_000_000.0
        self.settings, self.guard = copy.deepcopy(BASE), GUARD
        self.hold, self.sub = (None, None), "s1"
        self.sent, self.answer = [], lambda settings, traits: ("accepted", "")
        self.box = self.start()

    def start(self):
        return Outbox(self.layout, self, read_settings=lambda: copy.deepcopy(self.settings),
                      target=lambda: self.guard, gate=lambda: self.hold, clock=lambda: self.t,
                      mono=lambda: self.t, sleep=lambda s: None)

    # what Outbox needs of GatewayPush
    def subscribed_at(self):
        return self.sub

    def send(self, settings, traits):
        self.sent.append((traits, copy.deepcopy(settings)))
        return self.answer(settings, traits)

    def run(self, seconds=10):
        """Pass time in 2 s steps, as the worker does. Returns the traits sent."""
        before, end = len(self.sent), self.t + seconds
        while self.t < end:
            while self.box.tick():
                self.t += 1
            self.t += ob.TICK_S
        return [t for t, _ in self.sent[before:]]

    def group(self, name):
        return next(g for g in self.box.status()["groups"] if g["name"] == name)

    def user(self, name):
        return next(u["state"] for u in self.box.status()["users"] if u["name"] == name)


@pytest.fixture
def world(layout):
    return World(layout)


@pytest.fixture
def settled(world):
    world.run()
    assert world.box.status()["state"] == "delivered"
    world.sent.clear()
    return world


def traits(name):
    return next(g.traits for g in GROUPS if g.name == name)


def test_first_run_sends_the_core_in_steps_then_each_group(world):
    assert world.run() == ["00001401", "00001401,0000001d", CORE_TRAITS, *map(traits, OPTIONAL)]
    assert world.box.status()["state"] == "delivered"
    assert world.run(3600) == []  # and then nothing


def test_nothing_happens_before_setup(world):
    world.guard = None
    assert world.run() == [] and world.box.status()["state"] == "inactive"


def test_one_change_sends_one_push(settled):
    settled.settings["exit_allowance_sec"] = 30
    assert settled.run() == [traits("arm_settings")]


def test_pin_change_goes_at_once_and_options_settle(settled):
    settled.settings["exit_allowance_sec"] = 30
    settled.settings["users"].append(BOB)
    assert settled.box.tick() is True
    assert settled.sent[-1][0] == CORE_TRAITS
    assert settled.box.tick() is False  # the option has not settled yet
    settled.t += ob.SETTLE_S
    assert settled.box.tick() is True and settled.sent[-1][0] == traits("arm_settings")


def test_a_burst_is_one_push(settled):
    for value in (10, 15, 30):
        settled.settings["exit_allowance_sec"] = value
        settled.box.tick()
        settled.t += 1
    assert settled.run() == [traits("arm_settings")]
    assert settled.sent[-1][1]["exit_allowance_sec"] == 30


def test_a_change_undone_sends_nothing(settled):
    settled.settings["exit_allowance_sec"] = 30
    settled.box.tick()
    settled.settings["exit_allowance_sec"] = 60
    assert settled.run() == []


def test_a_change_during_a_push_is_sent_after_it(settled):
    def answer(sent, _traits):
        settled.settings["users"] = [ANN]  # Bob is removed while his PIN is on its way
        return "accepted", ""
    settled.answer = answer
    settled.settings["users"] = [ANN, BOB]
    settled.box.tick()
    assert settled.user("Bob") == "removing"
    settled.run()
    assert [len(s["users"]) for _, s in settled.sent] == [2, 1]
    assert [u["name"] for u in settled.box.status()["users"]] == ["Ann"]


def test_schedule_opening_while_armed_is_sent(settled):
    settled.hold = (None, ob.ARMED)
    settled.settings["users"] = [ANN, {**BOB, "enabled": False}]
    settled.settings["exit_allowance_sec"] = 30
    assert settled.run() == [CORE_TRAITS]
    assert settled.user("Bob") == "off"
    settled.settings["users"][1]["enabled"] = True
    assert settled.run() == [CORE_TRAITS] and settled.user("Bob") == "active"
    assert settled.group("arm_settings")["reason"] == ob.ARMED
    settled.hold = (None, None)
    assert settled.run() == [traits("arm_settings")]


def test_the_first_push_waits_for_disarm(world):
    world.hold = (None, ob.ARMED)
    assert world.run(60) == [] and world.group("passcodes")["reason"] == ob.ARMED


def test_removed_user_stays_listed_until_the_guard_confirms(settled):
    settled.settings["users"] = [ANN, BOB]
    settled.run()
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.settings["users"] = [ANN]
    settled.run()
    assert settled.user("Bob") == "removing"
    assert settled.box.summary()["pins"] == {"delivered": False, "refused": False, "overdue": False}
    settled.run(ob.OVERDUE_S)
    assert settled.box.summary()["pins"]["overdue"] is True
    settled.hold = (None, None)
    settled.run()
    assert settled.box.summary()["pins"] == {"delivered": True, "refused": False, "overdue": False}
    assert [u["name"] for u in settled.box.status()["users"]] == ["Ann"]


def test_a_changed_pin_is_changing_not_active(settled):
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.settings["users"] = [{**ANN, "pin": "999999"}]
    settled.run()
    assert settled.user("Ann") == "changing"


def test_an_id_given_to_someone_else(settled):
    # Upstream gives a deleted user's ID to the next new user.
    settled.settings["users"] = [ANN, BOB]
    settled.run()
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.settings["users"] = [ANN, {**BOB, "name": "Cleo", "pin": "616161"}]
    settled.run()
    assert (settled.user("Cleo"), settled.user("Bob")) == ("not_yet_active", "removing")


def test_refused_group_stops_until_its_value_changes(settled):
    settled.answer = lambda s, t: ("refused", "Guard answered x") if t == traits("arm_settings") else ("accepted", "")
    settled.settings["exit_allowance_sec"] = 30
    settled.settings["timezone_name"] = "Europe/Paris"
    assert sorted(settled.run(7200)) == sorted([traits("arm_settings"), traits("time_zone")])
    assert settled.group("arm_settings")["state"] == "refused"
    settled.box = settled.start()  # a restart must not try it again either
    assert settled.run(7200) == []
    settled.answer = lambda s, t: ("accepted", "")
    settled.settings["exit_allowance_sec"] = 45
    assert settled.run() == [traits("arm_settings")]


def test_refused_passcodes_stop_everything(settled):
    settled.answer = lambda s, t: ("refused", "no")
    settled.settings["users"] = [ANN, BOB]
    settled.settings["exit_allowance_sec"] = 30
    assert settled.run(7200) == [CORE_TRAITS]
    assert settled.box.summary()["pins"]["refused"] is True
    assert settled.group("arm_settings")["reason"] == ob.AFTER_PASSCODES
    settled.answer = lambda s, t: ("accepted", "")
    settled.box.retry_now()
    assert settled.run() == [CORE_TRAITS, traits("arm_settings")]


def test_no_reply_backs_off(settled):
    times = []
    settled.answer = lambda s, t: (times.append(settled.t), ("no_reply", "No answer"))[1]
    settled.settings["exit_allowance_sec"] = 30
    settled.run(9000)
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert [round(g / 60, 1) for g in gaps[:5]] == pytest.approx([0.5, 2, 10, 60, 60], abs=0.2)
    assert settled.group("arm_settings")["reason"] == ob.RETRYING


def test_a_reconnect_brings_the_retry_forward(settled):
    settled.answer = lambda s, t: ("lost_subscription", "gone")
    settled.settings["exit_allowance_sec"] = 30
    settled.run(1000)  # now waiting for an hour
    settled.sent.clear()
    settled.sub = "s2"
    settled.answer = lambda s, t: ("accepted", "")
    assert settled.run(120) == [traits("arm_settings")]


def test_resubscribing_three_times_counts_as_refused(settled):
    settled.answer = lambda s, t: ("resubscribed", "restarted")
    settled.settings["exit_allowance_sec"] = 30
    assert len(settled.run(7200)) == ob.RESUBSCRIBES_MAX
    assert settled.group("arm_settings")["state"] == "refused"


def test_restart_resumes_from_the_record(world):
    world.answer = lambda s, t: ("accepted", "") if len(world.sent) <= 4 else ("no_reply", "")
    world.run()
    world.answer = lambda s, t: ("accepted", "")
    world.box = world.start()
    assert world.run() == [traits(n) for n in OPTIONAL[1:]]


def test_a_crash_before_the_answer_is_saved_only_sends_again(settled):
    def crash(s, t):
        raise RuntimeError("PIN 535353")
    settled.answer = crash
    settled.settings["users"] = [ANN, BOB]
    with pytest.raises(RuntimeError):
        settled.box.tick()
    settled.answer = lambda s, t: ("accepted", "")
    settled.box = settled.start()
    assert settled.run() == [CORE_TRAITS]


def test_the_worker_survives_and_does_not_log_the_message(settled, caplog):
    class Stop(BaseException):
        pass

    def sleep(_s):
        raise Stop
    settled.box._sleep = sleep
    settled.answer = lambda s, t: (_ for _ in ()).throw(RuntimeError("PIN 535353"))
    settled.settings["users"] = [ANN, BOB]
    with pytest.raises(Stop):
        settled.box.run_forever()
    assert "RuntimeError" in caplog.text and "535353" not in caplog.text


def test_another_guard_or_fabric_starts_from_nothing(settled):
    settled.guard = Provisioning(GUARD.guard_node_id, "0d4f000000000002", "192.168.1.42")
    assert settled.run()[:3] == ["00001401", "00001401,0000001d", CORE_TRAITS]


def test_resend_all_keeps_the_people(settled):
    settled.settings["users"] = [ANN, BOB]
    settled.run()
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.settings["users"] = [ANN]
    settled.box.resend_all()
    assert settled.user("Bob") == "removing"
    settled.sent.clear()
    settled.hold = (None, None)
    assert len(settled.run()) == 3 + len(OPTIONAL)


def test_resend_during_a_push_ignores_its_answer(settled):
    def answer(s, t):
        if len(settled.sent) == 1:
            settled.box.resend_all()
        return "accepted", ""
    settled.answer = answer
    settled.settings["users"] = [ANN, BOB]
    assert len(settled.run()) == 1 + 3 + len(OPTIONAL)


@pytest.mark.parametrize("text", ["", "{nope", "[]", '{"key": "zz"}', '{"key": 5}',
                                  json.dumps({"key": "ab" * 32, "core": "2", "groups": {}, "refused": {}, "users": [], "maybe": []})])
def test_a_damaged_record_sends_everything(layout, text):
    layout.sac_dir.mkdir(parents=True)
    layout.delivery_file.write_text(text)
    assert load_record(layout)["groups"] == {}
    assert len(World(layout).run()) == 3 + len(OPTIONAL)


def test_a_full_disk_does_not_stop_delivery(world, monkeypatch, caplog):
    def full(*a):
        raise OSError("/secret/path")
    monkeypatch.setattr(ob, "write_private_json", full)
    assert len(world.run()) == 3 + len(OPTIONAL)
    assert "OSError" in caplog.text and "/secret/path" not in caplog.text


def test_no_pin_or_fingerprint_leaves(settled):
    settled.settings["users"] = [ANN, BOB]
    settled.run()
    text = layout_text = settled.layout.delivery_file.read_text()
    assert "424242" not in text and "535353" not in text and "ab" * 36 not in layout_text
    assert stat.S_IMODE(settled.layout.delivery_file.stat().st_mode) == 0o600
    record, shown = json.loads(text), json.dumps(settled.box.status())
    for secret in ("424242", "535353", record["key"], *record["groups"].values(),
                   *(u["fp"] for u in record["users"])):
        assert secret not in shown
    assert "Ann" not in json.dumps(settled.box.summary())


def test_undoing_a_change_the_guard_may_have_applied_is_sent(settled):
    settled.answer = lambda s, t: ("no_reply", "No answer")
    settled.settings["users"] = [ANN, BOB]
    settled.box.tick()
    settled.box = settled.start()  # a restart must not forget it
    settled.settings["users"] = [ANN]
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.box.tick()
    assert settled.user("Bob") == "removing" and settled.user("Ann") == "active"
    settled.hold = (None, None)
    settled.answer = lambda s, t: ("accepted", "")
    assert settled.run() == [CORE_TRAITS]
    assert [u["name"] for u in settled.box.status()["users"]] == ["Ann"]


def test_a_pin_changed_back_without_an_answer_is_in_doubt(settled):
    settled.answer = lambda s, t: ("no_reply", "No answer")
    settled.settings["users"] = [{**ANN, "pin": "999999"}]
    settled.box.tick()
    settled.settings["users"] = [ANN]
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.box.tick()
    assert settled.user("Ann") == "changing"


def test_pins_still_go_while_armed_after_send_everything(settled):
    settled.hold = (None, ob.ARMED)
    settled.box.resend_all()
    assert settled.run() == ["00001401", "00001401,0000001d", CORE_TRAITS, traits("nest_tags")]


class Api:
    def __init__(self, mode=1, ready=True, **status):
        self.arm = ArmState(ready=ready, mode=mode, counter=1, heard_at=1.0)
        self.body = {"combined_alarm_state": "NOT_ALARMING", "arm_state": "DISARMED", **status}

    def arm_state(self):
        return self.arm

    def status(self):
        if self.body.get("down"):
            raise GuardApiError(503, "x")
        return self.body


class Live:
    def __init__(self, live=True):
        self._live = live

    def live(self):
        return self._live


@pytest.mark.parametrize("api,live,want", [
    (Api(), True, (None, None)),
    (Api(mode=2), True, (None, ob.ARMED)),
    (Api(mode=3), True, (None, ob.ARMED)),
    (Api(mode=3, arm_state="ARMING"), True, (ob.BUSY, ob.BUSY)),
    (Api(mode=3, combined_alarm_state="PREALARMING"), True, (ob.BUSY, ob.BUSY)),
    (Api(mode=3, combined_alarm_state="ALARMING"), True, (ob.BUSY, ob.BUSY)),
    (Api(ready=False), True, (ob.OFFLINE, ob.OFFLINE)),
    (Api(down=True), True, (ob.OFFLINE, ob.OFFLINE)),
    (Api(), False, (ob.OFFLINE, ob.OFFLINE)),
])
def test_gate(layout, api, live, want):
    assert make_gate(layout, Live(live), api, Hardware())() == want


def test_gate_waits_after_a_command(layout):
    layout.command_result_file.parent.mkdir(parents=True)
    layout.command_result_file.write_text("{}")
    at = layout.command_result_file.stat().st_mtime
    assert make_gate(layout, Live(), Api(), Hardware(), clock=lambda: at + 9)() == (ob.BUSY, ob.BUSY)
    assert make_gate(layout, Live(), Api(), Hardware(), clock=lambda: at + 10)() == (None, None)


def test_gate_waits_for_a_job(layout):
    hardware = Hardware()
    with hardware.job():
        assert make_gate(layout, Live(), Api(), hardware)() == (ob.BUSY, ob.BUSY)
    assert make_gate(layout, Live(), Api(), hardware)() == (None, None)


def test_no_push_beside_a_job_and_the_hardware_is_free_after_one(settled):
    settled.settings["users"] = [ANN, BOB]
    with settled.box._hardware.job():
        assert settled.box.tick() is False and settled.sent == []
    held = []
    settled.answer = lambda s, t: (held.append(settled.box._hardware.try_push()), ("accepted", ""))[1]
    assert settled.box.tick() is True
    assert held == [False] and settled.box._hardware.try_push() is True


def test_refresh_shows_a_save_at_once(settled):
    settled.settings["users"] = [ANN, BOB]
    assert settled.box.status()["state"] == "delivered"
    settled.box.refresh()
    assert settled.box.status()["state"] == "pending"


DETECT = {"node_id": "18b4300000000aaa", "fixture_label": "Door"}


def test_detects_have_their_own_file_and_status(world):
    path = world.layout.detect_settings_file
    world.settings["detects"] = [DETECT]
    world.hold = ("guard_offline", "guard_offline")
    world.run()  # not even the Guard is needed
    first = json.loads(path.read_text())
    assert first["detects"] == [DETECT] and "424242" not in path.read_text()
    assert world.box.status()["detects"] == [
        {"id": DETECT["node_id"], "name": "Door", "state": "pending", "reason": "detect_offline"}]
    world.box.retry_now()  # nothing was refused, so nothing is sent again
    assert json.loads(path.read_text()) == first
    world.layout.state_dir.mkdir(parents=True, exist_ok=True)
    world.layout.detects_state_file.write_text(json.dumps(
        {"detects": {DETECT["node_id"]: {"sac_settings_refused": first["version"]}}}))
    world.box.retry_now()
    second = json.loads(path.read_text())
    assert second["version"] > first["version"]
    world.box.resend_all()
    assert json.loads(path.read_text())["version"] > second["version"]


def test_a_renamed_user_is_not_shown_as_removed(settled):
    settled.settings["users"] = [{**ANN, "name": "Anna"}]
    settled.box.refresh()
    assert settled.box.status()["users"] == [{"id": "1", "name": "Anna", "state": "active"}]
