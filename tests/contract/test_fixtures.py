import json
from pathlib import Path

from contract.record import normalise, record_all

FIXTURES = Path(__file__).resolve().parents[2] / "contract/fixtures"

EXPECTED = {
    "health.json", "status_disarmed.json", "status_arming_away.json",
    "status_armed_away.json", "status_armed_home.json", "detects.json",
    "users.json", "nfc_tags.json", "settings.json", "guard_options.json",
    "history.json", "arm_result.json", "disarm_invalid_pin.json",
    "disarm_pin_locked_out.json",
    "status_prealarming.json", "status_alarming.json", "status_offline.json",
    "users_two.json", "create_user.json",
}


def test_normalise_masks_volatile_values():
    raw = {"arm_mode": "DISARMED", "server_ts_utc": "2026-01-01T00:00:00Z",
           "subscription": {"age_seconds": 3, "timeout_sec": 120},
           "detects": [{"last_seen_utc": "x", "node_id": "n"}], "id": "user_1",
           "expected_arm_time_ms": None, "prealarm_end_time_ms": None, "x_utc": None}
    assert normalise(raw) == {
        "arm_mode": "DISARMED", "server_ts_utc": "<volatile>",
        "subscription": {"age_seconds": "<volatile>", "timeout_sec": 120},
        "detects": [{"last_seen_utc": "<volatile>", "node_id": "n"}], "id": "user_1",
        "expected_arm_time_ms": None, "prealarm_end_time_ms": None, "x_utc": None,
    }


def test_committed_fixtures_match_a_fresh_recording(tmp_path):
    written = record_all(tmp_path)
    assert set(written) == EXPECTED
    for name in sorted(EXPECTED):
        fresh = json.loads((tmp_path / name).read_text())
        committed = json.loads((FIXTURES / name).read_text())
        assert fresh == committed, f"{name} drifted; rerun python -m contract.record and review the diff"


def test_history_fixture_records_arm_and_disarm():
    events = json.loads((FIXTURES / "history.json").read_text())["events"]
    assert len(events) >= 1
    assert {"ARMED_AWAY", "DISARMED"} <= {e["kind"] for e in events}
