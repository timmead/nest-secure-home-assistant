"""The app's page and the iOS app show the same Guard: both sides build one section."""
import importlib
import itertools
import sys
from pathlib import Path

import pytest

from custom_components.secure_alarm_companion.companion import guard_section

from .test_companion_contract import validate

CONTROLLER = Path(__file__).resolve().parents[2] / "app/secure_alarm_companion/controller"


@pytest.fixture
def home():
    sys.path.insert(0, str(CONTROLLER))
    try:
        return importlib.import_module("sac_controller.home")
    finally:
        sys.path.pop(0)


def status(**more):
    return {"online": True, "arm_mode": "DISARMED", "arm_state": "DISARMED", "combined_alarm_state": "NOT_ALARMING",
            "device": {"node_id": "g", "guard_label": "Nest Guard"}, "power": {"ac_present": True, "battery_pct": 80,
            "battery_health": "OK"}, "detects": [], **more}


STATUSES = [None, {}, {"device": {"node_id": "g"}}, status(), status(tamper_state="TAMPERED", online=False)]
STATUSES += [status(arm_mode=mode, arm_state=state, combined_alarm_state=alarm, expected_arm_time_ms=1_800_000_000,
                    prealarm_end_time_ms=1_800_000_000_000)
             for mode, state, alarm in itertools.product(
                 ("DISARMED", "HOME_AND_GUARDING", "AWAY_AND_GUARDING", "NEW", None), ("DISARMED", "ARMING", "ARMED", None),
                 ("NOT_ALARMING", "PREALARMING", "ALARMING", None))]
STATUSES += [status(arm_mode="AWAY_AND_GUARDING", arm_state="ARMING", expected_arm_time_ms=t) for t in (None, 0, True, "1")]
STATUSES += [status(power=power, blocking_issues=issues) for power in (None, {}, {"ac_present": False, "battery_health": "LOW"})
             for issues in (None, [], [{"code": 7, "label": "Odd", "more": 1}, {"code": 8, "label": "Nest Guard was moved"}])]
STATUSES += [status(guard_options={"arming_requires_auth": True},
                    subscription={"last_notify_utc": "2027-01-01T00:00:00Z", "last_keepalive_utc": "2027-01-02T00:00:00Z"},
                    detects=[{"node_id": "g"}, {"node_id": None}, {"node_id": "a"},
                             {"node_id": "b", "where_label": "Den", "placement": "WALL", "open_close_state": "OPEN"},
                             {"node_id": "c", "fixture_label": "Door", "placement": "DOOR", "open_close_state": state,
                              "online": True, "last_motion_utc": "2027-01-01T00:00:00Z", "tamper_state": "TAMPERED",
                              "battery_health": "LOW"}])
             for state in ("OPEN", "CLOSED", None)]


@pytest.mark.parametrize("given", STATUSES)
def test_the_same_section(home, given):
    ours = home.guard(given or {})
    assert ours == guard_section(given, stale=False)
    if ours and ours["phase"]:
        validate("Guard", ours)


def test_the_makers_name_is_left_out(home):
    seen = home.guard(status(blocking_issues=[{"code": 8, "label": "Nest Guard was moved"}],
                             detects=[{"node_id": "a", "fixture_label": "Nest Detect"}, {"node_id": "b", "fixture_label": "Nest box"}]))
    assert (seen["name"], seen["problems"][0]["label"]) == ("Guard", "Guard was moved")
    assert [d["name"] for d in seen["detects"]] == ["Detect", "Nest box"]
