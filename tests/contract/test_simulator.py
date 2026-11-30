import http.client
import json
import time
from urllib.parse import urlparse

from contract.simulator.fixtures import DETECT_NODE_ID, GUARD_NODE_ID, OWNER_PIN

from .conftest import api


def wait_for_status(sim, predicate, timeout=6.0):
    """Poll /status until predicate(status) is true. Returns every status seen."""
    seen = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code, status = api(sim, "GET", "/api/v1/status")
        assert code == 200
        seen.append(status)
        if predicate(status):
            return seen
        time.sleep(0.1)
    raise AssertionError(f"status never matched; last: {seen[-1]['arm_mode']}/{seen[-1]['arm_state']}")


def test_health_needs_no_auth(sim):
    code, body = api(sim, "GET", "/api/v1/health", auth=False)
    assert code == 200
    assert body["ok"] is True
    assert body["guard_connected"] is True


def test_status_requires_bearer_token(sim):
    code, body = api(sim, "GET", "/api/v1/status", auth=False)
    assert code == 401
    assert "error" in body


def test_initial_status_is_disarmed_and_online(sim):
    code, status = api(sim, "GET", "/api/v1/status")
    assert code == 200
    assert status["online"] is True
    assert status["arm_mode"] == "DISARMED"
    assert status["arm_state"] == "DISARMED"
    assert status["combined_alarm_state"] == "NOT_ALARMING"
    assert status["device"]["node_id"] == GUARD_NODE_ID


def test_detect_is_listed(sim):
    code, body = api(sim, "GET", "/api/v1/detects")
    assert code == 200
    assert [d["node_id"] for d in body["detects"]] == [DETECT_NODE_ID]
    assert body["detects"][0]["open_close_state"] == "OPEN"


def test_arm_away_passes_through_arming_to_armed(sim):
    code, result = api(sim, "POST", "/api/v1/command/arm", {"mode": "AWAY_AND_GUARDING"})
    assert code == 200
    assert result["ok"] is True
    seen = wait_for_status(
        sim, lambda s: s["arm_mode"] == "AWAY_AND_GUARDING" and s["arm_state"] == "ARMED"
    )
    assert any(s["arm_state"] == "ARMING" for s in seen)


def test_disarm_requires_the_right_pin(sim):
    api(sim, "POST", "/api/v1/command/arm", {"mode": "HOME_AND_GUARDING"})
    wait_for_status(sim, lambda s: s["arm_state"] == "ARMED")

    code, result = api(sim, "POST", "/api/v1/command/disarm", {"pin": "0000"})
    assert code == 403
    assert result["outcome"] == "INVALID_PIN"

    code, result = api(sim, "POST", "/api/v1/command/disarm", {"pin": OWNER_PIN})
    assert code == 200
    assert result["ok"] is True
    wait_for_status(sim, lambda s: s["arm_mode"] == "DISARMED")


def read_sse_event(resp):
    """Read one SSE frame. Returns (event name, parsed data) or (None, None) for a comment."""
    name, data = None, None
    while True:
        line = resp.readline().decode().rstrip("\n")
        if line == "":
            return name, data
        if line.startswith("event: "):
            name = line[len("event: "):]
        elif line.startswith("data: "):
            data = json.loads(line[len("data: "):])


def test_event_stream_sends_state_then_arm_change(sim):
    url = urlparse(sim.base_url)
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=10)
    conn.request("GET", "/api/v1/events", headers={"Authorization": f"Bearer {sim.token}"})
    resp = conn.getresponse()
    assert resp.status == 200
    try:
        name, data = read_sse_event(resp)
        assert name == "state"
        assert data["arm_mode"] == "DISARMED"

        api(sim, "POST", "/api/v1/command/arm", {"mode": "AWAY_AND_GUARDING"})
        names = []
        deadline = time.monotonic() + 6
        while "arm_change" not in names and time.monotonic() < deadline:
            name, _ = read_sse_event(resp)
            if name:
                names.append(name)
        assert "arm_change" in names
    finally:
        conn.close()
