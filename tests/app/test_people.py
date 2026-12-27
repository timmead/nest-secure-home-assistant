"""People and PINs, against upstream's own Guard API."""
import json
import threading

import pytest

from sac_controller import api_launcher, people as mod
from sac_controller.controller import Conflict, InvalidRequest, NotReady
from sac_controller.finish_setup import _read_json
from sac_controller.guard_api import GuardApi, GuardApiError
from sac_controller.guard_options import Unreachable
from sac_controller.people import OwnerRequired, People, PersonNotFound, PinNotUnique
from tests.app.conftest import ROOT

OWNER, JO, SAM, CLEANER = "user:o", "user:jo", "user:sam", "person:cleaner"
OWNER_PIN = "55667788"


def person(key, name, **more):
    return {"id": key, "name": name, "active": True, "owner": key == OWNER, "admin": key == OWNER,
            "person": None, **more}


EVERYONE = [person(OWNER, "Tina"), person(JO, "Jo"), person(SAM, "Sam"), person(CLEANER, "Cleaner")]


class Outbox:
    """Only what People uses. Everything saved counts as delivered."""
    def __init__(self, layout):
        self.layout = layout

    def refresh(self):
        pass

    def status(self):
        return {"users": [{"id": u["id"], "name": u["name"], "state": "active" if u["enabled"] else "off"}
                          for u in _read_json(self.layout.settings_file).get("users", [])]}


class World:
    def __init__(self, layout, api):
        self.layout, self.api, self.ready = layout, api, True
        self.restart()

    def restart(self):
        self.people = People(self.layout, self.api, Outbox(self.layout), ready=lambda: self.ready,
                             read_settings=lambda: _read_json(self.layout.settings_file), clock=lambda: 0)

    def sync(self, *people, known=True):
        self.people.sync(list(people), known, "d")

    def on_guard(self):
        return {u["name"]: u for u in _read_json(self.layout.settings_file)["users"]}

    def row(self, key):
        return next(p for p in self.people.list()["people"] if p["id"] == key)

    def set(self, key, **values):
        return self.people.set(key, self.row(key)["revision"], values)


@pytest.fixture
def world(layout):
    for path in (layout.state_dir, layout.accounts_dir, layout.sac_dir):
        path.mkdir(parents=True, exist_ok=True)
    server, ctx = api_launcher.build_server(
        layout, host="127.0.0.1", port=0, upstream_dir=ROOT / ".upstream/server/owner-service",
        enrollment_dir=ROOT / "x")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    api = GuardApi(f"http://127.0.0.1:{server.server_address[1]}", lambda: ctx.token)
    api.create_user("Household", OWNER_PIN, "Owner")
    home = World(layout, api)
    home.server_module = api_launcher.sys.modules[type(ctx).__module__]
    yield home
    ctx.stop()
    server.shutdown()
    server.server_close()


@pytest.fixture
def home(world):
    world.sync(*EVERYONE)
    world.set(JO, pin="1234")
    world.set(CLEANER, pin="4321")
    return world


def test_the_guards_owner_becomes_home_assistants_owner(world):
    world.sync(*EVERYONE)
    assert {n: (u["dict_key"], u["pin"]) for n, u in world.on_guard().items()} == {"Tina": (1, OWNER_PIN)}
    assert world.row(OWNER)["pin"]["guard_owner"] is True
    for values in ({"enabled": False}, {"schedule": {"days": [1], "start_min": 0, "end_min": 60}}):
        with pytest.raises(OwnerRequired):
            world.set(OWNER, **values)
    with pytest.raises(OwnerRequired):
        world.people.clear(OWNER)
    world.set(OWNER, pin="998877")
    assert world.on_guard()["Tina"]["pin"] == "998877"


def test_give_change_and_remove_a_pin(home):
    assert home.on_guard()["Jo"]["pin"] == "1234"
    old = home.row(JO)["revision"]
    home.set(JO, pin="12345", schedule={"days": [5, 1], "start_min": 540, "end_min": 600})
    row = home.row(JO)
    assert row["pin"]["schedule"] == {"days": [1, 5], "start_min": 540, "end_min": 600,
                                      "start_date": None, "end_date": None}
    with pytest.raises(Conflict):
        home.people.set(JO, old, {"pin": "777777"})
    home.set(JO, schedule=None)
    assert home.row(JO)["pin"]["schedule"] is None and home.on_guard()["Jo"]["pin"] == "12345"
    home.people.clear(JO)
    assert home.row(JO)["pin"] is None and "Jo" not in home.on_guard()


def test_a_pin_belongs_to_one_person(home):
    for pin in ("1234", OWNER_PIN):
        with pytest.raises(PinNotUnique) as err:
            home.set(SAM, pin=pin)
        assert "Jo" not in str(err.value) and "Tina" not in str(err.value)
    home.set(JO, enabled=False)
    with pytest.raises(PinNotUnique):
        home.set(SAM, pin="1234")
    home.set(JO, pin="1234")  # one's own


@pytest.mark.parametrize("values,field", [
    ({}, "pin"), ({"enabled": True}, "pin"), ({"pin": "123"}, "pin"), ({"pin": "123456789"}, "pin"),
    ({"pin": "12a4"}, "pin"), ({"pin": "１２３４"}, "pin"), ({"pin": 1234}, "pin"), ({"x": 1}, "values"),
    ({"pin": "9999", "enabled": 1}, "enabled"),
    *(({"pin": "9999", "schedule": {"days": [1], "start_min": 0, "end_min": 60, **bad}}, "schedule") for bad in (
        {"days": []}, {"days": [0]}, {"days": [1, 1]}, {"days": [True]}, {"days": [[1]]}, {"end_min": 0},
        {"start_min": 1440}, {"start_date": "2027-02-30"}, {"start_date": "soon"}, {"x": 1},
        {"start_date": "2027-02-03", "end_date": "2027-02-01"})),
])
def test_what_is_refused(home, values, field):
    before = home.on_guard()
    with pytest.raises(InvalidRequest) as err:
        home.set(SAM, **values)
    assert err.value.field == field and home.on_guard() == before


def test_following_home_assistant(home):
    home.sync(person(OWNER, "Tina"), person(JO, "Joanna"), person(CLEANER, "Cleaner"))
    assert home.on_guard()["Joanna"]["pin"] == "1234"
    home.sync(person(OWNER, "Tina"), person(JO, "Joanna", active=False), person(CLEANER, "Cleaner"))
    assert home.on_guard()["Joanna"]["user_enabled"] is False
    home.sync(person(OWNER, "Tina"), person(JO, "Joanna"), person(CLEANER, "Cleaner"))
    assert home.on_guard()["Joanna"]["user_enabled"] is True
    home.sync(person(OWNER, "Tina"), person(CLEANER, "Cleaner"))
    assert set(home.on_guard()) == {"Tina", "Cleaner"}
    home.sync(person(OWNER, "Tina"))
    assert set(home.on_guard()) == {"Tina"}


def test_a_pin_turned_off_by_an_administrator_stays_off(home):
    home.set(JO, enabled=False)
    home.sync(person(OWNER, "Tina"), person(JO, "Jo", active=False))
    home.sync(*EVERYONE)
    assert home.on_guard()["Jo"]["user_enabled"] is False


def test_a_person_who_gets_a_login_keeps_the_pin(home):
    home.sync(person(OWNER, "Tina"), person("user:new", "Cleaner", person=CLEANER))
    assert home.on_guard()["Cleaner"]["pin"] == "4321"
    assert home.row("user:new")["pin"]


def test_nobody_seems_to_lose_a_pin_while_a_list_is_taken_over(home, monkeypatch):
    monkeypatch.setattr(home.people, "_catch_up", lambda: False)
    home.sync(person(OWNER, "Tina"), person("user:new", "Cleaner", person=CLEANER))
    assert home.row("user:new")["pin"]


def test_people_without_a_login_stay_when_the_list_says_nothing_about_them(home):
    home.sync(person(OWNER, "Tina"), known=False)
    assert set(home.on_guard()) == {"Tina", "Cleaner"}


def test_a_new_home_assistant_removes_nothing(home):
    before = {n: u["pin"] for n, u in home.on_guard().items()}
    home.sync(person("user:x", "New", owner=True), person("user:y", "Jo"))
    after = home.on_guard()
    assert set(after) == {"New", "Jo", "Cleaner"}  # the owner takes the new owner's name
    assert sorted(before.values()) == sorted(u["pin"] for u in after.values())
    assert home.people.state()["relink"] is True
    others = {o["name"]: o["id"] for o in home.people.list()["others"]}
    home.people.connect("user:y", others["Jo"])
    assert home.row("user:y")["pin"] and home.people.state()["relink"] is True
    home.people.remove_other(others["Cleaner"])
    assert home.people.state()["relink"] is False
    assert set(home.on_guard()) == {"New", "Jo"}


def test_deleting_the_only_other_person_with_a_pin(home):
    home.people.clear(CLEANER)
    links = home.people._rec["links"]
    home.people._commit(links={JO: links[JO]})  # the owner is not connected
    home.sync(person(OWNER, "Tina"))
    assert set(home.on_guard()) == {"Tina"} and not home.people.state()["relink"]


def test_users_from_before_and_the_integrations_own(world):
    world.api.create_user("Old", "2468", "Family")
    world.api.create_user("Home Assistant", "13571357", "Service")
    world.sync(*EVERYONE)
    listed = world.people.list()
    assert [(o["name"], o["guard_owner"]) for o in listed["others"]] == [("Old", False)]
    assert not world.people.state()["relink"]
    old = listed["others"][0]["id"]
    world.people.connect(SAM, old)
    assert world.on_guard()["Sam"]["pin"] == "2468" and "Old" not in world.on_guard()
    service = world.on_guard()["Home Assistant"]["id"]
    for call in (lambda: world.people.remove_other(service), lambda: world.people.connect(JO, service)):
        with pytest.raises(PersonNotFound):
            call()


def test_an_id_that_was_reused_is_not_ours(home):
    jo = home.on_guard()["Jo"]["id"]
    home.api.delete_user(jo)
    assert home.api.create_user("Stranger", "8642", "Family")["user"]["id"] == jo
    home.sync(person(OWNER, "Tina"), person(CLEANER, "Cleaner"))  # Jo is deleted
    assert "Stranger" in home.on_guard()


@pytest.mark.parametrize("people", [
    [], [{}], ["x"], [person(OWNER, "Tina"), person(OWNER, "Tina")], [person("bad", "x")],
    [{**person(OWNER, "Tina"), "active": None}], [{**person(OWNER, "Tina"), "name": None}]])
def test_an_odd_list_changes_nothing(home, people):
    before = home.on_guard()
    with pytest.raises(InvalidRequest):
        home.people.sync(people, True, "new")
    assert home.on_guard() == before and home.people.state()["digest"] == "d"


def test_nothing_happens_before_setup_is_finished(world):
    world.ready = False
    world.sync(*EVERYONE)
    assert "Household" in world.on_guard()
    with pytest.raises(NotReady):
        world.set(JO, pin="1234")
    world.ready = True
    world.people.tick()
    assert "Tina" in world.on_guard()


def test_a_removal_is_tried_again_also_after_a_restart(home, monkeypatch):
    def down(*args, **kw):
        raise GuardApiError(0, "down")
    monkeypatch.setattr(home.api, "delete_user", down)
    home.sync(person(OWNER, "Tina"), person(CLEANER, "Cleaner"))
    assert "Jo" in home.on_guard()
    monkeypatch.undo()
    home.restart()
    home.people.tick()
    assert "Jo" not in home.on_guard()


def test_a_crash_while_renaming_loses_nobody(home, monkeypatch):
    real = home.api.update_user

    def crash(*args, **kw):
        real(*args, **kw)
        raise KeyboardInterrupt
    monkeypatch.setattr(home.api, "update_user", crash)
    with pytest.raises(KeyboardInterrupt):
        home.sync(person(OWNER, "Tina"), person(JO, "Joanna"), person(CLEANER, "Cleaner"))
    monkeypatch.undo()
    home.restart()
    home.people.tick()
    assert home.row(JO)["pin"] and not home.people.list()["others"]


def test_an_answer_that_got_lost(home, monkeypatch):
    real = home.api.create_user

    def lost(*args, **kw):
        real(*args, **kw)
        raise GuardApiError(0, "lost")
    monkeypatch.setattr(home.api, "create_user", lost)
    home.set(SAM, pin="7777")
    assert home.row(SAM)["pin"] and not home.people.list()["others"]


def test_a_change_that_fails_is_not_shown_as_made(home, monkeypatch):
    def down(*args, **kw):
        raise GuardApiError(0, "down")
    monkeypatch.setattr(home.api, "update_user", down)
    with pytest.raises(Unreachable):
        home.set(JO, enabled=False)
    assert home.row(JO)["pin"]["enabled"] is True


def test_a_damaged_record(home):
    home.layout.people_file.write_text('{"links": 3}')
    home.restart()
    assert home.people.state() == {"digest": None, "relink": True, "rights": {}}
    home.sync(*EVERYONE)
    assert set(home.on_guard()) == {"Tina", "Jo", "Cleaner"}
    assert {o["name"] for o in home.people.list()["others"]} == {"Jo", "Cleaner"}


def test_long_and_empty_names_settle(home, monkeypatch):
    calls = []
    real = home.api.update_user
    monkeypatch.setattr(home.api, "update_user", lambda *a, **k: calls.append(k) or real(*a, **k))
    everyone = [person(OWNER, " "), person(JO, "x" * 31 + " y"), person(CLEANER, "Cleaner")]
    for _ in range(2):
        home.sync(*everyone)
    assert len(calls) == 2 and home.row(JO)["pin"] and home.row(OWNER)["pin"]


def test_viewing_a_pin_is_recorded_first(home, monkeypatch):
    assert home.people.view_pin(JO, "o") == {"pin": "1234"}
    assert home.row(JO)["pin"]["viewed"] == {"at": "1970-01-01T00:00:00+00:00", "by": "Tina"}
    with pytest.raises(PersonNotFound):
        home.people.view_pin(SAM)
    monkeypatch.setattr(mod, "write_private_json", lambda *a: (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):
        home.people.view_pin(JO, "o")


def test_pins_are_only_where_they_belong(home, caplog, capfd):
    pin = home.people.suggest_pin()["pin"]
    assert len(pin) == 6 and pin.isdigit()
    home.set(SAM, pin=pin)
    home.people.view_pin(SAM)
    said = json.dumps([home.people.list(), home.people.state()]) + caplog.text + str(capfd.readouterr())
    for secret in (pin, "1234", "4321", OWNER_PIN):
        assert f'"{secret}"' not in said and f" {secret}" not in said
        assert f'"{secret}"' not in home.layout.people_file.read_text()
    assert home.layout.people_file.stat().st_mode & 0o777 == 0o600
