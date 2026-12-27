"""Who upstream's history names, through its own event decoder and store."""
import pytest

from contract.simulator.harness import UPSTREAM_API, load_upstream_api
from sac_controller import history_names

ANN = "18b4300000000001"
GONE = "18b4300000000009"


@pytest.fixture
def api():
    if not UPSTREAM_API.is_file():
        pytest.skip("upstream not fetched")
    return load_upstream_api()


def event(mode, uid, method=3):
    actor = {"1": method, "2": None if uid is None else ((2).to_bytes(2, "little") + int(uid, 16).to_bytes(8, "little")).hex()}
    return {"profile_id": "0x235a0303", "event_type": 1, "timestamp_ms": 1_800_000_000_000,
            "data": {"1": mode, "3": actor, "5": 1 if mode == 1 else 3}}


@pytest.mark.parametrize(("uid", "actor"), [
    (ANN, "Ann"), (GONE, "Unknown user"), (None, "Nest Guard")])
@pytest.mark.parametrize("mode", [1, 2, 3])
def test_a_removed_user_is_not_taken_for_the_owner(api, mode, uid, actor):
    row = api._format_event_record(event(mode, uid), {ANN: "Ann"})
    assert row["actor"] == actor
    assert "Owner" not in row["subtitle"] and actor in row["subtitle"]


def test_a_user_named_owner_keeps_the_name(api):
    assert api._format_event_record(event(1, ANN), {ANN: "Owner"})["actor"] == "Owner"


def test_other_events_are_left_alone(api):
    alarm = {"profile_id": "0x235a0301", "event_type": 1, "timestamp_ms": 1, "data": {"1": 3, "6": {"1": 1}}}
    assert api._format_event_record(alarm, {})["kind"] == "ALARM"
    assert api._format_event_record({"profile_id": "0x235a0303", "data": None}, {}) is None


def test_installed_once(api):
    before = api._format_event_record
    history_names.install(api)
    assert api._format_event_record is before
