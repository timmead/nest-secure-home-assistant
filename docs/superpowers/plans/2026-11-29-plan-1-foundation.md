# Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pin and fetch upstream, build a simulator and recorded API contract that need no hardware, prove the multi-arch image build, and decide how three Weave roles share one container.

**Architecture:** Upstream (`osahum/nest-secure-resurrection`) is never copied into this repo; it is fetched at a pinned commit into a git-ignored `.upstream/` directory for tests and cloned at the same commit inside the Docker build. The simulator imports upstream's real `wyse_guard_api.py` and pairs it with a small fake gateway that answers the file-based command channel and rewrites the state file, so everything built later is tested against upstream's actual behaviour.

**Tech Stack:** Python 3.10+ (stdlib only for the simulator), pytest, Bash, Docker Buildx, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-11-29-nest-secure-home-assistant-design.md` (roadmap: `docs/superpowers/plans/2026-11-29-roadmap.md`)

## Global Constraints

- Project name is **Secure Alarm Companion**; app slug and integration domain are `secure_alarm_companion`.
- "Nest" names appear only descriptively. No Google or Nest logos or imagery anywhere in the repo.
- Upstream is pinned to commit `5da33b4a7cf26105ab09ab79401a5bfcfd89e8a5`; openweave-core to `e3c8ca3d416a2e1687d6f5b7cec0b7d0bf1e590e`. Both live only in `upstream.lock`.
- This repo is MIT. Anything derived from upstream or OpenWeave (patches, fixtures copied from upstream tests) is Apache-2.0 and carries a header saying so; `NOTICE` records attribution.
- Images target `linux/amd64` and `linux/arm64` only.
- The runtime image must be Ubuntu 22.04 based (Python 3.10), because upstream's `_WeaveDeviceMgr.so` is built against it.
- `guard-settings.json` is only ever written by upstream's API code. Nothing in this repo writes it directly except test fixtures that seed a fresh temp directory.
- Work on a branch named `foundation`, not `main`.
- Treat `.upstream/` as untrusted third-party code: import it for tests, never execute its shell scripts.

## File Structure

| Path | Responsibility |
|---|---|
| `upstream.lock` | The two pinned commits and the upstream URL. Single source of truth |
| `scripts/fetch-upstream.sh` | Check out the pinned upstream commit into `.upstream/` |
| `repository.yaml` | Home Assistant app repository manifest |
| `NOTICE`, `README.md`, `.gitignore`, `pyproject.toml` | Repo metadata and test configuration |
| `contract/simulator/fixtures.py` | Seed data: Guard and Detect WDM snapshots, settings |
| `contract/simulator/sim_gateway.py` | Fake gateway: answers commands, mutates state, keeps the subscription fresh |
| `contract/simulator/harness.py` | `Simulator`: wires upstream's API to the fake gateway in a temp directory |
| `contract/simulator/__main__.py` | Command-line entry point for running the simulator by hand |
| `contract/record.py` | Record normalised API responses to `contract/fixtures/` |
| `contract/fixtures/*.json` | Recorded contract, consumed by the integration and iOS tests in later plans |
| `tests/contract/` | Tests for the simulator and the recorded fixtures |
| `app/secure_alarm_companion/Dockerfile` | Multi-stage build of upstream binaries and scripts |
| `app/tests/smoke.sh` | Image smoke test |
| `.github/workflows/ci.yml` | Python tests and image build on both architectures |
| `docs/decisions/0001-three-roles-one-container.md` | Outcome of spike S2 |

---

### Task 1: Repo scaffold and upstream pin

**Files:**
- Create: `.gitignore`, `upstream.lock`, `scripts/fetch-upstream.sh`, `repository.yaml`, `NOTICE`, `README.md`, `pyproject.toml`
- Test: `tests/test_upstream_pin.py`

**Interfaces:**
- Produces: `.upstream/` containing upstream at the pinned commit, with `server/owner-service/wyse_guard_api.py` and `server/tests/`. `upstream.lock` variables `UPSTREAM_REPO`, `UPSTREAM_COMMIT`, `OPENWEAVE_COMMIT`.

- [ ] **Step 1: Create the branch**

```bash
git checkout -b foundation
```

- [ ] **Step 2: Write the failing test**

`tests/test_upstream_pin.py`:

```python
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_lock() -> dict[str, str]:
    out = {}
    for line in (ROOT / "upstream.lock").read_text().splitlines():
        if line and not line.startswith("#"):
            key, value = line.split("=", 1)
            out[key] = value
    return out


def test_lock_has_full_commit_hashes():
    lock = read_lock()
    assert lock["UPSTREAM_REPO"].startswith("https://github.com/")
    assert re.fullmatch(r"[0-9a-f]{40}", lock["UPSTREAM_COMMIT"])
    assert re.fullmatch(r"[0-9a-f]{40}", lock["OPENWEAVE_COMMIT"])


def test_fetched_upstream_matches_lock():
    head = subprocess.run(
        ["git", "-C", str(ROOT / ".upstream"), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    assert head == read_lock()["UPSTREAM_COMMIT"]
    assert (ROOT / ".upstream/server/owner-service/wyse_guard_api.py").is_file()
```

- [ ] **Step 3: Run it to verify it fails**

Run: `python3 -m pytest tests/test_upstream_pin.py -v`
Expected: FAIL with `FileNotFoundError` for `upstream.lock`.

- [ ] **Step 4: Create the files**

`upstream.lock`:

```
# Pinned third-party sources. Change only on a deliberate upstream bump.
UPSTREAM_REPO=https://github.com/osahum/nest-secure-resurrection.git
UPSTREAM_COMMIT=5da33b4a7cf26105ab09ab79401a5bfcfd89e8a5
OPENWEAVE_COMMIT=e3c8ca3d416a2e1687d6f5b7cec0b7d0bf1e590e
```

`scripts/fetch-upstream.sh` (then `chmod +x scripts/fetch-upstream.sh`):

```bash
#!/usr/bin/env bash
# Check out the pinned upstream commit into .upstream/ (git-ignored).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=/dev/null
source "$ROOT/upstream.lock"
DEST="$ROOT/.upstream"
if [[ ! -d "$DEST/.git" ]]; then
  git init -q "$DEST"
  git -C "$DEST" remote add origin "$UPSTREAM_REPO"
fi
git -C "$DEST" fetch -q --depth 1 origin "$UPSTREAM_COMMIT"
git -C "$DEST" checkout -q --detach FETCH_HEAD
echo "upstream at $(git -C "$DEST" rev-parse HEAD)"
```

`.gitignore`:

```
.upstream/
.venv/
__pycache__/
*.pyc
.pytest_cache/
.DS_Store
```

`pyproject.toml`:

```toml
[project]
name = "secure-alarm-companion"
version = "0.0.0"
requires-python = ">=3.10"

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["."]
```

`repository.yaml`:

```yaml
name: Secure Alarm Companion
url: https://github.com/timmead/nest-secure-home-assistant
maintainer: Tim M
```

`NOTICE`:

```
Secure Alarm Companion
Copyright (c) 2026 Tim M. Licensed under the MIT License (see LICENSE).

This project builds on, and at build time fetches and patches:

- Nest Secure Resurrection (https://github.com/osahum/nest-secure-resurrection),
  Apache License 2.0.
- OpenWeave Core (https://github.com/openweave/openweave-core),
  Copyright Nest Labs / Google LLC, Apache License 2.0.

Files in this repository derived from those projects (patches under
app/secure_alarm_companion/patches/, and test data marked as such) are
licensed under the Apache License 2.0.

"Nest", "Nest Secure", "Nest Guard", "Nest Detect" and "Nest Tag" are
trademarks of Google LLC. This project is not affiliated with, sponsored by
or endorsed by Google LLC.
```

`README.md`:

```markdown
# Secure Alarm Companion

Runs a discontinued Nest Secure alarm (Nest Guard, Nest Detect, Nest Tag) locally with Home Assistant: a Home Assistant app that hosts the local service, an integration that exposes the alarm, and an iOS app to set it up and operate it.

Status: early development. Not a certified or monitored alarm system. Use at your own risk.

Not affiliated with Google LLC. See `NOTICE` for attribution and trademarks.

## Development

    python3 -m venv .venv && .venv/bin/pip install pytest
    scripts/fetch-upstream.sh
    .venv/bin/python -m pytest

Design: `docs/superpowers/specs/`. Plans: `docs/superpowers/plans/`.
```

Confirm the `url` in `repository.yaml` with the repo owner before the first push; the Supervisor derives the app's ID from it.

- [ ] **Step 5: Fetch upstream and run the test**

```bash
python3 -m venv .venv && .venv/bin/pip install pytest
scripts/fetch-upstream.sh
.venv/bin/python -m pytest tests/test_upstream_pin.py -v
```

Expected: `upstream at 5da33b4a…`, then 2 passed.

- [ ] **Step 6: Record the upstream test baseline**

Run: `.venv/bin/python -m pytest .upstream/server/tests -q`
Expected: all pass. If any fail on this machine, do not fix them; list the failing test names under a "Known upstream baseline failures" heading in `README.md` so later failures can be told apart from these.

- [ ] **Step 7: Commit**

```bash
git add .gitignore upstream.lock scripts/fetch-upstream.sh repository.yaml NOTICE README.md pyproject.toml tests/test_upstream_pin.py
git commit -m "chore: scaffold repo and pin upstream"
```

---

### Task 2: Simulator

Runs upstream's real API in-process against a fake gateway. Background the implementer needs:

- Upstream's API reads Guard state from `guard-wdm-state.json` (raw Weave TLV as hex) and Detect state from `detects-wdm-state.json` in the same directory.
- It sends a command by writing `guard-command.json` and polling `guard-command-result.json` for a result with the same `id` (9 s timeout).
- In the Guard snapshot, the hex run `200101200301` encodes arm mode (first `01`) and arm state (second `01`). Modes: 1 disarmed, 2 home, 3 away. States: 1 disarmed, 2 arming, 3 armed.
- An arm or disarm command has `profile_id` `"0x235a0303"` and `args_tlv_hex` starting `152401MM`, where `MM` is the requested mode.
- The API reports the Guard offline if `last_notify_utc` is older than 300 s.

**Files:**
- Create: `contract/__init__.py` (empty), `contract/simulator/__init__.py`, `contract/simulator/fixtures.py`, `contract/simulator/sim_gateway.py`, `contract/simulator/harness.py`, `contract/simulator/__main__.py`
- Test: `tests/contract/__init__.py` (empty), `tests/contract/conftest.py`, `tests/contract/test_simulator.py`

**Interfaces:**
- Consumes: `.upstream/` from Task 1.
- Produces:
  - `contract.simulator.Simulator(workdir: Path, port: int = 0, exit_delay_s: float = 0.5)` with `start() -> None`, `stop() -> None`, `base_url: str`, `token: str`.
  - `contract.simulator.fixtures.OWNER_PIN = "5566"`, `GUARD_NODE_ID = "18b4300000000001"`, `DETECT_NODE_ID = "18b4300000000002"`.
  - pytest fixture `sim` (function scope) yielding a started `Simulator`, and helper `api(sim, method, path, body=None, auth=True) -> tuple[int, dict]` in `tests/contract/conftest.py`.

- [ ] **Step 1: Write the test helpers**

`tests/contract/conftest.py`:

```python
import json
import urllib.error
import urllib.request

import pytest

from contract.simulator import Simulator


@pytest.fixture
def sim(tmp_path):
    simulator = Simulator(tmp_path, exit_delay_s=0.5)
    simulator.start()
    yield simulator
    simulator.stop()


def api(sim, method, path, body=None, auth=True):
    """Call the simulator. Returns (status, parsed JSON body)."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(sim.base_url + path, data=data, method=method)
    if auth:
        req.add_header("Authorization", f"Bearer {sim.token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode())
```

- [ ] **Step 2: Write the failing tests**

`tests/contract/test_simulator.py`:

```python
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
```

- [ ] **Step 3: Run to verify they fail**

Run: `.venv/bin/python -m pytest tests/contract -v`
Expected: collection error, `ModuleNotFoundError: No module named 'contract'`.

- [ ] **Step 4: Write the fixtures**

`contract/simulator/fixtures.py`:

```python
# Licensed under the Apache License 2.0.
# The hex payloads below are copied from the test suite of Nest Secure
# Resurrection (server/tests/test_wyse_guard_api.py, Apache-2.0); see NOTICE.
"""Seed data for the simulator."""
from __future__ import annotations

from datetime import datetime, timezone

GUARD_NODE_ID = "18b4300000000001"
DETECT_NODE_ID = "18b4300000000002"
OWNER_PIN = "5566"

# Arm mode and arm state as they appear in GUARD_NOTIFY_HEX.
_ARM_DISARMED = "200101200301"

GUARD_NOTIFY_HEX = (
    "1525010110360a"
    # 0x0017 DeviceIdentity
    "15370135012402172701010000000030b4181818270267eb5fcae238c160350a"
    "25015a232c02044e65737424030c2c041b4e6573742047756172642028317374204765"
    "6e65726174696f6e292405132c0610303041413030414130303030303030312c0705312e34"
    "2d372c0807323031372d3131270a77665544332211001818"
    # 0x0019 ACPowerSource
    "15370135012402192701010000000030b418181827024385a75be6990be2350a2005012006011818"
    # 0x001c BatteryPowerSource (4178 mV)
    "153701350124021c2701010000000030b418181827027bcb892abe2a108f350a"
    "2502521020050120060229071818"
    # 0x235a0303 SecurityArm (1=mode, 3=state, 5=exit allowance 60 s)
    "1537013501260203035a232701010000000030b418181827021000000000000000350a"
    "20010120030120053c1818"
    # 0x235a0301 SecurityAlarming (1=1 not alarming, 4=30 s pre-alarm)
    "1537013501260201035a232701010000000030b418181827021100000000000000350a"
    "20010120041e1818"
    "1818"
)

DETECT_NOTIFY_HEX = (
    "1525010110360a"
    # 0x0017 DeviceIdentity
    "1537013501240217181827020100000000000000350a"
    "25015a232403082405102c0610303041413030414130303030303030322c0705312e332d321818"
    # 0x001c Battery
    "153701350124021c181827020200000000000000350a20050129071818"
    # 0x0e07 Tamper (clear)
    "15370135012502070e181827020300000000000000350a2001011818"
    # 0x235a020a OpenClose (open)
    "153701350126020a025a23181827020400000000000000350a2001021818"
    # 0x235a0214 Button (up, 3 presses)
    "1537013501260214025a23181827020500000000000000350a2001022003031818"
    "18"
    "361715240201240301260f01025a23241101353224010118181818"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def guard_snapshot(mode: int = 1, state: int = 1) -> dict:
    """Guard WDM state file content with the given arm mode and state."""
    now = utc_now()
    assert GUARD_NOTIFY_HEX.count(_ARM_DISARMED) == 1
    notify = GUARD_NOTIFY_HEX.replace(_ARM_DISARMED, f"2001{mode:02x}2003{state:02x}")
    return {
        "guard_node_id": GUARD_NODE_ID,
        "service_endpoint_id": "18b4300200000003",
        "subscription_id": "0000000000001001",
        "key_id": "0x2e2f",
        "timeout_sec": 120,
        "subscribed_at_utc": now,
        "last_notify_utc": now,
        "counter_sub_confirmed": True,
        "initial_notifys": [{"seq": 1, "ts_utc": now, "hex": notify}],
        "recent_deltas": [],
        "settings_push": {
            "pushed_at_utc": now,
            "ack_profile": "0x00000000",
            "ack_code": "0x0000",
            "data_version": 4,
            "pincodes_configured": True,
            "config_done": True,
            "timezone_name": "UTC",
        },
    }


def detects_snapshot() -> dict:
    now = utc_now()
    return {
        "detects": {
            DETECT_NODE_ID: {
                "node_id": DETECT_NODE_ID,
                "subscription_id": "0000000000001005",
                "timeout_sec": 1200,
                "subscribed_at_utc": now,
                "last_notify_utc": now,
                "counter_sub_confirmed": True,
                "settings_ack_code": "0x0000",
                "initial_notifys": [{"seq": 1, "ts_utc": now, "hex": DETECT_NOTIFY_HEX}],
                "recent_deltas": [],
            }
        }
    }


def settings() -> dict:
    """Initial guard-settings.json: one owner with OWNER_PIN. All keys are fake."""
    return {
        "pin": OWNER_PIN,
        "user_id": GUARD_NODE_ID,
        "fabric_secret_hex": "aa" * 36,
        "epoch_key_hex": "bb" * 32,
        "master_key_physical_hex": "cc" * 32,
        "master_key_structure_hex": "dd" * 32,
        "master_key_control_hex": "ee" * 32,
        "timezone_name": "UTC",
        "utc_offset_minutes": 0,
        "version": 1,
    }
```

- [ ] **Step 5: Write the fake gateway**

`contract/simulator/sim_gateway.py`:

```python
"""Fake gateway: answers upstream's file-based command channel and mutates state."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from . import fixtures

ARM_PROFILE = "0x235a0303"
KEEPALIVE_S = 30.0


def atomic_write_json(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, path)


class SimGateway:
    def __init__(self, state_dir: Path, accounts_dir: Path, exit_delay_s: float = 0.5):
        self.state_file = state_dir / "guard-wdm-state.json"
        self.detects_file = state_dir / "detects-wdm-state.json"
        self.command_file = state_dir / "guard-command.json"
        self.result_file = state_dir / "guard-command-result.json"
        self.settings_file = accounts_dir / "guard-settings.json"
        self.exit_delay_s = exit_delay_s
        self._mode = 1
        self._state = 1
        self._armed_at: float | None = None
        self._last_write = 0.0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="sim-gateway", daemon=True)

    def seed(self) -> None:
        atomic_write_json(self.settings_file, fixtures.settings())
        atomic_write_json(self.detects_file, fixtures.detects_snapshot())
        self._write_state()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _write_state(self) -> None:
        atomic_write_json(self.state_file, fixtures.guard_snapshot(self._mode, self._state))
        self._last_write = time.monotonic()

    def _loop(self) -> None:
        while not self._stop.wait(0.05):
            if self.command_file.exists():
                self._handle_command()
            if self._armed_at is not None and time.monotonic() >= self._armed_at:
                self._armed_at = None
                self._state = 3
                self._write_state()
            if time.monotonic() - self._last_write > KEEPALIVE_S:
                self._write_state()

    def _handle_command(self) -> None:
        try:
            cmd = json.loads(self.command_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # half-written; retry on the next tick
        self.command_file.unlink(missing_ok=True)
        if cmd.get("profile_id") == ARM_PROFILE:
            self._apply_arm(int(cmd["args_tlv_hex"][6:8], 16))
        atomic_write_json(
            self.result_file,
            {
                "id": cmd["id"],
                "ok": True,
                "resp_profile": "0x00000000",
                "resp_msg_type": 0,
                "status_profile": "0x00000000",
                "status_code": "0x0000",
                "resp_hex": "",
                "detail": "command_accepted",
                "ts_utc": fixtures.utc_now(),
            },
        )

    def _apply_arm(self, mode: int) -> None:
        self._mode = mode
        if mode == 1:
            self._state = 1
            self._armed_at = None
        else:
            self._state = 2
            self._armed_at = time.monotonic() + self.exit_delay_s
        self._write_state()
```

- [ ] **Step 6: Write the harness**

`contract/simulator/harness.py`:

```python
"""Wire upstream's real API to the fake gateway."""
from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path

from .sim_gateway import SimGateway

REPO_ROOT = Path(__file__).resolve().parents[2]
UPSTREAM_API = REPO_ROOT / ".upstream/server/owner-service/wyse_guard_api.py"


def load_upstream_api():
    """Import upstream's API module from .upstream/ (once per process)."""
    if "wyse_guard_api" in sys.modules:
        return sys.modules["wyse_guard_api"]
    if not UPSTREAM_API.is_file():
        raise RuntimeError("Upstream not fetched. Run scripts/fetch-upstream.sh first.")
    spec = importlib.util.spec_from_file_location("wyse_guard_api", UPSTREAM_API)
    module = importlib.util.module_from_spec(spec)
    sys.modules["wyse_guard_api"] = module
    spec.loader.exec_module(module)
    return module


class Simulator:
    def __init__(self, workdir: Path, port: int = 0, exit_delay_s: float = 0.5):
        self._state_dir = workdir / "state"
        self._accounts_dir = workdir / "accounts"
        self._port = port
        self._exit_delay_s = exit_delay_s
        self._ctx = None
        self._server = None
        self._gateway = None
        self._thread = None
        self.base_url = ""
        self.token = ""

    def start(self) -> None:
        api = load_upstream_api()
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._accounts_dir.mkdir(parents=True, exist_ok=True)
        self._gateway = SimGateway(self._state_dir, self._accounts_dir, self._exit_delay_s)
        self._gateway.seed()
        self._ctx = api.GuardApiContext(
            state_file=self._gateway.state_file,
            settings_file=self._gateway.settings_file,
            accounts_db=self._accounts_dir / "accounts.sqlite",
            gateway_container=None,
            token_file=self._accounts_dir / "api-token",
            history_db=self._state_dir / "guard-history.sqlite",
            command_file=self._gateway.command_file,
            command_result_file=self._gateway.result_file,
            ghome_enabled=False,
        )
        self._server = api.QuietThreadingHTTPServer(
            ("127.0.0.1", self._port), api.make_handler(self._ctx)
        )
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self.token = self._ctx.token
        self._gateway.start()
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="sim-api", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._ctx.stop()
        self._server.shutdown()
        self._server.server_close()
        self._gateway.stop()
```

`contract/simulator/__init__.py`:

```python
from .harness import Simulator

__all__ = ["Simulator"]
```

`contract/simulator/__main__.py`:

```python
"""Run the simulator by hand: python -m contract.simulator [--port 8420]"""
import argparse
import tempfile
import time
from pathlib import Path

from . import Simulator
from .fixtures import OWNER_PIN

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=8420)
parser.add_argument("--exit-delay", type=float, default=5.0)
args = parser.parse_args()

with tempfile.TemporaryDirectory(prefix="sac-sim-") as tmp:
    sim = Simulator(Path(tmp), port=args.port, exit_delay_s=args.exit_delay)
    sim.start()
    print(f"Simulator: {sim.base_url}\nToken:     {sim.token}\nOwner PIN: {OWNER_PIN}")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        sim.stop()
```

Also create empty `contract/__init__.py` and `tests/contract/__init__.py`.

- [ ] **Step 7: Run the tests**

Run: `.venv/bin/python -m pytest tests/contract -v`
Expected: 7 passed.

If a test fails on an assertion about upstream's behaviour (for example the Detect not being listed, or the PIN being rejected), the fixture is wrong, not the test's intent. Compare with how `.upstream/server/tests/test_wyse_guard_api.py` sets up the same case (`test_detects_decode_settings_crud_and_armed_delete_guard` for Detects, `test_token_generation_auth_and_users_crud` for users and PINs) and adjust `fixtures.py` to match. Do not weaken the assertions.

- [ ] **Step 8: Check it runs by hand**

Run: `.venv/bin/python -m contract.simulator --port 8420` and, in another shell, `curl -s http://127.0.0.1:8420/api/v1/health`
Expected: `"ok": true`. Stop it with Ctrl-C.

- [ ] **Step 9: Commit**

```bash
git add contract tests/contract
git commit -m "feat: simulator running upstream API against a fake gateway"
```

---

### Task 3: Recorded contract fixtures

Later plans (integration, iOS) test against stored JSON rather than starting the simulator. This task records those files and guards them against drift.

**Files:**
- Create: `contract/record.py`, `contract/fixtures/*.json` (generated)
- Test: `tests/contract/test_fixtures.py`

**Interfaces:**
- Consumes: `Simulator`, `OWNER_PIN` from Task 2.
- Produces:
  - `contract.record.record_all(out_dir: Path) -> list[str]` (file names written).
  - `contract.record.normalise(value)`; volatile values become the string `"<volatile>"`.
  - Files in `contract/fixtures/`: `health.json`, `status_disarmed.json`, `status_arming_away.json`, `status_armed_away.json`, `status_armed_home.json`, `detects.json`, `users.json`, `nfc_tags.json`, `settings.json`, `guard_options.json`, `history.json`, `arm_result.json`, `disarm_invalid_pin.json`.

- [ ] **Step 1: Write the failing test**

`tests/contract/test_fixtures.py`:

```python
import json
from pathlib import Path

from contract.record import normalise, record_all

FIXTURES = Path(__file__).resolve().parents[2] / "contract/fixtures"

EXPECTED = {
    "health.json", "status_disarmed.json", "status_arming_away.json",
    "status_armed_away.json", "status_armed_home.json", "detects.json",
    "users.json", "nfc_tags.json", "settings.json", "guard_options.json",
    "history.json", "arm_result.json", "disarm_invalid_pin.json",
}


def test_normalise_masks_volatile_values():
    raw = {"arm_mode": "DISARMED", "server_ts_utc": "2026-01-01T00:00:00Z",
           "subscription": {"age_seconds": 3, "timeout_sec": 120},
           "detects": [{"last_seen_utc": "x", "node_id": "n"}], "id": "user_1"}
    assert normalise(raw) == {
        "arm_mode": "DISARMED", "server_ts_utc": "<volatile>",
        "subscription": {"age_seconds": "<volatile>", "timeout_sec": 120},
        "detects": [{"last_seen_utc": "<volatile>", "node_id": "n"}], "id": "user_1",
    }


def test_committed_fixtures_match_a_fresh_recording(tmp_path):
    written = record_all(tmp_path)
    assert set(written) == EXPECTED
    for name in sorted(EXPECTED):
        fresh = json.loads((tmp_path / name).read_text())
        committed = json.loads((FIXTURES / name).read_text())
        assert fresh == committed, f"{name} drifted; rerun python -m contract.record and review the diff"
```

- [ ] **Step 2: Run to verify it fails**

Run: `.venv/bin/python -m pytest tests/contract/test_fixtures.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'contract.record'`.

- [ ] **Step 3: Write the recorder**

`contract/record.py`:

```python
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
            k: VOLATILE if _VOLATILE_KEY.search(k) and not isinstance(v, (dict, list)) else normalise(v)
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
```

- [ ] **Step 4: Record the fixtures**

Run: `.venv/bin/python -m contract.record`
Expected: thirteen `wrote contract/fixtures/…` lines.

- [ ] **Step 5: Run the tests twice**

Run: `.venv/bin/python -m pytest tests/contract/test_fixtures.py -v` and then run it again.
Expected: 2 passed both times.

If `test_committed_fixtures_match_a_fresh_recording` fails, the diff names a value that changes between runs (for example a counter or a derived deadline). Add that key to `_VOLATILE_KEY`, add the key to the `raw` and expected dictionaries in `test_normalise_masks_volatile_values`, re-record, and rerun until two consecutive runs pass. Mask only keys that genuinely vary; every masked key is a field later plans cannot assert on.

- [ ] **Step 6: Read the fixtures**

Open `contract/fixtures/status_disarmed.json` and `detects.json`. Confirm they contain no real serials, keys or tokens (the seed data is all fake: serial `00AA00AA00000001`, keys of repeated `aa`/`bb`). Confirm `users.json` does not contain the PIN, only `pin_length`.

- [ ] **Step 7: Commit**

```bash
git add contract/record.py contract/fixtures tests/contract/test_fixtures.py
git commit -m "feat: recorded API contract fixtures with drift test"
```

---

### Task 4: Multi-arch image build

Proves upstream compiles on both target architectures and produces the binaries and scripts plan 2 will wrap in services. This image is not yet an installable Home Assistant app.

Requires Docker with Buildx on the development machine.

**Files:**
- Create: `app/secure_alarm_companion/Dockerfile`, `app/tests/smoke.sh`, `.github/workflows/ci.yml`

**Interfaces:**
- Consumes: `upstream.lock` from Task 1.
- Produces: image `sac-dev:local` containing `/usr/local/bin/owner-service-v2`, `/usr/local/bin/weave`, `/opt/openweave-python/openweave/` (with `_WeaveDeviceMgr.so`), `/opt/sac/upstream/owner-service/*.py`, `/opt/sac/upstream/enrollment/*.py`.

- [ ] **Step 1: Write the failing smoke test**

`app/tests/smoke.sh` (then `chmod +x app/tests/smoke.sh`):

```bash
#!/usr/bin/env bash
# Smoke-test a built image: files present, binaries linkable, API importable.
set -euo pipefail
IMAGE="${1:?usage: smoke.sh <image>}"
docker run --rm --entrypoint /bin/bash "$IMAGE" -euc '
  test -x /usr/local/bin/owner-service-v2
  test -x /usr/local/bin/weave
  test -f /opt/openweave-python/openweave/_WeaveDeviceMgr.so
  test -f /opt/sac/upstream/owner-service/wyse_guard_api.py
  test -f /opt/sac/upstream/enrollment/guard_alarm.py
  for f in /usr/local/bin/owner-service-v2 /usr/local/bin/weave \
           /opt/openweave-python/openweave/_WeaveDeviceMgr.so; do
    if ldd "$f" | grep -q "not found"; then echo "unresolved libs in $f"; ldd "$f"; exit 1; fi
  done
  python3 --version | grep -q "Python 3.10"
  cd /opt/sac/upstream/owner-service && python3 -c "import wyse_guard_api"
  echo SMOKE-OK
'
```

- [ ] **Step 2: Run it to verify it fails**

Run: `app/tests/smoke.sh sac-dev:local`
Expected: FAIL, Docker reports it cannot find image `sac-dev:local`.

- [ ] **Step 3: Write the Dockerfile**

`app/secure_alarm_companion/Dockerfile`:

```dockerfile
# Secure Alarm Companion: build of the upstream OpenWeave owner service.
# Build context: the repository root (for upstream.lock).
# The build steps follow upstream's server/Dockerfile (Apache-2.0); see NOTICE.

FROM ubuntu:22.04 AS builder
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    git build-essential autoconf automake libtool pkg-config \
    libsqlite3-dev libssl-dev python3 python3-dev \
    perl curl wget ca-certificates patch \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY upstream.lock /build/upstream.lock

# 1. Upstream project at the pinned commit.
RUN . /build/upstream.lock \
    && git init -q upstream && cd upstream \
    && git remote add origin "$UPSTREAM_REPO" \
    && git fetch -q --depth 1 origin "$UPSTREAM_COMMIT" \
    && git checkout -q --detach FETCH_HEAD

# 2. OpenWeave at the pinned commit, with its dependencies.
RUN . /build/upstream.lock \
    && git clone --recursive https://github.com/openweave/openweave-core.git openweave-src \
    && cd openweave-src \
    && git checkout "$OPENWEAVE_COMMIT" \
    && git submodule update --init --recursive \
    && for dep in nlassert nlfaultinjection nlio nlunit-test; do \
         mkdir -p "third_party/${dep}"; \
         git clone --depth 1 "https://github.com/nestlabs/${dep}.git" "third_party/${dep}/repo"; \
       done

# 3. Apply upstream's patches and add its sources.
RUN cp upstream/server/patches/GuardEnrollment.h upstream/server/patches/GuardEnrollment.cpp \
       upstream/server/patches/MockTunnelServer.cpp openweave-src/src/test-apps/ \
    && mkdir owner-service \
    && cp upstream/server/owner-service/wyse_owner_service_v2.cpp \
          upstream/server/owner-service/wyse_owner_service_v2.mk owner-service/ \
    && cd openweave-src \
    && git apply /build/upstream/server/patches/openweave-core.patch \
    && ./bootstrap

# 4. Configure and build.
RUN mkdir -p /build/openweave-build && cd /build/openweave-build \
    && /build/openweave-src/configure \
        --with-target-network=sockets --with-crypto=openssl --with-bluez=no \
        --disable-java --disable-docs --disable-warnings-as-errors \
        'CFLAGS=-g -O2 -Wno-error' 'CXXFLAGS=-g -O2 -Wno-error' LIBS=-lsqlite3 \
    && make -j"$(nproc)" -C third_party \
    && make -j"$(nproc)" -C src/lib \
    && make -j"$(nproc)" -C src/tools/weave \
    && make -j"$(nproc)" -C src/device-manager \
    && make -j"$(nproc)" -C src/test-apps \
         mock_device-MockTunnelServer.o mock_device-MockPairingServer.o mock_device-GuardEnrollment.o \
    && make -C src/test-apps -f Makefile -f /build/owner-service/wyse_owner_service_v2.mk \
         CHECK_DIR=/build/owner-service owner-service-v2

FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    libstdc++6 libsqlite3-0 iproute2 python3 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /build/owner-service/owner-service-v2 /usr/local/bin/owner-service-v2
COPY --from=builder /build/openweave-build/src/tools/weave/weave /usr/local/bin/weave
COPY --from=builder /build/openweave-src/src/device-manager/python/openweave /opt/openweave-python/openweave
COPY --from=builder /build/openweave-build/src/device-manager/python/.libs/_WeaveDeviceMgr.so /opt/openweave-python/openweave/_WeaveDeviceMgr.so
COPY --from=builder /build/upstream/server/owner-service/*.py /opt/sac/upstream/owner-service/
COPY --from=builder /build/upstream/server/enrollment/*.py /opt/sac/upstream/enrollment/
```

- [ ] **Step 4: Build for the local architecture and smoke-test**

```bash
docker build -f app/secure_alarm_companion/Dockerfile -t sac-dev:local .
app/tests/smoke.sh sac-dev:local
```

Expected: the build takes 5–15 minutes and ends successfully; the smoke test prints `SMOKE-OK`.

If the build fails on an Apple Silicon Mac but upstream claims Raspberry Pi support, capture the failing step and compiler output in `docs/decisions/0002-aarch64-build.md` and fix it with a patch under `app/secure_alarm_companion/patches/` applied after step 3 of the Dockerfile. A failure here is the first evidence of whether the Home Assistant Green target (aarch64) is viable, so do not work around it by building only amd64.

- [ ] **Step 5: Add CI**

`.github/workflows/ci.yml`:

```yaml
name: CI
on:
  push:
    branches: [main]
  pull_request:

jobs:
  python:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.10"
      - run: pip install pytest
      - run: scripts/fetch-upstream.sh
      - name: Upstream baseline
        run: python -m pytest .upstream/server/tests -q
      - name: Our tests
        run: python -m pytest -v

  image:
    strategy:
      fail-fast: false
      matrix:
        include:
          - runner: ubuntu-24.04
            arch: amd64
          - runner: ubuntu-24.04-arm
            arch: arm64
    runs-on: ${{ matrix.runner }}
    steps:
      - uses: actions/checkout@v4
      - uses: docker/setup-buildx-action@v3
      - uses: docker/build-push-action@v6
        with:
          context: .
          file: app/secure_alarm_companion/Dockerfile
          load: true
          tags: sac-dev:ci
          cache-from: type=gha,scope=image-${{ matrix.arch }}
          cache-to: type=gha,mode=max,scope=image-${{ matrix.arch }}
      - run: app/tests/smoke.sh sac-dev:ci
```

Native runners are used for each architecture rather than emulation, which would take hours for this compile. Images are built and tested but not published; publishing to GHCR is added in plan 2 together with `config.yaml`.

- [ ] **Step 6: Commit**

```bash
git add app .github
git commit -m "build: multi-arch image of upstream owner service with smoke test and CI"
```

CI runs only after the branch is pushed. Pushing is the repo owner's call; ask before doing it, and report both `image` jobs' results once it has run.

---

### Task 5: Spike S2 — three roles in one container

A spike: the output is a decision record and, if the chosen option needs one, a working patch. Code written while exploring is throwaway unless it is the final patch.

**The problem.** Upstream starts the same binary three times (`--role directory`, `--role pairing`, `--role gateway`), each in its own container, each listening on TCP and UDP 11095. A Home Assistant app is one container. The Guard is told where the gateway and pairing roles are by the directory role (`WYSE_GATEWAY_HOST`/`WYSE_GATEWAY_PORT`, `WYSE_PAIRING_HOST`/`WYSE_PAIRING_PORT`), and upstream's single-IP mode already advertises ports 11096 and 11097 for them. So only the *listening* side needs solving.

**Files:**
- Create: `docs/decisions/0001-three-roles-one-container.md`
- Create if option 1 or 2 is chosen: `app/secure_alarm_companion/patches/0001-listen-address.patch`
- Create: `app/tests/three-roles.sh`

**Interfaces:**
- Consumes: image `sac-dev:local` from Task 4.
- Produces: a decision plan 2 builds on: the chosen option, the exact environment variables or flags each role needs, the capabilities the container needs, and the host-to-container port mapping.

- [ ] **Step 1: Write the acceptance test**

`app/tests/three-roles.sh` (then `chmod +x`). It passes when one container runs all three roles and each is reachable on its own host port.

```bash
#!/usr/bin/env bash
# Acceptance test for spike S2: three roles, one container, three host ports.
# The container must be started by the spike's chosen method and named sac-s2,
# publishing host ports 11095 (directory), 11096 (gateway), 11097 (pairing).
set -euo pipefail
for role in directory pairing gateway; do
  docker logs sac-s2 2>&1 | grep -q "Owner v2 ${role} ready" \
    || { echo "FAIL: ${role} never logged ready"; exit 1; }
done
for port in 11095 11096 11097; do
  python3 - "$port" <<'PY' || { echo "FAIL: nothing accepting TCP on $1"; exit 1; }
import socket, sys
socket.create_connection(("127.0.0.1", int(sys.argv[1])), 3).close()
PY
done
docker exec sac-s2 ip -6 addr show dev service-tun0 | grep -q "inet6 fd" \
  || { echo "FAIL: service-tun0 has no ULA address"; exit 1; }
echo S2-OK
```

- [ ] **Step 2: Reproduce upstream's layout as a baseline**

Generate a throwaway PKI and start the three roles the way `.upstream/server/owner-service/deploy_owner_service_v2.py` does, as three containers from `sac-dev:local` with a made-up fabric ID (`0011223344556677`). Read `stage_files()` and `start_v2_containers()` in that file for the exact directory layout, environment variables and arguments, and `create_owner_pki_v2.py` for PKI generation (run it inside the image with `WEAVE_TOOL=/usr/local/bin/weave`). Confirm each logs `Owner v2 <role> ready` and the gateway logs `ip4=1 ip6=1 acceptServiceEps=1`. This establishes what "working" looks like before changing anything. Note the commands used in the decision record.

- [ ] **Step 3: Find where the listening socket is configured**

```bash
# The runtime image has no sources, so read them from a separate clone.
git clone https://github.com/openweave/openweave-core.git /tmp/ow && git -C /tmp/ow checkout e3c8ca3d416a2e1687d6f5b7cec0b7d0bf1e590e
grep -rn "WEAVE_PORT" /tmp/ow/src/lib/core/WeaveMessageLayer.cpp /tmp/ow/src/lib/core/WeaveConfig.h /tmp/ow/src/lib/core/WeaveFabricState.h | head -40
grep -rn "ListenIPv4Addr\|ListenIPv6Addr\|ENABLE_TARGETED_LISTEN" /tmp/ow/src/lib/core | head -40
grep -n "MessageLayer\|FabricState\.\|Init(" .upstream/server/owner-service/wyse_owner_service_v2.cpp | sed -n 1,80p
```

Record in the decision document: whether the listening port is a compile-time constant or a runtime field, whether `FabricState.ListenIPv4Addr` exists and is honoured at this commit, and where the owner service initialises the message layer.

- [ ] **Step 4: Try the options in order; stop at the first that passes Step 1**

1. **Listen-port patch.** Make the owner service honour `WYSE_LISTEN_PORT` (default 11095) for both TCP and UDP listeners. Run three processes in one container with ports 11095/11096/11097 and `-p 11095:11095 -p 11096:11096 -p 11097:11097` (TCP and UDP). Needs `--cap-add NET_ADMIN --device /dev/net/tun` for the gateway.
2. **Bind-address patch plus DNAT.** Make the owner service honour `WYSE_LISTEN_ADDR`. In the container create a dummy interface with three addresses (`10.213.0.1`–`.3`), bind one role to each on 11095, and add `iptables -t nat -A PREROUTING -p tcp --dport 11096 -j DNAT --to 10.213.0.2:11095` (and the UDP and 11097 equivalents). Needs `NET_ADMIN` only.
3. **Network namespaces.** No patch: `ip netns add` one namespace per role inside the container, veth pairs to the container namespace, DNAT as in option 2. Needs `--cap-add SYS_ADMIN` as well; record that this costs a security-rating point.

For each option attempted, record what was done and why it passed or failed.

- [ ] **Step 5: Check the gateway's tunnel still works in the chosen layout**

Upstream verifies five ULA addresses on `service-tun0` (see the end of `start_v2_containers()`: suffixes `:11`, `:12`, `:10`, `:3`, `:5` under the fabric's `fd…` prefix) and that none is `tentative`. Run the same check against `sac-s2`:

```bash
docker exec sac-s2 ip -6 addr show dev service-tun0
```

Expected: five `inet6 fd…/128` lines, none marked `tentative`. If addresses are tentative, the container needs the sysctls upstream sets (`net.ipv6.conf.all.disable_ipv6=0`, `accept_dad=0`); record whether they can be set from inside the container with `NET_ADMIN`, because a Home Assistant app cannot pass `--sysctl`.

- [ ] **Step 6: Run the acceptance test**

Run: `app/tests/three-roles.sh`
Expected: `S2-OK`.

- [ ] **Step 7: Try upstream's simulated enrollment against the layout**

`.upstream/server/owner-service/test_simulated_guard_enrollment.cpp` (with its `.mk`) is a simulated Guard. Read its header comment and makefile to see what it expects, and attempt to build it in the builder stage and run it against the single-container layout. This is best-effort evidence: if it runs, record the result; if it needs more than an hour to adapt, record why and move on. Real-hardware confirmation is spike S1 in plan 4.

- [ ] **Step 8: Write the decision record**

`docs/decisions/0001-three-roles-one-container.md` with these headings, each filled from the steps above:

```markdown
# 0001 — Three Weave roles in one container

Status: accepted (pending hardware confirmation in spike S1)
Date: <date>

## Decision
<the chosen option in one paragraph>

## Evidence
<findings from Step 3; result of each option tried in Step 4; output of Steps 5–7>

## What plan 2 must do
- Per-role environment and arguments: <exact values>
- Container capabilities and devices: <exact list>
- Port mapping: <host:container, TCP and UDP>
- IPv6 and sysctl handling: <finding from Step 5>

## Not verified
<what only a real Guard can confirm>
```

- [ ] **Step 9: Commit**

```bash
git add docs/decisions app/tests/three-roles.sh app/secure_alarm_companion/patches
git commit -m "spike: decide how three Weave roles share one container"
```

If a patch was produced, also add a `git apply` line for it to the Dockerfile after the `openweave-core.patch` step (for a patch to `wyse_owner_service_v2.cpp`, apply it in `/build/owner-service` before the build), rebuild, and rerun `app/tests/smoke.sh` and `app/tests/three-roles.sh` before committing.

---

## Done when

- `python -m pytest` passes locally with upstream fetched.
- `contract/fixtures/` is committed and the drift test passes twice in a row.
- `sac-dev:local` builds and `app/tests/smoke.sh` prints `SMOKE-OK` on the development machine; both CI `image` jobs pass once the branch is pushed.
- `docs/decisions/0001-three-roles-one-container.md` records a chosen option that passes `app/tests/three-roles.sh`.

Plans 2 (app packaging) and 3 (integration MVP) are written next, from this plan's results.
