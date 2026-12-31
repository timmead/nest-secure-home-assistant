import json
import logging
import stat
import threading
from datetime import datetime, timezone

import pytest

from sac_controller import lock_links
from sac_controller.controller import InvalidRequest, ProvisionError
from sac_controller.disarm_job import Unlock
from sac_controller.ha_client import HaError
from sac_controller.lock_links import (Inside, Link, LinkStore, LockLink, catch_up, list_locks,
                                       list_phones, match_unlock)
from sac_controller.time_window import Window
from tests.app.test_ha_client import Clock, in_thread, wait_for
from tests.app.test_lock_disarm import SignallingLock

FIRED = "2026-12-24T01:20:23.836832+00:00"
AT = datetime(2026, 12, 24, 1, 20, 23, 836832, tzinfo=timezone.utc).timestamp()
LINKS = {"front": Link("Front Door Lock", AT - 3600)}
MORNING = Window((1, 2, 3, 4, 5, 6, 7), 420, 660)
LA = "America/Los_Angeles"  # where AT is 17:20 on a Wednesday
EVENING = Window((3,), 17 * 60, 18 * 60)
INSIDES = {"front": Inside("Front Door Lock", AT - 3600, EVENING)}
MANUAL = {"event": 2, "event_label": "Manual unlock operation", "parameters": {}}


def event(data=None, **changes):
    built = {"event_type": "zwave_js_notification",
             "data": {"domain": "zwave_js", "node_id": 30, "device_id": "front",
                      "command_class": 113, "command_class_name": "Notification", "type": 6,
                      "event": 6, "label": "Access Control",
                      "event_label": "Keypad unlock operation", "parameters": {"userId": 2}},
             "origin": "LOCAL", "time_fired": FIRED}
    built["data"].update(data or {})
    built.update(changes)
    return built


def test_match_unlock():
    assert match_unlock(event(), LINKS) == Unlock("front", "Front Door Lock", AT, 2)


@pytest.mark.parametrize("fired", ["2026-12-24T01:20:23.836832Z",
                                   "2026-12-24T02:20:23.836832+01:00"])
def test_match_unlock_reads_other_zones(fired):
    assert match_unlock(event(time_fired=fired), LINKS).at == AT


@pytest.mark.parametrize("data", [
    {"device_id": "garage"}, {"device_id": None}, {"device_id": ["front"]},
    {"event": 2}, {"event": 5}, {"type": 7}, {"command_class": 98},
    {"event": "6"}, {"event": 6.0}, {"type": "6"}, {"type": 6.0},
    {"command_class": "113"}, {"command_class": 113.0},
])
def test_other_events_do_not_match(data):
    assert match_unlock(event(data), LINKS) is None


@pytest.mark.parametrize("missing", ["device_id", "command_class", "type", "event"])
def test_an_event_missing_a_field_does_not_match(missing):
    built = event()
    del built["data"][missing]
    assert match_unlock(built, LINKS) is None


@pytest.mark.parametrize("bad", [
    None, [], "text", {}, event(data=None, event_type="zwave_js_value_notification"),
    event(event_type=None), {"event_type": "zwave_js_notification"},
    {"event_type": "zwave_js_notification", "data": [1], "time_fired": FIRED},
])
def test_bad_shapes_do_not_match(bad):
    assert match_unlock(bad, LINKS) is None


@pytest.mark.parametrize("fired", [None, 5, "", "yesterday", "2026-12-24T01:20:23"])
def test_unusable_time_is_warned_about(fired, caplog):
    assert match_unlock(event(time_fired=fired), LINKS) is None
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


@pytest.mark.parametrize("linked_at", [AT, AT + 3600])
def test_a_live_unlock_counts_whatever_the_clock_said_at_linking(linked_at):
    assert match_unlock(event(), {"front": Link("Front", linked_at)}).at == AT


@pytest.mark.parametrize("parameters", [
    None, {}, {"userId": "2"}, {"userId": 2.0}, {"userId": True}, [2],
])
def test_missing_slot_still_matches(parameters):
    assert match_unlock(event({"parameters": parameters}), LINKS).slot is None


def test_match_a_manual_unlock():
    knob = Unlock("front", "Front Door Lock", AT, None, inside=True)
    assert match_unlock(event(MANUAL), {}, INSIDES) == knob
    assert match_unlock(event(MANUAL), LINKS, INSIDES) == knob
    assert match_unlock(event({**MANUAL, "parameters": {"userId": 2}}), {}, INSIDES) == knob


def test_each_unlock_needs_its_own_setting():
    assert match_unlock(event(MANUAL), LINKS, {}) is None
    assert match_unlock(event(), {}, INSIDES) is None
    assert match_unlock(event(), LINKS, INSIDES) == Unlock("front", "Front Door Lock", AT, 2)


@pytest.mark.parametrize("number", [1, 3, 4, 5, "2", 2.0, True, None])
def test_other_events_do_not_match_with_both_settings(number):
    assert match_unlock(event({"event": number}), LINKS, INSIDES) is None


def entity(entity_id, device_id="d1", platform="zwave_js", **extra):
    return {"entity_id": entity_id, "platform": platform, "device_id": device_id,
            "area_id": None, "name": None, "original_name": None, "disabled_by": None, **extra}


def device(device_id, **extra):
    return {"id": device_id, "area_id": None, "name_by_user": None, "name": None,
            "disabled_by": None, **extra}


def registries(entities, devices=(), areas=()):
    answers = {"config/entity_registry/list": list(entities),
               "config/device_registry/list": list(devices),
               "config/area_registry/list": list(areas)}
    return lambda type, **fields: answers[type]


def test_list_locks():
    call = registries(
        [entity("lock.front", "d1", name="Front", area_id="hall", original_name="x"),
         entity("lock.matter", "d2", platform="matter"),
         entity("lock.off", "d3", disabled_by="user"),
         entity("lock.virtual", None, platform="template", original_name="Virtual"),
         entity("lock.bare", "d4", name="", original_name=""),
         entity("lock.model", "d5", name="", original_name="ignored"),
         entity("light.front", "d6"),
         entity("lock.orig", "d7", original_name="Original"),
         "junk", {"platform": "zwave_js"}],
        [device("d1", name_by_user="ignored", area_id="garage"),
         device("d2", name="ignored", name_by_user="Back", area_id="garage"),
         device("d4", name="", name_by_user=""), device("d5", name="Model"),
         device("d7", area_id="gone")],
        [{"area_id": "hall", "name": "Entry Hall"}, {"area_id": "garage", "name": "Garage"}])
    links = {"d1": Link("Old name", 1.0), "lost": Link("Attic", 2.0)}

    def row(device_id, name, area=None, supported=True, linked=False, found=True):
        return {"device_id": device_id, "name": name, "area": area, "supported": supported,
                "linked": linked, "inside": None, "found": found}

    assert list_locks(call, links) == [
        row("lost", "Attic", supported=False, linked=True, found=False),
        row("d2", "Back", "Garage", supported=False),
        row("d1", "Front", "Entry Hall", linked=True),
        row("d5", "Model"),
        row("d7", "Original"),
        row(None, "Virtual", supported=False),
        row("d4", "lock.bare"),
    ]


def test_list_locks_marks_the_inside_setting():
    window = {"days": [3], "start_min": 1020, "end_min": 1080}
    call = registries([entity("lock.front", "front", name="Front")])
    insides = {**INSIDES, "lost": Inside("Attic", 1.0, EVENING)}
    rows = list_locks(call, {"both": Link("Both", 1.0)},
                      {**insides, "both": Inside("Both", 1.0, EVENING)})
    assert [(r["device_id"], r["linked"], r["inside"], r["found"]) for r in rows] == [
        ("lost", False, window, False), ("both", True, window, False),
        ("front", False, window, True)]


@pytest.mark.parametrize("order", [1, -1])
def test_one_row_per_device_prefers_zwave(order):
    entities = [entity("lock.cloud", platform="cloud", name="Cloud"),
                entity("lock.zwave", name="Zwave")][::order]
    assert [r["name"] for r in list_locks(registries(entities), {})] == ["Zwave"]
    entities = [entity("lock.a", platform="a", name="A"),
                entity("lock.b", platform="b", name="B")][::order]
    assert [r["name"] for r in list_locks(registries(entities), {})] == [entities[0]["name"]]


def test_list_locks_lets_errors_through():
    def fail(type, **fields):
        raise HaError("timeout")

    with pytest.raises(HaError):
        list_locks(fail, {})
    with pytest.raises(HaError):  # not a list: keep the last one rather than show none
        list_locks(lambda type, **fields: None, {})


def test_an_area_row_without_an_id_names_nothing():
    call = registries([entity("lock.front", name="Front")], [device("d1")],
                      [{"name": "Stray"}, {"area_id": "", "name": "Empty"}])
    assert list_locks(call, {})[0]["area"] is None


def test_list_phones():
    services = {"notify": {"mobile_app_zed": {}, "persistent_notification": {},
                           "mobile_app_abe": {}}, "light": {"turn_on": {}}}
    assert list_phones(lambda type: services) == ["mobile_app_abe", "mobile_app_zed"]
    assert list_phones(lambda type: {}) == []
    with pytest.raises(HaError):
        list_phones(lambda type: None)


NOW = AT + 60


def entry(when=AT, label="Keypad unlock operation", domain="zwave_js"):
    return {"when": when, "name": "Front Door Lock", "domain": domain,
            "message": f"fired Notification CC 'notification' event 'Access Control': '{label}'"}


class Logbook:
    def __init__(self, **answers):
        self.answers, self.calls = answers, []

    def __call__(self, type, **fields):
        self.calls.append((type, fields))
        answer = self.answers.get(fields["device_ids"][0], [])
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_catch_up_asks_per_device_for_15_minutes():
    call = Logbook(front=[entry()], back=[entry(AT - 1)])
    links = {**LINKS, "back": Link("Back", 0.0)}
    assert catch_up(call, links, NOW) == (
        [Unlock("back", "Back", AT - 1, None), Unlock("front", "Front Door Lock", AT, None)], True)
    start = datetime.fromtimestamp(NOW - 900, timezone.utc).isoformat()
    assert call.calls == [
        ("logbook/get_events", {"start_time": start, "device_ids": ["front"]}),
        ("logbook/get_events", {"start_time": start, "device_ids": ["back"]})]


def test_catch_up_with_no_links_asks_nothing():
    call = Logbook()
    assert catch_up(call, {}, NOW) == ([], True)
    assert not call.calls


def test_catch_up_matches_exact_label():
    skipped = [entry(label="Manual unlock operation"), entry(label="Keypad lock operation"),
               entry(label="Not a Keypad unlock operation"), entry(domain="lock"),
               entry(domain=None), entry(when=None), entry(when="1"), entry(when=True),
               entry(when=float("nan")), entry(when=10**400), None, "text", {},
               {"when": AT, "domain": "zwave_js", "message": 5},
               {"when": AT, "domain": "zwave_js", "state": "unlocked"}]
    found, complete = catch_up(Logbook(front=skipped + [entry()]), LINKS, NOW)
    assert found == [Unlock("front", "Front Door Lock", AT, None)] and complete


def test_catch_up_ignores_unlocks_before_linking():
    links = {"front": Link("Front", AT)}
    call = Logbook(front=[entry(AT - 1), entry(AT), entry(AT + 1)])
    assert [u.at for u in catch_up(call, links, NOW)[0]] == [AT + 1]


def test_catch_up_leaves_out_unlocks_later_than_now():
    call = Logbook(front=[entry(NOW), entry(NOW + 1)])
    assert [u.at for u in catch_up(call, LINKS, NOW)[0]] == [NOW]


@pytest.mark.parametrize("answer", [HaError("unknown_command"), ValueError("code 1234"),
                                    {"message": "code 1234"}, None])
def test_catch_up_failure_is_logged_not_raised(answer, caplog):
    call = Logbook(front=answer, back=[entry()])
    links = {**LINKS, "back": Link("Back", 0.0)}
    assert catch_up(call, links, NOW) == ([Unlock("back", "Back", AT, None)], False)
    assert len(call.calls) == 2
    assert caplog.records and "1234" not in caplog.text
    if isinstance(answer, HaError):
        assert answer.code in caplog.text


def manual(when=AT):
    return entry(when, "Manual unlock operation")


def test_catch_up_finds_manual_unlocks():
    call = Logbook(front=[manual(), entry(AT + 1)], back=[manual()])
    links = {**LINKS, "back": Link("Back", 0.0)}
    assert catch_up(call, links, NOW, INSIDES, LA) == (
        [Unlock("front", "Front Door Lock", AT, None, inside=True),
         Unlock("front", "Front Door Lock", AT + 1, None)], True)
    assert [fields["device_ids"] for _, fields in call.calls] == [["front"], ["back"]]  # once each


def test_catch_up_with_only_the_inside_setting():
    call = Logbook(front=[entry(), entry(label="RF unlock operation"),
                          entry(label="Auto unlock operation"), manual(AT - 1)])
    assert catch_up(call, {}, NOW, INSIDES, LA)[0] == [
        Unlock("front", "Front Door Lock", AT - 1, None, inside=True)]


def test_catch_up_counts_manual_unlocks_since_the_setting():
    insides = {"front": Inside("Front", AT, EVENING)}
    call = Logbook(front=[manual(AT - 1), manual(AT), manual(AT + 1), manual(NOW + 1)])
    assert [u.at for u in catch_up(call, {}, NOW, insides, LA)[0]] == [AT + 1]


def test_catch_up_judges_the_window_by_the_time_of_the_unlock():
    six = AT - AT % 60 + 40 * 60  # 18:00, when the window ends
    call = Logbook(front=[manual(six - 1), manual(six)])
    assert [u.at for u in catch_up(call, {}, six + 60, INSIDES, LA)[0]] == [six - 1]


def test_catch_up_without_a_time_zone_is_incomplete_only_for_the_knob():
    call = Logbook(front=[entry(), manual()])
    code = [Unlock("front", "Front Door Lock", AT, None)]
    assert catch_up(call, LINKS, NOW, INSIDES, None) == (code, False)
    assert catch_up(call, LINKS, NOW, {}, None) == (code, True)


def test_links_survive_a_restart(tmp_path):
    path = tmp_path / "sac" / "lock-links.json"
    store = LinkStore(path)
    assert store.links() == {} and store.phone() is None
    store.set_linked("front", "Front", True, 100.0)
    store.set_phone("mobile_app_phone")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = LinkStore(path)
    assert again.links() == {"front": Link("Front", 100.0)}
    assert again.phone() == "mobile_app_phone"
    again.set_linked("front", "Front", False, 200.0)
    again.set_phone(None)
    assert LinkStore(path).links() == {} and LinkStore(path).phone() is None


def test_ticking_again_keeps_the_time(tmp_path):
    store = LinkStore(tmp_path / "links.json")
    store.set_linked("front", "Front", True, 100.0)
    store.set_linked("front", "Front door", True, 200.0)
    assert store.links() == {"front": Link("Front door", 100.0)}
    store.set_linked("front", "Front door", False, 300.0)
    store.set_linked("front", "Front door", True, 400.0)
    assert store.links() == {"front": Link("Front door", 400.0)}


def test_links_is_a_copy(tmp_path):
    store = LinkStore(tmp_path / "links.json")
    store.links()["x"] = Link("x", 0.0)
    assert store.links() == {}


def test_failed_save_changes_nothing(tmp_path, monkeypatch):
    path = tmp_path / "links.json"
    store = LinkStore(path)
    store.set_linked("front", "Front", True, 100.0)
    store.set_phone("mobile_app_a")
    store.set_inside("front", "Front", MORNING, 100.0)

    def fail(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(lock_links, "_write_atomic", fail)
    for change in (lambda: store.set_linked("back", "Back", True, 200.0),
                   lambda: store.set_linked("front", "Front", False, 200.0),
                   lambda: store.set_phone("mobile_app_b"), lambda: store.set_phone(None),
                   lambda: store.set_inside("back", "Back", MORNING, 200.0),
                   lambda: store.set_inside("front", "Front", None, 200.0),
                   lambda: store.rename("front", "Door")):
        with pytest.raises(OSError):
            change()
        assert store.links() == {"front": Link("Front", 100.0)}
        assert store.phone() == "mobile_app_a"
        assert store.insides() == {"front": Inside("Front", 100.0, MORNING)}


def test_the_two_settings_are_independent(tmp_path):
    path = tmp_path / "links.json"
    store = LinkStore(path)
    assert not store.any()
    store.set_inside("front", "Front", MORNING, 5.0)
    assert store.any() and store.links() == {}
    store.set_linked("front", "Front", True, 6.0)
    store.set_linked("front", "Front", False, 7.0)
    assert LinkStore(path).insides() == {"front": Inside("Front", 5.0, MORNING)}
    store.set_inside("front", "Front", None, 8.0)
    assert not LinkStore(path).any()


def test_a_changed_window_counts_from_then(tmp_path):
    store = LinkStore(tmp_path / "links.json")
    store.set_inside("front", "Front", MORNING, 5.0)
    store.set_inside("front", "Door", MORNING, 6.0)
    assert store.insides() == {"front": Inside("Door", 5.0, MORNING)}
    evening = Window((5,), 1320, 360)
    store.set_inside("front", "Door", evening, 7.0)
    assert store.insides() == {"front": Inside("Door", 7.0, evening)}


def test_the_inside_setting_is_saved_flat_beside_the_rest(tmp_path):
    path = tmp_path / "links.json"
    store = LinkStore(path)
    store.set_inside("front", "Front", MORNING, 5.0)
    store.set_phone("mobile_app_a")
    assert json.loads(path.read_text()) == {
        "locks": {}, "phone": "mobile_app_a",
        "inside": {"front": {"name": "Front", "since": 5.0, "days": [1, 2, 3, 4, 5, 6, 7],
                             "start_min": 420, "end_min": 660}}}
    assert LinkStore(path).insides() == {"front": Inside("Front", 5.0, MORNING)}


@pytest.mark.parametrize("linked,inside", [(True, False), (False, True), (True, True),
                                           (False, False)])
def test_rename_changes_whichever_settings_exist(tmp_path, linked, inside):
    path = tmp_path / "links.json"
    store = LinkStore(path)
    if linked:
        store.set_linked("front", "Front", True, 5.0)
    if inside:
        store.set_inside("front", "Front", MORNING, 6.0)
    store.rename("front", "Door")
    again = LinkStore(path)
    assert again.links() == ({"front": Link("Door", 5.0)} if linked else {})
    assert again.insides() == ({"front": Inside("Door", 6.0, MORNING)} if inside else {})
    assert path.exists() is (linked or inside)


def test_a_file_from_0_13_0_loads(tmp_path, caplog):
    path = tmp_path / "links.json"
    path.write_text('{"locks": {"front": {"name": "Front", "linked_at": 5.0}}, "phone": "mobile_app_x"}')
    store = LinkStore(path)
    assert store.links() == {"front": Link("Front", 5.0)} and store.insides() == {}
    assert store.phone() == "mobile_app_x"
    assert not caplog.records


GOOD_INSIDE = {"name": "A", "since": 1, "days": [1], "start_min": 420, "end_min": 660}


@pytest.mark.parametrize("inside", [
    5, [], None, {"a": 1}, {"a": {}},
    {"a": {**GOOD_INSIDE, "days": []}}, {"a": {**GOOD_INSIDE, "name": 1}},
    {"a": {**GOOD_INSIDE, "since": "1"}}, {"a": {**GOOD_INSIDE, "since": float("nan")}},
    {"a": {**GOOD_INSIDE, "extra": 1}},
    {"ok": GOOD_INSIDE, "bad": {**GOOD_INSIDE, "end_min": 420}},
])
def test_a_damaged_inside_part_does_not_lose_the_code_links(tmp_path, inside, caplog):
    path = tmp_path / "links.json"
    path.write_text(json.dumps({"locks": {"front": {"name": "Front", "linked_at": 5.0}},
                                "phone": "mobile_app_x", "inside": inside}))
    store = LinkStore(path)
    assert store.insides() == {}
    assert store.links() == {"front": Link("Front", 5.0)} and store.phone() == "mobile_app_x"
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


def saved(locks=None, phone=None):
    return json.dumps({"locks": locks or {}, "phone": phone})


@pytest.mark.parametrize("text", [
    "", "not json", "[]", "null", "{}", "[" * 100000,
    json.dumps({"locks": [], "phone": None}),
    saved(phone=5), saved({"a": 1}), saved({"a": {"name": "A"}}),
    saved({"a": {"name": 1, "linked_at": 1}}), saved({"a": {"name": "A", "linked_at": "1"}}),
    saved({"a": {"name": "A", "linked_at": True}}),
    '{"locks": {"a": {"name": "A", "linked_at": NaN}}, "phone": null}',
    saved({"ok": {"name": "A", "linked_at": 1}, "bad": {"name": "B", "linked_at": None}}),
])
def test_a_malformed_file_counts_as_empty(tmp_path, text, caplog):
    path = tmp_path / "links.json"
    path.write_text(text)
    store = LinkStore(path)
    assert store.links() == {} and store.phone() is None
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


def test_an_unreadable_file_counts_as_empty(tmp_path, caplog):
    path = tmp_path / "links.json"
    path.mkdir()
    assert LinkStore(path).links() == {}
    assert caplog.records


def test_concurrent_changes_are_all_kept(tmp_path):
    path = tmp_path / "links.json"
    store = LinkStore(path)
    threads = [threading.Thread(target=store.set_linked, args=(str(n), "L", True, 1.0))
               for n in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(store.links()) == 20 == len(LinkStore(path).links())


# --- LockLink ----------------------------------------------------------------------


class Jobs:
    """Records what LockLink asks of DisarmJobs."""

    def __init__(self, job=None):
        self.calls, self.job, self.last, self.during = [], job, None, None

    def submit(self, unlock):
        if self.during:
            during, self.during = self.during, None
            during()
        self.calls.append(("submit", unlock.device_id, unlock.at)
                          + (("inside",) if unlock.inside else ()))

    def drop(self, device_id, inside=False):
        self.calls.append(("drop", device_id) + (("inside",) if inside else ()))

    def snapshot(self):
        return {"job": self.job, "last": self.last, "message": None}


class Home:
    """Home Assistant as `call` and `status`. An answer that is an exception is raised."""

    def __init__(self):
        self.calls, self.listening, self.during = [], True, {}
        self.answers = {
            "config/entity_registry/list": [entity("lock.front", "front", name="Front Door Lock"),
                                            entity("lock.matter", "matter", platform="matter",
                                                   name="Matter Lock")],
            "config/device_registry/list": [], "config/area_registry/list": [],
            "get_services": {"notify": {"mobile_app_tims_phone": {}}},
            "logbook/get_events": [], "get_config": {"time_zone": LA}}

    def __call__(self, type, **fields):
        self.calls.append(type)
        if type in self.during:
            self.during.pop(type)()
        answer = self.answers[type]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def status(self):
        return (True, None) if self.listening else (False, "Lost the connection")


class Linked:
    """A LockLink with fake parts, a wall clock and a monotonic clock."""

    def __init__(self, tmp_path, *ticked, jobs=None, inside=()):
        self.path = tmp_path / "links.json"
        self.store = LinkStore(self.path)
        for device_id in ticked:
            self.store.set_linked(device_id, "Front Door Lock", True, AT - 3600)
        for device_id in inside:
            self.store.set_inside(device_id, "Front Door Lock", EVENING, AT - 3600)
        self.jobs, self.home = jobs or Jobs(), Home()
        self.wall, self.mono = Clock(), Clock()
        self.wall.t, self.mono.t = NOW, 100.0
        self.link = LockLink(self.store, self.jobs, call=self.home, status=self.home.status,
                             clock=self.wall, monotonic=self.mono)

    def tick(self, device_id="front", linked=True):
        return self.link.update({"device_id": device_id, "linked": linked})

    def set_inside(self, window, device_id="front"):
        return self.link.update({"device_id": device_id, "inside": window})

    def row(self, device_id="front"):
        return next((r for r in self.link.status()["locks"] if r["device_id"] == device_id), None)


def submitted(rig):
    return [call for call in rig.jobs.calls if call[0] == "submit"]


def test_status(tmp_path):
    rig = Linked(tmp_path, "front")
    rig.jobs.job = {"id": "x", "device_id": "front", "lock_name": "Front Door Lock", "at": AT,
                    "slot": 2, "baseline": 7, "last_unanswered_at": None, "warned": False,
                    "inside": False}
    rig.jobs.last = {"lock_name": "Front Door Lock", "slot": None, "at": AT,
                     "outcome": "disarmed", "elapsed_s": 1.4}
    status = rig.link.status()
    assert status["listening"] is True and status["reason"] is None
    assert [(r["name"], r["linked"]) for r in status["locks"]] == [
        ("Front Door Lock", True), ("Matter Lock", False)]
    assert status["phones"] == ["mobile_app_tims_phone"] and status["phone"] is None
    assert status["job"] == {"lock_name": "Front Door Lock", "slot": 2, "at": AT, "inside": False}
    assert status["time_zone"] == LA
    assert status["last"] == rig.jobs.last
    json.dumps(status)


def test_on_event_submits_a_linked_keypad_unlock(tmp_path):
    rig = Linked(tmp_path, "front")
    rig.link.on_event(event())
    rig.link.on_event(event({"device_id": "matter"}))
    rig.link.on_event(event({"event": 1}))
    assert submitted(rig) == [("submit", "front", AT)]
    assert rig.home.calls == []


def test_on_event_submits_a_manual_unlock_in_its_window(tmp_path):
    rig = Linked(tmp_path, inside=["front"])
    rig.link.status()  # reads the time zone

    def refuse(type, **fields):
        raise AssertionError("called Home Assistant")

    rig.link._call = refuse
    held = []
    rig.jobs.during = lambda: held.append(rig.link._lock.locked())
    rig.link.on_event(event(MANUAL))
    assert submitted(rig) == [("submit", "front", AT, "inside")] and held == [True]
    rig.link.on_event(event(MANUAL, time_fired="2026-12-24T02:00:00+00:00"))  # 18:00
    rig.link.on_event(event(MANUAL, time_fired="2026-12-25T01:20:23+00:00"))  # a Thursday
    assert len(submitted(rig)) == 1


def test_a_live_manual_unlock_counts_only_after_the_setting_was_saved(tmp_path):
    rig = Linked(tmp_path, "front")
    rig.link.status()
    rig.wall.t = AT
    rig.set_inside(EVENING_BODY)
    rig.link.on_event(event(MANUAL, time_fired=iso(AT - 1)))  # it waited for the save
    rig.link.on_event(event(MANUAL, time_fired=iso(AT)))
    assert submitted(rig) == []
    rig.link.on_event(event(MANUAL, time_fired=iso(AT + 1)))
    rig.wall.t = AT + 5
    rig.set_inside({**EVENING_BODY, "days": [3, 4]})  # a changed window starts again
    rig.link.on_event(event(MANUAL, time_fired=iso(AT + 4)))
    assert submitted(rig) == [("submit", "front", AT + 1, "inside")]


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def zone_reads(rig):
    return rig.home.calls.count("get_config")


def settle(rig):
    """Connect and run the catch-ups to their end; the delay after them."""
    rig.link.on_connected()
    assert rig.link.thread_step() == 10
    rig.mono.t += 10
    return rig.link.thread_step()


def test_the_time_zone_is_read_every_hour(tmp_path):
    rig = Linked(tmp_path, inside=["front"])
    assert settle(rig) == 3600
    calls = len(rig.home.calls)
    rig.home.answers["get_config"] = {"time_zone": "UTC"}  # where AT is a Thursday, 01:20
    rig.mono.t += 3599
    assert rig.link.thread_step() == 1
    assert len(rig.home.calls) == calls
    rig.mono.t += 1
    assert rig.link.thread_step() == 3600
    assert rig.home.calls[calls:] == ["get_config"]  # and the logbook is not asked
    rig.link.on_event(event(MANUAL))
    assert submitted(rig) == []
    rig.link.on_event(event(MANUAL, time_fired="2026-12-30T17:20:00+00:00"))
    assert len(submitted(rig)) == 1  # a Wednesday, 17:20 in UTC only


def test_a_failed_hourly_read_keeps_the_zone_and_waits_an_hour(tmp_path):
    rig = Linked(tmp_path, inside=["front"])
    settle(rig)
    rig.home.answers["get_config"] = HaError("timeout")
    rig.mono.t += 3600
    assert rig.link.thread_step() == 3600
    rig.link.on_event(event(MANUAL))
    assert submitted(rig) == [("submit", "front", AT, "inside")]


def test_no_time_zone_is_read_without_an_inside_setting(tmp_path):
    rig = Linked(tmp_path, "front")
    assert settle(rig) is None
    rig.mono.t += 7200
    assert rig.link.thread_step() is None
    assert zone_reads(rig) == 0 and rig.home.calls == ["logbook/get_events"] * 2


def test_no_hourly_read_without_a_connection(tmp_path, caplog):
    rig = Linked(tmp_path, inside=["front"])
    rig.home.listening = False
    assert rig.link.thread_step() is None  # the next connection wakes the thread
    assert rig.home.calls == [] and not caplog.records


def test_a_setting_turned_on_while_the_thread_is_idle_starts_the_hourly_read(tmp_path):
    rig = Linked(tmp_path, "front")
    rig.link.status()
    rig.mono.t += 7200
    waits = []
    wait = rig.link._wake.wait
    rig.link._wake.wait = lambda delay: (waits.append(delay), wait(delay))
    threading.Thread(target=rig.link.catch_up_forever, daemon=True).start()
    wait_for(lambda: waits == [None])
    rig.set_inside(EVENING_BODY)
    wait_for(lambda: waits == [None, 3600])
    assert zone_reads(rig) == 2 and "logbook/get_events" not in rig.home.calls


def test_turning_the_setting_on_reads_a_missing_time_zone(tmp_path):
    rig = Linked(tmp_path)
    good, rig.home.answers["get_config"] = rig.home.answers["get_config"], HaError("timeout")
    rig.link.status()  # the locks are known now, but no time zone
    rig.home.answers["get_config"] = good
    held = []
    rig.home.during["get_config"] = lambda: held.append(rig.link._lock.locked())
    assert rig.set_inside(EVENING_BODY)["time_zone"] == LA
    assert held == [False]
    rig.set_inside({**EVENING_BODY, "days": [1]})
    assert zone_reads(rig) == 2  # known now: a save does not wait for Home Assistant


def test_a_manual_unlock_without_a_time_zone_is_left_to_the_catch_up(tmp_path):
    rig = Linked(tmp_path, "front", inside=["front"])
    rig.home.answers["logbook/get_events"] = [manual()]
    rig.home.answers["get_config"] = HaError("timeout")
    rig.link.on_event(event(MANUAL))
    rig.link.on_event(event())
    assert submitted(rig) == [("submit", "front", AT)] and rig.home.calls == []
    rig.link.on_connected()
    assert rig.link.catch_up_step() == 10
    rig.mono.t += 10
    assert rig.link.catch_up_step() == 30  # it goes on for want of the time zone
    assert len(submitted(rig)) == 1 and rig.link.status()["time_zone"] is None
    rig.home.answers["get_config"] = {"time_zone": LA}
    rig.mono.t += 30
    assert rig.link.catch_up_step() is None
    assert submitted(rig)[1:] == [("submit", "front", AT, "inside")]


def test_the_time_zone_is_read_before_each_catch_up(tmp_path):
    rig = Linked(tmp_path, inside=["front"])
    rig.link.on_connected()
    rig.link.catch_up_step()
    rig.mono.t += 10
    rig.link.catch_up_step()
    assert rig.home.calls == ["get_config", "logbook/get_events"] * 2


@pytest.mark.parametrize("answer", [
    HaError("timeout"), ValueError("private detail"), None, {}, {"time_zone": None},
    {"time_zone": 5}, {"time_zone": ""}, {"time_zone": "Private/Place"}])
def test_a_bad_time_zone_keeps_the_last_one(tmp_path, answer, caplog):
    rig = Linked(tmp_path)
    good, rig.home.answers["get_config"] = rig.home.answers["get_config"], answer
    status = rig.link.status()
    assert status["time_zone"] is None and len(status["locks"]) == 2
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "private" not in caplog.text.lower()
    rig.home.answers["get_config"] = good
    rig.mono.t += 30
    assert rig.link.status()["time_zone"] == LA
    rig.home.answers["get_config"] = answer
    rig.mono.t += 30
    assert rig.link.status()["time_zone"] == LA


def test_tick_and_untick(tmp_path):
    rig = Linked(tmp_path)
    answer = rig.tick()
    assert [r["linked"] for r in answer["locks"]] == [True, False]
    assert rig.store.links() == {"front": Link("Front Door Lock", NOW)}
    assert [r["linked"] for r in rig.tick(linked=False)["locks"]] == [False, False]
    assert rig.store.links() == {} and rig.jobs.calls == [("drop", "front")]


def test_untick_during_an_unlock(tmp_path):
    rig = Linked(tmp_path, "front")
    lock = rig.link._lock = SignallingLock(rig.link._lock)
    held, saved_at_drop, threads = [], [], []
    drop = rig.jobs.drop
    rig.jobs.drop = lambda device_id: (saved_at_drop.append(LinkStore(rig.path).links()),
                                       drop(device_id))

    def untick():
        held.append(lock.lock.locked())  # matching and submitting hold it
        lock.wanted.clear()
        threads.append(in_thread(lambda: rig.tick(linked=False)))
        # It waits for the lock or, if nothing holds it off, finishes.
        wait_for(lambda: lock.wanted.is_set() or not threads[0].empty())

    rig.jobs.during = untick
    rig.link.on_event(event())
    assert isinstance(threads[0].get(timeout=5), dict)
    assert held == [True]
    assert rig.jobs.calls == [("submit", "front", AT), ("drop", "front")]
    assert saved_at_drop == [{}]  # saved first
    rig.link.on_event(event())
    assert len(submitted(rig)) == 1


@pytest.mark.parametrize("ticked_again", [False, True])
def test_untick_during_a_catch_up(tmp_path, ticked_again):
    rig = Linked(tmp_path, "front")
    rig.home.answers["logbook/get_events"] = [entry()]
    rig.link.status()

    def change():
        rig.tick(linked=False)
        if ticked_again:
            rig.wall.t += 1
            rig.tick()

    rig.home.during["logbook/get_events"] = change
    rig.link.on_connected()
    rig.link.catch_up_step()
    assert submitted(rig) == []


def test_catch_up_submits_what_is_still_linked(tmp_path):
    rig = Linked(tmp_path, "front")
    rig.home.answers["logbook/get_events"] = [entry()]
    rig.home.answers["config/entity_registry/list"] = [entity("lock.front", "front", name="New")]
    rig.home.during["logbook/get_events"] = rig.link.status  # renames the link meanwhile
    held = []
    rig.jobs.during = lambda: held.append(rig.link._lock.locked())
    rig.link.on_connected()
    rig.link.catch_up_step()
    assert held == [True]  # so that no untick can come between the recheck and the job
    assert rig.store.links()["front"].name == "New"
    assert submitted(rig) == [("submit", "front", AT)]


@pytest.mark.parametrize("change,counts", [
    (lambda rig: rig.set_inside({"days": [3], "start_min": 0, "end_min": 1440}), False),
    (lambda rig: rig.set_inside(None), False),
    (lambda rig: (rig.set_inside(None), rig.set_inside(EVENING_BODY)), False),
    (lambda rig: rig.set_inside(EVENING_BODY), True),  # nothing changed
    (lambda rig: rig.store.rename("front", "New"), True),
    (lambda rig: rig.tick(), True)])
def test_a_window_changed_during_a_catch_up(tmp_path, change, counts):
    rig = Linked(tmp_path, inside=["front"])
    rig.home.answers["logbook/get_events"] = [manual()]
    rig.link.status()
    rig.home.during["logbook/get_events"] = lambda: change(rig)
    rig.link.on_connected()
    rig.link.catch_up_step()
    assert submitted(rig) == ([("submit", "front", AT, "inside")] if counts else [])


@pytest.mark.parametrize("ticked,inside,job_inside,dropped", [
    (["front"], [], False, False), ([], ["front"], True, False),
    ([], [], False, True), ([], [], True, True),
    ([], ["front"], False, True), (["front"], [], True, True)])  # the other setting is on
def test_saved_job_whose_setting_is_off_is_dropped_at_start(tmp_path, ticked, inside, job_inside,
                                                            dropped):
    rig = Linked(tmp_path, *ticked, inside=inside,
                 jobs=Jobs({"device_id": "front", "inside": job_inside}))
    kind = ("inside",) if job_inside else ()
    assert rig.jobs.calls == ([("drop", "front") + kind] if dropped else [])


EVENING_BODY = {"days": [3], "start_min": 1020, "end_min": 1080}


def test_set_change_and_remove_the_window(tmp_path):
    rig = Linked(tmp_path)
    assert [r["inside"] for r in rig.set_inside(EVENING_BODY)["locks"]] == [EVENING_BODY, None]
    assert rig.store.insides() == {"front": Inside("Front Door Lock", NOW, EVENING)}
    assert rig.store.links() == {}
    rig.wall.t += 5
    later = {**EVENING_BODY, "days": [5, 1]}
    assert rig.set_inside(later)["locks"][0]["inside"] == {**later, "days": [1, 5]}
    assert rig.store.insides()["front"].since == NOW + 5
    assert rig.jobs.calls == []  # an unlock is judged once: its disarm goes on
    answer = rig.set_inside(None)
    assert [r["inside"] for r in answer["locks"]] == [None, None]
    assert rig.store.insides() == {} and rig.jobs.calls == [("drop", "front", "inside")]
    json.dumps(answer)


def test_turning_one_setting_off_leaves_the_other(tmp_path):
    rig = Linked(tmp_path, "front", inside=["front"])
    rig.set_inside(None)
    assert list(rig.store.links()) == ["front"]
    assert rig.jobs.calls == [("drop", "front", "inside")]
    rig.set_inside(EVENING_BODY)
    rig.tick(linked=False)
    assert list(rig.store.insides()) == ["front"]
    assert rig.jobs.calls[1:] == [("drop", "front")]


@pytest.mark.parametrize("device_id,window", [
    ("matter", EVENING_BODY), ("unknown", EVENING_BODY), ("front", {**EVENING_BODY, "days": []}),
    ("front", {**EVENING_BODY, "end_min": 1020}), ("front", {}), ("front", True), ("front", [])])
def test_a_bad_window_or_lock_is_refused(tmp_path, device_id, window):
    rig = Linked(tmp_path)
    with pytest.raises(InvalidRequest):
        rig.set_inside(window, device_id)
    assert rig.store.insides() == {} and rig.jobs.calls == []


def test_the_inside_setting_of_a_lock_that_is_gone(tmp_path):
    rig = Linked(tmp_path, inside=["gone"])
    row = rig.row("gone")
    assert (row["found"], row["linked"], row["inside"]) == (False, False, EVENING_BODY)
    with pytest.raises(InvalidRequest):
        rig.set_inside({**EVENING_BODY, "days": [1]}, "gone")
    rig.set_inside(None, "gone")
    assert rig.store.insides() == {} and rig.jobs.calls == [("drop", "gone", "inside")]


def test_a_failed_save_of_the_window_is_reported(tmp_path, monkeypatch):
    rig = Linked(tmp_path, inside=["front"])
    rig.link.status()
    monkeypatch.setattr(lock_links, "_write_atomic", full_disk)
    for window in ({**EVENING_BODY, "days": [1]}, None):
        with pytest.raises(ProvisionError) as raised:
            rig.set_inside(window)
        assert raised.value.status == 500
    assert rig.store.insides()["front"].window == EVENING and rig.jobs.calls == []


def test_catch_up_schedule(tmp_path):
    rig = Linked(tmp_path, "front")
    assert rig.link.catch_up_step() is None
    rig.link.on_connected()
    assert rig.home.calls == []  # it returned at once
    rig.home.answers["logbook/get_events"] = HaError("unknown_command")

    def run():
        """The times, after connecting, of each catch-up until the schedule ends."""
        start, times = rig.mono.t, []
        while True:
            before = len(rig.home.calls)
            delay = rig.link.catch_up_step()
            if len(rig.home.calls) > before:
                times.append(rig.mono.t - start)
            if delay is None:
                return times
            rig.mono.t += delay

    assert run() == [0, 10] + list(range(40, 901, 30))

    # A new connection starts over; 10 s later even when the first run was complete.
    rig.home.answers["logbook/get_events"] = []
    rig.mono.t += 5000
    rig.link.on_connected()
    assert run() == [0, 10]

    # It stops as soon as one is complete.
    rig.link.on_connected()
    rig.home.answers["logbook/get_events"] = HaError("timeout")
    assert rig.link.catch_up_step() == 10
    rig.mono.t += 10
    assert rig.link.catch_up_step() == 30
    rig.mono.t += 12
    assert rig.link.catch_up_step() == 18  # not due yet
    rig.home.answers["logbook/get_events"] = []
    rig.mono.t += 18
    assert rig.link.catch_up_step() is None

    # A connection made half way through a schedule restarts it.
    rig.link.on_connected()
    rig.link.catch_up_step()
    rig.mono.t += 3
    rig.link.on_connected()
    assert run() == [0, 10]


def test_a_failing_catch_up_is_tried_again(tmp_path, caplog):
    rig = Linked(tmp_path, "front")
    rig.home.answers["logbook/get_events"] = [entry()]

    def fail(unlock):
        raise RuntimeError("private detail")

    rig.jobs.submit = fail
    rig.link.on_connected()
    assert rig.link.catch_up_step() == 10
    assert "RuntimeError" in caplog.text and "private" not in caplog.text


def test_catch_up_runs_in_its_own_thread(tmp_path):
    rig = Linked(tmp_path, "front")
    rig.home.answers["logbook/get_events"] = [entry()]
    threading.Thread(target=rig.link.catch_up_forever, daemon=True).start()
    rig.link.on_connected()
    wait_for(lambda: submitted(rig))


def test_a_new_connection_during_a_catch_up_is_not_lost(tmp_path):
    rig = Linked(tmp_path, "front")
    rig.home.during["logbook/get_events"] = rig.link.on_connected
    threading.Thread(target=rig.link.catch_up_forever, daemon=True).start()
    rig.link.on_connected()
    # Promptly: the clock stands still, so the schedule's own next run is 10 real seconds away.
    wait_for(lambda: rig.home.calls.count("logbook/get_events") == 2)


def test_slow_answers_are_cached_from_when_they_arrived(tmp_path):
    rig = Linked(tmp_path)

    def slow():
        rig.mono.t += 40

    rig.home.during["get_services"] = slow
    rig.link.status()
    first = len(rig.home.calls)
    rig.mono.t += 29
    rig.link.status()
    assert len(rig.home.calls) == first


def test_answers_are_cached_for_30_s(tmp_path):
    rig = Linked(tmp_path)
    rig.link.status()
    first = len(rig.home.calls)
    rig.mono.t += 29
    rig.link.status()
    assert len(rig.home.calls) == first
    rig.mono.t += 1
    rig.link.status()
    assert len(rig.home.calls) == 2 * first


def test_one_refresh_at_a_time(tmp_path):
    rig = Linked(tmp_path, "front")
    started, release = threading.Event(), threading.Event()
    rig.home.during["config/entity_registry/list"] = (
        lambda: (started.set(), release.wait(5)))
    slow = in_thread(rig.link.status)
    assert started.wait(5)
    other = rig.link.status()  # does not wait, and does not call
    assert other["locks"][0]["found"] is None and rig.home.calls == ["config/entity_registry/list"]
    release.set()
    assert slow.get(timeout=5)["locks"][0]["found"] is True


def test_status_keeps_the_last_list_while_disconnected(tmp_path):
    rig = Linked(tmp_path)
    rig.link.status()
    calls = len(rig.home.calls)
    rig.home.listening = False
    rig.mono.t += 100
    status = rig.link.status()
    assert status["listening"] is False and status["reason"] == "Lost the connection"
    assert [r["linked"] for r in status["locks"]] == [False, False]
    assert status["phones"] == ["mobile_app_tims_phone"]
    assert [r["linked"] for r in rig.tick()["locks"]] == [True, False]  # ticks are current
    assert len(rig.home.calls) == calls


def test_status_before_the_first_list(tmp_path):
    rig = Linked(tmp_path, "front")
    rig.home.listening = False
    assert rig.link.status()["locks"] == [
        {"device_id": "front", "name": "Front Door Lock", "area": None, "supported": False,
         "linked": True, "inside": None, "found": None}]
    with pytest.raises(InvalidRequest):
        rig.tick("matter")
    assert rig.tick(linked=False)["locks"] == []
    assert rig.home.calls == []


def test_a_failure_of_get_services_does_not_hide_the_locks(tmp_path, caplog):
    rig = Linked(tmp_path)
    rig.home.answers["get_services"] = HaError("unauthorized")
    status = rig.link.status()
    assert len(status["locks"]) == 2 and status["phones"] == []
    assert "unauthorized" in caplog.text


@pytest.mark.parametrize("answer", [HaError("timeout"), None, ValueError("private detail")])
def test_a_failed_list_keeps_the_last_one(tmp_path, answer, caplog):
    rig = Linked(tmp_path)
    rig.link.status()
    rig.home.answers["config/entity_registry/list"] = answer
    rig.mono.t += 30
    assert len(rig.link.status()["locks"]) == 2
    assert "cannot list the locks" in caplog.text and "private" not in caplog.text


def test_a_renamed_lock_updates_its_link(tmp_path):
    rig = Linked(tmp_path, "front")
    rig.home.answers["config/entity_registry/list"] = [
        entity("lock.front", "front", name="Back Door"), entity("lock.matter", "matter")]
    rig.link.status()
    assert rig.store.links() == {"front": Link("Back Door", AT - 3600)}


def test_a_rename_reaches_both_settings_and_is_saved_once(tmp_path, monkeypatch):
    rig = Linked(tmp_path, "front", inside=["front"])
    write, writes = lock_links._write_atomic, []
    monkeypatch.setattr(lock_links, "_write_atomic",
                        lambda path, text: (writes.append(path), write(path, text)))
    rig.link.status()
    assert writes == []  # the names are the same
    rig.home.answers["config/entity_registry/list"] = [entity("lock.front", "front", name="New")]
    for _ in range(2):
        rig.mono.t += 30
        rig.link.status()
    assert rig.store.links() == {"front": Link("New", AT - 3600)}
    assert rig.store.insides() == {"front": Inside("New", AT - 3600, EVENING)}
    assert len(writes) == 1


def test_a_rename_does_not_link_again_a_lock_unticked_meanwhile(tmp_path):
    rig = Linked(tmp_path, "front")
    rig.home.answers["config/entity_registry/list"] = [entity("lock.front", "front", name="New")]
    rig.home.during["config/area_registry/list"] = (
        lambda: rig.store.set_linked("front", "", False, NOW))
    rig.link.status()
    assert rig.store.links() == {}


def test_an_untick_during_a_rename_waits_for_it(tmp_path, monkeypatch):
    rig = Linked(tmp_path, "front")
    rig.home.answers["config/entity_registry/list"] = [entity("lock.front", "front", name="New")]
    lock = rig.link._lock = SignallingLock(rig.link._lock)
    write, held, threads = lock_links._write_atomic, [], []

    def untick_during_the_save(path, text):
        if not threads:
            held.append(lock.lock.locked())
            lock.wanted.clear()
            threads.append(in_thread(lambda: rig.tick(linked=False)))
            wait_for(lambda: lock.wanted.is_set() or not threads[0].empty())
            assert threads[0].empty()  # it has not finished
        write(path, text)

    monkeypatch.setattr(lock_links, "_write_atomic", untick_during_the_save)
    rig.link.status()
    assert held == [True]
    assert isinstance(threads[0].get(timeout=5), dict)
    assert rig.store.links() == {}


def test_a_failed_save_of_a_new_name_is_ignored(tmp_path, monkeypatch, caplog):
    rig = Linked(tmp_path, "front")
    rig.home.answers["config/entity_registry/list"] = [entity("lock.front", "front", name="New")]
    monkeypatch.setattr(lock_links, "_write_atomic", full_disk)
    assert rig.row()["name"] == "New"
    assert rig.store.links()["front"].name == "Front Door Lock"
    assert "OSError" in caplog.text


def full_disk(path, text):
    raise OSError("private detail")


def test_failed_save_is_reported(tmp_path, monkeypatch, caplog):
    rig = Linked(tmp_path, "front")
    rig.home.answers["config/entity_registry/list"] = [
        entity("lock.front", "front", name="Front Door Lock"), entity("lock.b", "back")]
    rig.link.status()
    monkeypatch.setattr(lock_links, "_write_atomic", full_disk)
    for body in ({"device_id": "back", "linked": True}, {"device_id": "front", "linked": False},
                 {"phone": "mobile_app_tims_phone"}):
        with pytest.raises(ProvisionError) as raised:
            rig.link.update(body)
        assert raised.value.status == 500 and "not saved" in str(raised.value)
        assert "private" not in str(raised.value)
    assert list(rig.store.links()) == ["front"] and rig.store.phone() is None
    assert rig.jobs.calls == [] and "private" not in caplog.text
    rig.tick("back", linked=False)  # not linked: nothing to save


def test_the_phone_is_saved(tmp_path):
    rig = Linked(tmp_path)
    assert rig.link.update({"phone": "mobile_app_tims_phone"})["phone"] == "mobile_app_tims_phone"
    with pytest.raises(InvalidRequest):
        rig.link.update({"phone": "mobile_app_other"})
    assert rig.link.update({"phone": None})["phone"] is None


@pytest.mark.parametrize("body", [
    {}, {"device_id": "front"}, {"linked": True}, {"device_id": "front", "linked": 1},
    {"device_id": "front", "linked": "false"}, {"device_id": None, "linked": False},
    {"device_id": 5, "linked": False}, {"device_id": "front", "linked": False, "x": 1},
    {"device_id": "front", "linked": False, "phone": None}, {"phone": 5}, {"phone": ["x"]},
    {"phone": None, "x": 1}, {"inside": None}, {"device_id": 5, "inside": None},
    {"device_id": "front", "linked": True, "inside": None},
])
def test_other_bodies_are_refused(tmp_path, body):
    rig = Linked(tmp_path, "front")
    with pytest.raises(InvalidRequest):
        rig.link.update(body)
    assert list(rig.store.links()) == ["front"] and rig.jobs.calls == []
