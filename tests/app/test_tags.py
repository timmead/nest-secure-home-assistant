"""The Tags, against upstream's own Guard API, which checks their signatures."""
import pytest

from contract.simulator.fixtures import TAGS
from sac_controller.controller import Conflict, InvalidRequest, NotReady
from sac_controller.finish_setup import _read_json
from sac_controller.guard_api import GuardApiError
from sac_controller.guard_options import Unreachable
from sac_controller.settings_groups import fingerprints
from sac_controller.tags import TAGS_MAX, AlreadyAdded, TagNotFound, Tags, TooMany, within_limits
from tests.app.conftest import load_upstream
from tests.app.test_people import CLEANER, EVERYONE, JO, OWNER, SAM, person, world  # noqa: F401

ONE, TWO = TAGS
NIGHT = {"days": [1], "start_min": 0, "end_min": 1, "start_date": "2099-01-01", "end_date": None}


@pytest.fixture
def home(world):  # noqa: F811
    world.sync(*EVERYONE)
    world.set(JO, pin="1234")
    world.read = lambda: _read_json(world.layout.settings_file)
    world.tags = Tags(world.api, world.people, world.people._outbox, ready=lambda: world.ready, read_settings=world.read)
    world.add = lambda tag=ONE, person=JO, name="Keys", **more: world.tags.add(
        **{**tag, "person": person, "name": name, **more})
    world.sent = lambda: {t["token_id"]: t["enabled"] for t in within_limits(world.read()).get("nfc_tokens") or []}
    return world


def only(listed):
    [tag] = listed["tags"]
    return tag


def test_adding_a_tag(home):
    assert home.tags.list() == {"tags": [], "max": TAGS_MAX, "people": [
        {"id": OWNER, "name": "Tina"}, {"id": JO, "name": "Jo"}]}  # the others have no PIN
    tag = only(home.add())
    assert {k: tag[k] for k in tag if k != "revision"} == {
        "id": ONE["id"], "name": "Keys", "serial": ONE["serial"], "person": JO, "person_name": "Jo",
        "enabled": True, "active": True}
    saved = home.read()["nfc_tokens"][0]
    assert saved["public_key_hex"] == ONE["public_key"]
    assert saved["user_id"] == home.on_guard()["Jo"]["user_id"]
    assert home.tags.state() == {"count": 1}
    with pytest.raises(AlreadyAdded):  # it is not handed to somebody else by accident
        home.add(person=OWNER)
    assert only(home.tags.list())["person"] == JO
    assert len(home.add(TWO, OWNER, "Spare")["tags"]) == 2


@pytest.mark.parametrize("more,field", [
    ({"id": "00" * 8}, "id"), ({"id": "../users/user_1"}, "id"), ({"serial": "a b"}, "serial"), ({"serial": ""}, "serial"),
    ({"public_key": "04" * 64}, "public_key"), ({"public_key": "04" * 65}, "signature"),  # not on the curve
    ({"challenge": ""}, "challenge"), ({"signature": ""}, "signature"), ({"signature": "zz" * 70}, "signature"),
    ({"signature": TWO["signature"]}, "signature"), ({"id": TWO["id"]}, "signature"), ({"challenge": "11" * 16}, "signature"),
    ({"name": " "}, "name"), ({"name": "{}"}, "name"), ({"name": "x" * 33}, "name"), ({"name": "a\nb"}, "name"),
    ({"person": SAM}, "person"), ({"person": "user:nobody"}, "person")])
def test_what_cannot_be_added(home, more, field):
    with pytest.raises(InvalidRequest) as err:
        home.add(**more)
    assert err.value.field == field and not home.tags.list()["tags"]


def test_changing_a_tag(home):
    tag = only(home.add())
    changed = only(home.tags.set(ONE["id"], tag["revision"], {"name": 'My ["keys"]', "person": OWNER}))
    assert (changed["name"], changed["person"], changed["enabled"]) == ("My keys", OWNER, True)
    with pytest.raises(Conflict):
        home.tags.set(ONE["id"], tag["revision"], {"enabled": False})
    paused = only(home.tags.set(ONE["id"], changed["revision"], {"enabled": False}))
    assert (paused["enabled"], paused["active"], home.sent()) == (False, False, {ONE["id"]: False})
    for values in ({"name": ""}, {"name": 1}, {"enabled": 1}, {"person": SAM}, {"person": None}, {"person": []}, {"pin": "1"}):
        with pytest.raises(InvalidRequest):
            home.tags.set(ONE["id"], paused["revision"], values)
    assert only(home.tags.list()) == paused
    assert home.tags.remove(ONE["id"])["tags"] == []
    for change in (lambda: home.tags.remove(ONE["id"]), lambda: home.tags.set(ONE["id"], "r", {})):
        with pytest.raises(TagNotFound):
            change()


def test_a_tag_goes_with_its_persons_pin(home):
    home.add()
    home.set(JO, enabled=False)
    assert (only(home.tags.list())["enabled"], only(home.tags.list())["active"], home.sent()) == (True, False, {ONE["id"]: False})
    home.set(JO, enabled=True)
    assert home.sent() == {ONE["id"]: True}
    home.set(JO, pin="4321")  # another PIN is not another person
    assert only(home.tags.list())["person"] == JO
    # upstream would leave the Tag on outside the times of the PIN
    before = fingerprints(within_limits(home.read()), b"k")
    home.set(JO, schedule=NIGHT)
    assert home.read()["nfc_tokens"][0]["enabled"] is True and home.sent() == {ONE["id"]: False}
    assert only(home.tags.list())["active"] is False
    assert fingerprints(within_limits(home.read()), b"k")["nest_tags"] != before["nest_tags"]  # so it is sent
    # deactivated in Home Assistant, then deleted there
    home.set(JO, schedule=None)
    home.sync(EVERYONE[0], person(JO, "Jo", active=False))
    assert home.sent() == {ONE["id"]: False}
    home.sync(EVERYONE[0])
    assert home.tags.list()["tags"] == [] and home.sent() == {}


def test_a_new_person_does_not_get_the_tag_of_one_who_is_gone(home):
    home.add()
    home.people.clear(JO)
    home.set(CLEANER, pin="9876")
    assert home.tags.list()["tags"] == []


def test_a_tag_of_somebody_who_is_not_in_home_assistant(home):
    home.api.create_user("Old", "7777", "Family")
    home.api.add_tag({"token_id": TWO["id"], "public_key_hex": TWO["public_key"], "serial": TWO["serial"], "label": "Old",
                      "user_id": home.on_guard()["Old"]["user_id"]})
    listed = home.tags.list()
    assert (only(listed)["person"], only(listed)["person_name"]) == (None, "Old")
    assert [p["id"] for p in listed["people"]] == [OWNER, JO]
    assert only(home.tags.set(TWO["id"], only(listed)["revision"], {"person": JO}))["person"] == JO


def test_limits(home, monkeypatch):
    assert load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api").MAX_NFC_TAGS == TAGS_MAX
    monkeypatch.setattr("sac_controller.tags.TAGS_MAX", 1)
    home.add()
    with pytest.raises(TooMany):
        home.add(TWO)
    home.ready = False
    for call in (home.tags.list, home.add, lambda: home.tags.remove(ONE["id"])):
        with pytest.raises(NotReady):
            call()


def test_no_answer_from_the_api(home, monkeypatch):
    def fail(*args):
        raise GuardApiError(0, "gone")
    monkeypatch.setattr(home.api, "add_tag", fail)
    with pytest.raises(Unreachable):
        home.add()
    monkeypatch.setattr(home.api, "tags", fail)
    with pytest.raises(Unreachable):
        home.tags.list()


def test_settings_without_tags_are_left_alone():
    for settings in ({}, {"users": []}, {"nfc_tokens": []}, {"nfc_tokens": None, "users": []}):
        assert within_limits(settings) is settings
