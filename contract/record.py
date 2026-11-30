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
        finally:
            sim.stop()
    for name, payload in captured.items():
        (out_dir / name).write_text(
            json.dumps(normalise(payload), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return sorted(captured)


if __name__ == "__main__":
    for written in record_all(FIXTURES):
        print(f"wrote contract/fixtures/{written}")
