# Plan 4a: Guard Enrolment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enrol the real Guard with the app on the Green from the app's ingress page, with every diagnostic needed to debug a failure from one attempt. This is the first slice of roadmap plan 4 (hardware baseline).

**Architecture:**
- The controller writes upstream's `/etc/nest-secure-resurrection.env` into `/data`, through a symlink baked into the image. Upstream's enrolment and Detect-pairing scripts read the Guard's identity from that file when they start.
- A new ingress-only endpoint starts an enrolment job. The job runs `sac_controller.enroll_child` in a child process, with the Entry Key on stdin. The child reuses `guard_enroll.py`'s helpers and calls `WeaveDeviceMgr` to send `RegisterServicePairAccount`. The page polls the job and shows the full result.

**Tech Stack:** Python 3.10 (stdlib only) in the image; pytest; upstream `guard_enroll.py` and openweave `WeaveDeviceMgr` (already in the image at `/opt/nest-guard-enrollment`).

**Spec:** `docs/superpowers/specs/2026-11-29-nest-secure-home-assistant-design.md` (§5.5 step 6 LAN enrolment, §8 secrets, Phase 0 spikes S1, S4, S6 and S7).

**Why this plan is split.**
- The Bluetooth setup on 2026-12-22 found two places where this Guard's firmware disagrees with upstream:
  - `AddNetworkV2` is unsupported;
  - an empty `IdentifyRequest` gets no reply.
- LAN enrolment, the fabric-secret fetch and WDM may differ too. So plan 4a ships enrolment alone, followed by a hardware checkpoint.
- Plan 4b is written after that checkpoint, from what it shows. It will cover:
  - the fabric-secret sync (S6);
  - the raw-state and debug-arm routes (S4, S7);
  - LAN API access and the Mac CLI;
  - Detect pairing checks;
  - recordings and fixture reconciliation.

## Global Constraints

- Entry Keys and Wi-Fi passwords are never persisted, logged, put in argv or env, or returned in an API response (spec §8). The Entry Key reaches the child only on stdin.
- New controller endpoints are ingress-only (`INGRESS_PEERS`): the Supervisor proxy has already checked that the user is an admin.
- Port 8420 stays unpublished on the LAN in this plan.
- Runtime code is stdlib-only Python 3.10. Tests run with `python -m pytest` from the repo root (CI uses Python 3.10, `pip install pytest` only).
- Upstream files under `.upstream/` are never edited; behaviour changes go in our wrapper code.
- Version: `0.2.0` in both `app/secure_alarm_companion/config.yaml` and `sac_controller/__init__.py`.
- An image reaches the Green only after merging to `main`: `publish.yml` publishes on pushes to `main`, and Home Assistant reads the repository's default branch. The checkpoint therefore starts with a PR that the user merges.

## File Structure

| File | Responsibility |
|---|---|
| `app/secure_alarm_companion/controller/sac_controller/paths.py` (modify) | `Layout.nsr_env_file`, `Layout.guard_file` |
| `.../sac_controller/nsr_env.py` (create) | Render and atomically write upstream's env file |
| `.../sac_controller/provisioning.py` (modify) | `save_guard_ip`, `load_guard_ip` (`sac/guard.json`) |
| `.../sac_controller/controller.py` (modify) | Keep the env file current on provision and on every refresh |
| `.../sac_controller/enroll_child.py` (create) | Child process: one enrolment attempt, JSON result |
| `.../sac_controller/enrolment.py` (create) | Job manager: validation, one job at a time, child runner, result parsing |
| `.../sac_controller/server.py` (modify) | `POST`/`GET /controller/v1/enrol`, shared body reader |
| `.../sac_controller/main.py` (modify) | Wire `Enrolment` into the server |
| `.../sac_controller/page.html` (modify) | Enrol form and job display |
| `app/secure_alarm_companion/Dockerfile` (modify) | Symlink `/etc/nest-secure-resurrection.env` into `/data` |
| `app/tests/smoke.sh` (modify) | Assert the symlink |
| `app/secure_alarm_companion/DOCS.md`, `config.yaml`, `sac_controller/__init__.py` (modify) | Docs, version 0.2.0 |
| `tests/app/test_nsr_env.py`, `test_enroll_child.py`, `test_enrolment.py` (create); `test_controller.py`, `test_server.py` (modify) | Tests |
| `tests/hw/__init__.py`, `tests/hw/test_ble_provision.py` (create) | Tests for the committed BLE wrapper |

---

### Task 1: Upstream env file kept current by the controller

**Files:**
- Modify: `app/secure_alarm_companion/controller/sac_controller/paths.py`
- Create: `app/secure_alarm_companion/controller/sac_controller/nsr_env.py`
- Modify: `app/secure_alarm_companion/controller/sac_controller/provisioning.py`
- Modify: `app/secure_alarm_companion/controller/sac_controller/controller.py`
- Modify: `app/secure_alarm_companion/Dockerfile`, `app/tests/smoke.sh`
- Test: `tests/app/test_nsr_env.py`, `tests/app/test_controller.py`

**Interfaces:**
- Produces:
  - `Layout.nsr_env_file -> Path` (`sac/nsr.env`) and `Layout.guard_file -> Path` (`sac/guard.json`);
  - `nsr_env.render(record: Provisioning, guard_ip: str | None = None) -> str`;
  - `nsr_env.write(layout: Layout, record: Provisioning, guard_ip: str | None = None) -> bool` (True if the file changed);
  - `provisioning.save_guard_ip(layout, ip: str) -> None`;
  - `provisioning.load_guard_ip(layout) -> str | None`.

- [ ] **Step 1: Write the failing tests**

Create `tests/app/test_nsr_env.py`:

```python
import os

from sac_controller import nsr_env, provisioning
from sac_controller.provisioning import Provisioning
from tests.app.conftest import load_upstream

REC = Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.20")


def test_render_has_upstream_keys():
    text = nsr_env.render(REC)
    assert text == ("NSR_GUARD_NODE_ID=18b43000004052c7\n"
                    "NSR_FABRIC_ID=0d4f87e913021285\n"
                    "NSR_DIRECTORY_IP=192.168.1.20\n"
                    "NSR_ACCOUNT_ID=my-home\n")
    assert nsr_env.render(REC, "192.168.1.159").endswith("NSR_GUARD_IP=192.168.1.159\n")


def test_write_is_idempotent(layout):
    assert nsr_env.write(layout, REC) is True
    assert nsr_env.write(layout, REC) is False
    assert nsr_env.write(layout, REC, "192.168.1.159") is True
    assert layout.nsr_env_file.read_text().endswith("NSR_GUARD_IP=192.168.1.159\n")
    assert oct(os.stat(layout.nsr_env_file).st_mode & 0o777) == "0o644"


def test_upstream_loader_reads_it(layout, monkeypatch):
    nsr_env.write(layout, REC, "192.168.1.159")
    ge = load_upstream("enrollment/guard_enroll.py", "guard_enroll_envtest")
    for key in ("NSR_GUARD_NODE_ID", "NSR_FABRIC_ID", "NSR_DIRECTORY_IP", "NSR_GUARD_IP", "NSR_ACCOUNT_ID"):
        monkeypatch.delenv(key, raising=False)
    ge._load_default_env(layout.nsr_env_file)
    assert os.environ["NSR_GUARD_NODE_ID"] == "18b43000004052c7"
    assert os.environ["NSR_FABRIC_ID"] == "0d4f87e913021285"
    assert os.environ["NSR_DIRECTORY_IP"] == "192.168.1.20"
    assert os.environ["NSR_GUARD_IP"] == "192.168.1.159"


def test_guard_ip_record(layout):
    assert provisioning.load_guard_ip(layout) is None
    provisioning.save_guard_ip(layout, "192.168.1.159")
    assert provisioning.load_guard_ip(layout) == "192.168.1.159"
    layout.guard_file.write_text("not json")
    assert provisioning.load_guard_ip(layout) is None
```

Append to `tests/app/test_controller.py`:

```python
def test_env_file_written_on_provision_and_refresh(layout, tmp_path):
    c, *_ = make(layout, tmp_path)
    c.provision("18B430000000A001", "11223344556677")
    assert "NSR_GUARD_NODE_ID=18b430000000a001\n" in layout.nsr_env_file.read_text()
    layout.nsr_env_file.unlink()  # an install provisioned before 0.2.0 has no file
    provisioning.save_guard_ip(layout, "192.168.1.159")
    c.refresh()
    assert "NSR_GUARD_IP=192.168.1.159\n" in layout.nsr_env_file.read_text()


def test_no_env_file_while_unprovisioned(layout, tmp_path):
    c, *_ = make(layout, tmp_path)
    c.refresh()
    assert not layout.nsr_env_file.exists()
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `python -m pytest tests/app/test_nsr_env.py tests/app/test_controller.py -q`
Expected: FAIL. `test_nsr_env.py` fails at import with `ImportError: cannot import name 'nsr_env'`, and the controller tests fail with `AttributeError: 'Layout' object has no attribute 'nsr_env_file'`.

- [ ] **Step 3: Implement**

In `paths.py`, add after `enrolled_file`:

```python
    @property
    def nsr_env_file(self) -> Path:
        # /etc/nest-secure-resurrection.env is a symlink to this file (Dockerfile).
        return self.sac_dir / "nsr.env"

    @property
    def guard_file(self) -> Path:
        return self.sac_dir / "guard.json"
```

Create `nsr_env.py`:

```python
"""Upstream's /etc/nest-secure-resurrection.env, kept in the /data volume.

guard_enroll.py and detect_enroll.py read the Guard's identity from this file
(_load_default_env) when they are imported. The image symlinks the /etc path to
Layout.nsr_env_file, so every upstream subprocess (our enrolment child, and the
Detect pairing that /api/v1/detects/pair starts) sees the provisioned IDs
without a restart. Nothing in it is secret.
"""
from __future__ import annotations

import os
from typing import Optional

from .paths import Layout
from .provisioning import Provisioning, fsync_dir

ACCOUNT_ID = "my-home"  # upstream's default NSR_ACCOUNT_ID


def render(record: Provisioning, guard_ip: Optional[str] = None) -> str:
    lines = [
        f"NSR_GUARD_NODE_ID={record.guard_node_id}",
        f"NSR_FABRIC_ID={record.fabric_id}",
        f"NSR_DIRECTORY_IP={record.advertise_host}",
        f"NSR_ACCOUNT_ID={ACCOUNT_ID}",
    ]
    if guard_ip:
        lines.append(f"NSR_GUARD_IP={guard_ip}")
    return "\n".join(lines) + "\n"


def write(layout: Layout, record: Provisioning, guard_ip: Optional[str] = None) -> bool:
    """Atomically write the file if its content differs. Returns True if it changed."""
    text = render(record, guard_ip)
    path = layout.nsr_env_file
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, 0o644)  # O_CREAT's mode is filtered by the umask
    os.replace(tmp, path)
    fsync_dir(path.parent)
    return True
```

In `provisioning.py`, add at the end (and add `import ipaddress` to the imports):

```python
def save_guard_ip(layout: Layout, ip: str) -> None:
    write_private_json(layout.guard_file, {"guard_ip": ip})


def load_guard_ip(layout: Layout) -> str | None:
    """The Guard's LAN address from the last enrolment attempt, or None."""
    try:
        raw = json.loads(layout.guard_file.read_text(encoding="utf-8"))
        return str(ipaddress.IPv4Address(raw["guard_ip"]))
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return None
```

In `controller.py`:
- Change the first import line to `from . import __version__, nsr_env, provisioning, staging`.
- In `provision()`, directly after `provisioning.save(self._layout, Provisioning(node, fabric, host))`, add:

```python
            self._write_env(Provisioning(node, fabric, host))
```

- In `refresh()`, inside the first `with self._lock:` block, directly after `staged = staging.is_staged(self._layout)`, add:

```python
            if record is not None:
                self._write_env(record)
```

- Add this method to `Controller` (after `snapshot`):

```python
    def _write_env(self, record: Provisioning) -> None:
        try:
            if nsr_env.write(self._layout, record, provisioning.load_guard_ip(self._layout)):
                log.info("wrote %s", self._layout.nsr_env_file)
        except OSError as err:
            log.error("cannot write %s: %s", self._layout.nsr_env_file, err)
```

In `app/secure_alarm_companion/Dockerfile`, directly after `RUN ln -s /data/nest-guard-controller /var/lib/nest-guard-controller`, add:

```dockerfile
# Upstream's enrolment scripts read the Guard's IDs from this file; the
# controller writes it into /data (sac_controller/nsr_env.py).
RUN ln -s /data/nest-guard-controller/sac/nsr.env /etc/nest-secure-resurrection.env
```

In `app/tests/smoke.sh`, directly after the `readlink /var/lib/nest-guard-controller` line, add:

```bash
  test "$(readlink /etc/nest-secure-resurrection.env)" = /data/nest-guard-controller/sac/nsr.env
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/app -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add app/secure_alarm_companion/controller/sac_controller/{paths,nsr_env,provisioning,controller}.py \
        app/secure_alarm_companion/Dockerfile app/tests/smoke.sh tests/app/test_nsr_env.py tests/app/test_controller.py
git commit -m "feat(app): keep upstream's NSR env file current in /data"
```

---

### Task 2: Enrolment child process

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/enroll_child.py`
- Test: `tests/app/test_enroll_child.py`

**Interfaces:**
- Consumes: `Layout.identity_dir` and `Layout.accounts_db` (existing). Also upstream `guard_enroll`:
  - `validate_setup_code(code) -> str`, `validate_service_config(path) -> bytes`;
  - `issue_token(db_path) -> bytes`, `wake_guard(addr)`, `query_db_binding(db_path) -> dict | None`;
  - the module globals `GUARD_NODE_ID` and `FABRIC_ID`.
- Produces:
  - `enroll_child.enrol(guard_ip: str, entry_key: str, *, layout: Layout, ge, device_manager: Callable[[], Any], clock=time.monotonic) -> dict`. Result keys:
    - `ok: bool`, `stage: str` (one of `validate|token|wake|connect|register|done`);
    - `error: str | None`, `elapsed_s: float | None`;
    - `db_row: dict | None`, optional `db_error: str`;
    - `guard_node_id: str`, `fabric_id: str`.
  - Command line: `python3 -m sac_controller.enroll_child --guard-ip IP`, with the Entry Key on stdin. The last stdout line is the JSON result.

- [ ] **Step 1: Write the failing tests**

Create `tests/app/test_enroll_child.py`:

```python
import json
import types

import pytest

from sac_controller import enroll_child


class FakeGE(types.SimpleNamespace):
    def __init__(self, **kw):
        super().__init__(GUARD_NODE_ID="18b43000004052c7", FABRIC_ID="0d4f87e913021285",
                         calls=[], bound=True, **kw)

    def validate_setup_code(self, code):
        code = code.strip().upper()
        if len(code) != 6:
            raise ValueError("Setup code must be 6 alphanumeric characters")
        return code

    def validate_service_config(self, path):
        self.calls.append(("sc", path.name))
        return b"\xd5config"

    def issue_token(self, db):
        self.calls.append(("token", db.name))
        return b"t" * 64

    def wake_guard(self, addr):
        self.calls.append(("wake", addr))

    def query_db_binding(self, db):
        return {"node": self.GUARD_NODE_ID, "bound_at": 1766400000 if self.bound else None}


class FakeDM:
    def __init__(self, fail_at=None):
        self.fail_at, self.calls = fail_at, []

    def ConnectDirectWithPairingCode(self, node, deviceAddr, pairingCode):  # noqa: N802,N803
        self.calls.append(("connect", node, deviceAddr, pairingCode))
        if self.fail_at == "connect":
            raise RuntimeError("Weave Error 4099: Timeout")

    def RegisterServicePairAccount(self, svc, account, sc, token, init):  # noqa: N802
        self.calls.append(("register", svc, account, sc, token, init))
        if self.fail_at == "register":
            raise RuntimeError("Device Error: [ Common(00000000):20 ] Timeout")

    def Close(self):  # noqa: N802
        self.calls.append(("close",))


def test_success_runs_upstream_sequence(layout):
    ge, dm = FakeGE(), FakeDM()
    ticks = iter([10.0, 13.5])
    r = enroll_child.enrol("192.168.1.159", "ab12cd", layout=layout, ge=ge,
                           device_manager=lambda: dm, clock=lambda: next(ticks))
    assert r["ok"] is True and r["stage"] == "done" and r["error"] is None
    assert r["elapsed_s"] == 3.5 and r["db_row"]["bound_at"] == 1766400000
    assert ge.calls == [("sc", "service-config.weave"), ("token", "accounts.sqlite"),
                        ("wake", "192.168.1.159")]
    assert dm.calls[0] == ("connect", 0x18B43000004052C7, "192.168.1.159", "AB12CD")
    assert dm.calls[1] == ("register", 0x18B4300100000001, "my-home", b"\xd5config", b"t" * 64, b"")
    assert dm.calls[-1] == ("close",)


@pytest.mark.parametrize("fail_at,stage", [("connect", "connect"), ("register", "register")])
def test_failure_reports_stage_and_error(layout, fail_at, stage):
    ge, dm = FakeGE(bound=False), FakeDM(fail_at)
    r = enroll_child.enrol("192.168.1.159", "AB12CD", layout=layout, ge=ge,
                           device_manager=lambda: dm, clock=lambda: 1.0)
    assert r["ok"] is False and r["stage"] == stage
    assert r["error"].startswith("RuntimeError: ")
    assert dm.calls[-1] == ("close",)
    assert "AB12CD" not in json.dumps(r)


def test_unbound_row_is_not_success(layout):
    r = enroll_child.enrol("192.168.1.159", "AB12CD", layout=layout, ge=FakeGE(bound=False),
                           device_manager=FakeDM, clock=lambda: 1.0)
    assert r["ok"] is False and r["stage"] == "done"


def test_missing_ids_fail_before_contacting_guard(layout):
    ge = FakeGE()
    ge.GUARD_NODE_ID = ""
    r = enroll_child.enrol("192.168.1.159", "AB12CD", layout=layout, ge=ge,
                           device_manager=FakeDM, clock=lambda: 1.0)
    assert r["ok"] is False and r["stage"] == "validate"
    assert "nest-secure-resurrection.env" in r["error"]
    assert ge.calls == []


def test_bad_code_fails_validation_without_echoing_it(layout):
    r = enroll_child.enrol("192.168.1.159", "SECRET-TOO-LONG", layout=layout, ge=FakeGE(),
                           device_manager=FakeDM, clock=lambda: 1.0)
    assert r["stage"] == "validate" and "SECRET" not in json.dumps(r)


def test_main_prints_json_on_last_line(monkeypatch, capsys, layout):
    monkeypatch.setattr(enroll_child, "_load_modules",
                        lambda: (FakeGE(), FakeDM))
    monkeypatch.setattr(enroll_child.Layout, "from_env", classmethod(lambda cls: layout))
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(readline=lambda: "AB12CD\n"))
    rc = enroll_child.main(["--guard-ip", "192.168.1.159"])
    out = capsys.readouterr().out.strip().splitlines()
    assert rc == 0 and json.loads(out[-1])["ok"] is True


def test_main_reports_import_failure(monkeypatch, capsys):
    def boom():
        raise ImportError("No module named 'openweave'")
    monkeypatch.setattr(enroll_child, "_load_modules", boom)
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(readline=lambda: "AB12CD\n"))
    rc = enroll_child.main(["--guard-ip", "192.168.1.159"])
    result = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 1 and result["stage"] == "import" and "openweave" in result["error"]
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `python -m pytest tests/app/test_enroll_child.py -q`
Expected: FAIL with `ImportError: cannot import name 'enroll_child'`.

- [ ] **Step 3: Implement**

Create `enroll_child.py`:

```python
"""One LAN enrolment attempt, run as a child process by the controller.

    python3 -m sac_controller.enroll_child --guard-ip 192.168.1.159   (Entry Key on stdin)

The Entry Key arrives only on stdin: argv and the environment are readable by
other processes. The last stdout line is a JSON result; nothing printed
contains the key.

guard_enroll reads NSR_GUARD_NODE_ID, NSR_FABRIC_ID and NSR_DIRECTORY_IP from
/etc/nest-secure-resurrection.env when it is imported (nsr_env.py writes that
file), so it is imported here, in a fresh process. The sequence mirrors
upstream guard_enroll.main() without its Docker checks, pcaps and docker logs.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .paths import Layout

SERVICE_ID = 0x18B4300100000001  # upstream guard_enroll.SERVICE_ID
ACCOUNT_ID = "my-home"
DEFAULT_ENROLLMENT_DIR = "/opt/nest-guard-enrollment"


def enrol(guard_ip: str, entry_key: str, *, layout: Layout, ge: Any,
          device_manager: Callable[[], Any], clock: Callable[[], float] = time.monotonic) -> dict:
    result: dict[str, Any] = {
        "ok": False, "stage": "validate", "error": None, "elapsed_s": None, "db_row": None,
        "guard_node_id": ge.GUARD_NODE_ID, "fabric_id": ge.FABRIC_ID,
    }
    try:
        if not ge.GUARD_NODE_ID or not ge.FABRIC_ID:
            raise RuntimeError("Guard IDs missing from /etc/nest-secure-resurrection.env; "
                               "the app is not provisioned")
        try:
            code = ge.validate_setup_code(entry_key)
        except ValueError:
            raise ValueError("The Entry Key must be 6 letters or digits") from None
        service_config = ge.validate_service_config(layout.identity_dir / "service-config.weave")
        result["stage"] = "token"
        token = ge.issue_token(layout.accounts_db)
        result["stage"] = "wake"
        ge.wake_guard(guard_ip)
        result["stage"] = "connect"
        dm = device_manager()
        try:
            dm.ConnectDirectWithPairingCode(int(ge.GUARD_NODE_ID, 16), deviceAddr=guard_ip,
                                            pairingCode=code)
            result["stage"] = "register"
            t0 = clock()
            try:
                dm.RegisterServicePairAccount(SERVICE_ID, ACCOUNT_ID, service_config, token, b"")
            finally:
                result["elapsed_s"] = round(clock() - t0, 3)
        finally:
            dm.Close()
        result["stage"] = "done"
    except Exception as exc:  # report every failure with its stage
        result["error"] = f"{type(exc).__name__}: {exc}"
    try:
        result["db_row"] = ge.query_db_binding(layout.accounts_db)
    except Exception as exc:
        result["db_error"] = f"{type(exc).__name__}: {exc}"
    row = result["db_row"]
    result["ok"] = result["error"] is None and bool(row) and row.get("bound_at") is not None
    return result


def _load_modules():
    enrollment_dir = os.environ.get("SAC_ENROLLMENT_DIR", DEFAULT_ENROLLMENT_DIR)
    if enrollment_dir not in sys.path:
        sys.path.insert(0, enrollment_dir)
    import guard_enroll  # type: ignore[import-not-found]
    from openweave import WeaveDeviceMgr  # type: ignore[import-not-found]

    return guard_enroll, WeaveDeviceMgr.WeaveDeviceManager


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--guard-ip", required=True)
    args = p.parse_args(argv)
    entry_key = sys.stdin.readline().strip()
    try:
        ge, device_manager = _load_modules()
    except Exception as exc:
        result = {"ok": False, "stage": "import", "error": f"{type(exc).__name__}: {exc}"}
    else:
        result = enrol(args.guard_ip, entry_key, layout=Layout.from_env(), ge=ge,
                       device_manager=device_manager)
    sys.stdout.flush()
    print(json.dumps(result), flush=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/app/test_enroll_child.py -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add app/secure_alarm_companion/controller/sac_controller/enroll_child.py tests/app/test_enroll_child.py
git commit -m "feat(app): LAN enrolment child process built on upstream's helpers"
```

---

### Task 3: Enrolment job manager

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/enrolment.py`
- Test: `tests/app/test_enrolment.py`

**Interfaces:**
- Consumes:
  - from Task 1: `provisioning.save_guard_ip`, `nsr_env.write`;
  - existing: `provisioning.load`, `CorruptRecord`, and from `controller.py` the classes `ProvisionError`, `InvalidRequest`, `NotReady`, `AlreadyProvisioned` and `ProvisionFailed`.
- Produces:
  - `enrolment.Enrolment(layout, *, run_child=subprocess_child, spawn=thread_spawn, clock=time.time)`, with:
    - `.start(guard_ip: str, entry_key: str) -> dict`, which raises `ProvisionError` subclasses;
    - `.status() -> dict`.
  - Status dict:
    - always `state`: `idle|running|succeeded|failed`;
    - once started, `guard_ip` and `started_at`;
    - when finished, `finished_at` and `result`. `result` is the child's JSON plus `exit_code` and `log_tail: list[str]` (at most 40 lines).
  - `enrolment.EnrolmentBusy` (409) and `enrolment.AlreadyEnrolled` (409).
  - `subprocess_child(guard_ip, entry_key) -> tuple[int, str]`.

- [ ] **Step 1: Write the failing tests**

Create `tests/app/test_enrolment.py`:

```python
import json
import subprocess

import pytest

from sac_controller import enrolment, provisioning
from sac_controller.controller import InvalidRequest, NotReady
from sac_controller.provisioning import Provisioning


def provisioned(layout):
    provisioning.save(layout, Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.20"))


class Child:
    def __init__(self, rc=0, out=None, exc=None):
        self.rc, self.exc, self.calls = rc, exc, []
        self.out = out if out is not None else "weave: connecting\n" + json.dumps(
            {"ok": True, "stage": "done", "error": None})

    def __call__(self, ip, key):
        self.calls.append((ip, key))
        if self.exc:
            raise self.exc
        return self.rc, self.out


def make(layout, child):
    return enrolment.Enrolment(layout, run_child=child, spawn=lambda fn, *a: fn(*a),
                               clock=iter(range(100, 200)).__next__)


def test_success(layout):
    provisioned(layout)
    child = Child()
    e = make(layout, child)
    assert e.status() == {"state": "idle"}
    e.start(" 192.168.1.159 ", "ab12cd")
    s = e.status()
    assert s["state"] == "succeeded" and s["guard_ip"] == "192.168.1.159"
    assert s["result"]["ok"] is True and s["result"]["exit_code"] == 0
    assert s["result"]["log_tail"] == ["weave: connecting"]
    assert child.calls == [("192.168.1.159", "AB12CD")]
    assert provisioning.load_guard_ip(layout) == "192.168.1.159"
    assert "NSR_GUARD_IP=192.168.1.159" in layout.nsr_env_file.read_text()
    assert "AB12CD" not in json.dumps(s)


def test_failure_keeps_child_result(layout):
    provisioned(layout)
    out = "boom\n" + json.dumps({"ok": False, "stage": "connect", "error": "RuntimeError: x"})
    e = make(layout, Child(rc=1, out=out))
    e.start("192.168.1.159", "AB12CD")
    s = e.status()
    assert s["state"] == "failed" and s["result"]["stage"] == "connect"
    assert s["result"]["exit_code"] == 1


def test_unparseable_output(layout):
    provisioned(layout)
    e = make(layout, Child(rc=-11, out="Segmentation fault\n"))
    e.start("192.168.1.159", "AB12CD")
    r = e.status()["result"]
    assert r["ok"] is False and r["stage"] == "child" and "-11" in r["error"]
    assert r["log_tail"] == ["Segmentation fault"]


def test_timeout(layout):
    provisioned(layout)
    e = make(layout, Child(exc=subprocess.TimeoutExpired("enroll_child", 150, output=b"waking\n")))
    e.start("192.168.1.159", "AB12CD")
    r = e.status()["result"]
    assert r["stage"] == "timeout" and r["log_tail"] == ["waking"]


@pytest.mark.parametrize("ip", ["", "guard.local", "127.0.0.1", "8.8.8.8", "192.168.1.300", "fe80::1"])
def test_rejects_bad_ip(layout, ip):
    provisioned(layout)
    with pytest.raises(InvalidRequest):
        make(layout, Child()).start(ip, "AB12CD")


@pytest.mark.parametrize("key", ["", "ABC", "AB12CD7", "AB-2CD"])
def test_rejects_bad_key(layout, key):
    provisioned(layout)
    with pytest.raises(InvalidRequest) as err:
        make(layout, Child()).start("192.168.1.159", key)
    assert key not in str(err.value) or key == ""


def test_requires_provisioning(layout):
    with pytest.raises(NotReady):
        make(layout, Child()).start("192.168.1.159", "AB12CD")


def test_refuses_when_enrolled(layout):
    provisioned(layout)
    provisioning.mark_enrolled(layout)
    with pytest.raises(enrolment.AlreadyEnrolled):
        make(layout, Child()).start("192.168.1.159", "AB12CD")


def test_one_job_at_a_time(layout):
    provisioned(layout)
    pending = []
    e = enrolment.Enrolment(layout, run_child=Child(), spawn=lambda fn, *a: pending.append((fn, a)),
                            clock=lambda: 1.0)
    e.start("192.168.1.159", "AB12CD")
    assert e.status()["state"] == "running"
    with pytest.raises(enrolment.EnrolmentBusy):
        e.start("192.168.1.159", "AB12CD")
    fn, a = pending.pop()
    fn(*a)
    assert e.status()["state"] == "succeeded"


def test_subprocess_child_passes_key_on_stdin(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, **kw)
        return subprocess.CompletedProcess(argv, 0, stdout="{}\n")

    monkeypatch.setattr(enrolment.subprocess, "run", fake_run)
    assert enrolment.subprocess_child("192.168.1.159", "AB12CD") == (0, "{}\n")
    assert "AB12CD" not in " ".join(seen["argv"])
    assert seen["input"] == "AB12CD\n"
    assert seen["argv"][-2:] == ["--guard-ip", "192.168.1.159"]
    assert seen["timeout"] == enrolment.CHILD_TIMEOUT_S
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `python -m pytest tests/app/test_enrolment.py -q`
Expected: FAIL with `ImportError: cannot import name 'enrolment'`.

- [ ] **Step 3: Implement**

Create `enrolment.py`:

```python
"""Enrolment jobs: validate, run enroll_child in a subprocess, keep the result.

A job takes up to ~2 minutes (wake_guard up to 25 s, RegisterServicePairAccount
up to 60 s), longer than a browser or the ingress proxy should hold one request,
so POST starts the job and the page polls its status. The Entry Key is passed
straight to the child's stdin and is not stored anywhere, including the status.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import subprocess
import sys
import threading
import time
from typing import Callable

from . import nsr_env, provisioning
from .controller import InvalidRequest, NotReady, ProvisionError, ProvisionFailed
from .paths import Layout
from .provisioning import CorruptRecord

log = logging.getLogger("sac.enrolment")
CHILD_TIMEOUT_S = 150.0
LOG_TAIL_LINES = 40


class EnrolmentBusy(ProvisionError):
    status = 409


class AlreadyEnrolled(ProvisionError):
    status = 409


def subprocess_child(guard_ip: str, entry_key: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "sac_controller.enroll_child", "--guard-ip", guard_ip],
        input=entry_key + "\n", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        timeout=CHILD_TIMEOUT_S, check=False)
    return proc.returncode, proc.stdout


def thread_spawn(fn: Callable, *args) -> None:
    threading.Thread(target=fn, args=args, name="enrolment", daemon=True).start()


def _guard_ip(value: str) -> str:
    try:
        ip = ipaddress.IPv4Address(value.strip())
    except ValueError:
        raise InvalidRequest("Enter the Guard's IPv4 address, for example 192.168.1.50") from None
    if not ip.is_private or ip.is_loopback or ip.is_unspecified or ip.is_link_local:
        raise InvalidRequest("The Guard's address must be a private LAN address")
    return str(ip)


def _entry_key(value: str) -> str:
    key = value.strip().upper()
    if len(key) != 6 or not key.isalnum() or not key.isascii():
        raise InvalidRequest("The Entry Key is the 6 letters and digits on the back of the Guard")
    return key


def _parse(rc: int, output: str) -> dict:
    lines = output.splitlines()
    result: dict = {}
    for line in reversed(lines):
        if line.startswith("{"):
            try:
                result = json.loads(line)
            except ValueError:
                result = {}
            lines.remove(line)
            break
    if not isinstance(result, dict) or "ok" not in result:
        result = {"ok": False, "stage": "child",
                  "error": f"The enrolment process exited with code {rc} without a result"}
    result["exit_code"] = rc
    result["log_tail"] = lines[-LOG_TAIL_LINES:]
    return result


class Enrolment:
    def __init__(self, layout: Layout, *, run_child: Callable[[str, str], tuple[int, str]] = subprocess_child,
                 spawn: Callable = thread_spawn, clock: Callable[[], float] = time.time):
        self._layout = layout
        self._run_child = run_child
        self._spawn = spawn
        self._clock = clock
        self._lock = threading.Lock()
        self._job: dict = {"state": "idle"}

    def status(self) -> dict:
        with self._lock:
            return dict(self._job)

    def start(self, guard_ip: str, entry_key: str) -> dict:
        ip, key = _guard_ip(guard_ip), _entry_key(entry_key)
        try:
            record = provisioning.load(self._layout)
        except CorruptRecord as err:
            raise ProvisionFailed(f"The provisioning record is unreadable ({err})") from None
        if record is None:
            raise NotReady("Enter the Guard's IDs first")
        if self._layout.enrolled_file.exists():
            raise AlreadyEnrolled("The Guard is already enrolled with this app")
        with self._lock:
            if self._job["state"] == "running":
                raise EnrolmentBusy("An enrolment attempt is already running")
            self._job = {"state": "running", "guard_ip": ip, "started_at": self._clock()}
        try:
            provisioning.save_guard_ip(self._layout, ip)
            nsr_env.write(self._layout, record, ip)
        except OSError as err:
            with self._lock:
                self._job = {"state": "idle"}
            raise ProvisionFailed(f"Cannot save the Guard's address: {err}") from None
        log.info("enrolment started for guard at %s", ip)
        self._spawn(self._run, ip, key)
        return self.status()

    def _run(self, ip: str, key: str) -> None:
        try:
            rc, out = self._run_child(ip, key)
            result = _parse(rc, out)
        except subprocess.TimeoutExpired as err:
            out = err.output.decode(errors="replace") if isinstance(err.output, bytes) else (err.output or "")
            result = {"ok": False, "stage": "timeout",
                      "error": f"No result after {CHILD_TIMEOUT_S:.0f} seconds",
                      "log_tail": out.splitlines()[-LOG_TAIL_LINES:]}
        except Exception as err:  # never leave the job "running"
            result = {"ok": False, "stage": "child", "error": f"{type(err).__name__}: {err}",
                      "log_tail": []}
        state = "succeeded" if result.get("ok") else "failed"
        log.info("enrolment %s at stage %s: %s", state, result.get("stage"), result.get("error"))
        with self._lock:
            self._job = {**self._job, "state": state, "finished_at": self._clock(), "result": result}
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/app/test_enrolment.py -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add app/secure_alarm_companion/controller/sac_controller/enrolment.py tests/app/test_enrolment.py
git commit -m "feat(app): enrolment jobs that run the child and keep its diagnostics"
```

---

### Task 4: Enrol endpoints, page and wiring

**Files:**
- Modify: `app/secure_alarm_companion/controller/sac_controller/server.py`
- Modify: `app/secure_alarm_companion/controller/sac_controller/main.py`
- Modify: `app/secure_alarm_companion/controller/sac_controller/page.html`
- Test: `tests/app/test_server.py`

**Interfaces:**
- Consumes (Task 3): `Enrolment.start(guard_ip, entry_key) -> dict`, `Enrolment.status() -> dict`, and the `ProvisionError` subclasses with `.status`.
- Produces:
  - `make_server(controller, *, host, port, token_reader, ingress_peers=INGRESS_PEERS, enrolment=None)`;
  - `GET /controller/v1/enrol` (ingress only) returns 200 with the status;
  - `POST /controller/v1/enrol` (ingress only, JSON `{guard_ip, entry_key}`) returns 202 with the status, or the error's status with `{"error": ...}`.

- [ ] **Step 1: Write the failing tests**

In `tests/app/test_server.py`:
- Add `from sac_controller import enrolment as enrolment_mod` to the imports.
- Change the `serve` fixture so `start` accepts `enrol=None` and passes `enrolment=enrol` to `make_server`. The new `start` signature and `make_server` call are:

```python
    def start(ingress: bool, host="192.168.1.20", stage_fn=None, detected=None, enrol=None):
        ...
        srv = make_server(c, host="127.0.0.1", port=0, token_reader=lambda: TOKEN,
                          ingress_peers=frozenset({"127.0.0.1"}) if ingress else frozenset(),
                          enrolment=enrol)
```

Then append:

```python
class FakeEnrolment:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    def start(self, guard_ip, entry_key):
        self.calls.append((guard_ip, entry_key))
        if self.error:
            raise self.error
        return {"state": "running", "guard_ip": guard_ip, "started_at": 1.0}

    def status(self):
        return {"state": "idle"}


def test_enrol_post_starts_job(serve):
    fake = FakeEnrolment()
    base = serve(ingress=True, enrol=fake)
    status, _, body = call(base + "/controller/v1/enrol", "POST",
                           {"guard_ip": "192.168.1.159", "entry_key": "AB12CD"})
    assert status == 202 and json.loads(body)["state"] == "running"
    assert fake.calls == [("192.168.1.159", "AB12CD")]
    assert "AB12CD" not in body


def test_enrol_get_status(serve):
    status, _, body = call(serve(ingress=True, enrol=FakeEnrolment()) + "/controller/v1/enrol")
    assert status == 200 and json.loads(body) == {"state": "idle"}


def test_enrol_is_ingress_only(serve):
    base = serve(ingress=False, enrol=FakeEnrolment())
    assert call(base + "/controller/v1/enrol", "POST", {"guard_ip": "x", "entry_key": "y"},
                token=TOKEN)[0] == 403
    assert call(base + "/controller/v1/enrol", token=TOKEN)[0] == 403


def test_enrol_error_status_passes_through(serve):
    base = serve(ingress=True, enrol=FakeEnrolment(enrolment_mod.EnrolmentBusy("busy")))
    status, _, body = call(base + "/controller/v1/enrol", "POST",
                           {"guard_ip": "192.168.1.159", "entry_key": "AB12CD"})
    assert status == 409 and json.loads(body) == {"error": "busy"}


@pytest.mark.parametrize("payload", [[], {"guard_ip": "192.168.1.159"}, {"guard_ip": 1, "entry_key": "AB12CD"}])
def test_enrol_rejects_bad_body(serve, payload):
    fake = FakeEnrolment()
    status, _, _ = call(serve(ingress=True, enrol=fake) + "/controller/v1/enrol", "POST", payload)
    assert status == 400 and fake.calls == []


def test_enrol_absent_without_enrolment(serve):
    assert call(serve(ingress=True) + "/controller/v1/enrol")[0] == 404


def test_page_has_enrol_form(serve):
    _, _, body = call(serve(ingress=True) + "/")
    assert 'id="enrol"' in body and 'type="password"' in body and 'autocomplete="off"' in body
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `python -m pytest tests/app/test_server.py -q`
Expected: FAIL with `TypeError: make_server() got an unexpected keyword argument 'enrolment'`.

- [ ] **Step 3: Implement**

In `server.py`:
- Change the signature to:

```python
def make_server(controller: Controller, *, host: str, port: int, token_reader: Callable[[], str],
                ingress_peers: frozenset = INGRESS_PEERS, enrolment=None) -> ControllerHTTPServer:
```

- In `do_GET`, before the final 404 line, add:

```python
            if path == "/controller/v1/enrol" and enrolment is not None:
                if not self._ingress():
                    return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                return self._json(HTTPStatus.OK, enrolment.status())
```

- Replace the whole `do_POST` method with:

```python
        _INVALID = object()

        def _read_json(self):
            """The request body as JSON, or _INVALID after an error response was sent."""
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Expected application/json"})
                return self._INVALID
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            if length < 0:
                self.close_connection = True
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                return self._INVALID
            if length > MAX_BODY:
                self.close_connection = True
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Body too large"})
                return self._INVALID
            try:
                return json.loads(self.rfile.read(length) or b"null")
            except OSError:  # the client stalled past the socket timeout
                self.close_connection = True
                self._json(HTTPStatus.REQUEST_TIMEOUT, {"error": "Request timed out"})
            except ValueError:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Body is not valid JSON"})
            return self._INVALID

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            routes = {"/controller/v1/provision": self._provision}
            if enrolment is not None:
                routes["/controller/v1/enrol"] = self._enrol
            route = routes.get(path)
            if route is None:
                return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            if not self._ingress():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
            body = self._read_json()
            if body is self._INVALID:
                return None
            # Nothing the controller raises may be reported as a malformed body.
            try:
                if not isinstance(body, dict):
                    raise InvalidRequest("Body must be a JSON object")
                return route(body)
            except ProvisionError as err:
                return self._json(err.status, {"error": str(err)})

        def _provision(self, body: dict) -> None:
            node, fabric = body.get("guard_node_id"), body.get("fabric_id")
            if not isinstance(node, str) or not isinstance(fabric, str):
                raise InvalidRequest("guard_node_id and fabric_id are required strings")
            host = body.get("advertise_host")
            if host is not None and not isinstance(host, str):
                raise InvalidRequest("advertise_host must be a string")
            self._json(HTTPStatus.OK, controller.provision(node, fabric, advertise_host=host))

        def _enrol(self, body: dict) -> None:
            ip, key = body.get("guard_ip"), body.get("entry_key")
            if not isinstance(ip, str) or not isinstance(key, str):
                raise InvalidRequest("guard_ip and entry_key are required strings")
            self._json(HTTPStatus.ACCEPTED, enrolment.start(ip, key))
```

In `main.py`:
- Add `from .enrolment import Enrolment` to the imports.
- Change the `make_server` call to:

```python
    server = make_server(controller, host="0.0.0.0", port=INGRESS_PORT, token_reader=token,
                         enrolment=Enrolment(layout))
```

In `page.html`:
- Add this CSS line inside `<style>`:

```css
  pre { background: #f3f4f6; padding: 8px; overflow-x: auto; font-size: 12px; }
```

- Add this form after the closing `</form>` of `#provision`:

```html
<form id="enrol" hidden>
  <strong>Enrol the Guard</strong>
  <span class="note">The Guard must be on your Wi-Fi (set up over Bluetooth). Its address is in your router's device list; reserve it there.</span>
  <input name="guard_ip" placeholder="Guard IP address, e.g. 192.168.1.50" required autocomplete="off">
  <input name="entry_key" type="password" placeholder="Entry Key (6 characters, back of the Guard)" required autocomplete="off" maxlength="6">
  <span class="note">The Entry Key is sent to the Guard once and never stored.</span>
  <button type="submit">Enrol</button>
  <span id="enrolresult" class="note"></span>
  <details id="enroldetails" hidden><summary>Details</summary><pre id="enrollog"></pre></details>
</form>
```

- In `render(s)`, add as the last line:

```javascript
  $("enrol").hidden = s.state !== "PROVISIONED";
```

- Add before `load(); setInterval(load, 5000);`:

```javascript
function renderEnrol(j) {
  const btn = $("enrol").querySelector("button");
  btn.disabled = j.state === "running";
  const text = { idle: "", running: "Enrolling… this can take two minutes.",
                 succeeded: "Enrolled. The Guard should connect within a minute.",
                 failed: "Enrolment failed" + (j.result && j.result.stage ? ` at step "${j.result.stage}"` : "")
                         + (j.result && j.result.error ? `: ${j.result.error}` : ".") }[j.state] || "";
  $("enrolresult").textContent = text;
  $("enroldetails").hidden = !j.result;
  if (j.result) $("enrollog").textContent = JSON.stringify(j.result, null, 2);
  if (j.state === "running") setTimeout(pollEnrol, 2000);
}
async function pollEnrol() {
  const r = await fetch("controller/v1/enrol", { cache: "no-store" });
  if (r.ok) renderEnrol(await r.json());
}
$("enrol").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const r = await fetch("controller/v1/enrol", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ guard_ip: f.get("guard_ip"), entry_key: f.get("entry_key") }),
  });
  e.target.elements.entry_key.value = "";
  const body = await r.json();
  if (r.ok) renderEnrol(body); else $("enrolresult").textContent = body.error;
});
pollEnrol();
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/app -q`
Expected: all PASS, including the existing provision tests.

- [ ] **Step 5: Commit**

```bash
git add app/secure_alarm_companion/controller/sac_controller/{server,main}.py \
        app/secure_alarm_companion/controller/sac_controller/page.html tests/app/test_server.py
git commit -m "feat(app): enrol the Guard from the app's page"
```

---

### Task 5: BLE wrapper tests, docs and version 0.2.0

**Files:**
- Create: `tests/hw/__init__.py` (empty), `tests/hw/test_ble_provision.py`
- Modify: `app/secure_alarm_companion/DOCS.md`, `app/secure_alarm_companion/config.yaml`, `app/secure_alarm_companion/controller/sac_controller/__init__.py`, `tests/app/test_controller.py`

**Interfaces:**
- Consumes: `scripts/hw/ble_provision.py` (committed in `00b2fc3..hardware-baseline`). It provides:
  - `FixedFramer`, `_describe(pkt) -> str`;
  - `IDENTIFY_ANY: bytes`, `_execute_request_fixed(transport, session, req)`;
  - `_prompt_wifi_up_front()`, and the module attribute `_execute_request`.

- [ ] **Step 1: Write the tests**

Create `tests/hw/test_ble_provision.py`:

```python
import asyncio
import builtins
import getpass
import importlib.util
import sys

import pytest

from tests.app.conftest import ROOT, UPSTREAM_SERVER

if not (UPSTREAM_SERVER / "enrollment/guard_ble_provision.py").is_file():
    pytest.skip("upstream not fetched", allow_module_level=True)

spec = importlib.util.spec_from_file_location("ble_provision", ROOT / "scripts/hw/ble_provision.py")
bp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bp)
g = bp.g


def test_handshake_is_acked_and_fragment_size_honoured():
    f = bp.FixedFramer()
    assert f.handle_rx_packet(bytes([0x6E, 0x6C, 0x03, 0x64, 0x00, 0x06]))[0] == "ready"
    assert f.max_frag == 100 and f.has_unacked_rx and f.rx_last_seq == 0
    first, *_ = f.encode_weave_frame(bytes(250))
    assert first[1][:3] == bytes([0x09, 0x00, 0x00])  # begin+ack, ack=0, seq=0
    assert all(len(p) <= 100 for _, p in f.encode_weave_frame(bytes(250)))


def test_larger_guard_fragment_size_keeps_upstream_cap():
    f = bp.FixedFramer()
    f.handle_rx_packet(bytes([0x6E, 0x6C, 0x03, 0x80, 0x00, 0x03]))  # Guard's real reply: 128
    assert f.max_frag == 120


def test_standalone_ack_from_guard_needs_an_ack():
    f = bp.FixedFramer()
    f.handle_rx_packet(bytes([0x6E, 0x6C, 0x03, 0x80, 0x00, 0x03]))
    f.has_unacked_rx = False
    assert f.handle_rx_packet(bytes([0x08, 0x01, 0x01]))[0] == "ack"
    assert f.has_unacked_rx and f.rx_last_seq == 1


def test_describe_never_shows_payload():
    text = bp._describe(bytes([0x05, 0x07, 0x02, 0x00]) + b"SECRET")
    assert "SECRET" not in text and "534543524554" not in text
    assert text == "flags=0x05 seq=7 len=10"


def test_identify_any_body():
    assert bp.IDENTIFY_ANY == bytes.fromhex("ffffffffffffffff00000000ffffffff")


def test_add_network_falls_back(monkeypatch):
    calls = []

    async def fake(transport, session, req):
        calls.append(req.message_type)
        if req.message_type == 14:
            raise g.StatusReportError(0, 0x11)
        return {"body": b"\x01\x00\x00\x00"}

    monkeypatch.setattr(bp, "_execute_request", fake)
    asyncio.run(bp._execute_request_fixed(None, None, g.Request("AddNetworkV2", 3, 14, b"x")))
    assert calls == [14, 3]


def test_other_status_errors_propagate(monkeypatch):
    async def fake(transport, session, req):
        raise g.StatusReportError(0, 0x14)

    monkeypatch.setattr(bp, "_execute_request", fake)
    with pytest.raises(g.StatusReportError):
        asyncio.run(bp._execute_request_fixed(None, None, g.Request("AddNetworkV2", 3, 14, b"x")))


def test_wifi_prompted_before_connecting(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["ble_provision.py", "--address", "A", "--node-id", "1"])
    monkeypatch.setattr(builtins, "input", lambda prompt: "Home")
    monkeypatch.setattr(getpass, "getpass",
                        lambda prompt="": "wifi-pass" if "Wi-Fi" in prompt else "ENTRY1")
    monkeypatch.setattr(g, "getpass", getpass)
    bp._prompt_wifi_up_front()
    assert sys.argv[-2:] == ["--ssid", "Home"]
    assert g.getpass.getpass("Home Wi-Fi password: ") == "wifi-pass"
    assert g.getpass.getpass("Enter Nest Guard 6-character Entry Key: ") == "ENTRY1"


def test_status_run_skips_wifi_prompts(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["ble_provision.py", "--status"])
    monkeypatch.setattr(builtins, "input", lambda prompt: pytest.fail("prompted"))
    bp._prompt_wifi_up_front()
```

- [ ] **Step 2: Run them**

Run: `python -m pytest tests/hw -q`
Expected: all PASS. The wrapper already exists, so these are characterisation tests. If one fails, fix the test only when it misreads the wrapper; otherwise report the failure.

- [ ] **Step 3: Docs and version**

In `config.yaml`, set `version: "0.2.0"`. In `sac_controller/__init__.py`, set `__version__ = "0.2.0"`. In `tests/app/test_controller.py`, change `assert snap["version"] == "0.1.1"` to `assert snap["version"] == "0.2.0"`.

In `DOCS.md`, replace the whole `## Manual provisioning` section (heading and paragraph) with:

```markdown
## Setting up the Guard

1. **Wi-Fi and IDs, over Bluetooth, from a Mac or Linux computer near the Guard.** From a clone of this repository (with `scripts/fetch-upstream.sh` run once):

   ```
   python3 -m venv ~/sac-ble && ~/sac-ble/bin/pip install bleak
   ~/sac-ble/bin/python scripts/hw/ble_provision.py
   ```

   It asks for your Wi-Fi name and password and the Guard's Entry Key before it connects, and prints `NSR_GUARD_NODE_ID` and `NSR_FABRIC_ID` at the end. If the scan does not find the Guard, add `--scan-seconds 30`. A Guard that says "there was a problem setting up Wi-Fi" at the end may still have joined: check your router's device list.
2. **IDs.** Enter both IDs on the app's page and press *Provision*. The app saves them once.
3. **Enrol.** When the page shows `PROVISIONED`, enter the Guard's IP address (from your router; reserve it there) and the Entry Key, and press *Enrol*. It can take two minutes. If it fails, open *Details* and include them in a bug report; they never contain the Entry Key.

Automatic discovery of the Guard's address, so that no router reservation is needed, is planned.
```

- [ ] **Step 4: Run the whole suite**

Run: `python -m pytest -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add tests/hw app/secure_alarm_companion/DOCS.md app/secure_alarm_companion/config.yaml \
        app/secure_alarm_companion/controller/sac_controller/__init__.py tests/app/test_controller.py
git commit -m "test(hw): cover the BLE wrapper; docs and version 0.2.0 for enrolment"
```

---

### Task 6: Image check on the Mac Mini

**Files:** none changed unless the check fails.

- [ ] **Step 1: Build and smoke-test the image for arm64 on the Mac Mini**

```bash
rsync -a --delete --exclude .git --exclude .superpowers ./ timmead@192.168.1.225:~/sac-build/
ssh timmead@192.168.1.225 'cd ~/sac-build && docker build -f app/secure_alarm_companion/Dockerfile \
  --build-arg BUILD_VERSION=0.2.0 --build-arg BUILD_ARCH=aarch64 -t sac-dev:0.2.0 . \
  && app/tests/smoke.sh sac-dev:0.2.0 && app/tests/container.sh sac-dev:0.2.0'
```

Expected: `SMOKE-OK` and the container test's success line.

- [ ] **Step 2: Check the child imports inside the image**

```bash
ssh timmead@192.168.1.225 'docker run --rm --entrypoint /bin/bash sac-dev:0.2.0 -euc "
  cd / && echo | PYTHONPATH=/opt/sac/controller python3 -m sac_controller.enroll_child --guard-ip 192.168.1.159 | tail -1"'
```

Expected: one JSON line with `"stage": "validate"` and an error naming `/etc/nest-secure-resurrection.env`. That shows `guard_enroll` and `WeaveDeviceMgr` imported and the env file is missing, as it should be in a bare container. `"stage": "import"` is a failure: fix the import path before going on.

- [ ] **Step 3: Commit any fixes** with a message describing what the image check found.

---

## Hardware checkpoint 1: enrol the real Guard

The user runs these with Claude. Nothing secret passes through the conversation.

- [ ] **0. Before the PR, confirm:**
  - The Green has a DHCP reservation. Its address is in the signed service config, so a change means enrolling again.
  - The Guard has a DHCP reservation for 192.168.1.159.
  - A `--status` run of `scripts/hw/ble_provision.py` shows fabric `0d4f87e913021285` and two saved networks, one with `network_type: 1`. This confirms the Wi-Fi setup was not rolled back after the Guard's "problem setting up Wi-Fi" announcement.
- [ ] **1. Ship 0.2.0.**
  - Open the PR from `hardware-baseline`. The user merges it.
  - `publish.yml` publishes 0.2.0.
  - The user updates the app on the Green. Before updating, check that the app's page still shows `PROVISIONED`.
- [ ] **2. Enrol.** On the app's page, enter `192.168.1.159` and the Entry Key, press *Enrol* and wait.
  - **Success:** the page shows "Enrolled", then `Guard connected: yes` and state `ENROLLED` within about a minute.
  - **Failure:** the user pastes the *Details* JSON and the app log (Settings → Apps → Secure Alarm Companion → Log). Diagnose from the stage and error, fix in a follow-up 0.2.x, and repeat from step 1.
- [ ] **3. Record the first status.** Check that the integration's entities appear and show the Guard as disarmed.
- [ ] **4. Write plan 4b** from what checkpoint 1 showed. It covers:
  - S6 fabric-secret sync;
  - S7 and S4 debug routes and recordings;
  - LAN API and Mac CLI;
  - Detect pairing through the env file;
  - the Detect-drop check from the plan 3 results;
  - fixture reconciliation;
  - the results doc.

## Self-review

- **Spec coverage:** §5.5 step 6 (LAN enrolment from the ingress page) is covered by Tasks 2–4. §8 (Entry Key never stored, logged or echoed) is covered by the Task 2 and 3 tests that assert the key is absent, and by stdin-only transport. Spikes S1, S4, S6 and S7 are deliberately deferred to plan 4b, after checkpoint 1.
- **Types:**
  - `Enrolment.start` and `.status` match between Tasks 3 and 4.
  - `save_guard_ip`, `load_guard_ip` and `nsr_env.write` match between Tasks 1 and 3.
  - `enroll_child`'s CLI (`--guard-ip`, key on stdin) matches `subprocess_child`.
- **Detect pairing:** the env file from Task 1 also gives upstream's unchanged `/api/v1/detects/pair` subprocess its IDs. Plan 4b verifies that on hardware.
