# Plan 4b: Finish Setup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Take the enrolled Guard out of setup mode and give it a working owner keypad code, from a *Finish setup* panel on the app's page.

**Architecture.** The controller runs a three-step job. It calls upstream's Guard API (127.0.0.1:8420, bearer token) for the steps that write settings, so upstream's settings lock serialises every write.

1. **Settings.** `PUT /api/v1/settings` with Home Assistant's time zone writes the first `guard-settings.json`, with app keys and `app_configuration_complete`. The gateway pushes these to the Guard, which then leaves setup mode.
2. **Fabric secret.** A new bearer route in the Guard API process, `POST /sac/v1/fabric-secret/sync`, runs a child that fetches the secret from the Guard over CASE with the access token. The route merges it into the settings under `ctx._settings_lock`. It never returns the secret and never uses upstream's settings-erasing CLI.
3. **Owner.** `POST /api/v1/users` with the owner's name and Master Passcode. The passcode is never logged or returned.

**Tech Stack:** Python 3.10 stdlib (controller, Guard API extension); upstream `wyse_guard_api` and `guard_alarm`; openweave `WeaveDeviceMgr` in a child process; pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-nest-secure-home-assistant-design.md`, sections §5.5 (wizard steps after enrolment), §8 (secrets) and S6 (pincode push needs the fabric secret).

**Background.** These facts come from the real Guard on 2026-12-23, and from reading upstream's code.
- After enrolment the Guard says "Use your Nest app to begin setup". No `guard-settings.json` exists, so the gateway (`LoadGuardSettings`) has never pushed settings. That includes trait `0x1401`, which carries `app_configuration_complete` and `device_ready`, and the time zone.
- The gateway pushes `UserPincodesSettingsTrait` only when the settings file holds `fabric_secret_hex` (36 bytes) and the four app keys (`wyse_owner_service_v2.cpp` near line 1856). Upstream's API creates the app keys on its first save, but never fetches the fabric secret.
- Upstream's `guard_alarm sync-fabric-secret` CLI rewrites the settings file without its users, Detects or options, so it is never used.
- `PUT /api/v1/settings` writes `detects: []` when the file has none. From then on upstream stops listing the Guard as its own Detect.
- The runtime image has no `tzdata`. Upstream's `resolve_utc_offset_minutes` therefore falls back to a fixed offset, with no daylight-saving changes.

**Prerequisite:** PR #9 (the 0.2.3 page-script fix) is merged. Rebase this branch onto `main` before Task 1.

## Global Constraints

- Entry Keys and Master Passcodes are never logged, put in argv or env, or returned in an API response. The passcode is stored only by upstream, in `guard-settings.json`, as upstream requires (spec §8: backups hold the passcodes).
- The fabric secret never leaves the Guard API process except in the child's stdout to its parent. It is never logged or returned.
- New controller endpoints are ingress-only. The new Guard API route requires the API bearer token, like every upstream route.
- Port 8420 stays unpublished on the LAN.
- Runtime code is stdlib-only Python 3.10. Tests run with `python -m pytest` from the repo root, and the page's inline script must pass `tests/app/test_page_script.py`.
- Upstream files under `.upstream/` are never edited.
- Version `0.3.0` in `config.yaml` and `sac_controller/__init__.py`.
- The page avoids Safari's login heuristics: no `<form>` around the setup inputs, no `type="password"`, no `text-security`. The passcode is shown as typed and cleared on submit.
- Images reach the Green only by merging to `main`. Copy the repo to the Mac Mini with `--exclude .git --exclude .superpowers --exclude '.venv*'`. The Mac Mini builds amd64; CI builds arm64.

## File Structure

| File | Responsibility |
|---|---|
| `sac_controller/fabric_secret_child.py` (create) | Child process: fetch the fabric secret over CASE, print JSON |
| `sac_controller/api_launcher.py` (modify) | `POST /sac/v1/fabric-secret/sync` in the Guard API process |
| `sac_controller/guard_api.py` (create) | Minimal client for the local Guard API, plus the Supervisor time-zone lookup |
| `sac_controller/finish_setup.py` (create) | Finish-setup job and the read-only setup checklist |
| `sac_controller/server.py`, `main.py`, `page.html` (modify) | `GET`/`POST /controller/v1/setup`, wiring, *Finish setup* panel |
| `app/secure_alarm_companion/Dockerfile`, `app/tests/smoke.sh` (modify) | `tzdata` in the runtime image |
| `DOCS.md`, `config.yaml`, `__init__.py`, `tests/app/test_controller.py` (modify) | Docs, version 0.3.0 |
| `tests/app/test_fabric_secret.py`, `test_guard_api.py`, `test_finish_setup.py` (create); `test_server.py` (modify) | Tests |

Paths starting `sac_controller/` are under `app/secure_alarm_companion/controller/`.

---

### Task 1: Fabric-secret sync in the Guard API process

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/fabric_secret_child.py`
- Modify: `app/secure_alarm_companion/controller/sac_controller/api_launcher.py`
- Test: `tests/app/test_fabric_secret.py`

**Interfaces:**
- Consumes:
  - `provisioning.load(layout) -> Provisioning | None` and `provisioning.load_guard_ip(layout) -> str | None` (existing);
  - `Layout.identity_dir` and `Layout.settings_file`;
  - from upstream, `guard_alarm.fetch_fabric_secret_hex(node_id: int, device_addr: str, access_token_path: Path) -> str` (72 hex chars);
  - upstream `api._atomic_write_json(path, payload, mode)` and `api.load_settings_raw(path) -> dict`.
- Produces:
  - `fabric_secret_child.fetch(guard_ip: str, node_id: str, *, access_token: Path, ga) -> dict`, returning `{"ok": True, "fabric_secret_hex": str}` or `{"ok": False, "error": str}`;
  - CLI `python3 -m sac_controller.fabric_secret_child --guard-ip IP --node-id HEX`, whose last stdout line is that JSON;
  - `build_server(layout, *, host, port, upstream_dir, enrollment_dir, fabric_secret_runner=subprocess_fabric_secret)`, where the runner is `Callable[[str, str], tuple[int, str]]`;
  - `POST /sac/v1/fabric-secret/sync` (bearer), which returns one of:
    - 200 `{"ok": true, "fabric_secret_configured": true}`;
    - 412 `{"error": ...}` (not enrolled, no Guard IP, or no settings yet);
    - 502 `{"error": ...}` (child failure; the message never contains the secret).

- [ ] **Step 1: Write the failing tests**

Create `tests/app/test_fabric_secret.py`:

```python
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from sac_controller import fabric_secret_child, provisioning
from sac_controller.api_launcher import build_server
from sac_controller.init_data import init_data, read_token
from sac_controller.provisioning import Provisioning
from tests.app.conftest import UPSTREAM_SERVER

SECRET = "ab" * 36


class FakeGA:
    def __init__(self, result=SECRET, exc=None):
        self.result, self.exc, self.calls = result, exc, []

    def fetch_fabric_secret_hex(self, node_id, device_addr, access_token_path):
        self.calls.append((node_id, device_addr, Path(access_token_path).name))
        if self.exc:
            raise self.exc
        return self.result


def test_child_fetch_ok(tmp_path):
    ga = FakeGA()
    r = fabric_secret_child.fetch("192.168.1.159", "18b43000004052c7",
                                  access_token=tmp_path / "access-token.bin", ga=ga)
    assert r == {"ok": True, "fabric_secret_hex": SECRET}
    assert ga.calls == [(0x18B43000004052C7, "192.168.1.159", "access-token.bin")]


def test_child_fetch_rejects_malformed_secret(tmp_path):
    r = fabric_secret_child.fetch("192.168.1.159", "18b43000004052c7",
                                  access_token=tmp_path / "t", ga=FakeGA(result="zz"))
    assert r["ok"] is False and "zz" not in r["error"]


def test_child_fetch_reports_errors(tmp_path):
    r = fabric_secret_child.fetch("192.168.1.159", "18b43000004052c7", access_token=tmp_path / "t",
                                  ga=FakeGA(exc=TimeoutError("Timed out waking Guard")))
    assert r == {"ok": False, "error": "TimeoutError: Timed out waking Guard"}


@pytest.fixture
def serve(layout):
    if not (UPSTREAM_SERVER / "owner-service/wyse_guard_api.py").is_file():
        pytest.skip("upstream not fetched")
    init_data(layout)
    started = []

    def start(runner):
        server, ctx = build_server(layout, host="127.0.0.1", port=0,
                                   upstream_dir=UPSTREAM_SERVER / "owner-service",
                                   enrollment_dir=UPSTREAM_SERVER / "enrollment",
                                   fabric_secret_runner=runner)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append((server, ctx))
        return f"http://127.0.0.1:{server.server_address[1]}", read_token(layout.token_file)

    yield start
    for server, ctx in started:
        ctx.stop()
        server.shutdown()
        server.server_close()


def post(url, token=None):
    req = urllib.request.Request(url, data=b"{}", method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def enrolled(layout, settings: dict | None = None):
    provisioning.save(layout, Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.42"))
    provisioning.save_guard_ip(layout, "192.168.1.159")
    if settings is not None:
        layout.settings_file.write_text(json.dumps(settings))


def child_ok(ip, node):
    return 0, "openweave chatter\n" + json.dumps({"ok": True, "fabric_secret_hex": SECRET})


def test_sync_requires_token(serve, layout):
    base, _ = serve(child_ok)
    assert post(base + "/sac/v1/fabric-secret/sync")[0] == 401


def test_sync_merges_secret_and_keeps_everything_else(serve, layout):
    calls = []

    def runner(ip, node):
        calls.append((ip, node))
        return child_ok(ip, node)

    existing = {"version": 3, "users": [{"name": "Tim", "pin": "1234"}], "detects": [{"node_id": "x"}],
                "timezone_name": "Australia/Sydney"}
    enrolled(layout, existing)
    base, token = serve(runner)
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 200 and body == {"ok": True, "fabric_secret_configured": True}
    assert SECRET not in json.dumps(body)
    saved = json.loads(layout.settings_file.read_text())
    assert saved == {**existing, "fabric_secret_hex": SECRET}
    assert calls == [("192.168.1.159", "18b43000004052c7")]
    assert oct(layout.settings_file.stat().st_mode & 0o777) == "0o600"


def test_sync_needs_settings_first(serve, layout):
    enrolled(layout, settings=None)
    base, token = serve(child_ok)
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 412 and "settings" in body["error"].lower()


def test_sync_needs_guard_ip(serve, layout):
    provisioning.save(layout, Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.42"))
    layout.settings_file.write_text("{}")
    base, token = serve(child_ok)
    assert post(base + "/sac/v1/fabric-secret/sync", token)[0] == 412


def test_sync_child_failure_is_502_without_secret(serve, layout):
    enrolled(layout, {"version": 1})

    def runner(ip, node):
        return 1, json.dumps({"ok": False, "error": "TimeoutError: Timed out waking Guard"})

    base, token = serve(runner)
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 502 and "Timed out" in body["error"]
    assert "fabric_secret_hex" not in json.loads(layout.settings_file.read_text())


def test_sync_unparseable_child_output(serve, layout):
    enrolled(layout, {"version": 1})
    base, token = serve(lambda ip, node: (-11, "Segmentation fault\n"))
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 502 and "-11" in body["error"]
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `python -m pytest tests/app/test_fabric_secret.py -q`
Expected: FAIL with `ImportError: cannot import name 'fabric_secret_child'`.

- [ ] **Step 3: Implement**

Create `fabric_secret_child.py`:

```python
"""Fetch the Guard's fabric secret over CASE (access token), as a child process.

    python3 -m sac_controller.fabric_secret_child --guard-ip IP --node-id HEX

The last stdout line is JSON: {"ok": true, "fabric_secret_hex": "<72 hex>"} or
{"ok": false, "error": "..."}. Only the Guard API process runs this and reads
the secret; it is never logged. guard_alarm.fetch_fabric_secret_hex wakes the
Guard, connects with the service access token and reads GetFabricConfig.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from .paths import Layout

DEFAULT_ENROLLMENT_DIR = "/opt/nest-guard-enrollment"
_SECRET = re.compile(r"[0-9a-f]{72}")


def fetch(guard_ip: str, node_id: str, *, access_token: Path, ga: Any) -> dict:
    try:
        secret = str(ga.fetch_fabric_secret_hex(int(node_id, 16), guard_ip, access_token)).lower()
    except Exception as exc:  # report every failure; the message cannot contain the secret
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if not _SECRET.fullmatch(secret):
        return {"ok": False, "error": "The Guard returned a fabric secret of the wrong length"}
    return {"ok": True, "fabric_secret_hex": secret}


def _load_guard_alarm():
    enrollment_dir = os.environ.get("SAC_ENROLLMENT_DIR", DEFAULT_ENROLLMENT_DIR)
    if enrollment_dir not in sys.path:
        sys.path.insert(0, enrollment_dir)
    import guard_alarm  # type: ignore[import-not-found]

    return guard_alarm


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--guard-ip", required=True)
    p.add_argument("--node-id", required=True)
    args = p.parse_args(argv)
    try:
        ga = _load_guard_alarm()
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    else:
        result = fetch(args.guard_ip, args.node_id,
                       access_token=Layout.from_env().identity_dir / "access-token.bin", ga=ga)
    print(flush=True)  # C-library output without a newline cannot glue onto the JSON
    print(json.dumps(result), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
```

In `api_launcher.py`:
- Add these imports: `import json`, `import subprocess`, and `from . import provisioning`.
- Add after `DEFAULT_ENROLLMENT_DIR`:

```python
FABRIC_SECRET_PATH = "/sac/v1/fabric-secret/sync"
FABRIC_SECRET_TIMEOUT_S = 90.0


def subprocess_fabric_secret(guard_ip: str, node_id: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "sac_controller.fabric_secret_child",
         "--guard-ip", guard_ip, "--node-id", node_id],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
        timeout=FABRIC_SECRET_TIMEOUT_S, check=False)
    return proc.returncode, proc.stdout


def _child_result(rc: int, output: str) -> dict:
    for line in reversed(output.splitlines()):
        if line.startswith("{"):
            try:
                result = json.loads(line)
            except ValueError:
                break
            if isinstance(result, dict) and "ok" in result:
                return result
            break
    return {"ok": False, "error": f"The fabric-secret process exited with code {rc} without a result"}
```

- Change the signature of `build_server` to:

```python
def build_server(layout: Layout, *, host: str, port: int, upstream_dir: Path, enrollment_dir: Path,
                 fabric_secret_runner=subprocess_fabric_secret):
```

- Inside `class Handler(base)`, add this method:

```python
        def _sync_fabric_secret(self) -> None:
            if not self._require_auth():
                return
            record = provisioning.load(layout)
            guard_ip = provisioning.load_guard_ip(layout)
            if record is None or guard_ip is None:
                self._send_json(HTTPStatus.PRECONDITION_FAILED,
                                {"error": "Enrol the Guard before syncing its fabric secret"})
                return
            if not layout.settings_file.exists():
                self._send_json(HTTPStatus.PRECONDITION_FAILED,
                                {"error": "Save the Guard's settings before syncing its fabric secret"})
                return
            try:
                rc, out = fabric_secret_runner(guard_ip, record.guard_node_id)
                result = _child_result(rc, out)
            except subprocess.TimeoutExpired:
                result = {"ok": False, "error": f"No result after {FABRIC_SECRET_TIMEOUT_S:.0f} seconds"}
            if not result.get("ok"):
                self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(result.get("error"))})
                return
            with ctx._settings_lock:
                raw = api.load_settings_raw(layout.settings_file)
                raw["fabric_secret_hex"] = result["fabric_secret_hex"]
                api._atomic_write_json(layout.settings_file, raw, 0o600)
            self._send_json(HTTPStatus.OK, {"ok": True, "fabric_secret_configured": True})
```

- Replace `do_POST` in `Handler` with:

```python
        def do_POST(self) -> None:  # noqa: N802
            if self._reject_blocked():
                return
            if urlparse(self.path).path == FABRIC_SECRET_PATH:
                self._sync_fabric_secret()
                return
            super().do_POST()
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/app -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add app/secure_alarm_companion/controller/sac_controller/{fabric_secret_child,api_launcher}.py tests/app/test_fabric_secret.py
git commit -m "feat(app): sync the Guard's fabric secret without losing settings"
```

---

### Task 2: Guard API client and Supervisor time zone

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/guard_api.py`
- Test: `tests/app/test_guard_api.py`

**Interfaces:**
- Produces:
  - `guard_api.GuardApiError(Exception)`, with attributes `.status: int` (0 for transport errors) and `.message: str`;
  - `guard_api.GuardApi(base_url: str, token_reader: Callable[[], str], *, timeout: float = 10.0)`, with these methods:
    - `.put_settings(timezone_name: str) -> dict`;
    - `.sync_fabric_secret() -> dict` (timeout 120 s);
    - `.list_users() -> list[dict]`;
    - `.create_user(name: str, pin: str, role: str) -> dict`;
    - `.status() -> dict`.
  - `guard_api.fetch_timezone(supervisor_token: str | None, *, url: str = "http://supervisor/info", timeout: float = 5) -> str | None`.

- [ ] **Step 1: Write the failing tests**

Create `tests/app/test_guard_api.py`:

```python
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sac_controller.guard_api import GuardApi, GuardApiError, fetch_timezone


@pytest.fixture
def fake():
    seen = []
    routes = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _do(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else None
            seen.append((self.command, self.path, self.headers.get("Authorization"), body))
            status, payload = routes.get((self.command, self.path), (404, {"error": "Not found"}))
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_PUT = do_POST = _do

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", routes, seen
    srv.shutdown()
    srv.server_close()


def test_calls_carry_token_and_bodies(fake):
    base, routes, seen = fake
    routes[("PUT", "/api/v1/settings")] = (200, {"timezone_name": "Australia/Sydney"})
    routes[("POST", "/api/v1/users")] = (201, {"user": {"name": "Tim", "role": "Owner"}})
    routes[("GET", "/api/v1/users")] = (200, {"users": [{"name": "Tim", "role": "Owner"}]})
    routes[("POST", "/sac/v1/fabric-secret/sync")] = (200, {"ok": True, "fabric_secret_configured": True})
    api = GuardApi(base, lambda: "tok")
    assert api.put_settings("Australia/Sydney")["timezone_name"] == "Australia/Sydney"
    assert api.create_user("Tim", "1234", "Owner")["user"]["role"] == "Owner"
    assert api.list_users() == [{"name": "Tim", "role": "Owner"}]
    assert api.sync_fabric_secret()["ok"] is True
    assert seen[0] == ("PUT", "/api/v1/settings", "Bearer tok", {"timezone_name": "Australia/Sydney"})
    assert seen[1][3] == {"name": "Tim", "pin": "1234", "role": "Owner"}


def test_http_error_carries_upstream_message(fake):
    base, routes, _ = fake
    routes[("POST", "/api/v1/users")] = (400, {"error": "PIN must be 4 to 8 ASCII digits"})
    with pytest.raises(GuardApiError) as err:
        GuardApi(base, lambda: "tok").create_user("Tim", "12", "Owner")
    assert err.value.status == 400 and err.value.message == "PIN must be 4 to 8 ASCII digits"


def test_transport_error_is_status_zero():
    with pytest.raises(GuardApiError) as err:
        GuardApi("http://127.0.0.1:9", lambda: "tok", timeout=1).status()
    assert err.value.status == 0


def test_fetch_timezone(fake):
    base, routes, seen = fake
    routes[("GET", "/info")] = (200, {"result": "ok", "data": {"timezone": "Australia/Sydney"}})
    assert fetch_timezone("sup", url=base + "/info") == "Australia/Sydney"
    assert seen[-1][2] == "Bearer sup"
    assert fetch_timezone(None, url=base + "/info") is None
    routes[("GET", "/info")] = (200, {"data": {}})
    assert fetch_timezone("sup", url=base + "/info") is None
    assert fetch_timezone("sup", url="http://127.0.0.1:9/info", timeout=1) is None
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `python -m pytest tests/app/test_guard_api.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'sac_controller.guard_api'`.

- [ ] **Step 3: Implement**

Create `guard_api.py`:

```python
"""Minimal client for upstream's local Guard API, and the Supervisor time zone.

The controller writes Guard settings only through the Guard API, so upstream's
settings lock serialises every write. Request bodies may carry a passcode; they
are never logged.
"""
from __future__ import annotations

import http.client
import json
import logging
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

log = logging.getLogger("sac.guard_api")
SUPERVISOR_INFO_URL = "http://supervisor/info"
SYNC_TIMEOUT_S = 120.0


class GuardApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class GuardApi:
    def __init__(self, base_url: str, token_reader: Callable[[], str], *, timeout: float = 10.0):
        self._base = base_url.rstrip("/")
        self._token = token_reader
        self._timeout = timeout

    def _call(self, method: str, path: str, body: Optional[dict] = None,
              timeout: Optional[float] = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self._base + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self._token()}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self._timeout) as resp:
                return json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as err:
            with err:
                try:
                    message = str(json.loads(err.read()).get("error") or err.reason)
                except (ValueError, AttributeError):
                    message = str(err.reason)
            raise GuardApiError(err.code, message) from None
        except (OSError, ValueError, http.client.HTTPException) as err:
            raise GuardApiError(0, f"The Guard API is not reachable ({type(err).__name__})") from None

    def put_settings(self, timezone_name: str) -> dict:
        return self._call("PUT", "/api/v1/settings", {"timezone_name": timezone_name})

    def sync_fabric_secret(self) -> dict:
        return self._call("POST", "/sac/v1/fabric-secret/sync", {}, timeout=SYNC_TIMEOUT_S)

    def list_users(self) -> list[dict]:
        users = (self._call("GET", "/api/v1/users") or {}).get("users")
        return users if isinstance(users, list) else []

    def create_user(self, name: str, pin: str, role: str) -> dict:
        return self._call("POST", "/api/v1/users", {"name": name, "pin": pin, "role": role})

    def status(self) -> dict:
        result = self._call("GET", "/api/v1/status")
        return result if isinstance(result, dict) else {}


def fetch_timezone(supervisor_token: Optional[str], *, url: str = SUPERVISOR_INFO_URL,
                   timeout: float = 5) -> Optional[str]:
    """Home Assistant's IANA time zone from the Supervisor, or None."""
    if not supervisor_token:
        return None
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {supervisor_token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read())
    except (OSError, ValueError, http.client.HTTPException) as err:
        if isinstance(err, urllib.error.HTTPError):
            err.close()
        log.warning("cannot read the time zone from the Supervisor: %s", type(err).__name__)
        return None
    tz = ((body or {}).get("data") or {}).get("timezone") if isinstance(body, dict) else None
    return tz if isinstance(tz, str) and tz else None
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/app/test_guard_api.py -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add app/secure_alarm_companion/controller/sac_controller/guard_api.py tests/app/test_guard_api.py
git commit -m "feat(app): local Guard API client and Supervisor time zone"
```

---

### Task 3: Finish-setup job and checklist

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/finish_setup.py`
- Test: `tests/app/test_finish_setup.py`

**Interfaces:**
- Consumes:
  - from Task 2, `GuardApi` and `GuardApiError`;
  - `provisioning.load`, `Layout.enrolled_file`, `Layout.settings_file` and `Layout.state_file`;
  - from `controller.py`, `InvalidRequest`, `NotReady` and `ProvisionError`;
  - from `enrolment.py`, `thread_spawn`.
- Produces:
  - `finish_setup.FinishSetup(layout, api, *, timezone: Callable[[], str | None], spawn=thread_spawn)`, with:
    - `.start(owner_name: str, pin: str) -> dict`, which raises `ProvisionError` subclasses;
    - `.status() -> dict`, returning `{"state": "idle"|"running"|"succeeded"|"failed", "steps": [...], "checklist": {...}}`.
  - Each step is `{"name": "settings"|"fabric_secret"|"owner", "state": "pending"|"done"|"skipped"|"failed", "detail": str}`.
  - `finish_setup.checklist(layout) -> dict` has these keys:
    - `settings_saved: bool`, `fabric_secret: bool`, `owner: bool`;
    - `config_done: bool | None` and `pincodes_configured: bool | None` (from the state file's `settings_push`, None when absent);
    - `settings_ack: str | None` (`"<profile>:<code>"`).
  - `finish_setup.SetupBusy` (409).

- [ ] **Step 1: Write the failing tests**

Create `tests/app/test_finish_setup.py`:

```python
import json

import pytest

from sac_controller import finish_setup, provisioning
from sac_controller.controller import InvalidRequest, NotReady
from sac_controller.guard_api import GuardApiError
from sac_controller.provisioning import Provisioning

PIN = "482915"


class FakeApi:
    def __init__(self, layout, *, users=None, fail=None):
        self.layout, self.users, self.fail, self.calls = layout, list(users or []), fail or {}, []

    def _maybe_fail(self, name):
        if name in self.fail:
            raise self.fail[name]

    def put_settings(self, tz):
        self.calls.append(("settings", tz))
        self._maybe_fail("settings")
        raw = json.loads(self.layout.settings_file.read_text()) if self.layout.settings_file.exists() else {}
        self.layout.settings_file.write_text(json.dumps({**raw, "timezone_name": tz, "users": self.users}))
        return {"timezone_name": tz}

    def sync_fabric_secret(self):
        self.calls.append(("fabric_secret",))
        self._maybe_fail("fabric_secret")
        raw = json.loads(self.layout.settings_file.read_text())
        self.layout.settings_file.write_text(json.dumps({**raw, "fabric_secret_hex": "ab" * 36}))
        return {"ok": True}

    def list_users(self):
        return list(self.users)

    def create_user(self, name, pin, role):
        self.calls.append(("owner", name, role))
        self._maybe_fail("owner")
        self.users.append({"name": name, "role": role, "pin": pin})
        raw = json.loads(self.layout.settings_file.read_text())
        self.layout.settings_file.write_text(json.dumps({**raw, "users": self.users}))
        return {"user": {"name": name, "role": role}}


def enrolled(layout):
    provisioning.save(layout, Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.42"))
    provisioning.mark_enrolled(layout)


def make(layout, api, tz="Australia/Sydney"):
    return finish_setup.FinishSetup(layout, api, timezone=lambda: tz, spawn=lambda fn, *a: fn(*a))


def test_runs_all_steps_in_order(layout):
    enrolled(layout)
    api = FakeApi(layout)
    job = make(layout, api)
    job.start(" Tim ", PIN)
    s = job.status()
    assert s["state"] == "succeeded"
    assert [(st["name"], st["state"]) for st in s["steps"]] == [
        ("settings", "done"), ("fabric_secret", "done"), ("owner", "done")]
    assert api.calls == [("settings", "Australia/Sydney"), ("fabric_secret",), ("owner", "Tim", "Owner")]
    assert s["checklist"]["settings_saved"] and s["checklist"]["fabric_secret"] and s["checklist"]["owner"]
    assert PIN not in json.dumps(s)


def test_is_idempotent_on_rerun(layout):
    enrolled(layout)
    api = FakeApi(layout)
    make(layout, api).start("Tim", PIN)
    api.calls.clear()
    job = make(layout, api)
    job.start("Tim", PIN)
    states = {st["name"]: st["state"] for st in job.status()["steps"]}
    assert states == {"settings": "done", "fabric_secret": "skipped", "owner": "skipped"}
    assert api.calls == [("settings", "Australia/Sydney")]


def test_utc_when_time_zone_unknown(layout):
    enrolled(layout)
    api = FakeApi(layout)
    make(layout, api, tz=None).start("Tim", PIN)
    assert api.calls[0] == ("settings", "UTC")


def test_stops_at_first_failure_and_keeps_upstream_message(layout):
    enrolled(layout)
    api = FakeApi(layout, fail={"fabric_secret": GuardApiError(502, "TimeoutError: Timed out waking Guard")})
    job = make(layout, api)
    job.start("Tim", PIN)
    s = job.status()
    assert s["state"] == "failed"
    assert [(st["name"], st["state"]) for st in s["steps"]] == [
        ("settings", "done"), ("fabric_secret", "failed"), ("owner", "pending")]
    assert "Timed out waking Guard" in s["steps"][1]["detail"]
    assert ("owner", "Tim", "Owner") not in api.calls


def test_unexpected_exception_fails_the_step(layout):
    enrolled(layout)
    job = make(layout, FakeApi(layout, fail={"settings": RuntimeError("boom")}))
    job.start("Tim", PIN)
    assert job.status()["steps"][0] == {"name": "settings", "state": "failed", "detail": "RuntimeError: boom"}


@pytest.mark.parametrize("name,pin", [("", PIN), ("x" * 33, PIN), ("Tim", "123"), ("Tim", "123456789"),
                                      ("Tim", "12a4"), ("Tim", "١٢٣٤")])
def test_validates_input_without_echoing_pin(layout, name, pin):
    enrolled(layout)
    with pytest.raises(InvalidRequest) as err:
        make(layout, FakeApi(layout)).start(name, pin)
    assert pin not in str(err.value)


def test_requires_enrolment(layout):
    provisioning.save(layout, Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.42"))
    with pytest.raises(NotReady):
        make(layout, FakeApi(layout)).start("Tim", PIN)


def test_one_job_at_a_time(layout):
    enrolled(layout)
    pending = []
    job = finish_setup.FinishSetup(layout, FakeApi(layout), timezone=lambda: "UTC",
                                   spawn=lambda fn, *a: pending.append((fn, a)))
    job.start("Tim", PIN)
    with pytest.raises(finish_setup.SetupBusy):
        job.start("Tim", PIN)


def test_checklist_reads_settings_push(layout):
    assert finish_setup.checklist(layout) == {
        "settings_saved": False, "fabric_secret": False, "owner": False,
        "config_done": None, "pincodes_configured": None, "settings_ack": None}
    layout.state_file.parent.mkdir(parents=True, exist_ok=True)
    layout.state_file.write_text(json.dumps({"settings_push": {
        "config_done": True, "pincodes_configured": False,
        "ack_profile": "0x00000000", "ack_code": "0x0000"}}))
    layout.settings_file.parent.mkdir(parents=True, exist_ok=True)
    layout.settings_file.write_text(json.dumps({"users": [{"role": "owner"}]}))
    c = finish_setup.checklist(layout)
    assert c["settings_saved"] and c["owner"] and not c["fabric_secret"]
    assert c["config_done"] is True and c["pincodes_configured"] is False
    assert c["settings_ack"] == "0x00000000:0x0000"
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `python -m pytest tests/app/test_finish_setup.py -q`
Expected: FAIL with `ImportError: cannot import name 'finish_setup'`.

- [ ] **Step 3: Implement**

Create `finish_setup.py`:

```python
"""Finish setup after enrolment: settings, fabric secret, owner.

The Guard leaves setup mode once the gateway pushes settings, which include
app_configuration_complete. It accepts keypad codes once the settings also hold
the fabric secret, and it needs at least one user. Every step goes through the
Guard API so upstream's settings lock serialises the writes. The owner's
passcode reaches only the Guard API request body: it is never logged, stored by
this module, or returned in a status.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any, Callable, Optional

from . import provisioning
from .controller import InvalidRequest, NotReady, ProvisionError
from .enrolment import thread_spawn
from .guard_api import GuardApiError
from .paths import Layout

log = logging.getLogger("sac.finish_setup")
STEPS = ("settings", "fabric_secret", "owner")
OWNER_ROLE = "Owner"
_PIN = re.compile(r"[0-9]{4,8}")


class SetupBusy(ProvisionError):
    status = 409


def _read_json(path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _has_owner(users: Any) -> bool:
    return isinstance(users, list) and any(
        isinstance(u, dict) and str(u.get("role", "")).lower() == "owner" for u in users)


def checklist(layout: Layout) -> dict:
    settings = _read_json(layout.settings_file)
    push = _read_json(layout.state_file).get("settings_push")
    push = push if isinstance(push, dict) else {}
    secret = settings.get("fabric_secret_hex")
    ack = (f"{push['ack_profile']}:{push['ack_code']}"
           if "ack_profile" in push and "ack_code" in push else None)
    return {
        "settings_saved": layout.settings_file.exists(),
        "fabric_secret": isinstance(secret, str) and len(secret) == 72,
        "owner": _has_owner(settings.get("users")),
        "config_done": push.get("config_done") if "config_done" in push else None,
        "pincodes_configured": push.get("pincodes_configured") if "pincodes_configured" in push else None,
        "settings_ack": ack,
    }


def _validate(owner_name: str, pin: str) -> tuple[str, str]:
    name = owner_name.strip()
    if not 1 <= len(name) <= 32:
        raise InvalidRequest("Enter the owner's name (up to 32 characters)")
    if not _PIN.fullmatch(pin.strip()):
        raise InvalidRequest("The Master Passcode is 4 to 8 digits")
    return name, pin.strip()


class FinishSetup:
    def __init__(self, layout: Layout, api, *, timezone: Callable[[], Optional[str]],
                 spawn: Callable = thread_spawn):
        self._layout = layout
        self._api = api
        self._timezone = timezone
        self._spawn = spawn
        self._lock = threading.Lock()
        self._job: dict = {"state": "idle", "steps": []}

    def status(self) -> dict:
        with self._lock:
            job = {"state": self._job["state"], "steps": [dict(s) for s in self._job["steps"]]}
        job["checklist"] = checklist(self._layout)
        return job

    def start(self, owner_name: str, pin: str) -> dict:
        name, pin = _validate(owner_name, pin)
        if provisioning.load(self._layout) is None or not self._layout.enrolled_file.exists():
            raise NotReady("Enrol the Guard first")
        with self._lock:
            if self._job["state"] == "running":
                raise SetupBusy("Setup is already running")
            self._job = {"state": "running",
                         "steps": [{"name": n, "state": "pending", "detail": ""} for n in STEPS]}
        log.info("finish setup started")
        self._spawn(self._run, name, pin)
        return self.status()

    def _set(self, index: int, state: str, detail: str = "") -> None:
        with self._lock:
            self._job["steps"][index] = {"name": STEPS[index], "state": state, "detail": detail}

    def _step(self, index: int, name: str, pin: str) -> None:
        if STEPS[index] == "settings":
            tz = self._timezone() or "UTC"
            self._api.put_settings(tz)
            self._set(index, "done", f"Time zone {tz}")
        elif STEPS[index] == "fabric_secret":
            if checklist(self._layout)["fabric_secret"]:
                self._set(index, "skipped", "Already synced")
            else:
                self._api.sync_fabric_secret()
                self._set(index, "done", "Synced from the Guard")
        else:
            if _has_owner(self._api.list_users()):
                self._set(index, "skipped", "An owner already exists")
            else:
                self._api.create_user(name, pin, OWNER_ROLE)
                self._set(index, "done", f"Created {name}")

    def _run(self, name: str, pin: str) -> None:
        state = "succeeded"
        for index in range(len(STEPS)):
            try:
                self._step(index, name, pin)
            except GuardApiError as err:
                self._set(index, "failed", err.message)
                state = "failed"
            except Exception as err:  # never leave the job "running"
                self._set(index, "failed", f"{type(err).__name__}: {err}")
                state = "failed"
            if state == "failed":
                log.info("finish setup failed at %s", STEPS[index])
                break
        with self._lock:
            self._job["state"] = state
        if state == "succeeded":
            log.info("finish setup succeeded")
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/app/test_finish_setup.py -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add app/secure_alarm_companion/controller/sac_controller/finish_setup.py tests/app/test_finish_setup.py
git commit -m "feat(app): finish-setup job (settings, fabric secret, owner)"
```

---

### Task 4: Endpoints, page panel, wiring, tzdata, docs and 0.3.0

**Files:**
- Modify:
  - `app/secure_alarm_companion/controller/sac_controller/server.py`, `main.py` and `page.html`;
  - `app/secure_alarm_companion/Dockerfile` and `app/tests/smoke.sh`;
  - `app/secure_alarm_companion/DOCS.md`, `config.yaml` and `sac_controller/__init__.py`;
  - `tests/app/test_server.py` and `tests/app/test_controller.py`.

**Interfaces:**
- Consumes: from Task 3, `FinishSetup.start/status` and `SetupBusy`; from Task 2, `GuardApi` and `fetch_timezone`.
- Produces:
  - `make_server(..., enrolment=None, setup=None)`;
  - `GET /controller/v1/setup` (ingress only), returning 200 with `FinishSetup.status()`;
  - `POST /controller/v1/setup` (ingress only, JSON `{owner_name, pin}`), returning 202 with the status, or the error's status with `{"error": ...}`.

- [ ] **Step 1: Write the failing tests**

In `tests/app/test_server.py`, make the `serve` fixture's `start` accept `setup=None` and pass `setup=setup` to `make_server`. Then append:

```python
class FakeSetup:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    def start(self, owner_name, pin):
        self.calls.append((owner_name, pin))
        if self.error:
            raise self.error
        return {"state": "running", "steps": [], "checklist": {}}

    def status(self):
        return {"state": "idle", "steps": [], "checklist": {"settings_saved": False}}


def test_setup_post_starts_job_without_echoing_pin(serve):
    fake = FakeSetup()
    status, _, body = call(serve(ingress=True, setup=fake) + "/controller/v1/setup", "POST",
                           {"owner_name": "Tim", "pin": "482915"})
    assert status == 202 and json.loads(body)["state"] == "running"
    assert fake.calls == [("Tim", "482915")] and "482915" not in body


def test_setup_get_and_ingress_only(serve):
    assert json.loads(call(serve(ingress=True, setup=FakeSetup()) + "/controller/v1/setup")[2])["state"] == "idle"
    base = serve(ingress=False, setup=FakeSetup())
    assert call(base + "/controller/v1/setup", token=TOKEN)[0] == 403
    assert call(base + "/controller/v1/setup", "POST", {"owner_name": "a", "pin": "1234"}, token=TOKEN)[0] == 403


@pytest.mark.parametrize("payload", [{"owner_name": "Tim"}, {"owner_name": 1, "pin": "1234"}, []])
def test_setup_rejects_bad_body(serve, payload):
    fake = FakeSetup()
    assert call(serve(ingress=True, setup=fake) + "/controller/v1/setup", "POST", payload)[0] == 400
    assert fake.calls == []


def test_page_has_setup_panel_without_login_signals(serve):
    _, _, body = call(serve(ingress=True) + "/")
    panel = body[body.index('id="setup"'):body.index("</div>", body.index('id="setup"'))]
    assert 'id="ownername"' in panel and 'id="ownerpin"' in panel and 'inputmode="numeric"' in panel
    assert "<form" not in panel and 'type="password"' not in body and "text-security" not in body
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `python -m pytest tests/app/test_server.py -q`
Expected: FAIL with `TypeError: ... unexpected keyword argument 'setup'`.

- [ ] **Step 3: Implement**

In `server.py`:
- Add `setup=None` to the `make_server` keyword arguments.
- In `do_GET`, before the final 404, add:

```python
            if path == "/controller/v1/setup" and setup is not None:
                if not self._ingress():
                    return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                return self._json(HTTPStatus.OK, setup.status())
```

- In `do_POST`, after the line that registers `/controller/v1/enrol`, add:

```python
            if setup is not None:
                routes["/controller/v1/setup"] = self._setup
```

- Add this method next to `_enrol`:

```python
        def _setup(self, body: dict) -> None:
            name, pin = body.get("owner_name"), body.get("pin")
            if not isinstance(name, str) or not isinstance(pin, str):
                raise InvalidRequest("owner_name and pin are required strings")
            self._json(HTTPStatus.ACCEPTED, setup.start(name, pin))
```

In `main.py`:
- Add the imports `from .finish_setup import FinishSetup` and `from .guard_api import GuardApi, fetch_timezone`.
- Add the constant `GUARD_API_URL = "http://127.0.0.1:8420"`.
- Replace the `make_server` call with:

```python
    setup = FinishSetup(layout, GuardApi(GUARD_API_URL, token),
                        timezone=lambda: fetch_timezone(supervisor_token))
    server = make_server(controller, host="0.0.0.0", port=INGRESS_PORT, token_reader=token,
                         enrolment=Enrolment(layout), setup=setup)
```

In `page.html`:
- Add this panel after the closing `</div>` of `#enrol`:

```html
<div id="setup" class="panel" role="group" aria-labelledby="setuptitle" hidden>
  <strong id="setuptitle">Finish setup</strong>
  <span class="note">Saves the Guard's settings (with Home Assistant's time zone), copies its keypad secret, and creates the owner. The Guard then leaves setup mode and accepts the Master Passcode at its keypad.</span>
  <ul id="setupchecklist" class="note"></ul>
  <input id="ownername" type="text" aria-label="Owner's name" placeholder="Owner's name" maxlength="32"
         autocomplete="off" autocorrect="off" spellcheck="false"
         data-1p-ignore data-lpignore="true" data-bwignore data-form-type="other">
  <input id="ownerpin" type="text" inputmode="numeric" class="code" aria-label="Master Passcode"
         placeholder="Master Passcode (4 to 8 digits)" maxlength="8"
         autocomplete="off" autocorrect="off" spellcheck="false"
         data-1p-ignore data-lpignore="true" data-bwignore data-form-type="other">
  <span class="note">Shown as you type, so check nobody is watching. It is cleared when you press Finish setup.</span>
  <button id="setupbutton" type="button">Finish setup</button>
  <ol id="setupsteps" class="note"></ol>
</div>
```

- In `render(s)`, add as the last line:

```javascript
  $("setup").hidden = s.state !== "ENROLLED";
```

- Add before `pollEnrol();`:

```javascript
const CHECK_LABELS = { settings_saved: "Settings saved", fabric_secret: "Keypad secret copied",
  owner: "Owner created", config_done: "Guard told setup is complete", pincodes_configured: "Passcodes sent to the Guard" };
function renderSetup(j) {
  const c = j.checklist || {};
  $("setupchecklist").replaceChildren(...Object.entries(CHECK_LABELS).map(([k, label]) => {
    const li = document.createElement("li");
    li.textContent = `${c[k] === true ? "✓" : c[k] === false ? "✗" : "–"} ${label}`;
    return li;
  }));
  $("setupsteps").replaceChildren(...(j.steps || []).map((st) => {
    const li = document.createElement("li");
    li.textContent = `${st.name}: ${st.state}${st.detail ? " (" + st.detail + ")" : ""}`;
    return li;
  }));
  $("setupbutton").disabled = j.state === "running";
  if (j.state === "running") setTimeout(pollSetup, 2000);
}
async function pollSetup() {
  try {
    const r = await fetch("controller/v1/setup", { cache: "no-store" });
    if (r.ok) renderSetup(await r.json());
  } catch (err) { /* the next state refresh retries */ }
}
async function finishSetup() {
  const payload = JSON.stringify({ owner_name: $("ownername").value, pin: $("ownerpin").value });
  $("ownerpin").value = "";
  try {
    const r = await fetch("controller/v1/setup", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: payload,
    });
    const body = await r.json();
    if (r.ok) renderSetup(body);
    else $("setupsteps").replaceChildren(Object.assign(document.createElement("li"), { textContent: body.error }));
  } catch (err) {
    $("setupsteps").replaceChildren(Object.assign(document.createElement("li"), { textContent: "Could not reach the app. Try again." }));
  }
}
$("setupbutton").addEventListener("click", finishSetup);
for (const id of ["ownername", "ownerpin"]) {
  $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); finishSetup(); } });
}
setInterval(() => { if (!$("setup").hidden) pollSetup(); }, 5000);
pollSetup();
```

In `Dockerfile`, add `tzdata` to the runtime stage's `apt-get install` list, the one with `libstdc++6 libsqlite3-0 libssl3 iproute2 python3 python3-six openssl`. Also add `ENV TZ=UTC` next to the existing `ENV S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0 \` block by adding the line `    TZ=UTC \` after it. This keeps the container clock in UTC while zoneinfo has the database.

In `app/tests/smoke.sh`, after the `unixepoch()` check, add:

```bash
  test -f /usr/share/zoneinfo/Australia/Sydney
  python3 -c "from zoneinfo import ZoneInfo; ZoneInfo(\"Europe/London\")"
```

Set version `0.3.0` in `config.yaml` and `sac_controller/__init__.py`, and update the version assertion in `tests/app/test_controller.py` to match.

In `DOCS.md`, add this step 4 after step 3 (**Enrol.**) in `## Setting up the Guard`:

```markdown
4. **Finish setup.** When the page shows `ENROLLED`, enter the owner's name and a Master Passcode (4 to 8 digits) under *Finish setup* and press it. The app saves the Guard's settings with Home Assistant's time zone, copies the Guard's keypad secret, and creates the owner. The Guard then stops asking for the Nest app, and the Master Passcode works at its keypad. The checklist shows each part; if one fails, press *Finish setup* again: the steps that are done are skipped.
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest -q`
Expected: all PASS, including `tests/app/test_page_script.py`.

- [ ] **Step 5: Commit**

```bash
git add app/secure_alarm_companion tests/app
git commit -m "feat(app): finish setup from the app's page (0.3.0)"
```

---

### Task 5: Image and runtime check on the Mac Mini

**Files:** none changed, unless a check fails.

- [ ] **Step 1: Build and smoke-test the image**

```bash
rsync -a --delete --exclude .git --exclude .superpowers --exclude '.venv*' ./ timmead@192.168.1.225:~/sac-build/
ssh timmead@192.168.1.225 'export PATH=/usr/local/bin:$PATH; cd ~/sac-build && docker build -q \
  -f app/secure_alarm_companion/Dockerfile --build-arg BUILD_VERSION=0.3.0 --build-arg BUILD_ARCH=aarch64 \
  -t sac-dev:0.3.0 . && app/tests/smoke.sh sac-dev:0.3.0 && app/tests/container.sh sac-dev:0.3.0'
```

Expected: `SMOKE-OK` and the container test's success line.

- [ ] **Step 2: Runtime check with the roles running**

Start the container the way `app/tests/container.sh` does, and provision it with fake IDs (guard `18b4300000000042`, fabric `0d4f87e913021285`). Then, inside the container:
1. Write `sac/enrolled.json` and `sac/guard.json` (`{"guard_ip": "192.0.2.1"}`) so the setup job is allowed.
2. From a client at the ingress IP (172.30.32.2, as in plan 4a's runtime check), POST `/controller/v1/setup` with `{"owner_name": "Test", "pin": "482915"}` and poll GET.

Expected:
- **settings:** `done (Time zone UTC)`. There is no Supervisor, so the time zone is UTC.
- **fabric_secret:** `failed`, with a wake timeout to 192.0.2.1. That address is unreachable, which proves the route and the child run.
- **owner:** `pending`.
- `guard-settings.json` exists, mode 0600, with `timezone_name: "UTC"`, the four app keys, `detects: []` and no `fabric_secret_hex`.
- The status, the container log and the controller log contain no `482915`.

- [ ] **Step 3: Commit any fixes**, with a message describing what the check found.

---

## Hardware checkpoint 2: finish setup on the real Guard

1. **Ship 0.3.0.** Open a PR from `finish-setup`; the user merges it, and updates the app on the Green.
2. **Finish setup.** On the app's page, enter the owner's name and a Master Passcode, then press *Finish setup*.

   Expected checklist:
   - Settings saved, Keypad secret copied and Owner created: all ✓.
   - Within a minute, "Guard told setup is complete" ✓ and "Passcodes sent to the Guard" ✓.

   The app log should show `WDM settings ... notify ACK profile=0x00000000 code=0x0000`.
3. **The Guard leaves setup mode.** Press a button on the Guard: it should no longer say "Use your Nest app to begin setup".
4. **Keypad test.** Warn the user first that a failed disarm can sound the siren.
   1. Arm *Home* from Home Assistant without a code: "Actions without a code" stays off, so use the owner's code in the panel.
   2. Disarm at the Guard's keypad with the Master Passcode.

   This answers spike S6 on hardware.
5. **The Guard's *Problem* sensor.** Record what it shows now, and the `blocking_issues` from the Guard API.
6. **Write plan 4c** from what this checkpoint showed. It covers:
   - Detect pairing, which now writes the explicit Detect list;
   - the raw-status recordings and fixture reconciliation (spikes S1 and S4);
   - S7, a non-user actor;
   - the Mac command-line tool;
   - the "Actions without a code" check;
   - the results doc.

## Self-review

- **Spec coverage.** §5.5's post-enrolment step (owner and passcode) and the S6 prerequisite (fabric secret) are covered by Tasks 1–4. §8 is covered too:
  - The PIN never appears in a status: tests check the setup status and the server response.
  - The fabric secret is never returned: a test checks the route's response.
  - The PIN reaches the child or the Guard API only in a request body.
- **Types.**
  - `GuardApi` methods match the fake API in the Task 3 tests.
  - `FinishSetup.start/status` matches the Task 4 server routes.
  - The `fabric_secret_runner` signature `(guard_ip, node_id) -> (rc, output)` matches `subprocess_fabric_secret` and the test runners.
- **Ordering.** Settings come before the fabric secret: the route returns 412 without settings, and the job runs the steps in order. The fabric secret comes before the owner, so the first user save already carries the secret and the gateway pushes the passcodes at once.
