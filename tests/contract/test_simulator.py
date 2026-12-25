import http.client
import json
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

import pytest

from contract.simulator import fixtures, sim_gateway
from contract.simulator.fixtures import DETECT_NODE_ID, GUARD_NODE_ID, OWNER_PIN
from contract.simulator.harness import load_upstream_api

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


def _get(sim, path):
    req = urllib.request.Request(sim.base_url + path, headers={"Authorization": f"Bearer {sim.token}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def _until(fn, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition not met")


def test_alarm_states(sim):
    sim.gateway.set_guard(alarm=2)
    _until(lambda: _get(sim, "/api/v1/status")[1]["combined_alarm_state"] == "PREALARMING")
    sim.gateway.set_guard(alarm=3)
    _until(lambda: _get(sim, "/api/v1/status")[1]["combined_alarm_state"] == "ALARMING")
    sim.gateway.set_guard(alarm=1)
    _until(lambda: _get(sim, "/api/v1/status")[1]["combined_alarm_state"] == "NOT_ALARMING")


def test_offline_and_mains(sim):
    sim.gateway.set_guard(online=False, ac_present=False)
    st = _until(lambda: (s := _get(sim, "/api/v1/status")[1]) and not s["online"] and s)
    assert st["power"]["ac_present"] is False
    assert st["power"]["battery_pct"] == 100
    sim.gateway.set_guard(online=True, ac_present=True)
    _until(lambda: _get(sim, "/api/v1/status")[1]["online"])


def test_detect_open_motion_tamper(sim):
    sim.gateway.set_detect(open=False, motion=False, tamper=True)

    def detect():
        d = _get(sim, "/api/v1/status")[1]["detects"][0]
        return d if d["open_close_state"] == "CLOSED" else None

    d = _until(detect)
    assert d["motion_detected"] is False and d["tamper_state"] == "TAMPERED"
    sim.gateway.set_detect(open=True, motion=True, tamper=False)
    d = _until(lambda: (x := _get(sim, "/api/v1/status")[1]["detects"][0])
               and x["open_close_state"] == "OPEN" and x)
    assert d["motion_detected"] is True and d["tamper_state"] == "CLEAR"


def test_set_guard_and_detect_reject_bad_values_and_keep_state(sim):
    import pytest
    for kwargs in ({"alarm": 300}, {"alarm": True}, {"alarm": "2"}, {"online": "false"}):
        with pytest.raises(ValueError):
            sim.gateway.set_guard(**kwargs)
    for kwargs in ({"open": 1}, {"tamper": "no"}):
        with pytest.raises(ValueError):
            sim.gateway.set_detect(**kwargs)
    assert sim.gateway._guard == {"alarm": 1, "online": True, "ac_present": True}
    sim.gateway.set_guard(alarm=3)
    _until(lambda: _get(sim, "/api/v1/status")[1]["combined_alarm_state"] == "ALARMING")


def test_malformed_command_does_not_kill_the_gateway(sim):
    sim.gateway.command_file.write_text('{"profile_id": "0x235a0303"}')  # no id, no args
    time.sleep(0.3)
    assert sim.gateway._thread.is_alive()


def test_delta_list_is_capped(sim):
    for _ in range(80):
        sim.gateway._record_event(1, 1)
    assert len(sim.gateway._deltas) <= 50


def test_empty_mode_then_provision(tmp_path):
    from contract.simulator import Simulator
    s = Simulator(tmp_path, empty=True)
    s.start()
    try:
        assert _get(s, "/api/v1/status")[0] == 503
        assert _get(s, "/api/v1/users")[1] == {"users": []}
        s.gateway.provision()
        _until(lambda: _get(s, "/api/v1/status")[0] == 200)
        assert _get(s, "/api/v1/users")[1]["users"][0]["name"] == "Owner"
    finally:
        s.stop()


def test_stop_is_safe_before_start(tmp_path):
    from contract.simulator import Simulator
    Simulator(tmp_path).stop()  # must not raise


def test_cli_with_control_port(tmp_path):
    import socket
    import subprocess
    import sys
    from pathlib import Path

    def free():
        with socket.socket() as so:
            so.bind(("127.0.0.1", 0))
            return so.getsockname()[1]

    port, cport = free(), free()
    repo = Path(__file__).resolve().parents[2]
    proc = subprocess.Popen(
        [sys.executable, "-u", "-m", "contract.simulator", "--port", str(port),
         "--control-port", str(cport), "--workdir", str(tmp_path / "w"), "--empty"],
        cwd=repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = f"http://127.0.0.1:{port}"

        def up():
            try:
                with urllib.request.urlopen(base + "/api/v1/health", timeout=1):
                    return True
            except OSError:
                return False

        _until(up, timeout=20)
        token = (tmp_path / "w/accounts/api-token").read_text().strip()
        req = urllib.request.Request(f"http://127.0.0.1:{cport}/sim/provision", data=b"{}",
                                     method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read()) == {"ok": True}

        def ok():
            req = urllib.request.Request(base + "/api/v1/status",
                                         headers={"Authorization": f"Bearer {token}"})
            try:
                with urllib.request.urlopen(req, timeout=2) as r:
                    return r.status == 200
            except urllib.error.HTTPError:
                return False

        _until(ok)

        def post(path, body):
            req = urllib.request.Request(f"http://127.0.0.1:{cport}{path}",
                                         data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read())

        def status():
            req = urllib.request.Request(base + "/api/v1/status",
                                         headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read())

        assert post("/sim/guard", {"alarm": 3}) == (200, {"ok": True})
        _until(lambda: status()["combined_alarm_state"] == "ALARMING")
        assert post("/sim/detect", {"open": False}) == (200, {"ok": True})
        _until(lambda: status()["detects"][0]["open_close_state"] == "CLOSED")
        code, body = post("/sim/guard", {"bogus": 1})
        assert code == 400 and body["ok"] is False
        code, body = post("/sim/guard", {"alarm": 300})
        assert code == 400 and body["ok"] is False
        assert post("/sim/nope", {})[0] == 400
    finally:
        proc.terminate()
        assert proc.wait(10) == 0  # SIGTERM is a clean exit


def test_arm_sends_actor_method_5(sim):
    code, _ = api(sim, "POST", "/api/v1/command/arm", {"mode": "HOME_AND_GUARDING"})
    assert code == 200
    wait_for_status(sim, lambda s: s["arm_state"] == "ARMED")
    actor = sim.gateway._actor
    assert actor is not None and actor[0] == 5


def make_gateway(tmp_path, **kwargs):
    state_dir, accounts_dir = tmp_path / "state", tmp_path / "accounts"
    state_dir.mkdir()
    accounts_dir.mkdir()
    gateway = sim_gateway.SimGateway(state_dir, accounts_dir, exit_delay_s=0.1, **kwargs)
    gateway.seed()
    gateway.start()
    return gateway


@pytest.fixture
def gateway_with_counter(tmp_path):
    gateway = make_gateway(tmp_path, counter=7)
    yield gateway
    gateway.stop()


def arm_fields(gateway):
    status = load_upstream_api().guard_alarm.read_status(gateway.state_file)
    return status["security"]["0x235a0303"]["fields"]


def send_arm(gateway, mode, timeout_s=5.0):
    upstream = load_upstream_api()
    return upstream.dispatch_guard_command(
        gateway.command_file, gateway.result_file, profile_id="0x235a0303", command_type=1,
        schema_version=5, args_tlv_hex=upstream._build_arm_command_args_hex(mode, GUARD_NODE_ID),
        timeout_s=timeout_s)


def test_counter_is_absent_by_default():
    assert fixtures.guard_snapshot()["initial_notifys"][0]["hex"] == fixtures.GUARD_NOTIFY_HEX


def test_counter_rises_once_per_mode_change(gateway_with_counter):
    assert arm_fields(gateway_with_counter)["field_2"] == 7
    gateway_with_counter.keypad_arm(3)
    assert arm_fields(gateway_with_counter)["field_2"] == 8
    _until(lambda: arm_fields(gateway_with_counter)["field_3"] == 3)  # the exit delay ends
    assert arm_fields(gateway_with_counter)["field_2"] == 8
    gateway_with_counter.keypad_arm(1)
    assert arm_fields(gateway_with_counter)["field_2"] == 9
    assert gateway_with_counter.sent == []


def test_app_commands_move_the_counter_only_on_a_mode_change(gateway_with_counter):
    for mode, counter in ((2, 8), (2, 8), (1, 9)):
        assert send_arm(gateway_with_counter, mode)["ok"] is True
        assert arm_fields(gateway_with_counter)["field_2"] == counter
    assert gateway_with_counter.sent == [2, 2, 1]


def test_silent_guard_takes_commands_without_answering(gateway_with_counter):
    gateway_with_counter.set_silent(True)
    res = send_arm(gateway_with_counter, mode=1, timeout_s=0.5)
    assert res["detail"] == "gateway_command_timeout"
    assert gateway_with_counter.sent == [1]
    assert not gateway_with_counter.command_file.exists()


def test_silent_guard_does_not_act_on_commands(gateway_with_counter):
    gateway_with_counter.set_silent(True)
    send_arm(gateway_with_counter, mode=2, timeout_s=0.5)
    gateway_with_counter.set_silent(False)
    assert arm_fields(gateway_with_counter)["field_1"] == 1
    assert arm_fields(gateway_with_counter)["field_2"] == 7


def test_nothing_writes_the_state_file_while_silent(gateway_with_counter):
    gateway = gateway_with_counter
    gateway.set_silent(True)
    before = gateway.state_file.stat().st_mtime_ns
    gateway.keypad_arm(3)
    gateway.set_guard(alarm=2)
    gateway.provision()
    _until(lambda: gateway._state == 3)  # the exit delay ends unheard
    gateway._last_write -= sim_gateway.KEEPALIVE_S + 1  # a keepalive is now due
    time.sleep(0.2)
    assert gateway.state_file.stat().st_mtime_ns == before
    gateway.set_silent(False)
    fields = arm_fields(gateway)
    assert (fields["field_1"], fields["field_2"], fields["field_3"]) == (3, 8, 3)


def test_keypad_arm_without_a_counter(tmp_path):
    gateway = make_gateway(tmp_path)
    try:
        gateway.keypad_arm(2)
        assert arm_fields(gateway)["field_1"] == 2
        assert "field_2" not in arm_fields(gateway)
    finally:
        gateway.stop()


def test_simulator_rejects_bad_counter_mode_and_silent_values(tmp_path, gateway_with_counter):
    for counter in (-1, 128, True, "7"):
        with pytest.raises(ValueError):
            fixtures.guard_snapshot(counter=counter)
        with pytest.raises(ValueError):
            sim_gateway.SimGateway(tmp_path, tmp_path, counter=counter)
    for mode in (0, 4, True, "3", None):
        with pytest.raises(ValueError):
            gateway_with_counter.keypad_arm(mode)
    for silent in (None, 1, "false"):
        with pytest.raises(ValueError):
            gateway_with_counter.set_silent(silent)
    assert arm_fields(gateway_with_counter)["field_2"] == 7
