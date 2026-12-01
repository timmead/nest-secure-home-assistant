# Integration MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Home Assistant integration (`secure_alarm_companion`) that finds the app through Supervisor discovery and shows the Guard as a native alarm panel with Detect devices. It supports arm and disarm with codes, and code-less disarm through a service user. The app also starts detecting its own LAN address, so nobody types an IP.

**Architecture:**
- The app change is small and ships first, as version 0.1.1. The controller asks the Supervisor for the host's primary IPv4 address, and `advertise_host` becomes an optional override.
- The integration is a custom component under `custom_components/secure_alarm_companion/`:
  - an aiohttp client for upstream's REST + SSE API;
  - a push coordinator fed by the event stream;
  - entity platforms that appear only once a Guard exists.
- Integration tests run Home Assistant's test harness against the real upstream API. The simulator runs as a subprocess and gains a control port, so tests can drive alarm, offline and Detect states.

**Tech Stack:**
- Python 3.10 (app and controller) and Python 3.14 (integration tests);
- Home Assistant 2026.10.4 through `pytest-homeassistant-custom-component==0.13.375`;
- aiohttp, voluptuous, jsonschema 4.26.0 and PyYAML 6.0.3 (tests only);
- GitHub Actions, hassfest and the HACS action.

**Spec:** `docs/superpowers/specs/2026-11-29-nest-secure-home-assistant-design.md` (sections 5.1, 5.4, 6.1–6.3, 8, 9). Roadmap row 3 in `docs/superpowers/plans/2026-11-29-roadmap.md`. Inputs come from `docs/superpowers/plans/2026-11-29-plan-1-results.md` and `docs/superpowers/plans/2026-11-29-plan-2-results.md`.

## Global Constraints

- Naming: the project, app, integration and devices' integration are **Secure Alarm Companion**, domain `secure_alarm_companion`. "Nest", "Nest Guard" and "Nest Detect" appear only descriptively: as the manufacturer and model of devices, and in the non-affiliation notice. No Google or Nest logos.
- Integration manifest: `iot_class: local_push`, `integration_type: hub`, `after_dependencies: [hassio]`, `config_flow: true`.
- The integration holds no alarm logic: the Guard is the state machine (spec §3, §6.5).
- Upstream accepts only 4–8 ASCII-digit passcodes (`guard_alarm.validate_pin`). The service passcode is 8 random digits from `secrets`, never shown, and stored in the config entry (spec §6.3).
- The API token never leaves the Supervisor network and is never logged (spec §8). No log line, exception message or diagnostic may contain a token or a passcode.
- Arm levels are Home and Away only. Disarm needs a passcode; arm does not (spec §2).
- App changes run on the image's Python 3.10. Integration code runs on Home Assistant's Python (3.14 in tests). Never import integration code from the app or the reverse.
- Every commit ends with the attribution lines from the session's system reminder.
- Actions in workflows are pinned by full commit SHA with a version comment, as in `.github/workflows/ci.yml`.

## Facts this plan relies on (verified 2026-11-30)

- **Upstream API with no Guard yet** (probed with empty state directories):
  - `GET /api/v1/health` returns 200 `{"ok": true, "guard_connected": false, ...}`.
  - `GET /api/v1/status` returns **503** `{"error": "State file not found: ..."}`.
  - `GET /api/v1/users` returns 200 `{"users": []}`.
  - `GET /api/v1/events` returns 200 headers and then **no frame** until a state file appears. Upstream sends `: keepalive` comments every 15 s.
  - `POST /api/v1/command/arm` **blocks about 9 s** (`dispatch_guard_command(timeout_s=9.0)`) and then fails.
- **SSE format** (`wyse_guard_api.py:2936-2994`):
  - frames are `event: <name>\ndata: <json>\n\n`, and the first frame is `state`;
  - names are `state`, `arm_change` (full status payload), `alarm` (`level`, `source`, `prealarm_duration_sec`, `arm_mode`) and `: keepalive` comments.
- **Pushed and computed state.** State is broadcast only when the state, detects or settings files change. Two values are computed from the clock and never pushed:
  - Detect motion is computed as `now - last_motion <= 60 s`.
  - `online` turns false when the subscription is older than `max(timeout_sec + 180, 1500)` s.
- **Enums:**
  - `arm_mode`: `DISARMED`, `HOME_AND_GUARDING`, `AWAY_AND_GUARDING`.
  - `arm_state`: `DISARMED`, `ARMING`, `ARMED`.
  - `combined_alarm_state`: `NOT_ALARMING`, `PREALARMING`, `ALARMING`.
  - Guard `power.battery_health`: `OK`, `LOW`, `VERY_LOW`, `UNKNOWN`.
  - Detect `battery_health`: `OK`, `DEGRADED`, `LOW`, `CRITICAL`.
  - Detect `placement`: `DOOR`, `WINDOW`, `WALL`, `OBJECT`.
  - `tamper_state`: `CLEAR`, `TAMPERED`.
- **Arm, disarm and users:**
  - Arm with no `pin` is attributed to the first enabled user. Disarm without `pin` gives 400. A wrong pin gives 403 `{"ok": false, "outcome": "INVALID_PIN"}`.
  - The other outcomes are `PASSCODE_DISABLED`, `OUTSIDE_SCHEDULE`, `ALREADY_APPLIED`, `SUCCESS`, `FAILED` and `BLOCKED_BY_ISSUES`.
  - `POST /api/v1/users {name, pin, role}` returns 201 `{"user": {...}}`. The first user ever created gets `dict_key` 1, which upstream treats as the owner (no schedules allowed).
  - `PUT /api/v1/users/{id}` accepts `pin`. `DELETE /api/v1/users/{id}` refuses to delete the last user.
- **Supervisor (`home-assistant/supervisor` `main`, 2026-11-30):**
  - `GET http://supervisor/network/info` matches the V1 default-role pattern `^(?:|/.+/info)$` in `supervisor/api/middleware/security.py`. An app with `hassio_api: true` and the default role may call it.
  - `rating_security` in `supervisor/apps/utils.py` subtracts nothing for `hassio_api` with the default role.
  - Interfaces come from `interface_struct_v1`: `interface`, `type`, `enabled`, `connected`, `primary`, and `ipv4: {method, address: ["192.168.1.50/24"], gateway, ...}`.
- **Home Assistant test harness:**
  - `pytest-homeassistant-custom-component==0.13.375` installs Home Assistant 2026.10.4 and needs Python 3.14.
  - It blocks sockets: a fixture must request `socket_enabled` *in its own signature* before opening one, and only 127.0.0.1 is allowed.
  - It fails tests that leave threads behind, so the simulator must run as a **subprocess**. Started with `python -u`, the simulator answers a real aiohttp request from a test in 0.2 s (spike on 2026-11-30).
  - Blocking HTTP calls inside the event loop are rejected, so test helpers run blocking calls through `hass.async_add_executor_job`.
- **Home Assistant alarm panel:** `AlarmControlPanelEntity._attr_code_arm_required` defaults to **True**, and `check_code_arm_required` raises `ServiceValidationError` when no code is given. The entity must set it from the Guard option.

## Scope

**In:**
- App 0.1.1: LAN address auto-detection with an override, confirmation on the page, and drift reported as a FAULT.
- Simulator control surface, an empty (no Guard) mode, hardening, and new fixtures.
- Integration:
  - typed client;
  - config flow (Supervisor discovery, manual, reauth);
  - push coordinator.
- Entities:
  - alarm panel (arm home, arm away, disarm, panic trigger);
  - Guard binary sensors: tamper, mains power, connectivity, problem, battery low;
  - Guard battery level;
  - Detect binary sensors: door/window, motion with local expiry, tamper, connectivity, battery low;
  - Detect sensors: battery health and temperature;
  - App state sensor.
- Code-less arm and disarm through the "Home Assistant" service user, with an options flow (on/off, rotate) and a repair issue when the user is recreated.
- `contract/openapi.yaml` with a validation test.
- CI jobs for the integration tests, hassfest and HACS.

**Out (later plans):**
- From spec §6.2: config switches, selects and buttons; event entities; the last-change and countdown sensors; Guard ambient motion; firmware and voltage diagnostics.
- Tag devices, people mapping, structured actor and `changed_by` (plan 6).
- Diagnostics download, the websocket proxy for iOS and blueprints (plan 6).
- Reconfigure flow (plan 6).

## Rulings recorded while writing this plan

1. **Service user in plan 3.** The roadmap's plan 3 row puts the service user here, while spec §10 put it in Phase 4. The roadmap is the later decision. *Cost if wrong:* none, because the work is needed anyway.
2. **The service user is created only when the Guard already has a user.** On an unprovisioned app `GET /users` is empty, and the first user created becomes the owner (`dict_key` 1). *Cost if wrong:* code-less disarm stays unavailable until the Guard is enrolled, which is correct anyway.
3. **Arm also sends the service passcode** when no code is given, so history reads "Home Assistant" and not "Owner". *Cost if wrong:* attribution only.
4. **A 60 s consistency refresh** runs alongside the stream, because `online` staleness is never pushed. Motion expiry is computed locally from `last_motion_utc`. *Cost if wrong:* one local request a minute.
5. **One config entry, `unique_id = "secure_alarm_companion"`.** The manifest does **not** set `single_config_entry`. That flag would abort rediscovery before `async_step_hassio` runs, so a reinstalled app's new token could never reach the entry. *Cost if wrong:* a second manual entry is refused with `already_configured`.
6. **`hassio_api: true`** is added to the app, although spec §5.1 says "no `hassio_api`". Detection needs `/network/info`, and the Supervisor source shows it costs no rating points. The spec is updated in Task 10. *Cost if wrong:* revert one line and go back to manual entry.
7. **No SSE text fixture and no `expected_arm_time_ms`.** The SSE parser is tested with literal frames in upstream's format, and the integration's stream tests run against the live simulator. There is no countdown entity in the MVP. *Cost if wrong:* a fixture added in plan 6.
8. **No Guard ambient-motion entity.** The status carries no timestamp for it, and it is never pushed, so it would stick on. *Cost if wrong:* deferred to plan 4, where real recordings can show its timing.
9. **The OpenAPI test runs in the integration suite**, which has PyYAML, and gains jsonschema. *Cost if wrong:* none.
10. **HACS validation ignores `brands`**, because a new custom integration has no brand entry. If the action fails only on repository metadata (description, topics, issues), the implementer adds those check names to `ignore` and records them in the task report. *Cost if wrong:* the catalogue listing is deferred to plan 9 anyway.

---

## File structure

```
app/secure_alarm_companion/
  config.yaml                         # Task 1: version 0.1.1, hassio_api: true
  translations/en.yaml  DOCS.md       # Task 1
  controller/sac_controller/
    __init__.py                       # Task 1: __version__ = "0.1.1"
    host_address.py                   # Task 1 (new): pick_ipv4, fetch_network_info, HostResolver
    options.py  lifecycle.py  controller.py  server.py  main.py  page.html   # Task 1
contract/
  simulator/fixtures.py  sim_gateway.py  harness.py  __main__.py  control.py(new)  # Task 2
  record.py  fixtures/*.json          # Task 2
  openapi.yaml                        # Task 9 (new)
custom_components/__init__.py         # Task 3 (empty; makes the package importable in tests)
custom_components/secure_alarm_companion/
  manifest.json  const.py  api.py     # Task 3
  coordinator.py  __init__.py         # Task 4 (AppStateCoordinator added in Task 7)
  config_flow.py  strings.json  translations/en.json   # Task 5 (extended in 6, 7, 8)
  entity.py  mapping.py  alarm_control_panel.py        # Task 6
  binary_sensor.py  sensor.py         # Task 7
  service_user.py                     # Task 8
hacs.json                             # Task 5
requirements-integration.txt          # Task 3
tests/integration/                    # Task 3+ (no __init__.py: its own rootdir)
  pytest.ini  conftest.py  test_api.py  test_coordinator.py  test_config_flow.py
  test_alarm_panel.py  test_sensors.py  test_service_user.py  test_openapi.py
.github/workflows/ci.yml              # Tasks 3 and 5
docs/decisions/0005-host-address-detection.md      # Task 1
docs/decisions/0006-integration-mvp.md             # Task 10
docs/superpowers/plans/2026-11-30-plan-3-results.md # Task 10
```

---

### Task 1: App 0.1.1 — detect the LAN address

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/host_address.py`
- Create: `tests/app/test_host_address.py`
- Create: `docs/decisions/0005-host-address-detection.md`
- Modify:
  - `app/secure_alarm_companion/controller/sac_controller/options.py` (`advertise_host_problem` message)
  - `app/secure_alarm_companion/controller/sac_controller/lifecycle.py` (`derive_state` drift rule)
  - `app/secure_alarm_companion/controller/sac_controller/controller.py` (constructor, `provision`, `refresh`)
  - `app/secure_alarm_companion/controller/sac_controller/server.py` (optional `advertise_host` in the provision body)
  - `app/secure_alarm_companion/controller/sac_controller/main.py` (wire detection)
  - `app/secure_alarm_companion/controller/sac_controller/page.html` (confirmation line)
  - `app/secure_alarm_companion/controller/sac_controller/__init__.py` (`__version__ = "0.1.1"`)
  - `app/secure_alarm_companion/config.yaml` (`version: "0.1.1"`, add `hassio_api: true`)
  - `app/secure_alarm_companion/translations/en.yaml`, `app/secure_alarm_companion/DOCS.md`, `README.md`
  - Tests: `tests/app/test_controller.py`, `tests/app/test_lifecycle.py`, `tests/app/test_paths_options.py`, `tests/app/test_server.py`

**Interfaces:**
- Produces `sac_controller.host_address`:
  - `pick_ipv4(network_info: dict) -> str | None`
  - `fetch_network_info(token: str, *, url: str = NETWORK_INFO_URL, timeout: float = 5) -> dict | None`
  - `HostChoice(host: str, source: str)`, where `source` is `"option"`, `"detected"` or `"none"`.
  - `HostResolver(options_loader, detect, *, clock=time.monotonic, ttl_s=60.0)`, callable and returning `HostChoice`.
- `Controller.__init__` gains `detect_host: Callable[[], Optional[str]] = lambda: None`.
- `Controller.provision(guard_node_id, fabric_id, advertise_host: Optional[str] = None)` raises `HostMismatch` (409) when a confirmed host differs from the current one.
- The `/controller/v1/state` snapshot gains `advertise_host_source`: `"recorded"`, `"option"`, `"detected"` or `"none"`. Plan 3's integration reads only `state` and `problems`.

- [ ] **Step 1: Write the failing tests for `host_address`**

`tests/app/test_host_address.py`:

```python
import json

from sac_controller.host_address import HostChoice, HostResolver, fetch_network_info, pick_ipv4
from sac_controller.options import Options


def iface(name, *, primary=False, enabled=True, connected=True, addresses=("192.168.1.50/24",)):
    return {"interface": name, "type": "ethernet", "enabled": enabled, "connected": connected,
            "primary": primary, "ipv4": {"method": "auto", "address": list(addresses),
                                          "gateway": "192.168.1.1"}}


def info(*interfaces):
    return {"result": "ok", "data": {"interfaces": list(interfaces)}}


def test_primary_interface_wins():
    payload = info(iface("wlan0", addresses=("10.0.0.9/24",)), iface("end0", primary=True))
    assert pick_ipv4(payload) == "192.168.1.50"


def test_falls_back_to_any_connected_interface():
    payload = info(iface("end0", connected=False), iface("wlan0", addresses=("10.0.0.9/24",)))
    assert pick_ipv4(payload) == "10.0.0.9"


def test_skips_loopback_link_local_and_garbage():
    payload = info(iface("end0", primary=True,
                         addresses=("127.0.0.1/8", "169.254.3.4/16", "nonsense", "192.168.1.7/24")))
    assert pick_ipv4(payload) == "192.168.1.7"


def test_nothing_usable():
    assert pick_ipv4({}) is None
    assert pick_ipv4(info()) is None
    assert pick_ipv4(info(iface("end0", enabled=False, primary=True))) is None
    assert pick_ipv4({"data": {"interfaces": [{"ipv4": None, "enabled": True, "connected": True}]}}) is None


def test_fetch_network_info_sends_the_token(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(info(iface("end0", primary=True))).encode()

    def fake_urlopen(req, timeout):
        seen["auth"] = req.get_header("Authorization")
        seen["url"] = req.full_url
        return Resp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert pick_ipv4(fetch_network_info("tok")) == "192.168.1.50"
    assert seen == {"auth": "Bearer tok", "url": "http://supervisor/network/info"}


def test_fetch_network_info_failure_is_none(monkeypatch, caplog):
    def boom(req, timeout):
        raise OSError("refused")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert fetch_network_info("secret-token") is None
    assert "secret-token" not in caplog.text


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_resolver_prefers_the_override():
    calls = []
    r = HostResolver(lambda: Options("10.1.1.1", "info"), lambda: calls.append(1) or "192.168.1.50")
    assert r() == HostChoice("10.1.1.1", "option")
    assert calls == []


def test_resolver_detects_and_caches():
    clock, calls = Clock(), []

    def detect():
        calls.append(1)
        return "192.168.1.50"

    r = HostResolver(lambda: Options("", "info"), detect, clock=clock, ttl_s=60)
    assert r() == HostChoice("192.168.1.50", "detected")
    clock.t = 59
    r()
    assert len(calls) == 1
    clock.t = 61
    r()
    assert len(calls) == 2


def test_resolver_keeps_last_good_answer_and_survives_errors():
    clock = Clock()
    answers = iter(["192.168.1.50", None])

    def detect():
        value = next(answers, "boom")
        if value == "boom":
            raise RuntimeError("supervisor down")
        return value

    r = HostResolver(lambda: Options("", "info"), detect, clock=clock, ttl_s=1)
    assert r().host == "192.168.1.50"
    clock.t = 2
    assert r() == HostChoice("192.168.1.50", "detected")  # None keeps the last answer
    clock.t = 4
    assert r() == HostChoice("192.168.1.50", "detected")  # an exception does too


def test_resolver_none():
    r = HostResolver(lambda: Options("", "info"), lambda: None)
    assert r() == HostChoice("", "none")
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/app/test_host_address.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'sac_controller.host_address'`.

- [ ] **Step 3: Implement `host_address.py`**

```python
"""Find this Home Assistant host's LAN IPv4 address through the Supervisor (ADR 0005).

The app runs on the Supervisor's bridge network, so the host's LAN address is
not visible inside the container. GET /network/info is allowed for an app with
hassio_api: true and the default role (Supervisor security.py, V1 pattern
"/.+/info").
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from .options import Options

log = logging.getLogger("sac.host")
NETWORK_INFO_URL = "http://supervisor/network/info"


def pick_ipv4(network_info: dict) -> Optional[str]:
    """Return the first usable IPv4 address, primary interface first."""
    data = network_info.get("data") if isinstance(network_info, dict) else None
    interfaces = data.get("interfaces") if isinstance(data, dict) else None
    if not isinstance(interfaces, list):
        return None
    usable = [i for i in interfaces
              if isinstance(i, dict) and i.get("enabled") and i.get("connected")]
    usable.sort(key=lambda i: not i.get("primary"))  # stable: primary first, then API order
    for iface in usable:
        ipv4 = iface.get("ipv4")
        if not isinstance(ipv4, dict):
            continue
        for addr in ipv4.get("address") or []:
            try:
                ip = ipaddress.IPv4Interface(str(addr)).ip
            except ValueError:
                continue
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
                continue
            return str(ip)
    return None


def fetch_network_info(token: str, *, url: str = NETWORK_INFO_URL,
                       timeout: float = 5) -> Optional[dict]:
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read())
    except (OSError, ValueError, http.client.HTTPException) as err:
        if isinstance(err, urllib.error.HTTPError):
            err.close()
        log.warning("cannot read the host's network info: %s", type(err).__name__)
        return None
    return body if isinstance(body, dict) else None


@dataclass(frozen=True)
class HostChoice:
    host: str    # "" when unknown
    source: str  # "option", "detected" or "none"


class HostResolver:
    """The advertise_host override if set, else the detected address (cached for ttl_s)."""

    def __init__(self, options_loader: Callable[[], Options], detect: Callable[[], Optional[str]],
                 *, clock: Callable[[], float] = time.monotonic, ttl_s: float = 60.0):
        self._options_loader = options_loader
        self._detect = detect
        self._clock = clock
        self._ttl = ttl_s
        self._cached: Optional[str] = None
        self._checked_at: Optional[float] = None

    def __call__(self) -> HostChoice:
        override = self._options_loader().advertise_host
        if override:
            return HostChoice(override, "option")
        now = self._clock()
        if self._checked_at is None or now - self._checked_at >= self._ttl:
            self._checked_at = now
            try:
                found = self._detect()
            except Exception as err:  # never let detection break the lifecycle loop
                log.warning("address detection failed: %s", type(err).__name__)
                found = None
            if found:
                self._cached = found
        return HostChoice(self._cached, "detected") if self._cached else HostChoice("", "none")
```

- [ ] **Step 4: Run the `host_address` tests**

Run: `.venv/bin/python -m pytest tests/app/test_host_address.py -q`
Expected: PASS (10 tests).

- [ ] **Step 5: Update the lifecycle, options, controller and server tests to the new behaviour**

In `tests/app/test_lifecycle.py`, replace `test_derive_unprovisioned_reports_missing_host` and the first assertion of `test_derive_faults`, and add a test:

```python
def test_derive_unprovisioned_reports_missing_host():
    state, problems = derive_state(provisioning=None, advertise_host="", staged=False,
                                   enrolled=False, tunnel_problems=[])
    assert state is State.UNPROVISIONED
    assert len(problems) == 1 and "could not be detected" in problems[0]


def test_derive_unknown_current_host_is_not_drift():
    # Detection briefly failing after provisioning must not FAULT a working system.
    kw = dict(provisioning=PROV, advertise_host="", staged=True, tunnel_problems=[])
    assert derive_state(enrolled=True, **kw) == (State.ENROLLED, [])
```

and, inside `test_derive_faults`:

```python
    state, problems = derive_state(**{**base, "advertise_host": "192.168.1.99"})
    assert state is State.FAULT and "re-enrol" in problems[0] and "192.168.1.99" in problems[0]
```

In `tests/app/test_paths_options.py`, change the `""` assertion in `test_advertise_host_problem`:

```python
    assert "not set" in advertise_host_problem("") and "could not be detected" in advertise_host_problem("")
```

In `tests/app/test_controller.py`:
- Change `make()` so it takes a detected host and passes it through:
  ```python
  def make(layout, tmp_path, *, host="192.168.1.20", detected=None, tunnel=good_tunnel,
           health=lambda: {"guard_connected": False}):
  ```
  and add `detect_host=lambda: detected,` to the `Controller(...)` call.
- In `test_unprovisioned_snapshot`, replace the version assertion with `assert snap["version"] == "0.1.1"`.
- Add `HostMismatch` to the `from sac_controller.controller import ...` line.
- Append these tests:

```python
def test_detected_host_is_used_when_no_override(layout, tmp_path):
    c, _, _, pki_calls = make(layout, tmp_path, host="", detected="192.168.1.50")
    snap = c.refresh()
    assert snap["state"] == "UNPROVISIONED" and snap["problems"] == []
    assert snap["advertise_host"] == "192.168.1.50" and snap["advertise_host_source"] == "detected"
    c.provision("18b430000000a001", FABRIC, advertise_host="192.168.1.50")
    assert pki_calls == ["192.168.1.50"]
    assert c.refresh()["advertise_host_source"] == "recorded"


def test_confirmed_host_must_match(layout, tmp_path):
    c, *_ = make(layout, tmp_path, host="", detected="192.168.1.50")
    with pytest.raises(HostMismatch):
        c.provision("18b430000000a001", FABRIC, advertise_host="192.168.1.51")
    assert provisioning.load(layout) is None


def test_nothing_detected_blocks_provisioning(layout, tmp_path):
    c, *_ = make(layout, tmp_path, host="", detected=None)
    assert "could not be detected" in c.refresh()["problems"][0]
    with pytest.raises(NotReady):
        c.provision("18b430000000a001", FABRIC)


def test_detected_drift_faults(layout, tmp_path):
    state = {"ip": "192.168.1.50"}
    c, *_ = make(layout, tmp_path, host="")
    c._resolver._detect = lambda: state["ip"]  # same object the controller consults
    c.provision("18b430000000a001", FABRIC)
    state["ip"] = "192.168.1.77"
    c._resolver._checked_at = None  # expire the 60 s cache
    snap = c.refresh()
    assert snap["state"] == "FAULT" and "192.168.1.77" in snap["problems"][0]
    assert snap["advertise_host"] == "192.168.1.50"
```

In `tests/app/test_server.py`:
- Give the `serve` fixture's `start` a `detected=None` parameter and pass `detect_host=lambda: detected` to `Controller(...)`.
- Add:

```python
def test_provision_with_mismatched_host_is_409(serve):
    url = serve(ingress=True, host="", detected="192.168.1.50") + "/controller/v1/provision"
    body = {"guard_node_id": "18b430000000a001", "fabric_id": "0011223344556677"}
    status, _, text = call(url, "POST", {**body, "advertise_host": "192.168.1.51"})
    assert status == 409 and "192.168.1.50" in json.loads(text)["error"]
    status, _, text = call(url, "POST", {**body, "advertise_host": 7})
    assert status == 400 and "advertise_host must be a string" in json.loads(text)["error"]
    status, _, text = call(url, "POST", {**body, "advertise_host": "192.168.1.50"})
    assert status == 200 and json.loads(text)["advertise_host"] == "192.168.1.50"
```

- [ ] **Step 6: Run the app suite and see the new tests fail**

Run: `.venv/bin/python -m pytest tests/app -q`
Expected: FAIL. The new tests fail on `detect_host` / `HostMismatch` / `advertise_host_source` / the new messages. Everything else passes.

- [ ] **Step 7: Implement the controller changes**

`options.py`: replace the `if not host:` branch of `advertise_host_problem`:

```python
    if not host:
        return ("advertise_host is not set and this host's LAN address could not be detected. "
                "Set Advertised host in the app's Configuration tab (turn on \"Show unused "
                "optional configuration options\"), then restart the app.")
```

`lifecycle.py`: replace the drift block in `derive_state`:

```python
    if advertise_host and provisioning.advertise_host != advertise_host:
        return State.FAULT, [
            f"This host's address is now {advertise_host!r}, but the Guard was set up to connect "
            f"to {provisioning.advertise_host!r}, so it cannot reach this app. Give the host its "
            "old address back (a DHCP reservation in your router keeps it fixed), or re-enrol "
            "the Guard (re-enrolment arrives in a later version)."
        ]
```

`controller.py`:
- Add `from .host_address import HostChoice, HostResolver`.
- Add the exception class after `NotReady`:
  ```python
  class HostMismatch(ProvisionError):
      status = 409
  ```
- Add `detect_host: Callable[[], Optional[str]] = lambda: None` to `__init__` and store `self._resolver = HostResolver(options_loader, detect_host, clock=clock)`. Keep `self._options_loader`, because tests use it.
- In `provision`, change the signature to `def provision(self, guard_node_id: str, fabric_id: str, advertise_host: Optional[str] = None) -> dict:`.
- Replace the two lines that read the option, and the `problem` check after them, with:

```python
            choice = self._resolver()
            host = choice.host
            problem = advertise_host_problem(host)
            if problem:
                raise NotReady(problem)
            if advertise_host is not None and advertise_host != host:
                raise HostMismatch(
                    f"This host's address is now {host!r}, not {advertise_host!r}. "
                    "Reload the page, check the address and try again.")
```

`provision` runs under `self._lock`, and `self._resolver()` can do network I/O at most once a minute. That is accepted here: provisioning is rare and the resolver times out after 5 s.

In `refresh`, replace `opts = self._options_loader()` with `choice: HostChoice = self._resolver()  # may do I/O: no lock held`. Then:
- pass `advertise_host=choice.host` to `derive_state`;
- build the snapshot's host fields as:

```python
                "advertise_host": record.advertise_host if record else choice.host,
                "advertise_host_source": "recorded" if record else choice.source,
```

`server.py`: in `do_POST`, after reading `node` and `fabric`:

```python
                host = body.get("advertise_host")
                if host is not None and not isinstance(host, str):
                    raise InvalidRequest("advertise_host must be a string")
                return self._json(HTTPStatus.OK, controller.provision(node, fabric, advertise_host=host))
```

`main.py`:
- Import `from . import discovery, host_address, staging`.
- Before building the `Controller`, add:

```python
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")

    def detect_host() -> str | None:
        if not supervisor_token:
            return None  # outside the Supervisor (container.sh): only the override applies
        return host_address.pick_ipv4(host_address.fetch_network_info(supervisor_token) or {})
```

- Pass `detect_host=detect_host` to `Controller(...)`.
- Delete the later duplicate `supervisor_token = os.environ.get("SUPERVISOR_TOKEN")` line.

`__init__.py`: `__version__ = "0.1.1"`.

- [ ] **Step 8: Update the page**

In `page.html`, add a paragraph inside the form, before the button:

```html
  <p id="hostconfirm" class="note"></p>
```

In `render(s)`, after setting `$("host")`, add:

```javascript
  const src = { detected: "detected automatically", option: "set in the app options" }[s.advertise_host_source];
  $("hostconfirm").textContent = s.advertise_host
    ? `The Guard will be told to connect to ${s.advertise_host} (${src}). Make sure this address never changes: reserve it in your router.`
    : "This host's address is unknown, so the Guard cannot be set up yet.";
  $("provision").querySelector("button").disabled = !s.advertise_host;
  window.currentHost = s.advertise_host;
```

In the submit handler's body, send the confirmed address:

```javascript
    body: JSON.stringify({ guard_node_id: f.get("guard_node_id"), fabric_id: f.get("fabric_id"),
                           advertise_host: window.currentHost }),
```

- [ ] **Step 9: Update the app config, translations and docs**

`config.yaml`: `version: "0.1.1"`, and add `hassio_api: true` directly after `discovery:` and its list item.

`translations/en.yaml`, `configuration.advertise_host`:

```yaml
  advertise_host:
    name: Advertised host (override)
    description: >-
      Leave empty: the app detects this host's LAN address. Set it only if the
      detected address is wrong, for example on a host with several networks.
      Changing it after setup means re-enrolling the Guard.
```

`DOCS.md`, section "Before you start": replace its paragraph with:

```markdown
Give the Home Assistant host a fixed LAN IP address, for example with a DHCP reservation in your router. The app detects this address and shows it on its page before setup; the Guard is told to connect to it. If the address later changes, the app page shows a fault.

Only if the detected address is wrong (for example on a host with several networks), set *Advertised host (override)* in the app configuration. It is hidden until you turn on *Show unused optional configuration options*.
```

`README.md`, "Install (development)": replace step 3 with:

```markdown
3. Give the host a fixed LAN IP (a DHCP reservation). The app detects it; set *Advertised host (override)* only if the app page shows the wrong address.
```

- [ ] **Step 10: Write ADR 0005**

`docs/decisions/0005-host-address-detection.md`:

```markdown
# 0005 — Detect the host's LAN address

Date: 2026-11-30. Status: accepted.

## Context

The Guard is given the address of this app inside the signed service config. In 0.1.0 the user had to type it into the `advertise_host` option. Home Assistant hides optional options without a default, so the field was hard to find, and a wrong value means re-enrolling the Guard.

## Decision

- The controller asks the Supervisor for `GET /network/info` and uses the first IPv4 address of the primary, enabled, connected interface (falling back to any connected interface). Loopback, link-local and unspecified addresses are skipped.
- `advertise_host` stays as an override. When set, it wins and detection does not run.
- Detection runs at most once a minute. A failed detection keeps the last good answer.
- The page shows "The Guard will be told to connect to X" and the provision request carries X. A mismatch answers 409, so the Guard never gets an address the user did not see.
- After provisioning, the current address is compared with the recorded one. A difference is a FAULT that says what changed. An unknown current address (Supervisor briefly unreachable) is not a FAULT.

## Consequences

- `config.yaml` gains `hassio_api: true`. The default role allows `/network/info` (V1 pattern `^(?:|/.+/info)$` in `supervisor/api/middleware/security.py`), and `rating_security` (`supervisor/apps/utils.py`) subtracts nothing for it. Checked against Supervisor `main` on 2026-11-30.
- Outside the Supervisor (`app/tests/container.sh`) there is no token, so only the override applies; the container test keeps setting it.
- Detection does not make the address fixed. The docs still ask for a DHCP reservation.
```

- [ ] **Step 11: Run the app suite**

Run: `.venv/bin/python -m pytest tests/app -q`
Expected: PASS. The count is 118 plus the new tests.

- [ ] **Step 12: Run the container test if the Mac Mini is reachable**

Run:
- `rsync -a --delete --exclude .venv --exclude .venv-ha ./ timmead@192.168.1.225:~/sac-build/`
- then `ssh timmead@192.168.1.225 'cd ~/sac-build && docker build -f app/secure_alarm_companion/Dockerfile -t sac-dev:local . && app/tests/smoke.sh sac-dev:local && app/tests/container.sh sac-dev:local'`

Expected: `SMOKE-OK` and `CONTAINER-OK`. If the host is unreachable, say so in the report: CI runs both on the pull request.

- [ ] **Step 13: Commit**

```bash
git add app/secure_alarm_companion tests/app docs/decisions/0005-host-address-detection.md README.md
git commit -m "feat(app): detect the host's LAN address; advertise_host becomes an override (0.1.1)"
```

---

### Task 2: Simulator — control port, empty mode, hardening, new fixtures

**Files:**
- Create: `contract/simulator/control.py`
- Modify:
  - `contract/simulator/fixtures.py` (`guard_snapshot`, `detects_snapshot` parameters)
  - `contract/simulator/sim_gateway.py` (`set_guard`, `set_detect`, `provision`, command hardening, delta cap, lock)
  - `contract/simulator/harness.py` (`empty` mode, `gateway` property, safe `stop`, module cleanup)
  - `contract/simulator/__main__.py` (`--control-port`, `--workdir`, `--empty`, SIGTERM, flushed output)
  - `contract/record.py` (new fixtures)
- Create fixtures:
  - `contract/fixtures/status_prealarming.json`
  - `contract/fixtures/status_alarming.json`
  - `contract/fixtures/status_offline.json`
  - `contract/fixtures/users_two.json`
  - `contract/fixtures/create_user.json`
- Test: `tests/contract/test_simulator.py`, `tests/contract/test_fixtures.py`

**Interfaces:**
- `SimGateway.set_guard(*, alarm: int | None = None, online: bool | None = None, ac_present: bool | None = None) -> None`. For `alarm`, 1 is `NOT_ALARMING`, 2 is `PREALARMING` and 3 is `ALARMING`.
- `SimGateway.set_detect(*, open: bool | None = None, motion: bool | None = None, tamper: bool | None = None) -> None`.
- `SimGateway.provision() -> None`: writes the Guard state, Detect state and settings files of an `empty` simulator.
- `Simulator(workdir, port=0, exit_delay_s=0.5, empty=False)` and `Simulator.gateway`.
- The command line is `python -u -m contract.simulator --port P --control-port C --workdir DIR [--empty] [--exit-delay S]`. The token is in `DIR/accounts/api-token`.
- The control port takes `POST /sim/guard` with a JSON body of `set_guard` keyword arguments, `POST /sim/detect` likewise, and `POST /sim/provision` with `{}`. Each answers 200 `{"ok": true}`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/contract/test_simulator.py`. Reuse its existing `call`/`wait` helpers; if it has none, add these two:

```python
import json
import time
import urllib.request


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
```

Then the tests (use the module's simulator fixture; if it has none, build `Simulator(tmp_path)`, call `start()`, and `stop()` in a `finally`):

```python
def test_alarm_states(sim):
    sim.gateway.set_guard(alarm=2)
    _until(lambda: _get(sim, "/api/v1/status")[1]["combined_alarm_state"] == "PREALARMING")
    sim.gateway.set_guard(alarm=3)
    _until(lambda: _get(sim, "/api/v1/status")[1]["combined_alarm_state"] == "ALARMING")
    sim.gateway.set_guard(alarm=1)
    _until(lambda: _get(sim, "/api/v1/status")[1]["combined_alarm_state"] == "NOT_ALARMING")


def test_offline_and_mains(sim):
    sim.gateway.set_guard(online=False, ac_present=False)
    st = _until(lambda: (s := _get(sim, "/api/v1/status")[1]) if not s["online"] else None)
    assert st["power"]["ac_present"] is False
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
               if x["open_close_state"] == "OPEN" else None)
    assert d["motion_detected"] is True and d["tamper_state"] == "CLEAR"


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
    finally:
        proc.terminate()
        assert proc.wait(10) == 0  # SIGTERM is a clean exit
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/contract -q`
Expected: the new tests FAIL (`AttributeError: 'SimGateway' object has no attribute 'set_guard'`, `unexpected keyword argument 'empty'`, and so on). The existing tests pass.

- [ ] **Step 3: Extend the fixtures**

In `contract/simulator/fixtures.py`, add these markers beside `_ARM_DISARMED`:

```python
# Value markers inside GUARD_NOTIFY_HEX / DETECT_NOTIFY_HEX (each must occur exactly once).
_ALARM_FIELD = "350a20010120041e1818"          # SecurityAlarming: field 1 = 1 (NOT_ALARMING)
_AC_PRESENT = "350a2005012006011818"           # ACPowerSource: field 5 = 1 (present)
_DETECT_OPEN = "27020400000000000000350a2001021818"    # OpenClose: field 1 = 2 (OPEN)
_DETECT_TAMPER_CLEAR = "27020300000000000000350a2001011818"  # Tamper: field 1 = 1 (CLEAR)
OLD_UTC = "2020-01-01T00:00:00Z"               # a motion time far outside the 60 s window
```

Replace `guard_snapshot`:

```python
def guard_snapshot(mode: int = 1, state: int = 1, recent_deltas: list | None = None, *,
                   alarm: int = 1, online: bool = True, ac_present: bool = True) -> dict:
    """Guard WDM state file content with the given arm, alarm, power and online state."""
    now = utc_now()
    for marker in (_ARM_DISARMED, _ALARM_FIELD, _AC_PRESENT):
        assert GUARD_NOTIFY_HEX.count(marker) == 1, marker
    ac_hex = _AC_PRESENT if ac_present else "350a2005002006011818"  # field 5: 1 present, 0 absent
    notify = (GUARD_NOTIFY_HEX
              .replace(_ARM_DISARMED, f"2001{mode:02x}2003{state:02x}")
              .replace(_ALARM_FIELD, f"350a2001{alarm:02x}20041e1818")
              .replace(_AC_PRESENT, ac_hex))
    return {
        "guard_node_id": GUARD_NODE_ID,
        "service_endpoint_id": "18b4300200000003",
        "subscription_id": "0000000000001001",
        "key_id": "0x2e2f",
        "timeout_sec": 120,
        "subscribed_at_utc": now,
        "last_notify_utc": now,
        # upstream: online = controller_recognized and fresh and counter_sub_confirmed
        "counter_sub_confirmed": online,
        "initial_notifys": [{"seq": 1, "ts_utc": now, "hex": notify}],
        "recent_deltas": list(recent_deltas or []),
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
```

Replace `detects_snapshot`. The motion event in `DETECT_NOTIFY_HEX` has no timestamp of its own, so upstream dates it from the packet's `ts_utc`.

```python
def detects_snapshot(*, open: bool = True, motion: bool = True, tamper: bool = False) -> dict:
    now = utc_now()
    for marker in (_DETECT_OPEN, _DETECT_TAMPER_CLEAR):
        assert DETECT_NOTIFY_HEX.count(marker) == 1, marker
    notify = (DETECT_NOTIFY_HEX
              .replace(_DETECT_OPEN, _DETECT_OPEN[:-6] + ("02" if open else "01") + "1818")
              .replace(_DETECT_TAMPER_CLEAR,
                       _DETECT_TAMPER_CLEAR[:-6] + ("02" if tamper else "01") + "1818"))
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
                "initial_notifys": [{"seq": 1, "ts_utc": now if motion else OLD_UTC,
                                     "hex": notify}],
                "recent_deltas": [],
            }
        }
    }
```

If a marker or `OLD_UTC` does not produce the expected decoded value (the tests in Step 1 decide), read upstream's decoder in `.upstream/server/owner-service/wyse_guard_api.py`:
- lines 2040–2170 for Detects;
- lines 2260–2330 for the Guard.

Correct the marker there. Do not change upstream.

- [ ] **Step 4: Extend the gateway**

In `contract/simulator/sim_gateway.py`:
- Add `MAX_DELTAS = 50` under `KEEPALIVE_S`.
- In `__init__`, add:
  ```python
          self._lock = threading.Lock()
          self._guard = {"alarm": 1, "online": True, "ac_present": True}
          self._detect = {"open": True, "motion": True, "tamper": False}
          self._provisioned = True
  ```
- Replace `seed`, `_write_state` and `_handle_command`, and add `set_guard`, `set_detect` and `provision`:

```python
    def seed(self, *, empty: bool = False) -> None:
        """Write the initial files. empty=True models an unprovisioned app: no files at all."""
        self._provisioned = not empty
        if not empty:
            self.provision()

    def provision(self) -> None:
        with self._lock:
            self._provisioned = True
            atomic_write_json(self.settings_file, fixtures.settings())
            atomic_write_json(self.detects_file, fixtures.detects_snapshot(**self._detect))
            self._write_state_locked()

    def set_guard(self, *, alarm: int | None = None, online: bool | None = None,
                  ac_present: bool | None = None) -> None:
        with self._lock:
            for key, value in (("alarm", alarm), ("online", online), ("ac_present", ac_present)):
                if value is not None:
                    self._guard[key] = value
            self._write_state_locked()

    def set_detect(self, *, open: bool | None = None, motion: bool | None = None,
                   tamper: bool | None = None) -> None:
        with self._lock:
            for key, value in (("open", open), ("motion", motion), ("tamper", tamper)):
                if value is not None:
                    self._detect[key] = value
            atomic_write_json(self.detects_file, fixtures.detects_snapshot(**self._detect))

    def _write_state(self) -> None:
        with self._lock:
            self._write_state_locked()

    def _write_state_locked(self) -> None:
        if not self._provisioned:
            return
        atomic_write_json(self.state_file, fixtures.guard_snapshot(
            self._mode, self._state, self._deltas, **self._guard))
        self._last_write = time.monotonic()

    def _handle_command(self) -> None:
        try:
            cmd = json.loads(self.command_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # half-written; retry on the next tick
        self.command_file.unlink(missing_ok=True)
        try:
            if cmd.get("profile_id") == ARM_PROFILE:
                args = cmd["args_tlv_hex"]
                self._actor = parse_arm_actor(args)
                self._apply_arm(int(args[6:8], 16))
            result_id = cmd["id"]
        except (KeyError, TypeError, ValueError) as err:
            print(f"[sim-gateway] ignoring malformed command: {type(err).__name__}", flush=True)
            return
        atomic_write_json(
            self.result_file,
            {
                "id": result_id,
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
```

- In `_record_event`, after the `append`, add `del self._deltas[:-MAX_DELTAS]`.
- In `_loop`, wrap the body of the `while` in `try: ... except Exception as err: print(f"[sim-gateway] loop error: {err}", flush=True)`, so one bad tick never ends the thread.
- `_apply_arm` keeps calling `self._write_state()`, which now takes the lock.

- [ ] **Step 5: Harness, control server and command line**

`contract/simulator/harness.py`:
- In `load_upstream_api`, wrap `spec.loader.exec_module(module)` in `try: ... except BaseException: sys.modules.pop("wyse_guard_api", None); raise`.
- Add `empty: bool = False` to `Simulator.__init__` and store it.
- Call `self._gateway.seed(empty=self._empty)`.
- Add the property:
  ```python
      @property
      def gateway(self) -> SimGateway:
          return self._gateway
  ```
- Replace `stop` with:

```python
    def stop(self) -> None:
        if self._ctx is not None:
            self._ctx.stop()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._gateway is not None:
            self._gateway.stop()
```

Upstream's `GuardApiContext` must tolerate a missing state file at start. The empty-state probe on 2026-11-30 showed that it does.

`contract/simulator/control.py`:

```python
"""Tiny HTTP control surface for a simulator run as a subprocess (tests only)."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .sim_gateway import SimGateway


def start_control(gateway: SimGateway, port: int) -> ThreadingHTTPServer:
    routes = {"/sim/guard": gateway.set_guard, "/sim/detect": gateway.set_detect,
              "/sim/provision": lambda: gateway.provision()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):  # noqa: N802
            action = routes.get(self.path)
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if action is None:
                    raise KeyError(self.path)
                action(**body)
                status, payload = 200, {"ok": True}
            except Exception as err:  # report, never crash the simulator
                status, payload = 400, {"ok": False, "error": f"{type(err).__name__}: {err}"}
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, name="sim-control", daemon=True).start()
    return server
```

`contract/simulator/__main__.py`:

```python
"""Run the simulator by hand or from tests.

python -u -m contract.simulator [--port 8420] [--control-port 0] [--workdir DIR] [--empty]
The API token is written to DIR/accounts/api-token.
"""
import argparse
import signal
import tempfile
import threading
from pathlib import Path

from . import Simulator
from .control import start_control
from .fixtures import OWNER_PIN

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=8420)
parser.add_argument("--control-port", type=int, default=None)
parser.add_argument("--exit-delay", type=float, default=5.0)
parser.add_argument("--workdir", type=Path, default=None)
parser.add_argument("--empty", action="store_true", help="start with no Guard (unprovisioned app)")
args = parser.parse_args()

stop = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: stop.set())
signal.signal(signal.SIGINT, lambda *_: stop.set())

with tempfile.TemporaryDirectory(prefix="sac-sim-") as tmp:
    workdir = args.workdir or Path(tmp)
    sim = Simulator(workdir, port=args.port, exit_delay_s=args.exit_delay, empty=args.empty)
    sim.start()
    control = start_control(sim.gateway, args.control_port) if args.control_port is not None else None
    print(f"Simulator: {sim.base_url}\nToken:     {sim.token}\nOwner PIN: {OWNER_PIN}", flush=True)
    if control is not None:
        print(f"Control:   http://127.0.0.1:{control.server_address[1]}", flush=True)
    stop.wait()
    if control is not None:
        control.shutdown()
    sim.stop()
```

- [ ] **Step 6: Record the new fixtures**

In `contract/record.py`, inside `record_all`, after `captured["history.json"] = ...`, add:

```python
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
```

and the helpers beside `_wait`:

```python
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
```

Upstream caches status for 10 s keyed on the file signature. Writing the file changes the signature, so a write refreshes the cache. If a wait still times out, write the file a second time 50 ms later: `mtime_ns` can be identical within one tick.

Run: `.venv/bin/python -m contract.record`
Expected: prints `wrote contract/fixtures/<name>` for 17 files, the 12 existing ones plus the 5 new ones. `git diff --stat contract/fixtures` must show **no change** to the existing 12 files, because this task does not change their content.

If `tests/contract/test_fixtures.py` hard-codes the fixture list, add the five new names to it.

- [ ] **Step 7: Run the contract suite**

Run: `.venv/bin/python -m pytest tests/contract -q`
Expected: PASS, including the drift test.

- [ ] **Step 8: Commit**

```bash
git add contract tests/contract
git commit -m "feat(contract): simulator control port, empty mode, alarm/offline/Detect fixtures, hardening"
```

---

### Task 3: Integration package, API client and test harness

**Files:**
- Create:
  - `custom_components/__init__.py` (empty)
  - `custom_components/secure_alarm_companion/manifest.json`
  - `custom_components/secure_alarm_companion/const.py`
  - `custom_components/secure_alarm_companion/api.py`
  - `custom_components/secure_alarm_companion/__init__.py` (setup stub, replaced in Task 4)
  - `requirements-integration.txt`
  - `tests/integration/pytest.ini`
  - `tests/integration/conftest.py`
  - `tests/integration/test_api.py`
- Modify:
  - `pyproject.toml` (keep the 3.10 suite out of `tests/integration`)
  - `.gitignore` (`.venv-ha/`)
  - `.github/workflows/ci.yml` (`integration` job)

**Interfaces:**
- Produces `api.py`:
  - `SacClient(session: aiohttp.ClientSession, host: str, port: int, token: str, *, controller_port: int | None = None)`
  - Reads: `get_status() -> dict | None` (None means no Guard yet), `get_users() -> list[dict]`
  - Users: `create_user(name: str, pin: str, role: str) -> dict`, `update_user(user_id: str, **fields) -> dict`, `delete_user(user_id: str) -> None`
  - Commands: `arm(mode: str, pin: str | None) -> dict`, `disarm(pin: str) -> dict`, `panic() -> dict`
  - `get_controller_state() -> dict`
  - `events() -> AsyncIterator[tuple[str, Any]]`
- Exceptions: `SacError`, `SacConnectionError(SacError)`, `SacAuthError(SacError)`, `SacCommandError(SacError)` with an `.outcome: str`.
- `SseParser.feed(chunk: bytes) -> list[tuple[str, Any]]`.
- `PATHS: dict[str, str]`, every API path the client uses. Task 9 checks it against the OpenAPI file.
- `const.py`:
  - `DOMAIN`, `TITLE`, `MANUFACTURER`
  - `CONF_TOKEN`, `CONF_CONTROLLER_PORT`, `CONF_SERVICE_USER`, `CONF_CODELESS`, `CONF_ROTATE`
  - `DEFAULT_PORT`, `MOTION_WINDOW_S`, `CONSISTENCY_REFRESH`, `ARM_HOME`, `ARM_AWAY`
- Test fixtures (`tests/integration/conftest.py`):
  - `sim` (provisioned) and `empty_sim` (no Guard), each a `Sim` with `host`, `port`, `token`, `url`, `controller_url` and `async control(hass, path, **body)`, plus `stop()`;
  - `mock_entry(sim) -> MockConfigEntry`.

- [ ] **Step 1: Create the test environment**

Create `requirements-integration.txt`:

```
# Integration tests: Home Assistant's harness on Python 3.14 (plan 3).
pytest-homeassistant-custom-component==0.13.375
jsonschema==4.26.0
```

Run:
- `uv venv -p 3.14 .venv-ha`
- `VIRTUAL_ENV=.venv-ha uv pip install -r requirements-integration.txt`

Expected: the install succeeds, and `.venv-ha/bin/python -c "import homeassistant.const as c; print(c.__version__)"` prints `2026.10.4`.

Add `.venv-ha/` to `.gitignore`.

`tests/integration/pytest.ini`:

```ini
[pytest]
# Run with: .venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration
asyncio_mode = auto
pythonpath = ../..
testpaths = .
addopts = -p no:cacheprovider
```

`pyproject.toml`, under `[tool.pytest.ini_options]`:

```toml
addopts = "--ignore=tests/integration"
```

- [ ] **Step 2: Write the harness and the failing client tests**

`tests/integration/conftest.py`:

```python
"""Integration test fixtures: upstream's real API behind the simulator, in a subprocess.

A subprocess, not a thread: the Home Assistant harness fails tests that leave
threads behind. Sockets must be enabled (socket_enabled) before any is opened.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.secure_alarm_companion.const import CONF_TOKEN, DOMAIN

REPO = Path(__file__).resolve().parents[2]
OWNER_PIN = "5566"  # contract/simulator/fixtures.py


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class Sim:
    host: str
    port: int
    token: str
    control_url: str
    proc: subprocess.Popen

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _post(self, path: str, body: dict) -> None:
        req = urllib.request.Request(self.control_url + path, data=json.dumps(body).encode(),
                                     method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read())
        assert payload == {"ok": True}, payload

    async def control(self, hass, path: str, **body) -> None:
        await hass.async_add_executor_job(self._post, path, body)

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)


def _start(tmp_path: Path, *, empty: bool) -> Sim:
    port, cport = _free_port(), _free_port()
    workdir = tmp_path / "sim"
    log = open(tmp_path / "sim.log", "w")  # a file, never a pipe: a full pipe would block the sim
    cmd = [sys.executable, "-u", "-m", "contract.simulator", "--port", str(port),
           "--control-port", str(cport), "--exit-delay", "0.5", "--workdir", str(workdir)]
    if empty:
        cmd.append("--empty")
    proc = subprocess.Popen(cmd, cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 20
    while True:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=1):
                break
        except (OSError, urllib.error.URLError):
            if proc.poll() is not None or time.monotonic() > deadline:
                proc.kill()
                raise RuntimeError("simulator did not start:\n" + (tmp_path / "sim.log").read_text())
            time.sleep(0.1)
    token = (workdir / "accounts" / "api-token").read_text().strip()
    return Sim("127.0.0.1", port, token, f"http://127.0.0.1:{cport}", proc)


@pytest.fixture
def sim(socket_enabled, tmp_path):
    s = _start(tmp_path, empty=False)
    yield s
    s.stop()


@pytest.fixture
def empty_sim(socket_enabled, tmp_path):
    s = _start(tmp_path, empty=True)
    yield s
    s.stop()


def make_entry(s: Sim, *, options: dict | None = None, **extra) -> MockConfigEntry:
    return MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, title="Secure Alarm Companion",
                           data={"host": s.host, "port": s.port, CONF_TOKEN: s.token, **extra},
                           options=options or {})


async def wait_for(hass, predicate, timeout: float = 10.0):
    """Let the event loop run until predicate() is truthy (real time: the simulator is real)."""
    import asyncio
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await hass.async_block_till_done()
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met in time")
```

`tests/integration/test_api.py`:

```python
import aiohttp
import pytest

from custom_components.secure_alarm_companion.api import (
    SacAuthError, SacClient, SacCommandError, SacConnectionError, SseParser)

from .conftest import OWNER_PIN


def test_sse_parser_frames_split_across_chunks():
    p = SseParser()
    assert p.feed(b'event: state\ndata: {"a"') == []
    assert p.feed(b': 1}\n\n: keepalive\n\nevent: alarm\ndata: {"level": "ALARMING"}\n\n') == [
        ("state", {"a": 1}), ("alarm", {"level": "ALARMING"})]


def test_sse_parser_crlf_multiline_and_garbage():
    p = SseParser()
    out = p.feed(b'event: state\r\ndata: {"a":\r\ndata: 2}\r\n\r\ndata: not json\n\n')
    assert out == [("state", {"a": 2})]


async def test_status_users_and_commands(sim):
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, sim.host, sim.port, sim.token)
        status = await client.get_status()
        assert status["arm_mode"] == "DISARMED" and status["device"]["node_id"] == "18b4300000000001"
        assert [u["name"] for u in await client.get_users()] == ["Owner"]
        assert (await client.arm("HOME_AND_GUARDING", None))["ok"] is True
        with pytest.raises(SacCommandError) as err:
            await client.disarm("0000")
        assert err.value.outcome == "INVALID_PIN"
        assert (await client.disarm(OWNER_PIN))["ok"] is True


async def test_user_crud(sim):
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, sim.host, sim.port, sim.token)
        user = await client.create_user("Home Assistant", "12345678", "Service")
        assert user["name"] == "Home Assistant" and user["role"] == "Service"
        updated = await client.update_user(user["id"], pin="87654321")
        assert updated["id"] == user["id"]
        await client.delete_user(user["id"])
        await client.delete_user(user["id"])  # already gone: not an error
        with pytest.raises(SacCommandError):
            await client.create_user("x", "12", "Service")  # upstream: 4-8 digits


async def test_events_first_frame_is_state(sim):
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, sim.host, sim.port, sim.token)
        async for name, payload in client.events():
            assert name == "state" and payload["arm_mode"] == "DISARMED"
            break


async def test_no_guard_yet(empty_sim):
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, empty_sim.host, empty_sim.port, empty_sim.token)
        assert await client.get_status() is None
        assert await client.get_users() == []


async def test_bad_token_and_unreachable(sim, socket_enabled):
    async with aiohttp.ClientSession() as session:
        with pytest.raises(SacAuthError):
            await SacClient(session, sim.host, sim.port, "wrong").get_users()
        sim.stop()
        with pytest.raises(SacConnectionError) as err:
            await SacClient(session, sim.host, sim.port, sim.token).get_status()
        assert sim.token not in str(err.value)
```

- [ ] **Step 3: Run and see them fail**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration -q`
Expected: collection error, `ModuleNotFoundError: No module named 'custom_components.secure_alarm_companion'`.

- [ ] **Step 4: Implement the package**

`custom_components/__init__.py`: empty file.

`custom_components/secure_alarm_companion/manifest.json`:

```json
{
  "domain": "secure_alarm_companion",
  "name": "Secure Alarm Companion",
  "after_dependencies": ["hassio"],
  "codeowners": ["@timmead"],
  "config_flow": true,
  "documentation": "https://github.com/timmead/nest-secure-home-assistant",
  "integration_type": "hub",
  "iot_class": "local_push",
  "issue_tracker": "https://github.com/timmead/nest-secure-home-assistant/issues",
  "requirements": [],
  "version": "0.1.0"
}
```

`custom_components/secure_alarm_companion/const.py`:

```python
"""Constants for Secure Alarm Companion."""
from __future__ import annotations

from datetime import timedelta
import logging

DOMAIN = "secure_alarm_companion"
TITLE = "Secure Alarm Companion"
MANUFACTURER = "Nest"  # descriptive only: identifies the supported hardware (spec naming rule)
LOGGER = logging.getLogger(__package__)

CONF_TOKEN = "token"
CONF_CONTROLLER_PORT = "controller_port"
CONF_SERVICE_USER = "service_user"   # {"id": str, "pin": str} in entry.data
CONF_CODELESS = "codeless_disarm"    # option, default True
CONF_ROTATE = "rotate_service_passcode"

DEFAULT_PORT = 8420
MOTION_WINDOW_S = 60.0               # upstream: motion_detected = now - last_motion <= 60 s
CONSISTENCY_REFRESH = timedelta(seconds=60)  # online staleness is never pushed

ARM_HOME = "HOME_AND_GUARDING"
ARM_AWAY = "AWAY_AND_GUARDING"
```

`custom_components/secure_alarm_companion/api.py`:

```python
"""Client for the app's REST + SSE API (upstream wyse_guard_api; contract/openapi.yaml)."""
from __future__ import annotations

from collections.abc import AsyncIterator
import json
from typing import Any

import aiohttp

PATHS = {
    "status": "/api/v1/status",
    "users": "/api/v1/users",
    "user": "/api/v1/users/{user_id}",
    "arm": "/api/v1/command/arm",
    "disarm": "/api/v1/command/disarm",
    "panic": "/api/v1/command/panic",
    "events": "/api/v1/events",
    "controller_state": "/controller/v1/state",
}

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)
COMMAND_TIMEOUT = aiohttp.ClientTimeout(total=20)  # upstream waits up to 9 s for the Guard
# Upstream sends a keepalive comment every 15 s; three missed means the stream is dead.
STREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=45)


class SacError(Exception):
    """Base error."""


class SacConnectionError(SacError):
    """The app could not be reached or answered unexpectedly."""


class SacAuthError(SacError):
    """The API token was rejected."""


class SacCommandError(SacError):
    """The API refused a command or request."""

    def __init__(self, outcome: str, message: str) -> None:
        super().__init__(message)
        self.outcome = outcome


class SseParser:
    """Incremental text/event-stream parser: event and data fields, comments ignored."""

    def __init__(self) -> None:
        self._buf = b""

    def feed(self, chunk: bytes) -> list[tuple[str, Any]]:
        self._buf = (self._buf + chunk).replace(b"\r\n", b"\n")
        out: list[tuple[str, Any]] = []
        while b"\n\n" in self._buf:
            block, self._buf = self._buf.split(b"\n\n", 1)
            name, data = "message", []
            for line in block.decode("utf-8", "replace").split("\n"):
                if not line or line.startswith(":"):
                    continue
                field, _, value = line.partition(":")
                value = value[1:] if value.startswith(" ") else value
                if field == "event":
                    name = value
                elif field == "data":
                    data.append(value)
            if not data:
                continue
            try:
                out.append((name, json.loads("\n".join(data))))
            except ValueError:
                continue
        return out


class SacClient:
    """Typed access to the upstream API and the controller state endpoint."""

    def __init__(self, session: aiohttp.ClientSession, host: str, port: int, token: str,
                 *, controller_port: int | None = None) -> None:
        self._session = session
        self.base_url = f"http://{host}:{port}"
        self._controller_url = f"http://{host}:{controller_port}" if controller_port else None
        self._headers = {"Authorization": f"Bearer {token}"}

    async def _request(self, method: str, url: str, *, body: dict | None = None,
                       timeout: aiohttp.ClientTimeout = REQUEST_TIMEOUT) -> tuple[int, Any]:
        try:
            async with self._session.request(method, url, json=body, headers=self._headers,
                                             timeout=timeout) as resp:
                if resp.status == 401:
                    raise SacAuthError("The app rejected the API token")
                try:
                    payload = await resp.json(content_type=None)
                except ValueError:
                    payload = None
                return resp.status, payload
        except SacError:
            raise
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SacConnectionError(
                f"Cannot reach the app at {self.base_url}: {type(err).__name__}") from err

    @staticmethod
    def _refusal(status: int, payload: Any) -> SacCommandError:
        if isinstance(payload, dict):
            return SacCommandError(str(payload.get("outcome") or "FAILED"),
                                   str(payload.get("error") or payload.get("detail")
                                       or f"Request failed ({status})"))
        return SacCommandError("FAILED", f"Request failed ({status})")

    async def get_status(self) -> dict | None:
        status, payload = await self._request("GET", self.base_url + PATHS["status"])
        if status == 503:
            return None  # no Guard yet: the gateway has written no state file
        if status != 200 or not isinstance(payload, dict):
            raise SacConnectionError(f"Unexpected status response ({status})")
        return payload

    async def get_users(self) -> list[dict]:
        status, payload = await self._request("GET", self.base_url + PATHS["users"])
        if status != 200 or not isinstance(payload, dict) or not isinstance(payload.get("users"), list):
            raise SacConnectionError(f"Unexpected users response ({status})")
        return payload["users"]

    async def create_user(self, name: str, pin: str, role: str) -> dict:
        status, payload = await self._request(
            "POST", self.base_url + PATHS["users"], body={"name": name, "pin": pin, "role": role})
        if status != 201 or not isinstance(payload, dict) or not isinstance(payload.get("user"), dict):
            raise self._refusal(status, payload)
        return payload["user"]

    async def update_user(self, user_id: str, **fields: Any) -> dict:
        url = self.base_url + PATHS["user"].format(user_id=user_id)
        status, payload = await self._request("PUT", url, body=fields)
        if status != 200 or not isinstance(payload, dict) or not isinstance(payload.get("user"), dict):
            raise self._refusal(status, payload)
        return payload["user"]

    async def delete_user(self, user_id: str) -> None:
        url = self.base_url + PATHS["user"].format(user_id=user_id)
        status, payload = await self._request("DELETE", url)
        if status not in (200, 404):
            raise self._refusal(status, payload)

    async def _command(self, key: str, body: dict) -> dict:
        status, payload = await self._request(
            "POST", self.base_url + PATHS[key], body=body, timeout=COMMAND_TIMEOUT)
        if isinstance(payload, dict) and payload.get("ok"):
            return payload
        raise self._refusal(status, payload)

    async def arm(self, mode: str, pin: str | None) -> dict:
        body: dict[str, Any] = {"mode": mode}
        if pin:
            body["pin"] = pin
        return await self._command("arm", body)

    async def disarm(self, pin: str) -> dict:
        return await self._command("disarm", {"pin": pin})

    async def panic(self) -> dict:
        return await self._command("panic", {"action": "TRIGGER"})

    async def get_controller_state(self) -> dict:
        if self._controller_url is None:
            raise SacConnectionError("No controller port configured")
        status, payload = await self._request("GET", self._controller_url + PATHS["controller_state"])
        if status != 200 or not isinstance(payload, dict):
            raise SacConnectionError(f"Unexpected controller response ({status})")
        return payload

    async def events(self) -> AsyncIterator[tuple[str, Any]]:
        """Yield (event, data) until the stream ends; raise on connection or auth errors."""
        try:
            async with self._session.get(self.base_url + PATHS["events"], headers=self._headers,
                                         timeout=STREAM_TIMEOUT) as resp:
                if resp.status == 401:
                    raise SacAuthError("The app rejected the API token")
                if resp.status != 200:
                    raise SacConnectionError(f"Unexpected event stream response ({resp.status})")
                parser = SseParser()
                async for chunk in resp.content.iter_any():
                    for event in parser.feed(chunk):
                        yield event
        except SacError:
            raise
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SacConnectionError(f"Event stream lost: {type(err).__name__}") from err
```

`custom_components/secure_alarm_companion/__init__.py`, the stub until Task 4:

```python
"""Secure Alarm Companion integration."""
from __future__ import annotations
```

- [ ] **Step 5: Run the client tests**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration -q`
Expected: PASS (7 tests).

Run: `.venv/bin/python -m pytest -q`
Expected: the 3.10 suite still passes and does not collect `tests/integration`.

- [ ] **Step 6: Add the CI job**

In `.github/workflows/ci.yml`, add this job beside `python`:

```yaml
  integration:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5
        with:
          python-version: "3.14"
      - run: pip install -r requirements-integration.txt
      - run: scripts/fetch-upstream.sh
      - name: Integration tests
        run: python -m pytest -c tests/integration/pytest.ini tests/integration -v
```

- [ ] **Step 7: Commit**

```bash
git add custom_components requirements-integration.txt tests/integration pyproject.toml .gitignore .github/workflows/ci.yml
git commit -m "feat(integration): API client, SSE parser and simulator-backed test harness"
```

---

### Task 4: Coordinator and entry setup

**Files:**
- Create: `custom_components/secure_alarm_companion/coordinator.py`
- Modify: `custom_components/secure_alarm_companion/__init__.py`
- Test: `tests/integration/test_coordinator.py`

**Interfaces:**
- Produces `SacCoordinator(hass, entry, client)`, a `DataUpdateCoordinator[dict | None]`:
  - `data` is the latest status, or `None` while there is no Guard;
  - `client` is the `SacClient`;
  - `async_start_stream()` is a callback;
  - it raises `ConfigEntryAuthFailed` on 401.
- Produces `SacRuntime` (dataclass: `client`, `coordinator`, `app_state: AppStateCoordinator | None = None`, `service_user: ServiceUser | None = None`), plus `type SacConfigEntry = ConfigEntry[SacRuntime]` and `PLATFORMS: list[Platform]`, empty in this task. `AppStateCoordinator` arrives in Task 7 and `ServiceUser` in Task 8. In this task, annotate the two fields `object | None` and narrow them when those tasks land.

- [ ] **Step 1: Write the failing tests**

`tests/integration/test_coordinator.py`:

```python
from homeassistant.config_entries import ConfigEntryState

from .conftest import make_entry, wait_for


async def test_setup_streams_state(hass, sim):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data.coordinator
    assert coordinator.data["arm_mode"] == "DISARMED"
    await coordinator.client.arm("AWAY_AND_GUARDING", None)
    # Pushed over SSE, not polled (the consistency refresh is 60 s).
    await wait_for(hass, lambda: coordinator.data["arm_state"] == "ARMING")
    await wait_for(hass, lambda: coordinator.data["arm_state"] == "ARMED")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_no_guard_then_guard_appears(hass, empty_sim):
    entry = make_entry(empty_sim)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data.coordinator
    assert entry.state is ConfigEntryState.LOADED and coordinator.data is None
    await empty_sim.control(hass, "/sim/provision")
    await wait_for(hass, lambda: coordinator.data is not None, timeout=15)
    assert coordinator.data["device"]["node_id"] == "18b4300000000001"


async def test_stream_loss_marks_failure_and_recovers(hass, sim, tmp_path):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data.coordinator
    sim.stop()
    await wait_for(hass, lambda: not coordinator.last_update_success, timeout=15)


async def test_bad_token_starts_reauth(hass, sim):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "token": "wrong"})
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)


async def test_app_unreachable_is_retried(hass, sim):
    entry = make_entry(sim)
    sim.stop()
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
```

`test_bad_token_starts_reauth` needs a config flow with a `reauth` step. It will pass after Task 5. In this task, mark it `@pytest.mark.xfail(reason="config flow arrives in Task 5", strict=True)` and import `pytest`. Task 5 removes the marker.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration/test_coordinator.py -q`
Expected: FAIL (`async_setup_entry` is missing, so setup returns False).

- [ ] **Step 3: Implement the coordinator and setup**

`coordinator.py`:

```python
"""Push coordinator: the Guard snapshot from the app's event stream."""
from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import SacAuthError, SacClient, SacConnectionError, SacError
from .const import CONSISTENCY_REFRESH, DOMAIN, LOGGER

STATUS_EVENTS = ("state", "arm_change")  # both carry the full normalised status
MAX_BACKOFF_S = 30.0


class SacCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Holds the latest status. None means the app has no Guard yet (spec §5.6)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SacClient) -> None:
        super().__init__(hass, LOGGER, config_entry=entry, name=DOMAIN,
                         update_interval=CONSISTENCY_REFRESH)
        self.client = client

    async def _async_update_data(self) -> dict[str, Any] | None:
        try:
            return await self.client.get_status()
        except SacAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except SacError as err:
            raise UpdateFailed(str(err)) from err

    @callback
    def async_start_stream(self) -> None:
        self.config_entry.async_create_background_task(
            self.hass, self._run_stream(), f"{DOMAIN} event stream")

    async def _run_stream(self) -> None:
        backoff = 1.0
        while True:
            try:
                async for name, payload in self.client.events():
                    backoff = 1.0
                    if name in STATUS_EVENTS and isinstance(payload, dict):
                        self.async_set_updated_data(payload)
                raise SacConnectionError("event stream closed by the app")
            except SacAuthError:
                self.config_entry.async_start_reauth(self.hass)
                return
            except SacError as err:
                LOGGER.debug("event stream: %s; reconnecting in %.0f s", err, backoff)
                self.async_set_update_error(UpdateFailed(str(err)))
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_S)
            await self.async_refresh()  # catch up; the stream's first frame follows anyway
```

`__init__.py`:

```python
"""Secure Alarm Companion integration."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SacClient
from .const import CONF_CONTROLLER_PORT, CONF_TOKEN
from .coordinator import SacCoordinator

PLATFORMS: list[Platform] = []


@dataclass
class SacRuntime:
    client: SacClient
    coordinator: SacCoordinator
    app_state: object | None = None      # AppStateCoordinator (Task 7)
    service_user: object | None = None   # ServiceUser (Task 8)


type SacConfigEntry = ConfigEntry[SacRuntime]


async def async_setup_entry(hass: HomeAssistant, entry: SacConfigEntry) -> bool:
    client = SacClient(async_get_clientsession(hass), entry.data[CONF_HOST], entry.data[CONF_PORT],
                       entry.data[CONF_TOKEN], controller_port=entry.data.get(CONF_CONTROLLER_PORT))
    coordinator = SacCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = SacRuntime(client=client, coordinator=coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start_stream()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SacConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
```

- [ ] **Step 4: Run the tests**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration -q`
Expected: PASS, with `test_bad_token_starts_reauth` reported as xfail.

The harness may report a lingering task or timer at teardown, for example the stream task when a test does not unload. Then add `await hass.config_entries.async_unload(entry.entry_id)` at the end of that test. Do not suppress the check.

- [ ] **Step 5: Commit**

```bash
git add custom_components/secure_alarm_companion tests/integration/test_coordinator.py
git commit -m "feat(integration): push coordinator on the event stream; set up with or without a Guard"
```

---

### Task 5: Config flow, strings, hassfest and HACS

**Files:**
- Create:
  - `custom_components/secure_alarm_companion/config_flow.py`
  - `custom_components/secure_alarm_companion/strings.json`
  - `custom_components/secure_alarm_companion/translations/en.json`
  - `hacs.json`
- Modify:
  - `.github/workflows/ci.yml` (`hassfest` and `hacs` jobs)
  - `tests/integration/test_coordinator.py` (remove the xfail marker)
- Test: `tests/integration/test_config_flow.py`

**Interfaces:**
- Produces `SacConfigFlow` with these steps: `user`, `hassio` (then `hassio_confirm`), `reauth` (then `reauth_confirm`).
- Entry data keys: `host`, `port`, `token`, and optionally `controller_port`.
- `unique_id` is always `DOMAIN`.
- Task 8 adds `async_get_options_flow` and the options strings.

- [ ] **Step 1: Write the failing tests**

`tests/integration/test_config_flow.py`:

```python
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from custom_components.secure_alarm_companion.const import DOMAIN

from .conftest import make_entry


def discovery(sim, token=None):
    return HassioServiceInfo(
        config={"host": sim.host, "port": sim.port, "token": token or sim.token,
                "controller_port": 8099},
        name="Secure Alarm Companion", slug="abcd1234_secure_alarm_companion", uuid="u1")


async def test_user_flow(hass, sim):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": sim.host, "port": sim.port, "token": sim.token})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"host": sim.host, "port": sim.port, "token": sim.token}
    assert result["result"].unique_id == DOMAIN


async def test_user_flow_errors(hass, sim):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": sim.host, "port": sim.port, "token": "wrong"})
    assert result["errors"] == {"base": "invalid_auth"}
    sim.stop()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": sim.host, "port": sim.port, "token": sim.token})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_hassio_discovery(hass, sim):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_HASSIO}, data=discovery(sim))
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "hassio_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["controller_port"] == 8099 and result["data"]["token"] == sim.token


async def test_rediscovery_updates_token(hass, sim):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "token": "old"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_HASSIO}, data=discovery(sim))
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert entry.data["token"] == sim.token and entry.data["controller_port"] == 8099


async def test_second_manual_entry_is_refused(hass, sim):
    make_entry(sim).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": sim.host, "port": sim.port, "token": sim.token})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_reauth(hass, sim):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "token": "old"})
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"token": "wrong"})
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"token": sim.token})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data["token"] == sim.token


def test_strings_and_translation_match():
    import json
    from pathlib import Path
    base = Path(__file__).resolve().parents[2] / "custom_components/secure_alarm_companion"
    assert json.loads((base / "strings.json").read_text()) == json.loads(
        (base / "translations/en.json").read_text())
```

Remove the `xfail` marker from `test_bad_token_starts_reauth` in `test_coordinator.py`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration/test_config_flow.py -q`
Expected: FAIL (`Flow handler not found` / no `config_flow` module).

- [ ] **Step 3: Implement the flow**

`config_flow.py`:

```python
"""Config flow: Supervisor discovery, manual setup and reauth (spec §6.1)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .api import SacAuthError, SacClient, SacError
from .const import CONF_CONTROLLER_PORT, CONF_TOKEN, DEFAULT_PORT, DOMAIN, TITLE

USER_SCHEMA = vol.Schema({
    vol.Required(CONF_HOST): str,
    vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(vol.Coerce(int), vol.Range(1, 65535)),
    vol.Required(CONF_TOKEN): str,
})
TOKEN_SCHEMA = vol.Schema({vol.Required(CONF_TOKEN): str})


class SacConfigFlow(ConfigFlow, domain=DOMAIN):
    """One entry per Home Assistant; unique_id is the domain (plan 3 ruling 5)."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: dict[str, Any] | None = None

    async def _validate(self, host: str, port: int, token: str) -> dict[str, str]:
        client = SacClient(async_get_clientsession(self.hass), host, port, token)
        try:
            await client.get_users()  # needs the token, works before a Guard exists
        except SacAuthError:
            return {"base": "invalid_auth"}
        except SacError:
            return {"base": "cannot_connect"}
        return {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._validate(user_input[CONF_HOST], user_input[CONF_PORT],
                                          user_input[CONF_TOKEN])
            if not errors:
                await self.async_set_unique_id(DOMAIN)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=TITLE, data=dict(user_input))
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors)

    async def async_step_hassio(self, discovery_info: HassioServiceInfo) -> ConfigFlowResult:
        cfg = discovery_info.config
        data = {CONF_HOST: cfg["host"], CONF_PORT: int(cfg["port"]), CONF_TOKEN: cfg["token"],
                CONF_CONTROLLER_PORT: int(cfg.get("controller_port", 8099))}
        await self.async_set_unique_id(DOMAIN)
        # The app re-announces on every start; a reinstall brings a new token.
        self._abort_if_unique_id_configured(updates=data)
        self._discovered = data
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._discovered is not None
        if user_input is not None:
            d = self._discovered
            errors = await self._validate(d[CONF_HOST], d[CONF_PORT], d[CONF_TOKEN])
            if errors:
                return self.async_abort(reason=errors["base"])
            return self.async_create_entry(title=TITLE, data=d)
        return self.async_show_form(step_id="hassio_confirm")

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._validate(entry.data[CONF_HOST], entry.data[CONF_PORT],
                                          user_input[CONF_TOKEN])
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_TOKEN: user_input[CONF_TOKEN]})
        return self.async_show_form(step_id="reauth_confirm", data_schema=TOKEN_SCHEMA, errors=errors)
```

`strings.json` (copy it byte for byte to `translations/en.json`):

```json
{
  "config": {
    "step": {
      "user": {
        "title": "Connect to Secure Alarm Companion",
        "description": "Only needed when the service runs outside this Home Assistant. With the Secure Alarm Companion app installed, it is found automatically.",
        "data": {"host": "Host", "port": "Port", "token": "API token"}
      },
      "hassio_confirm": {
        "title": "Secure Alarm Companion",
        "description": "Set up Secure Alarm Companion using the app installed on this Home Assistant?"
      },
      "reauth_confirm": {
        "title": "API token rejected",
        "description": "The app rejected the stored API token. Enter the token from the app's data folder (accounts/api-token), or restart the app so it announces itself again.",
        "data": {"token": "API token"}
      }
    },
    "error": {
      "cannot_connect": "Cannot reach the app.",
      "invalid_auth": "The API token was rejected."
    },
    "abort": {
      "already_configured": "Secure Alarm Companion is already set up.",
      "reauth_successful": "The token was updated.",
      "cannot_connect": "Cannot reach the app.",
      "invalid_auth": "The API token was rejected."
    }
  }
}
```

`hacs.json`:

```json
{
  "name": "Secure Alarm Companion",
  "homeassistant": "2026.10.0",
  "render_readme": true
}
```

- [ ] **Step 4: Run the tests**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration -q`
Expected: PASS, with no xfail left.

- [ ] **Step 5: Add hassfest and HACS to CI**

Resolve the SHAs and record each with its date in the commit message body:
- `gh api repos/home-assistant/actions/commits/master --jq .sha`
- `gh api repos/hacs/action/commits/main --jq .sha`

```yaml
  hassfest:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - uses: home-assistant/actions/hassfest@<sha from the command above> # master, <date>

  hacs:
    runs-on: ubuntu-24.04
    steps:
      - uses: hacs/action@<sha from the command above> # main, <date>
        with:
          category: integration
          ignore: brands
```

Substitute the real SHA and date. The angle-bracket text must not be committed. Ruling 10 says what to do if HACS fails only on repository metadata. Neither job can run locally, so the pull request's CI is their check: report them as unverified until then.

- [ ] **Step 6: Commit**

```bash
git add custom_components/secure_alarm_companion hacs.json tests/integration .github/workflows/ci.yml
git commit -m "feat(integration): config flow (discovery, manual, reauth); hassfest and HACS in CI"
```

---

### Task 6: Entities and the alarm panel

**Files:**
- Create:
  - `custom_components/secure_alarm_companion/mapping.py`
  - `custom_components/secure_alarm_companion/entity.py`
  - `custom_components/secure_alarm_companion/alarm_control_panel.py`
- Modify:
  - `custom_components/secure_alarm_companion/__init__.py` (`PLATFORMS = [Platform.ALARM_CONTROL_PANEL]`)
  - `strings.json` and `translations/en.json` (`exceptions`)
- Test: `tests/integration/test_alarm_panel.py`

**Interfaces:**
- `mapping.panel_state(status: dict) -> AlarmControlPanelState | None`
- `entity.py`:
  - `SacEntity(CoordinatorEntity[SacCoordinator])`
  - `GuardEntity(coordinator, key: str)`, with `.status: dict`, available only while the Guard is online
  - `DetectEntity(coordinator, detect: dict, key: str)`, with `.detect: dict | None`
  - `async_add_devices(entry, coordinator, add_entities, *, guard: Callable[[dict], list], detect: Callable[[dict, dict], list])`, which adds entities when the Guard and each Detect first appear
- `GuardAlarmPanel`, unique_id `<guard node id>_alarm`.
- Exception translation keys: `invalid_pin`, `passcode_disabled`, `outside_schedule`, `code_required`, `command_failed`, `cannot_connect`.

- [ ] **Step 1: Write the failing tests**

`tests/integration/test_alarm_panel.py`:

```python
import pytest

from homeassistant.components.alarm_control_panel import AlarmControlPanelState
from homeassistant.exceptions import ServiceValidationError

from custom_components.secure_alarm_companion.mapping import panel_state

from .conftest import OWNER_PIN, make_entry, wait_for

ENTITY = "alarm_control_panel.nest_guard"


@pytest.mark.parametrize(("status", "expected"), [
    ({"arm_mode": "DISARMED", "arm_state": "DISARMED", "combined_alarm_state": "NOT_ALARMING"},
     AlarmControlPanelState.DISARMED),
    ({"arm_mode": "AWAY_AND_GUARDING", "arm_state": "ARMING", "combined_alarm_state": "NOT_ALARMING"},
     AlarmControlPanelState.ARMING),
    ({"arm_mode": "HOME_AND_GUARDING", "arm_state": "ARMED", "combined_alarm_state": "NOT_ALARMING"},
     AlarmControlPanelState.ARMED_HOME),
    ({"arm_mode": "AWAY_AND_GUARDING", "arm_state": "ARMED", "combined_alarm_state": "NOT_ALARMING"},
     AlarmControlPanelState.ARMED_AWAY),
    ({"arm_mode": "AWAY_AND_GUARDING", "arm_state": "ARMED", "combined_alarm_state": "PREALARMING"},
     AlarmControlPanelState.PENDING),
    ({"arm_mode": "DISARMED", "arm_state": "DISARMED", "combined_alarm_state": "ALARMING"},
     AlarmControlPanelState.TRIGGERED),  # panic while disarmed
    ({}, None),
])
def test_panel_state(status, expected):
    assert panel_state(status) == expected


async def setup(hass, s):
    entry = make_entry(s)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def call(hass, service, **data):
    await hass.services.async_call("alarm_control_panel", service, {"entity_id": ENTITY, **data},
                                   blocking=True)


async def test_arm_and_disarm(hass, sim):
    await setup(hass, sim)
    assert hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED
    attrs = hass.states.get(ENTITY).attributes
    assert attrs["code_format"] == "number" and attrs["code_arm_required"] is False
    await call(hass, "alarm_arm_home")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "alarm_disarm", code="0000")
    assert err.value.translation_key == "invalid_pin"
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "alarm_disarm")  # no service user until Task 8
    assert err.value.translation_key == "code_required"
    await call(hass, "alarm_disarm", code=OWNER_PIN)
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED)


async def test_alarm_states_and_offline(hass, sim):
    await setup(hass, sim)
    await sim.control(hass, "/sim/guard", alarm=2)
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.PENDING)
    await sim.control(hass, "/sim/guard", alarm=3)
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.TRIGGERED)
    await sim.control(hass, "/sim/guard", alarm=1, online=False)
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == "unavailable")


async def test_panel_appears_when_guard_appears(hass, empty_sim):
    await setup(hass, empty_sim)
    assert hass.states.get(ENTITY) is None
    await empty_sim.control(hass, "/sim/provision")
    await wait_for(hass, lambda: hass.states.get(ENTITY) is not None, timeout=15)


async def test_trigger_sends_panic(hass, sim):
    await setup(hass, sim)
    await call(hass, "alarm_trigger")  # the simulator accepts any command; this checks the wiring
```

The entity ID comes from the device name `Nest Guard` (the fixture's `guard_label`) and `_attr_name = None`. If Home Assistant derives a different ID, read it from the entity registry by unique_id `18b4300000000001_alarm` instead of hard-coding it.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration/test_alarm_panel.py -q`
Expected: FAIL (no `mapping` module).

- [ ] **Step 3: Implement**

`mapping.py`:

```python
"""Pure mappings from the API's status to Home Assistant values (spec §6.2)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.alarm_control_panel import AlarmControlPanelState

from .const import ARM_AWAY, ARM_HOME


def panel_state(status: dict[str, Any]) -> AlarmControlPanelState | None:
    combined = status.get("combined_alarm_state")
    if combined == "ALARMING":       # intrusion or panic
        return AlarmControlPanelState.TRIGGERED
    if combined == "PREALARMING":    # entry delay
        return AlarmControlPanelState.PENDING
    mode, arm = status.get("arm_mode"), status.get("arm_state")
    if mode == "DISARMED" or arm == "DISARMED":
        return AlarmControlPanelState.DISARMED
    if arm == "ARMING":              # exit delay
        return AlarmControlPanelState.ARMING
    if mode == ARM_HOME:
        return AlarmControlPanelState.ARMED_HOME
    if mode == ARM_AWAY:
        return AlarmControlPanelState.ARMED_AWAY
    return None
```

`entity.py`:

```python
"""Base entities and dynamic device discovery from the coordinator."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import SacCoordinator


def guard_node_id(status: dict[str, Any] | None) -> str | None:
    return ((status or {}).get("device") or {}).get("node_id") or None


class SacEntity(CoordinatorEntity[SacCoordinator]):
    _attr_has_entity_name = True


class GuardEntity(SacEntity):
    def __init__(self, coordinator: SacCoordinator, key: str) -> None:
        super().__init__(coordinator)
        dev = coordinator.data["device"]
        self._node_id = dev["node_id"]
        self._attr_unique_id = f"{self._node_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._node_id)},
            manufacturer=MANUFACTURER,
            model=dev.get("model_label") or "Nest Guard",
            name=dev.get("guard_label") or "Nest Guard",
            serial_number=dev.get("serial_number"),
            sw_version=dev.get("sw_version"),
        )

    @property
    def status(self) -> dict[str, Any]:
        return self.coordinator.data or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self.status.get("online"))


class DetectEntity(SacEntity):
    def __init__(self, coordinator: SacCoordinator, detect: dict[str, Any], key: str) -> None:
        super().__init__(coordinator)
        self._node_id = detect["node_id"]
        self._attr_unique_id = f"{self._node_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._node_id)},
            via_device=(DOMAIN, coordinator.data["device"]["node_id"]),
            manufacturer=MANUFACTURER,
            model="Nest Detect",
            name=detect.get("fixture_label") or detect.get("where_label") or "Nest Detect",
            serial_number=detect.get("serial_number"),
            sw_version=detect.get("sw_version"),
            suggested_area=detect.get("where_label") or None,
        )

    @property
    def detect(self) -> dict[str, Any] | None:
        for d in (self.coordinator.data or {}).get("detects") or []:
            if d.get("node_id") == self._node_id:
                return d
        return None

    @property
    def available(self) -> bool:
        d = self.detect
        return (super().available and bool((self.coordinator.data or {}).get("online"))
                and d is not None and bool(d.get("online", True)))


@callback
def async_add_devices(entry: ConfigEntry, coordinator: SacCoordinator,
                      add_entities: Callable[[list[Entity]], None], *,
                      guard: Callable[[dict[str, Any]], list[Entity]],
                      detect: Callable[[dict[str, Any], dict[str, Any]], list[Entity]]) -> None:
    """Add Guard entities once a Guard exists and Detect entities as each Detect appears."""
    seen_guard = False
    seen_detects: set[str] = set()

    @callback
    def _check() -> None:
        nonlocal seen_guard
        status = coordinator.data
        if not guard_node_id(status):
            return
        new: list[Entity] = []
        if not seen_guard:
            seen_guard = True
            new += guard(status)
        for d in status.get("detects") or []:
            nid = d.get("node_id")
            if nid and nid not in seen_detects:
                seen_detects.add(nid)
                new += detect(status, d)
        if new:
            add_entities(new)

    _check()
    entry.async_on_unload(coordinator.async_add_listener(_check))
```

`alarm_control_panel.py`:

```python
"""The Guard as a native alarm panel (spec §6.2, §6.3)."""
from __future__ import annotations

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity, AlarmControlPanelEntityFeature, AlarmControlPanelState, CodeFormat)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SacConfigEntry
from .api import SacCommandError, SacError
from .const import ARM_AWAY, ARM_HOME, DOMAIN
from .entity import GuardEntity, async_add_devices
from .mapping import panel_state

PIN_OUTCOMES = {"INVALID_PIN": "invalid_pin", "PASSCODE_DISABLED": "passcode_disabled",
                "OUTSIDE_SCHEDULE": "outside_schedule"}


async def async_setup_entry(hass: HomeAssistant, entry: SacConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_devices(entry, coordinator, async_add_entities,
                      guard=lambda status: [GuardAlarmPanel(coordinator, entry)],
                      detect=lambda status, d: [])


class GuardAlarmPanel(GuardEntity, AlarmControlPanelEntity):
    _attr_name = None
    _attr_code_format = CodeFormat.NUMBER
    _attr_supported_features = (AlarmControlPanelEntityFeature.ARM_HOME
                                | AlarmControlPanelEntityFeature.ARM_AWAY
                                | AlarmControlPanelEntityFeature.TRIGGER)

    def __init__(self, coordinator, entry: SacConfigEntry) -> None:
        super().__init__(coordinator, "alarm")
        self._entry = entry

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        return panel_state(self.status)

    @property
    def code_arm_required(self) -> bool:
        # Home Assistant defaults this to True; mirror the Guard's option instead.
        return bool((self.status.get("guard_options") or {}).get("arming_requires_auth"))

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._arm(ARM_HOME, code)

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._arm(ARM_AWAY, code)

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        if not code:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="code_required")
        await _run(self.coordinator.client.disarm(code))

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        await _run(self.coordinator.client.panic())

    async def _arm(self, mode: str, code: str | None) -> None:
        await _run(self.coordinator.client.arm(mode, code or None))


async def _run(awaitable) -> dict:
    """Await a client call and translate its errors for the user."""
    try:
        return await awaitable
    except SacCommandError as err:
        if err.outcome in PIN_OUTCOMES:
            raise ServiceValidationError(translation_domain=DOMAIN,
                                         translation_key=PIN_OUTCOMES[err.outcome]) from err
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="command_failed",
                                 translation_placeholders={"message": str(err)}) from err
    except SacError as err:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="cannot_connect") from err
```

Add to `strings.json` and `translations/en.json`, at the top level beside `config`:

```json
  "exceptions": {
    "invalid_pin": {"message": "Incorrect passcode."},
    "passcode_disabled": {"message": "This passcode is paused."},
    "outside_schedule": {"message": "This passcode is outside its scheduled hours."},
    "code_required": {"message": "A passcode is required to disarm."},
    "command_failed": {"message": "The Guard did not accept the command: {message}"},
    "cannot_connect": {"message": "Cannot reach the Secure Alarm Companion app."}
  }
```

`__init__.py`: `PLATFORMS: list[Platform] = [Platform.ALARM_CONTROL_PANEL]`.

- [ ] **Step 4: Run the tests**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add custom_components/secure_alarm_companion tests/integration/test_alarm_panel.py
git commit -m "feat(integration): Guard alarm panel with arm, disarm and panic; dynamic devices"
```

---

### Task 7: Binary sensors, sensors and the app state sensor

**Files:**
- Create:
  - `custom_components/secure_alarm_companion/binary_sensor.py`
  - `custom_components/secure_alarm_companion/sensor.py`
- Modify:
  - `custom_components/secure_alarm_companion/coordinator.py` (add `AppStateCoordinator`)
  - `custom_components/secure_alarm_companion/__init__.py` (platforms; create `app_state` when `controller_port` is set)
  - `strings.json` and `translations/en.json` (`entity` names and enum states)
- Test: `tests/integration/test_sensors.py`

**Interfaces:**
- `AppStateCoordinator(hass, entry, client)`: a `DataUpdateCoordinator[dict]` polling `get_controller_state()` every 30 s.
- Entity unique_ids are `<node id>_<key>`. The Guard keys are:
  - binary sensors: `tamper`, `power`, `connectivity`, `problem`, `battery_low`;
  - sensor: `battery`.
- The Detect keys are:
  - binary sensors: `opening`, `motion`, `tamper`, `connectivity`, `battery_low`;
  - sensors: `battery_health`, `temperature`.
- The app state sensor's unique_id is `<entry_id>_app_state`, on a device with identifiers `{(DOMAIN, entry_id)}`.

- [ ] **Step 1: Write the failing tests**

`tests/integration/test_sensors.py`:

```python
from datetime import timedelta

from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from .conftest import make_entry, wait_for

GUARD = "18b4300000000001"
DETECT = "18b4300000000002"


def entity_id(hass, platform, unique_id):
    return er.async_get(hass).async_get_entity_id(platform, "secure_alarm_companion", unique_id)


def state(hass, platform, unique_id):
    return hass.states.get(entity_id(hass, platform, unique_id))


async def setup(hass, s, **extra):
    entry = make_entry(s, **extra)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_guard_sensors(hass, sim):
    await setup(hass, sim)
    assert state(hass, "binary_sensor", f"{GUARD}_power").state == "on"
    assert state(hass, "binary_sensor", f"{GUARD}_tamper").state == "off"
    assert state(hass, "binary_sensor", f"{GUARD}_problem").state == "off"
    assert state(hass, "binary_sensor", f"{GUARD}_battery_low").state == "off"
    assert state(hass, "sensor", f"{GUARD}_battery").state == "100"
    await sim.control(hass, "/sim/guard", ac_present=False)
    await wait_for(hass, lambda: state(hass, "binary_sensor", f"{GUARD}_power").state == "off")
    await sim.control(hass, "/sim/guard", online=False)
    await wait_for(hass, lambda: state(hass, "binary_sensor", f"{GUARD}_connectivity").state == "off")
    # Connectivity stays available to report the outage; the rest go unavailable.
    assert state(hass, "binary_sensor", f"{GUARD}_power").state == "unavailable"


async def test_detect_sensors(hass, sim):
    await setup(hass, sim)
    opening = state(hass, "binary_sensor", f"{DETECT}_opening")
    assert opening.state == "on" and opening.attributes["device_class"] == "door"
    assert state(hass, "binary_sensor", f"{DETECT}_motion").state == "on"
    assert state(hass, "sensor", f"{DETECT}_battery_health").state == "ok"
    await sim.control(hass, "/sim/detect", open=False, tamper=True)
    await wait_for(hass, lambda: state(hass, "binary_sensor", f"{DETECT}_opening").state == "off")
    assert state(hass, "binary_sensor", f"{DETECT}_tamper").state == "on"


async def test_motion_expires_locally(hass, sim, freezer):
    await setup(hass, sim)
    assert state(hass, "binary_sensor", f"{DETECT}_motion").state == "on"
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert state(hass, "binary_sensor", f"{DETECT}_motion").state == "off"


async def test_app_state_sensor_without_guard(hass, empty_sim):
    # No controller in tests: serve /controller/v1/state from a tiny aiohttp app.
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    async def handler(request):
        assert request.headers["Authorization"] == f"Bearer {empty_sim.token}"
        return web.json_response({"state": "UNPROVISIONED", "problems": []})

    app = web.Application()
    app.router.add_get("/controller/v1/state", handler)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        await setup(hass, empty_sim, controller_port=server.port)
        entry = hass.config_entries.async_entries("secure_alarm_companion")[0]
        s = state(hass, "sensor", f"{entry.entry_id}_app_state")
        assert s.state == "unprovisioned"
        assert s.attributes["options"] == ["unprovisioned", "provisioned", "enrolled", "fault"]
        assert entity_id(hass, "alarm_control_panel", f"{GUARD}_alarm") is None
        await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await server.close()
```

The `freezer` fixture comes with the Home Assistant harness. Freezing time leaves the simulator's real clock alone: expiry is computed locally from `last_motion_utc`, which is what this test checks.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration/test_sensors.py -q`
Expected: FAIL (entities do not exist).

- [ ] **Step 3: Implement**

Append to `coordinator.py`:

```python
APP_STATE_REFRESH = timedelta(seconds=30)


class AppStateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """The controller's lifecycle state (/controller/v1/state), polled."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SacClient) -> None:
        super().__init__(hass, LOGGER, config_entry=entry, name=f"{DOMAIN} app state",
                         update_interval=APP_STATE_REFRESH)
        self.client = client

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self.client.get_controller_state()
        except SacAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except SacError as err:
            raise UpdateFailed(str(err)) from err
```

Add `from datetime import timedelta` to the imports.

In `__init__.py`:
- `PLATFORMS = [Platform.ALARM_CONTROL_PANEL, Platform.BINARY_SENSOR, Platform.SENSOR]`.
- After the first refresh of the main coordinator, add:

```python
    app_state = None
    if entry.data.get(CONF_CONTROLLER_PORT):
        app_state = AppStateCoordinator(hass, entry, client)
        await app_state.async_refresh()  # failure is not fatal: the sensor shows unavailable
    entry.runtime_data = SacRuntime(client=client, coordinator=coordinator, app_state=app_state)
```

Also:
- import `AppStateCoordinator`;
- type the field as `app_state: AppStateCoordinator | None = None`.

`binary_sensor.py`:

```python
"""Binary sensors for the Guard and each Detect (spec §6.2)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass, BinarySensorEntity, BinarySensorEntityDescription)
from homeassistant.const import EntityCategory
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from . import SacConfigEntry
from .const import MOTION_WINDOW_S
from .entity import DetectEntity, GuardEntity, async_add_devices


@dataclass(frozen=True, kw_only=True)
class SacBinaryDescription(BinarySensorEntityDescription):
    is_on: Callable[[dict[str, Any]], bool]


GUARD_SENSORS = (
    SacBinaryDescription(key="tamper", translation_key="tamper",
                         device_class=BinarySensorDeviceClass.TAMPER,
                         is_on=lambda s: s.get("tamper_state") == "TAMPERED"),
    SacBinaryDescription(key="power", translation_key="mains_power",
                         device_class=BinarySensorDeviceClass.POWER,
                         is_on=lambda s: bool((s.get("power") or {}).get("ac_present"))),
    SacBinaryDescription(key="problem", translation_key="problem",
                         device_class=BinarySensorDeviceClass.PROBLEM,
                         is_on=lambda s: bool(s.get("blocking_issues"))),
    SacBinaryDescription(key="battery_low", translation_key="backup_battery_low",
                         device_class=BinarySensorDeviceClass.BATTERY,
                         is_on=lambda s: (s.get("power") or {}).get("battery_health") in ("LOW", "VERY_LOW")),
)

DETECT_SENSORS = (
    SacBinaryDescription(key="tamper", translation_key="tamper",
                         device_class=BinarySensorDeviceClass.TAMPER,
                         is_on=lambda d: d.get("tamper_state") == "TAMPERED"),
    SacBinaryDescription(key="battery_low", device_class=BinarySensorDeviceClass.BATTERY,
                         is_on=lambda d: d.get("battery_status") in ("LOW", "CRITICAL")),
)

OPENING_CLASS = {"DOOR": BinarySensorDeviceClass.DOOR, "WINDOW": BinarySensorDeviceClass.WINDOW}


async def async_setup_entry(hass: HomeAssistant, entry: SacConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data.coordinator

    def guard(status):
        return ([GuardBinary(coordinator, d) for d in GUARD_SENSORS]
                + [GuardConnectivity(coordinator, "connectivity")])

    def detect(status, d):
        entities = [DetectBinary(coordinator, d, desc) for desc in DETECT_SENSORS]
        entities += [DetectMotion(coordinator, d, "motion"),
                     DetectConnectivity(coordinator, d, "connectivity")]
        if d.get("placement") != "WALL":  # a wall-mounted Detect is a motion sensor only
            entities.append(DetectOpening(coordinator, d, "opening"))
        return entities

    async_add_devices(entry, coordinator, async_add_entities, guard=guard, detect=detect)


class GuardBinary(GuardEntity, BinarySensorEntity):
    entity_description: SacBinaryDescription

    def __init__(self, coordinator, description: SacBinaryDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool:
        return self.entity_description.is_on(self.status)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key == "problem":
            return {"issues": list(self.status.get("blocking_issues") or [])}
        return None


class GuardConnectivity(GuardEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:  # must stay available to report that the Guard is offline
        return self.coordinator.last_update_success and self.coordinator.data is not None

    @property
    def is_on(self) -> bool:
        return bool(self.status.get("online"))


class DetectBinary(DetectEntity, BinarySensorEntity):
    entity_description: SacBinaryDescription

    def __init__(self, coordinator, detect, description: SacBinaryDescription) -> None:
        super().__init__(coordinator, detect, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool:
        return self.entity_description.is_on(self.detect or {})


class DetectOpening(DetectEntity, BinarySensorEntity):
    def __init__(self, coordinator, detect, key) -> None:
        super().__init__(coordinator, detect, key)
        self._attr_device_class = OPENING_CLASS.get(detect.get("placement"),
                                                    BinarySensorDeviceClass.OPENING)

    @property
    def is_on(self) -> bool:
        return (self.detect or {}).get("open_close_state") == "OPEN"


class DetectConnectivity(DetectEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        return (self.coordinator.last_update_success
                and bool((self.coordinator.data or {}).get("online")) and self.detect is not None)

    @property
    def is_on(self) -> bool:
        return bool((self.detect or {}).get("online"))


class DetectMotion(DetectEntity, BinarySensorEntity):
    """Motion expires locally: upstream computes it from the clock and never pushes the end."""

    _attr_device_class = BinarySensorDeviceClass.MOTION
    _unsub: CALLBACK_TYPE | None = None

    def _remaining(self) -> float:
        ts = (self.detect or {}).get("last_motion_utc")
        last = dt_util.parse_datetime(ts) if ts else None
        if last is None:
            return 0.0
        return MOTION_WINDOW_S - (dt_util.utcnow() - last).total_seconds()

    @property
    def is_on(self) -> bool:
        return self._remaining() > 0

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._schedule_clear()
        self.async_on_remove(self._cancel)

    @callback
    def _handle_coordinator_update(self) -> None:
        self._schedule_clear()
        super()._handle_coordinator_update()

    @callback
    def _schedule_clear(self) -> None:
        self._cancel()
        remaining = self._remaining()
        if remaining > 0:
            self._unsub = async_call_later(self.hass, remaining + 0.5, self._clear)

    @callback
    def _clear(self, _now: datetime) -> None:
        self._unsub = None
        self.async_write_ha_state()

    @callback
    def _cancel(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
```

`sensor.py`:

```python
"""Sensors: Guard backup battery, Detect battery health and temperature, app state."""
from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass, SensorEntity, SensorStateClass)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import SacConfigEntry
from .const import DOMAIN, TITLE
from .entity import DetectEntity, GuardEntity, async_add_devices

BATTERY_HEALTH = ["ok", "degraded", "low", "critical"]
APP_STATES = ["unprovisioned", "provisioned", "enrolled", "fault"]


async def async_setup_entry(hass: HomeAssistant, entry: SacConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    runtime = entry.runtime_data
    coordinator = runtime.coordinator
    if runtime.app_state is not None:
        async_add_entities([AppStateSensor(runtime.app_state, entry)])
    async_add_devices(
        entry, coordinator, async_add_entities,
        guard=lambda status: [GuardBattery(coordinator, "battery")],
        detect=lambda status, d: [DetectBatteryHealth(coordinator, d, "battery_health"),
                                  DetectTemperature(coordinator, d, "temperature")])


class GuardBattery(GuardEntity, SensorEntity):
    _attr_translation_key = "backup_battery"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> int | None:
        return (self.status.get("power") or {}).get("battery_pct")


class DetectBatteryHealth(DetectEntity, SensorEntity):
    _attr_translation_key = "battery_health"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = BATTERY_HEALTH

    @property
    def native_value(self) -> str | None:
        value = str((self.detect or {}).get("battery_health") or "").lower()
        return value if value in BATTERY_HEALTH else None


class DetectTemperature(DetectEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> float | None:
        return (self.detect or {}).get("battery_temperature_c")


class AppStateSensor(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "app_state"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = APP_STATES
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry: SacConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_app_state"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name=TITLE,
                                            entry_type=DeviceEntryType.SERVICE)

    @property
    def native_value(self) -> str | None:
        value = str((self.coordinator.data or {}).get("state") or "").lower()
        return value if value in APP_STATES else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"problems": list((self.coordinator.data or {}).get("problems") or [])}
```

Add an `entity` section to `strings.json` and `translations/en.json`:

```json
  "entity": {
    "binary_sensor": {
      "tamper": {"name": "Tamper"},
      "mains_power": {"name": "Mains power"},
      "problem": {"name": "Problem"},
      "backup_battery_low": {"name": "Backup battery low"}
    },
    "sensor": {
      "backup_battery": {"name": "Backup battery"},
      "battery_health": {"name": "Battery health",
        "state": {"ok": "OK", "degraded": "Degraded", "low": "Low", "critical": "Critical"}},
      "app_state": {"name": "App state",
        "state": {"unprovisioned": "Waiting for the Guard", "provisioned": "Provisioned",
                  "enrolled": "Enrolled", "fault": "Fault"}}
    }
  },
```

- [ ] **Step 4: Run the tests**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add custom_components/secure_alarm_companion tests/integration/test_sensors.py
git commit -m "feat(integration): Guard and Detect sensors, local motion expiry, app state sensor"
```

---

### Task 8: Service user — code-less arm and disarm

**Files:**
- Create: `custom_components/secure_alarm_companion/service_user.py`
- Modify:
  - `custom_components/secure_alarm_companion/__init__.py` (create `ServiceUser`, ensure it when a Guard is present)
  - `custom_components/secure_alarm_companion/alarm_control_panel.py` (code-less paths, retry once after a rejection)
  - `custom_components/secure_alarm_companion/config_flow.py` (`async_get_options_flow`, `SacOptionsFlow`)
  - `strings.json` and `translations/en.json` (`options`, `issues`, `exceptions.codeless_off`)
- Test: `tests/integration/test_service_user.py`

**Interfaces:**
- `ServiceUser(hass, entry, client)`:
  - `enabled: bool` is the `codeless_disarm` option, default True;
  - `async_ensure() -> str | None` returns the PIN, creating the user only if the Guard already has a user;
  - `async_replace() -> str | None` recreates the user and raises the repair issue;
  - `async_rotate() -> None`;
  - `async_remove() -> None`.
- Stored in `entry.data["service_user"] = {"id": str, "pin": str}`.
- Repair issue ID `service_user_recreated`, translation key `service_user_recreated`.

- [ ] **Step 1: Write the failing tests**

`tests/integration/test_service_user.py`:

```python
import aiohttp
import pytest

from homeassistant.components.alarm_control_panel import AlarmControlPanelState
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir

from custom_components.secure_alarm_companion.api import SacClient

from .conftest import make_entry, wait_for

ENTITY = "alarm_control_panel.nest_guard"


async def users(sim):
    async with aiohttp.ClientSession() as session:
        return await SacClient(session, sim.host, sim.port, sim.token).get_users()


async def history(sim):
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{sim.url}/api/v1/history?limit=5",
                               headers={"Authorization": f"Bearer {sim.token}"}) as r:
            return (await r.json())["events"]


async def setup(hass, s, options=None):
    entry = make_entry(s, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def call(hass, service, **data):
    await hass.services.async_call("alarm_control_panel", service, {"entity_id": ENTITY, **data},
                                   blocking=True)


async def test_created_and_used_without_a_code(hass, sim):
    entry = await setup(hass, sim)
    stored = await wait_for(hass, lambda: entry.data.get("service_user"))
    assert len(stored["pin"]) == 8 and stored["pin"].isdigit()
    names = {u["name"]: u for u in await users(sim)}
    assert names["Home Assistant"]["role"] == "Service" and names["Home Assistant"]["id"] == stored["id"]
    await call(hass, "alarm_arm_away")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_AWAY)
    await call(hass, "alarm_disarm")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED)
    assert (await history(sim))[0]["actor"] == "Home Assistant"


async def test_not_created_before_the_guard_has_users(hass, empty_sim):
    entry = await setup(hass, empty_sim)
    await hass.async_block_till_done()
    assert "service_user" not in entry.data
    assert await users(empty_sim) == []


async def test_recreated_when_deleted(hass, sim):
    entry = await setup(hass, sim)
    stored = await wait_for(hass, lambda: entry.data.get("service_user"))
    async with aiohttp.ClientSession() as session:
        await SacClient(session, sim.host, sim.port, sim.token).delete_user(stored["id"])
    await call(hass, "alarm_arm_home")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    await call(hass, "alarm_disarm")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED)
    assert entry.data["service_user"]["id"] != stored["id"]
    assert ir.async_get(hass).async_get_issue("secure_alarm_companion", "service_user_recreated")


async def test_option_off_removes_user_and_requires_a_code(hass, sim):
    entry = await setup(hass, sim)
    await wait_for(hass, lambda: entry.data.get("service_user"))
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"codeless_disarm": False, "rotate_service_passcode": False})
    await hass.async_block_till_done()
    assert "Home Assistant" not in {u["name"] for u in await users(sim)}
    assert "service_user" not in entry.data
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "alarm_disarm")
    assert err.value.translation_key == "code_required"


async def test_rotate(hass, sim):
    entry = await setup(hass, sim)
    before = await wait_for(hass, lambda: entry.data.get("service_user"))
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"codeless_disarm": True, "rotate_service_passcode": True})
    await hass.async_block_till_done()
    after = entry.data["service_user"]
    assert after["id"] == before["id"] and after["pin"] != before["pin"]
    await call(hass, "alarm_arm_home")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    await call(hass, "alarm_disarm")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED)
```

In `tests/integration/test_alarm_panel.py`, the no-code disarm assertion in `test_arm_and_disarm` now succeeds through the service user. Give that file's `setup()` an `options=None` parameter passed to `make_entry(s, options=options)`, and call `setup(hass, sim, options={"codeless_disarm": False})` in `test_arm_and_disarm`. Keep the `code_required` assertion.

The first test's history assertion relies on the simulator echoing the arm command's actor into its synthetic event (Task 2 and plan 1). If upstream labels it differently, assert on the actor that `client.disarm` returns. Do it by spying on `SacClient.disarm` with `wraps`, and assert `result["actor"] == "Home Assistant"`. Note in the report which one held.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration/test_service_user.py -q`
Expected: FAIL (no service user is created).

- [ ] **Step 3: Implement `service_user.py`**

```python
"""The integration's own Guard user for actions without a code (spec §6.3)."""
from __future__ import annotations

import asyncio
import secrets

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .api import SacClient, SacError
from .const import CONF_CODELESS, CONF_SERVICE_USER, DOMAIN, LOGGER

NAME = "Home Assistant"
ROLE = "Service"
ISSUE = "service_user_recreated"


def new_pin() -> str:
    """8 random digits: upstream accepts 4-8 ASCII digits only."""
    return "".join(secrets.choice("0123456789") for _ in range(8))


class ServiceUser:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SacClient) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self._entry.options.get(CONF_CODELESS, True))

    def _stored(self) -> dict | None:
        return self._entry.data.get(CONF_SERVICE_USER)

    def _store(self, value: dict | None) -> None:
        data = {k: v for k, v in self._entry.data.items() if k != CONF_SERVICE_USER}
        if value is not None:
            data[CONF_SERVICE_USER] = value
        self._hass.config_entries.async_update_entry(self._entry, data=data)

    async def async_ensure(self) -> str | None:
        """The service PIN, creating the user if needed; None if off or no Guard owner yet."""
        if not self.enabled:
            return None
        async with self._lock:
            users = await self._client.get_users()
            if not users:
                return None  # the first user created would become the Guard's owner (dict_key 1)
            stored = self._stored()
            if stored and any(u.get("id") == stored["id"] for u in users):
                return stored["pin"]
            return await self._create(recreated=stored is not None)

    async def async_replace(self) -> str | None:
        """The stored PIN was rejected: drop the user and create a new one."""
        if not self.enabled:
            return None
        async with self._lock:
            stored = self._stored()
            if stored:
                try:
                    await self._client.delete_user(stored["id"])
                except SacError:
                    LOGGER.debug("could not delete the stale service user")
            return await self._create(recreated=True)

    async def _create(self, *, recreated: bool) -> str:
        pin = new_pin()
        user = await self._client.create_user(NAME, pin, ROLE)
        self._store({"id": user["id"], "pin": pin})
        if recreated:
            ir.async_create_issue(self._hass, DOMAIN, ISSUE, is_fixable=False,
                                  severity=ir.IssueSeverity.WARNING, translation_key=ISSUE)
        LOGGER.info("created the Guard user %r for actions without a code", NAME)
        return pin

    async def async_rotate(self) -> None:
        async with self._lock:
            stored = self._stored()
            if not stored:
                return
            pin = new_pin()
            await self._client.update_user(stored["id"], pin=pin)
            self._store({"id": stored["id"], "pin": pin})

    async def async_remove(self) -> None:
        async with self._lock:
            stored = self._stored()
            if stored:
                await self._client.delete_user(stored["id"])
            self._store(None)
```

- [ ] **Step 4: Wire it in**

In `__init__.py`:
- type `service_user: ServiceUser | None = None` in `SacRuntime`;
- create `service_user = ServiceUser(hass, entry, client)` and pass it to `SacRuntime(...)`;
- after `coordinator.async_start_stream()`, add:

```python
    async def _ensure_quietly() -> None:
        try:
            await service_user.async_ensure()
        except SacError as err:
            LOGGER.warning("could not set up the Home Assistant Guard user: %s", err)

    @callback
    def _on_update() -> None:
        if coordinator.data is not None and service_user.enabled and not entry.data.get(CONF_SERVICE_USER):
            entry.async_create_background_task(hass, _ensure_quietly(), f"{DOMAIN} service user")

    _on_update()
    entry.async_on_unload(coordinator.async_add_listener(_on_update))
```

Add the imports: `callback` from `homeassistant.core`; `SacError`; `CONF_SERVICE_USER`, `DOMAIN` and `LOGGER`; `ServiceUser`.

A listener can fire many times before the user exists, so guard against duplicate creation: the lock in `async_ensure` plus its `GET /users` check. That is enough. Leave a short comment saying so.

In `alarm_control_panel.py`, replace `async_alarm_disarm` and `_arm`:

```python
    async def async_alarm_disarm(self, code: str | None = None) -> None:
        if code:
            await _run(self.coordinator.client.disarm(code))
            return
        await self._without_code(self.coordinator.client.disarm, required=True)

    async def _arm(self, mode: str, code: str | None) -> None:
        if code:
            await _run(self.coordinator.client.arm(mode, code))
            return
        # Send the service PIN so history says "Home Assistant", not the first user (ruling 3).
        await self._without_code(lambda pin: self.coordinator.client.arm(mode, pin), required=False)

    async def _without_code(self, send, *, required: bool) -> None:
        service = self._entry.runtime_data.service_user
        try:
            pin = await service.async_ensure() if service else None
        except SacError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="cannot_connect") from err
        if pin is None:
            if required:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="code_required")
            await _run(send(None))
            return
        try:
            await send(pin)
        except SacCommandError as err:
            if err.outcome != "INVALID_PIN":
                raise _translate(err) from err
            pin = await service.async_replace()  # someone edited or removed the user (spec §6.3)
            await _run(send(pin))
        except SacError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="cannot_connect") from err
```

and split the error translation out of `_run`:

```python
def _translate(err: SacCommandError) -> HomeAssistantError:
    if err.outcome in PIN_OUTCOMES:
        return ServiceValidationError(translation_domain=DOMAIN, translation_key=PIN_OUTCOMES[err.outcome])
    return HomeAssistantError(translation_domain=DOMAIN, translation_key="command_failed",
                              translation_placeholders={"message": str(err)})


async def _run(awaitable) -> dict:
    try:
        return await awaitable
    except SacCommandError as err:
        raise _translate(err) from err
    except SacError as err:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="cannot_connect") from err
```

`async_ensure` recreates a user deleted outside Home Assistant before the command is sent, which is what `test_recreated_when_deleted` checks. `async_replace` covers a user whose passcode was changed outside Home Assistant.

In `config_flow.py`, add:

```python
from homeassistant.config_entries import ConfigEntry, OptionsFlowWithReload
from homeassistant.core import callback

from .const import CONF_CODELESS, CONF_ROTATE


class SacOptionsFlow(OptionsFlowWithReload):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            service = self.config_entry.runtime_data.service_user
            try:
                if not user_input[CONF_CODELESS]:
                    await service.async_remove()
                elif user_input.get(CONF_ROTATE):
                    await service.async_rotate()
            except SacError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(data={CONF_CODELESS: user_input[CONF_CODELESS]})
        schema = vol.Schema({
            vol.Required(CONF_CODELESS, default=self.config_entry.options.get(CONF_CODELESS, True)): bool,
            vol.Optional(CONF_ROTATE, default=False): bool,
        })
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
```

and, inside `SacConfigFlow`:

```python
    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> SacOptionsFlow:
        return SacOptionsFlow()
```

Turning the option back on creates the user again on the next update or the next code-less action.

Add to `strings.json` and `translations/en.json`, at the top level:

```json
  "options": {
    "step": {
      "init": {
        "title": "Actions without a code",
        "description": "Automations and dashboard buttons can arm and disarm without a code. Home Assistant then uses its own Guard user, \"Home Assistant\", whose random 8-digit passcode is stored in Home Assistant and never shown. That passcode also works on the Guard's keypad. Anyone who can call services in Home Assistant can disarm.",
        "data": {
          "codeless_disarm": "Allow arming and disarming without a code",
          "rotate_service_passcode": "Change the Home Assistant user's passcode now"
        }
      }
    },
    "error": {"cannot_connect": "Cannot reach the app."}
  },
  "issues": {
    "service_user_recreated": {
      "title": "The Home Assistant Guard user was recreated",
      "description": "The Guard user named \"Home Assistant\" was missing or its passcode was changed outside Home Assistant, so a new one was created. If you did not remove it yourself, check who has access to the Guard's users."
    }
  },
```

- [ ] **Step 5: Run the tests**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add custom_components/secure_alarm_companion tests/integration
git commit -m "feat(integration): Home Assistant service user for code-less arm and disarm"
```

---

### Task 9: OpenAPI contract

**Files:**
- Create: `contract/openapi.yaml`
- Test: `tests/integration/test_openapi.py`

**Interfaces:**
- `components.schemas`:
  - `Status`, `Detect`, `Power`, `Device`, `GuardOptions`
  - `User`, `UsersResponse`, `UserResponse`
  - `CommandResult`, `CommandError`, `Health`, `ControllerState`, `Error`
- Every value in `api.PATHS` is a key of `paths`.

- [ ] **Step 1: Write the failing test**

`tests/integration/test_openapi.py`:

```python
import json
from pathlib import Path

import aiohttp
import jsonschema
import pytest
import yaml

from custom_components.secure_alarm_companion.api import PATHS, SacClient

REPO = Path(__file__).resolve().parents[2]
SPEC = yaml.safe_load((REPO / "contract/openapi.yaml").read_text())


def validator(name):
    # OpenAPI 3.1 schemas are JSON Schema 2020-12; resolve #/components/schemas/... refs.
    schema = {"$ref": f"#/components/schemas/{name}", "components": SPEC["components"]}
    return jsonschema.Draft202012Validator(schema)


FIXTURES = [
    ("health.json", "Health"), ("status_disarmed.json", "Status"),
    ("status_armed_home.json", "Status"), ("status_armed_away.json", "Status"),
    ("status_arming_away.json", "Status"), ("status_prealarming.json", "Status"),
    ("status_alarming.json", "Status"), ("status_offline.json", "Status"),
    ("users.json", "UsersResponse"), ("users_two.json", "UsersResponse"),
    ("create_user.json", "UserResponse"), ("arm_result.json", "CommandResult"),
    ("disarm_invalid_pin.json", "CommandError"),
]


@pytest.mark.parametrize(("fixture", "schema"), FIXTURES)
def test_fixture_matches_schema(fixture, schema):
    validator(schema).validate(json.loads((REPO / "contract/fixtures" / fixture).read_text()))


def test_client_paths_are_in_the_spec():
    assert set(PATHS.values()) <= set(SPEC["paths"])


async def test_live_responses_match(sim):
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, sim.host, sim.port, sim.token)
        validator("Status").validate(await client.get_status())
        validator("UsersResponse").validate({"users": await client.get_users()})
        validator("User").validate(await client.create_user("Spec Check", "13572468", "Family"))
```

- [ ] **Step 2: Run it and see it fail**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration/test_openapi.py -q`
Expected: FAIL (`FileNotFoundError: contract/openapi.yaml`).

- [ ] **Step 3: Write `contract/openapi.yaml`**

The schemas list only the fields the integration reads, and they set `additionalProperties: true`. They are a floor, not a full description of upstream. Timestamps are `type: [string, "null"]`, because fixtures replace them with `"<volatile>"`.

```yaml
openapi: 3.1.0
info:
  title: Secure Alarm Companion app API
  version: "0.1.1"
  description: >-
    The subset of upstream's wyse_guard_api (pinned in upstream.lock) and of the
    controller that the Home Assistant integration relies on. Fields not listed
    may exist. Fixtures in contract/fixtures/ are validated against these schemas.
security:
  - bearer: []
paths:
  /api/v1/health:
    get:
      security: []
      responses:
        "200": {description: Always, content: {application/json: {schema: {$ref: "#/components/schemas/Health"}}}}
  /api/v1/status:
    get:
      responses:
        "200": {description: Guard status, content: {application/json: {schema: {$ref: "#/components/schemas/Status"}}}}
        "503": {description: No Guard yet (state file missing), content: {application/json: {schema: {$ref: "#/components/schemas/Error"}}}}
  /api/v1/events:
    get:
      description: >-
        text/event-stream. Frames "event: state|arm_change" carry a Status;
        "event: alarm" carries {level, source, prealarm_duration_sec, arm_mode};
        ": keepalive" comments every 15 s. No frame is sent until a Guard exists.
      responses:
        "200": {description: Event stream}
  /api/v1/users:
    get:
      responses:
        "200": {description: Users, content: {application/json: {schema: {$ref: "#/components/schemas/UsersResponse"}}}}
    post:
      requestBody:
        content:
          application/json:
            schema:
              type: object
              required: [name, pin]
              properties:
                name: {type: string, maxLength: 32}
                pin: {type: string, pattern: "^[0-9]{4,8}$"}
                role: {type: string, maxLength: 16}
      responses:
        "201": {description: Created, content: {application/json: {schema: {$ref: "#/components/schemas/UserResponse"}}}}
        "400": {description: Invalid, content: {application/json: {schema: {$ref: "#/components/schemas/Error"}}}}
  /api/v1/users/{user_id}:
    parameters:
      - {name: user_id, in: path, required: true, schema: {type: string}}
    put:
      requestBody:
        content:
          application/json:
            schema:
              type: object
              properties:
                pin: {type: string, pattern: "^[0-9]{4,8}$"}
                name: {type: string}
                enabled: {type: boolean}
      responses:
        "200": {description: Updated, content: {application/json: {schema: {$ref: "#/components/schemas/UserResponse"}}}}
        "404": {description: Not found}
    delete:
      responses:
        "200": {description: Deleted}
        "400": {description: Cannot delete the last user}
        "404": {description: Not found}
  /api/v1/command/arm:
    post:
      requestBody:
        content:
          application/json:
            schema:
              type: object
              required: [mode]
              properties:
                mode: {enum: [HOME_AND_GUARDING, AWAY_AND_GUARDING]}
                pin: {type: string}
      responses:
        "200": {description: Accepted, content: {application/json: {schema: {$ref: "#/components/schemas/CommandResult"}}}}
        "403": {description: Passcode refused, content: {application/json: {schema: {$ref: "#/components/schemas/CommandError"}}}}
        "502": {description: Guard did not accept}
  /api/v1/command/disarm:
    post:
      requestBody:
        content:
          application/json:
            schema: {type: object, required: [pin], properties: {pin: {type: string}}}
      responses:
        "200": {description: Accepted, content: {application/json: {schema: {$ref: "#/components/schemas/CommandResult"}}}}
        "400": {description: No passcode}
        "403": {description: Passcode refused, content: {application/json: {schema: {$ref: "#/components/schemas/CommandError"}}}}
        "502": {description: Guard did not accept}
  /api/v1/command/panic:
    post:
      requestBody:
        content:
          application/json:
            schema: {type: object, required: [action], properties: {action: {enum: [TRIGGER, END]}, pin: {type: string}}}
      responses:
        "200": {description: Accepted, content: {application/json: {schema: {$ref: "#/components/schemas/CommandResult"}}}}
  /controller/v1/state:
    get:
      description: Served by the controller on controller_port (discovery), to ingress or the bearer token.
      responses:
        "200": {description: Lifecycle, content: {application/json: {schema: {$ref: "#/components/schemas/ControllerState"}}}}
components:
  securitySchemes:
    bearer: {type: http, scheme: bearer}
  schemas:
    Error:
      type: object
      required: [error]
      properties: {error: {type: string}}
    Health:
      type: object
      required: [ok, guard_connected]
      properties: {ok: {type: boolean}, guard_connected: {type: boolean}, product: {type: string}}
    Power:
      type: object
      required: [ac_present, battery_pct, battery_health]
      properties:
        ac_present: {type: boolean}
        battery_pct: {type: [integer, "null"]}
        battery_health: {enum: [OK, LOW, VERY_LOW, UNKNOWN]}
    Device:
      type: object
      required: [node_id]
      properties:
        node_id: {type: string, pattern: "^[0-9a-f]{16}$"}
        guard_label: {type: string}
        model_label: {type: string}
        serial_number: {type: [string, "null"]}
        sw_version: {type: [string, "null"]}
    GuardOptions:
      type: object
      required: [arming_requires_auth]
      properties: {arming_requires_auth: {type: boolean}}
    Detect:
      type: object
      required: [node_id, online, open_close_state, placement, tamper_state, battery_status, battery_health]
      properties:
        node_id: {type: string, pattern: "^[0-9a-f]{16}$"}
        online: {type: boolean}
        open_close_state: {enum: [OPEN, CLOSED, UNKNOWN]}
        placement: {enum: [DOOR, WINDOW, WALL, OBJECT]}
        last_motion_utc: {type: [string, "null"]}
        tamper_state: {enum: [CLEAR, TAMPERED, UNKNOWN]}
        battery_status: {type: string}
        battery_health: {enum: [OK, DEGRADED, LOW, CRITICAL, UNKNOWN]}
        battery_temperature_c: {type: [number, "null"]}
        fixture_label: {type: [string, "null"]}
        where_label: {type: [string, "null"]}
        serial_number: {type: [string, "null"]}
        sw_version: {type: [string, "null"]}
    Status:
      type: object
      required: [online, arm_mode, arm_state, combined_alarm_state, tamper_state, blocking_issues, power, device, guard_options, detects]
      properties:
        online: {type: boolean}
        arm_mode: {enum: [DISARMED, HOME_AND_GUARDING, AWAY_AND_GUARDING]}
        arm_state: {enum: [DISARMED, ARMING, ARMED]}
        combined_alarm_state: {enum: [NOT_ALARMING, PREALARMING, ALARMING]}
        tamper_state: {enum: [CLEAR, TAMPERED, UNKNOWN]}
        blocking_issues: {type: array}
        power: {$ref: "#/components/schemas/Power"}
        device: {$ref: "#/components/schemas/Device"}
        guard_options: {$ref: "#/components/schemas/GuardOptions"}
        detects: {type: array, items: {$ref: "#/components/schemas/Detect"}}
    User:
      type: object
      required: [id, name, role, enabled]
      properties:
        id: {type: string}
        name: {type: string}
        role: {type: string}
        enabled: {type: boolean}
        user_id: {type: string}
    UsersResponse:
      type: object
      required: [users]
      properties: {users: {type: array, items: {$ref: "#/components/schemas/User"}}}
    UserResponse:
      type: object
      required: [user]
      properties: {user: {$ref: "#/components/schemas/User"}}
    CommandResult:
      type: object
      required: [ok, outcome]
      properties:
        ok: {const: true}
        outcome: {enum: [SUCCESS, ALREADY_APPLIED]}
        actor: {type: [string, "null"]}
    CommandError:
      type: object
      required: [ok, outcome, error]
      properties:
        ok: {const: false}
        outcome: {enum: [INVALID_PIN, PASSCODE_DISABLED, OUTSIDE_SCHEDULE, PIN_REQUIRED, FAILED, BLOCKED_BY_ISSUES]}
        error: {type: string}
    ControllerState:
      type: object
      required: [state, problems, version]
      properties:
        state: {enum: [UNPROVISIONED, PROVISIONED, ENROLLED, FAULT]}
        problems: {type: array, items: {type: string}}
        advertise_host: {type: [string, "null"]}
        advertise_host_source: {enum: [recorded, option, detected, none]}
        version: {type: string}
```

- [ ] **Step 4: Run the tests**

Run: `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration -q`
Expected: PASS.

If a fixture fails because upstream returns a value the schema does not allow, widen the schema to the real value and note it in the report. Never edit the fixture to fit.

- [ ] **Step 5: Commit**

```bash
git add contract/openapi.yaml tests/integration/test_openapi.py
git commit -m "docs(contract): OpenAPI for the API surface the integration uses, checked against fixtures"
```

---

### Task 10: Docs, ADR, spec and results

**Files:**
- Create:
  - `docs/decisions/0006-integration-mvp.md`
  - `docs/superpowers/plans/2026-11-30-plan-3-results.md`
- Modify:
  - `README.md` (install the integration)
  - `docs/superpowers/specs/2026-11-29-nest-secure-home-assistant-design.md` (§5.1, §6.1, §6.3, §9)
  - `docs/superpowers/plans/2026-11-29-roadmap.md` (plan 3 row)

**Interfaces:** none (documentation).

- [ ] **Step 1: README**

Add this section after "Install (development)":

```markdown
## Install the integration (development)

1. In Home Assistant, open HACS → ⋮ → Custom repositories, add `https://github.com/timmead/nest-secure-home-assistant` with type *Integration*, and install *Secure Alarm Companion*. Without HACS, copy `custom_components/secure_alarm_companion` into your Home Assistant `config/custom_components/`.
2. Restart Home Assistant.
3. Settings → Devices & services shows a discovered *Secure Alarm Companion*; select *Add*. The app state sensor appears at once; the Guard and Detects appear when the Guard is enrolled.
4. Optional: in the integration's *Configure* dialog, turn off arming and disarming without a code.

Integration tests: `uv venv -p 3.14 .venv-ha && VIRTUAL_ENV=.venv-ha uv pip install -r requirements-integration.txt`, then `.venv-ha/bin/python -m pytest -c tests/integration/pytest.ini tests/integration`.
```

- [ ] **Step 2: ADR 0006**

Write `docs/decisions/0006-integration-mvp.md`, dated 2026-11-30, status accepted. Use these sections:

- **Context:** one paragraph. Plan 3 builds the integration against the simulator, before hardware arrives.
- **Decision:** one bullet for each of rulings 2, 3, 4, 5, 7, 8 and 10 from this plan, each with its reason in one sentence.
- **Also decided:**
  - the client treats 503 as "no Guard yet";
  - entities are added when the Guard and each Detect first appear;
  - Guard connectivity stays available while the other entities go unavailable;
  - the app state sensor polls the controller every 30 s.
- **Consequences:**
  - code-less disarm needs an enrolled Guard with at least one user;
  - the service passcode is also a keypad code (spec §6.3);
  - Detect temperature is the battery temperature reading (`battery_temperature_c`), the only temperature upstream exposes.

- [ ] **Step 3: Spec updates**

- **§5.1:** In the `config.yaml` essentials, change "no `hassio_api`" to "`hassio_api: true` (default role, for `/network/info`; ADR 0005)". Replace the Options bullet with:

```markdown
- **Options:** `advertise_host` (`str?`) is an override. By default the controller detects the host's LAN IPv4 address from the Supervisor (`/network/info`), shows it on the app page for confirmation, and reports a FAULT if it later changes (ADR 0005). Also log level.
```

- **§6.1:** After the Config flow bullet, add: "One entry, `unique_id` = the domain. Rediscovery updates host, port and token (a reinstalled app has a new token). Reconfigure is deferred to plan 6."
- **§6.3:** At the end of the "Service user" paragraph, add: "It is created only once the Guard has at least one user, because the first user becomes the owner. Arm without a code also uses it, so history is attributed to Home Assistant (ADR 0006)."
- **§9:** In the Integration bullet, replace "against the fake" with "against the simulator (upstream's real API in a subprocess, with a control port)".

- [ ] **Step 4: Roadmap**

In the plan 3 row of `2026-11-29-roadmap.md`, append to the Exit cell: "Also: app 0.1.1 detects the host's LAN address (ADR 0005)."

- [ ] **Step 5: Results file**

`docs/superpowers/plans/2026-11-30-plan-3-results.md` has these sections:

1. **Outcome:**
   - test counts for both suites;
   - CI jobs and their status on the pull request;
   - which history attribution held in Task 8.
2. **Not verified:**
   - a real Guard, so every state is simulated;
   - Supervisor discovery reaching the integration on the Green;
   - `/network/info` on the Green;
   - HACS install from the custom repository;
   - hassfest and HACS until the pull request's CI runs.
3. **Inputs for plan 4:**
   - check that `last_motion_utc`, `online`, `combined_alarm_state`, `power.ac_present` and `battery_temperature_c` behave on real hardware as the simulator models them;
   - check that the service user's passcode push reaches the Guard (spike S6);
   - record whether a code-less disarm shows as "Home Assistant" in the Guard's own history.
4. **Inputs for plan 6:**
   - `changed_by` and events need the structured actor;
   - the reconfigure flow;
   - diagnostics redaction of `service_user.pin` and `token`.
5. **Manual acceptance on the Green**, as a checklist:
   1. Update the app to 0.1.1 and check that the page shows the detected address.
   2. Install the integration with HACS or by copying it.
   3. Accept the discovered entry and check that *App state* reads "Waiting for the Guard".
   4. After plan 4 enrols the Guard, check that the panel, the sensors and the "Home Assistant" Guard user appear.

- [ ] **Step 6: Commit**

```bash
git add README.md docs
git commit -m "docs: ADR 0006, spec and roadmap updates, plan 3 results"
```

---

## Self-review notes

- **Spec coverage (MVP scope):**
  - §6.1: discovery, manual and reauth are Task 5; the coordinator is Task 4.
  - §6.2: the panel is Task 6; the MVP binary sensors and sensors are Task 7.
  - §6.3: the service user, option, rotation and repair are Task 8.
  - §5.1 and ADR 0005: host detection is Task 1.
  - §9: the integration tests against the simulator are Tasks 3–8; the contract is Task 9.
  - Out-of-scope items are listed under Scope.
- **Type and name consistency:**
  - `SacClient` methods (Task 3) are used unchanged in Tasks 4–9.
  - `SacRuntime` fields: `app_state` comes in Task 7 and `service_user` in Task 8.
  - The unique_id keys in Task 7 match its tests.
  - `CONF_CODELESS = "codeless_disarm"` and `CONF_ROTATE = "rotate_service_passcode"` match the Task 8 tests.
  - `HostChoice.source` values match the snapshot's `advertise_host_source`, minus `recorded`, which the controller adds.
- **Known judgement points for implementers** (each with its fallback written in the task):
  - the TLV markers and `OLD_UTC` (Task 2);
  - the entity ID derivation (Task 6);
  - history attribution in the simulator (Task 8);
  - the HACS metadata checks (Task 5).
