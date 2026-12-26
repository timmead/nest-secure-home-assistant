"""Who may arm and disarm from Home Assistant, against upstream's own Guard API."""
import json

import pytest

from sac_controller.alarm import Alarm, NotAllowed, PinRequired
from sac_controller.controller import Conflict, InvalidRequest, NotReady
from sac_controller.guard_api import GuardApi
from tests.app.test_people import (CLEANER, EVERYONE, JO, OWNER, OWNER_PIN, SAM, home,  # noqa: F401
                                   world)

SERVICE_PIN = "80706050"
AWAY = "AWAY_AND_GUARDING"
NEVER = {"days": [1, 2, 3, 4, 5, 6, 7], "start_min": 0, "end_min": 1440,
         "start_date": "2099-01-01", "end_date": None}


@pytest.fixture
def house(home, monkeypatch):  # noqa: F811
    """`house.sent` is what goes to upstream; its answer comes from upstream's own checks."""
    home.api.create_user("Home Assistant", SERVICE_PIN, "Service")
    home.sent, home.options, home.states = [], {}, {}
    real = GuardApi.command
    # No gateway is behind the API here, so a command that upstream lets through fails at once.
    monkeypatch.setattr(home.server_module, "dispatch_guard_command",
                        lambda *a, **k: {"ok": True, "detail": "sent"})

    def command(self, name, body):
        home.sent.append((name, body.get("pin")))
        return real(self, name, body)
    monkeypatch.setattr(GuardApi, "command", command)
    home.alarm = Alarm(home.api, home.people, read_settings=lambda: home.options)
    return home


def test_the_right_to_disarm(house):
    assert [house.row(k)["disarm"] for k in (OWNER, JO, CLEANER)] == ["yes", "no", None]
    for pin in (None, "1234", OWNER_PIN):
        with pytest.raises(NotAllowed):  # also with a valid PIN
            house.alarm.disarm(False, pin, caller="jo")
    assert house.sent == []
    house.set(JO, disarm="pin")
    with pytest.raises(PinRequired):
        house.alarm.disarm(False, caller="jo")
    assert house.alarm.disarm(False, "1234", caller="jo")["ok"]
    assert house.alarm.disarm(False, "9999", caller="jo")["outcome"] == "INVALID_PIN"
    house.set(JO, disarm="yes")
    assert house.alarm.disarm(False, caller="jo")["ok"]
    assert house.sent[-1] == ("disarm", "1234")  # so the Guard records Jo
    house.set(OWNER, disarm="no")
    with pytest.raises(NotAllowed):
        house.alarm.disarm(True, caller="o")
    assert house.people.state()["rights"] == {"jo": "yes", "o": "no"}


def test_a_right_without_a_pin(house):
    house.set(SAM, disarm="yes")
    assert house.row(SAM)["pin"] is None
    assert house.alarm.disarm(False, caller="sam")["ok"]
    assert house.sent == [("disarm", SERVICE_PIN)]
    service = house.on_guard()["Home Assistant"]
    house.api.delete_user(service["id"])
    with pytest.raises(PinRequired):
        house.alarm.disarm(False, caller="sam")


def test_somebody_the_guard_does_not_know_yet(house, monkeypatch):
    house.set(JO, disarm="yes")
    monkeypatch.setattr(house.people, "_delivery", lambda: {})
    assert house.people.pins_to_act("jo") == (None, SERVICE_PIN)
    house.set(JO, schedule=NEVER)
    assert house.people.pins_to_act("jo") == ("1234", SERVICE_PIN)


@pytest.mark.parametrize("limit,outcome", [({"enabled": False}, "PASSCODE_DISABLED"),
                                           ({"schedule": NEVER}, "OUTSIDE_SCHEDULE")])
def test_limits_count_without_typing_the_pin(house, limit, outcome):
    house.set(JO, disarm="yes", **limit)
    assert house.alarm.disarm(False, caller="jo")["outcome"] == outcome
    assert house.sent == [("disarm", "1234")]
    # Arming is open to everyone, so it goes on with Home Assistant's PIN.
    assert house.alarm.arm(AWAY, False, caller="jo")["ok"]
    assert house.sent[-1] == ("arm", SERVICE_PIN)


def test_arming(house):
    assert house.alarm.arm(AWAY, False, caller="jo")["ok"]
    assert house.alarm.arm(AWAY, False, caller="sam")["ok"]
    assert house.sent == [("arm", "1234"), ("arm", SERVICE_PIN)]
    house.options["arming_requires_auth"] = True
    with pytest.raises(PinRequired):
        house.alarm.arm(AWAY, False, caller="jo")
    assert house.alarm.arm(AWAY, False, "1234", caller="jo")["ok"]
    assert house.alarm.arm(AWAY, True, caller="o")["ok"]
    with pytest.raises(InvalidRequest):
        house.alarm.arm("OFF", True, caller="o")


def test_nobody_and_not_ready(house):
    with pytest.raises(InvalidRequest):
        house.alarm.disarm(True)
    house.ready = False
    with pytest.raises(NotReady):
        house.alarm.disarm(True, caller="o")
    assert house.sent == []


def test_rights_follow_the_user(house):
    house.set(JO, disarm="yes")
    house.set(OWNER, disarm="pin")
    house.set(OWNER, disarm="yes")  # the usual choice is not saved
    assert house.people.state()["rights"] == {"jo": "yes"}
    assert house.people.right("o", False) == "no"  # no longer an administrator
    house.restart()
    assert house.people.right("jo", False) == "yes"
    house.sync(*[p for p in EVERYONE if p["id"] != JO])
    assert house.people.state()["rights"] == {}


def test_setting_the_right(house):
    old = house.row(JO)["revision"]
    house.set(JO, disarm="yes")
    with pytest.raises(Conflict):
        house.people.set(JO, old, {"disarm": "no"})
    for key, value in ((JO, "maybe"), (JO, []), (CLEANER, "yes")):
        with pytest.raises(InvalidRequest) as err:
            house.set(key, disarm=value)
        assert err.value.field == "disarm"
    rec = json.loads(house.layout.people_file.read_text())
    house.layout.people_file.write_text(json.dumps({**rec, "rights": {JO: "always"}}))
    house.restart()
    assert house.people.right("jo", False) == "no"


def test_no_answer_and_no_connection(house):
    nowhere = GuardApi("http://127.0.0.1:1", lambda: "t")
    assert nowhere.command("disarm", {"pin": "1"})["detail"] == "send_failed"
