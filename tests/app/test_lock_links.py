import json
import logging
import stat
import threading
from datetime import datetime, timezone

import pytest

from sac_controller import lock_links
from sac_controller.disarm_job import Unlock
from sac_controller.ha_client import HaError
from sac_controller.lock_links import (Link, LinkStore, catch_up, list_locks, list_phones,
                                       match_unlock)

FIRED = "2026-12-24T01:20:23.836832+00:00"
AT = datetime(2026, 12, 24, 1, 20, 23, 836832, tzinfo=timezone.utc).timestamp()
LINKS = {"front": Link("Front Door Lock", AT - 3600)}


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
                "linked": linked, "found": found}

    assert list_locks(call, links) == [
        row("lost", "Attic", supported=False, linked=True, found=False),
        row("d2", "Back", "Garage", supported=False),
        row("d1", "Front", "Entry Hall", linked=True),
        row("d5", "Model"),
        row("d7", "Original"),
        row(None, "Virtual", supported=False),
        row("d4", "lock.bare"),
    ]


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

    def fail(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(lock_links, "_write_atomic", fail)
    for change in (lambda: store.set_linked("back", "Back", True, 200.0),
                   lambda: store.set_linked("front", "Front", False, 200.0),
                   lambda: store.set_phone("mobile_app_b"), lambda: store.set_phone(None)):
        with pytest.raises(OSError):
            change()
        assert store.links() == {"front": Link("Front", 100.0)}
        assert store.phone() == "mobile_app_a"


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
