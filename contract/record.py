"""Record normalised API responses from the simulator into contract/fixtures/.

Run: python -m contract.record
"""
from __future__ import annotations

import json
import re
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from contract.simulator import Simulator
from contract.simulator.fixtures import OWNER_PIN

FIXTURES = Path(__file__).resolve().parent / "fixtures"
VOLATILE = "<volatile>"
# Keys whose values change from run to run: timestamps and ages.
# "id" is deliberately not here: user and tag ids are stable and part of the contract.
_VOLATILE_KEY = re.compile(r"(_utc|_ms)$|^age_seconds$")


def normalise(value):
    if isinstance(value, dict):
        return {
            k: VOLATILE if _VOLATILE_KEY.search(k) and v is not None and not isinstance(v, (dict, list)) else normalise(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [normalise(v) for v in value]
    return value


def _call(sim, method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(sim.base_url + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {sim.token}")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        return json.loads(err.read().decode())


def _wait(sim, mode, state, timeout=6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = _call(sim, "GET", "/api/v1/status")
        if status["arm_mode"] == mode and status["arm_state"] == state:
            return status
        time.sleep(0.05)
    raise RuntimeError(f"simulator never reached {mode}/{state}")


def _wait_alarm(sim, level, timeout=6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = _call(sim, "GET", "/api/v1/status")
        if status.get("combined_alarm_state") == level:
            return status
        time.sleep(0.05)
    raise RuntimeError(f"simulator never reached {level}")


def _wait_online(sim, online, timeout=6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = _call(sim, "GET", "/api/v1/status")
        if status.get("online") is online:
            return status
        time.sleep(0.05)
    raise RuntimeError(f"simulator never reached online={online}")


def record_all(out_dir: Path) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    captured: dict[str, object] = {}
    with tempfile.TemporaryDirectory(prefix="sac-rec-") as tmp:
        sim = Simulator(Path(tmp), exit_delay_s=1.0)
        sim.start()
        try:
            captured["health.json"] = _call(sim, "GET", "/api/v1/health")
            captured["status_disarmed.json"] = _wait(sim, "DISARMED", "DISARMED")
            for name, path in [
                ("detects.json", "/api/v1/detects"), ("users.json", "/api/v1/users"),
                ("nfc_tags.json", "/api/v1/nfc-tags"), ("settings.json", "/api/v1/settings"),
                ("guard_options.json", "/api/v1/guard-options"),
            ]:
                captured[name] = _call(sim, "GET", path)

            arm_result = _call(
                sim, "POST", "/api/v1/command/arm", {"mode": "AWAY_AND_GUARDING"})
            arm_result["id"] = VOLATILE  # random per-command id
            captured["arm_result.json"] = arm_result
            captured["status_arming_away.json"] = _wait(sim, "AWAY_AND_GUARDING", "ARMING")
            captured["status_armed_away.json"] = _wait(sim, "AWAY_AND_GUARDING", "ARMED")
            captured["disarm_invalid_pin.json"] = _call(
                sim, "POST", "/api/v1/command/disarm", {"pin": "0000"})
            _call(sim, "POST", "/api/v1/command/disarm", {"pin": OWNER_PIN})
            _wait(sim, "DISARMED", "DISARMED")
            _call(sim, "POST", "/api/v1/command/arm", {"mode": "HOME_AND_GUARDING"})
            captured["status_armed_home.json"] = _wait(sim, "HOME_AND_GUARDING", "ARMED")
            captured["history.json"] = _call(sim, "GET", "/api/v1/history?limit=50")
            sim.gateway.set_guard(alarm=2)
            captured["status_prealarming.json"] = _wait_alarm(sim, "PREALARMING")
            sim.gateway.set_guard(alarm=3)
            captured["status_alarming.json"] = _wait_alarm(sim, "ALARMING")
            sim.gateway.set_guard(alarm=1, online=False)
            captured["status_offline.json"] = _wait_online(sim, False)
            sim.gateway.set_guard(online=True)
            _wait_online(sim, True)
            created = _call(sim, "POST", "/api/v1/users",
                            {"name": "Alex", "pin": "246810", "role": "Family"})
            captured["create_user.json"] = created
            captured["users_two.json"] = _call(sim, "GET", "/api/v1/users")
            # Last: a lockout blocks every later disarm. The 5th wrong passcode
            # in the window is the one that locks (retry_after is the full 900 s).
            for _ in range(4):
                _call(sim, "POST", "/api/v1/command/disarm", {"pin": "0000"})
            locked = _call(sim, "POST", "/api/v1/command/disarm", {"pin": "0000"})
            # Upstream computes retry_after as int(lockout_until - now), so a
            # slow run reads 899. Anything within 5 s of 900 is the full lockout.
            if isinstance(locked.get("retry_after"), int) and 895 <= locked["retry_after"] <= 900:
                locked["retry_after"] = 900
            captured["disarm_pin_locked_out.json"] = locked
        finally:
            sim.stop()
    for name, payload in captured.items():
        (out_dir / name).write_text(
            json.dumps(normalise(payload), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return sorted(captured)


if __name__ == "__main__":
    for written in record_all(FIXTURES):
        print(f"wrote contract/fixtures/{written}")
