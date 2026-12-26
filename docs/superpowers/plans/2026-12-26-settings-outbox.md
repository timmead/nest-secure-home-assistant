# Settings Outbox Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A change to a user, a PIN or a setting reaches the Guard by itself, and the app says honestly whether the Guard has it. Today it arrives only when someone presses *Finish setup*, so a removed PIN keeps working until then.

**Architecture:** One worker thread compares the saved settings with a record of what the Guard last accepted, and sends one group that differs. There is no list of pending changes, so every writer is covered, including upstream's own schedule timer, and a crash loses nothing. Finish setup no longer sends; it waits for the worker. The page shows each user and group, and the integration raises a Repair issue when a PIN change is stuck.

**Tech Stack:** Python 3.10 standard library only (controller), plain JavaScript (page), Home Assistant integration on Python 3.14, pytest, Node for the page tests.

**Spec:** [HA foundations design](../specs/2026-12-26-ha-foundations-design.md), section 4 and step A of section 11.

**How far this is proven:** The code below was built in a scratch copy and split into these tasks. Applying this document's code to commit `590fc2b` gives exactly the tree that was tested. The affected app tests pass after Tasks 1 to 6 and 8, and all tests that can run here pass at the end. That excludes the container scripts, `test_ha_client.py` (its `websocket` package was not installed), and anything on a real Guard.

## Global Constraints

- **Secrets.** PINs, keys and fingerprints never appear in a log, an error, a route or the page. A PIN has at most 8 digits, so even its fingerprint gives it away to anyone who has the key. Log the type of an exception, never its message.
- **Send full values.** Every push carries the core traits plus at most one more. This is the only form proven on the real Guard. Never send `235a0802`: it makes the Guard reconnect.
- **Armed.** Only PINs and Tags may go out while armed. Nothing goes out during the arming countdown, an entry delay or an alarm.
- **"Delivered" means that the Guard acknowledged it.** Do not show it for anything weaker.
- **Other work.** `main.py`, `server.py` and `page.html` are shared with lock link. Do not touch its own modules or `.upstream/`. No gateway patch in this step.
- **Detects.** A push to the Guard still sends Detects their settings as a side effect, but a setting used only by Detects does not start a push. Step D changes both.

## Review Focus

1. **A push without an answer, then the change is undone.** Bob is added, the answer is lost, Bob is removed. The settings now equal the last confirmed ones, but the Guard may hold Bob's PIN. Expected: Bob shows as *removed, but the PIN may still work*, and the PINs are sent again, also after a restart.
2. **A change during a push.** Expected: the record holds what was sent, so the change goes out next.
3. **Clock set back.** Expected: versions still climb, or the gateway ignores the file.
4. **A deleted user's ID given to a new user.** Upstream does this. Expected: the new one is *not yet active* and the old one is *removed, may still work*.
5. **Guard enrolled again, or another Guard.** Expected: the record starts over, with the opening steps.
6. **Resend pressed during a push.** Expected: that push's answer is not recorded.
7. **Alarm armed when the update is installed.** Expected: the first full push waits until it is off, because nothing tells us yet what the Guard has.
8. **The Guard reconnects by itself during a push.** It does this often. Expected: two more tries before the group counts as refused.
9. **Upstream's status without a report from the Guard says `DISARMED`.** Expected: the gate reads `arm_state().ready` and holds everything.
10. **The record is damaged or the disk is full.** Expected: everything is sent again, or kept in memory. Delivery goes on.

---

### Task 1: Which setting feeds which push

The map from saved settings to pushes, with a keyed fingerprint per push. The last two tests compare the map with the gateway's C++ source and with what upstream saves, so an upstream update that adds a setting fails here instead of never reaching the Guard.

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/settings_groups.py`
- Test: `tests/app/test_settings_groups.py`


**Interfaces:**
- Consumes: nothing
- Produces: `GROUPS: tuple[Group, ...]` (`name`, `traits`, `credentials`, …), `CORE = "passcodes"`, `CORE_STEPS`, `CORE_TRAITS`, `fingerprints(settings: dict, key: bytes) -> dict[str, str]`, `user_marks(settings: dict, key: bytes) -> list[dict]` (`id`, `name`, `enabled`, `fp`)

- [ ] **Step 1: Write the failing tests.**

`tests/app/test_settings_groups.py`:

````python
import copy
import re

import pytest

from sac_controller import settings_groups as sg
from tests.app.conftest import UPSTREAM_SERVER, load_upstream

KEY = b"k" * 32
USER = {"id": "1", "dict_key": 1, "user_id": "18b4300000000001", "name": "Ann", "pin": "424242",
        "role": "Owner", "enabled": True}
DETECT = {"node_id": "18b4300000000aaa", "major_fixture_type": 1, "minor_fixture_type": 2, "where_id": 0,
          "where_label": "Entryway", "fixture_label": "Door", "motion_enabled": True, "home_enabled": True,
          "away_enabled": True, "chime_sound": 1, "quiet_open_enabled": True, "pathlight_brightness": 2}
TAG = {"dict_key": 1, "token_id": "18b4300000000bbb", "user_id": "18b4300000000001",
       "public_key_hex": "04" + "11" * 64, "enabled": True}
SETTINGS = {"users": [USER], "detects": [DETECT], "nfc_tokens": [TAG]}


def changed(before, after):
    a, b = sg.fingerprints(before, KEY), sg.fingerprints(after, KEY)
    return {name for name in a if a[name] != b[name]}


@pytest.mark.parametrize("key,groups", [
    ("timezone_name", {"time_zone"}), ("utc_offset_minutes", {"time_zone"}),
    ("exit_allowance_sec", {"arm_settings"}), ("arming_requires_auth", {"arm_settings"}),
    ("prealarm_home_sec", {"alarm_settings"}), ("prealarm_away_sec", {"alarm_settings"}),
    ("motion_detection_enabled", {"motion", "intrusion"}), ("microphone_enabled", {"intrusion"}),
    ("home_motion_enabled", {"intrusion"}), ("away_glass_break_enabled", {"intrusion"}),
    ("bypass_feature_enabled", {"security_030c"}), ("where_id", {"location"}), ("guard_room", {"location"}),
    ("fabric_secret_hex", {"passcodes"}), ("epoch_key_hex", {"passcodes"}),
    ("version", set()), ("updated_at_utc", set()), ("guard_label", set()), ("pet_rejection_enabled", set()),
])
def test_top_level_keys(key, groups):
    assert changed(SETTINGS, {**SETTINGS, key: "new"}) == groups


@pytest.mark.parametrize("key,groups", [
    ("major_fixture_type", {"intrusion", "location"}), ("motion_enabled", {"intrusion"}),
    ("home_enabled", {"intrusion"}), ("fixture_label", {"location"}), ("where_id", {"location"}),
    ("chime_sound", {"chimes"}), ("node_id", {"intrusion", "detects", "location", "chimes"}),
    ("quiet_open_enabled", set()), ("placement", set()),
])
def test_detect_keys(key, groups):
    assert changed(SETTINGS, {**SETTINGS, "detects": [{**DETECT, key: "new"}]}) == groups


def test_users_tags_and_order():
    for key in sg.USER_KEYS:
        assert changed(SETTINGS, {**SETTINGS, "users": [{**USER, key: "new"}]}) == {"passcodes"}
    for key in sg.TAG_KEYS:
        assert changed(SETTINGS, {**SETTINGS, "nfc_tokens": [{**TAG, key: "new"}]}) == {"nest_tags"}
    assert changed(SETTINGS, {**SETTINGS, "users": [{**USER, "name": "x", "schedule_label": "y"}]}) == set()
    two = {**SETTINGS, "detects": [DETECT, {**DETECT, "node_id": "18b4300000000ccc"}]}
    assert changed(two, {**two, "detects": two["detects"][::-1]}) == set()


def test_fingerprints_depend_on_the_key_and_the_encoding(monkeypatch):
    assert not set(sg.fingerprints(SETTINGS, KEY).values()) & set(sg.fingerprints(SETTINGS, b"x" * 32).values())
    before = sg.fingerprints(SETTINGS, KEY)
    bumped = tuple(sg.Group(**{**g.__dict__, "encoding": 2}) if g.name == "motion" else g for g in sg.GROUPS)
    monkeypatch.setattr(sg, "GROUPS", bumped)
    after = sg.fingerprints(SETTINGS, KEY)
    assert {n for n in before if before[n] != after[n]} == {"motion"}


@pytest.mark.parametrize("damaged", [{}, {"users": None, "detects": 5, "nfc_tokens": ["x"]}])
def test_damaged_settings_do_not_raise(damaged):
    assert set(sg.fingerprints(damaged, KEY)) == set(sg.BY_NAME) and sg.user_marks(damaged, KEY) == []


# -- the lists cover everything --

TOP = {k for g in sg.GROUPS for k in g.top}
IN_DETECT = {"node_id"} | {k for g in sg.GROUPS for k in g.detect}
LISTS = {"users", "detects", "nfc_tokens"}


def gateway_keys(function):
    source = UPSTREAM_SERVER / "owner-service/wyse_owner_service_v2.cpp"
    if not source.is_file():
        pytest.skip("upstream not fetched; run scripts/fetch-upstream.sh")
    text = source.read_text(encoding="utf-8")
    start = re.search(rf"^static \w+ {function}\(.*\)\n{{", text, re.M).start()
    body = text[start:text.index("\n}\n", start)]
    keys = set(re.findall(r'ExtractJson\w+\(\w+, "(\w+)"', body))
    assert keys, function
    return keys


def test_every_key_the_gateway_reads_is_placed():
    assert gateway_keys("LoadGuardSettings") == TOP | sg.DETECT_ONLY_TOP | {"version", "pin", "user_id"}
    assert gateway_keys("ParseDetectsArray") == IN_DETECT | sg.DETECT_ONLY
    assert gateway_keys("ParseGuardUsersArray") == set(sg.USER_KEYS)
    assert gateway_keys("ParseNfcTokensArray") == set(sg.TAG_KEYS)


def test_every_key_upstream_saves_is_placed(tmp_path):
    api = load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api")
    path = tmp_path / "s.json"
    saved = api.save_settings_with_users(path, [copy.deepcopy(USER)], detects=[{"node_id": DETECT["node_id"]}])
    assert set(saved) - LISTS <= TOP | sg.DETECT_ONLY_TOP | sg.IGNORED_TOP
    assert set(saved["detects"][0]) <= IN_DETECT | sg.DETECT_ONLY | sg.IGNORED_DETECT
    assert set(saved["users"][0]) <= set(sg.USER_KEYS) | sg.IGNORED_USER
````

- [ ] **Step 2: Run them and confirm they fail.** Run: `python -m pytest tests/app/test_settings_groups.py -q`. Expected: FAIL (no module `settings_groups`).

- [ ] **Step 3: Implement.** `DETECT_ONLY*` and `IGNORED_*` exist only for the coverage tests. Their comments say why each key is left out.

`app/secure_alarm_companion/controller/sac_controller/settings_groups.py`:

````python
"""Which saved settings feed which push to the Guard, and their fingerprints.

One entry per push: the core traits together, and each other trait on its own. The
inputs are those the gateway reads when it writes the trait (wyse_owner_service_v2.cpp,
BuildServiceSettingsNotification). A key that belongs nowhere would never reach the
Guard, so tests/app/test_settings_groups.py checks every key the gateway reads and every
key upstream saves against these lists.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any

CORE = "passcodes"
CORE_STEPS: tuple[tuple[str, str], ...] = (  # the first time only, in this order
    ("setup_complete", "00001401"),
    ("app_keys", "00001401,0000001d"),
)
CORE_TRAITS = "00001401,0000001d,00000e01,00000d02"

USER_KEYS = ("dict_key", "user_id", "pin", "enabled")
TAG_KEYS = ("dict_key", "token_id", "user_id", "public_key_hex", "enabled")


@dataclass(frozen=True)
class Group:
    name: str
    traits: str
    top: tuple[str, ...] = ()
    detect: tuple[str, ...] = ()  # keys of each Detect; node_id is always included
    detects: bool = False         # the list of Detects itself is an input
    credentials: bool = False     # sent while armed, and without the settling delay
    encoding: int = 1             # raise when a patch changes how the trait is written


def _optional(name: str, trait: str, **kw: Any) -> Group:
    return Group(name, f"{CORE_TRAITS},{trait}", **kw)


GROUPS: tuple[Group, ...] = (
    Group(CORE, CORE_TRAITS, credentials=True, top=(
        "app_configuration_complete", "device_ready", "fabric_secret_hex", "epoch_key_hex",
        "master_key_physical_hex", "master_key_structure_hex", "master_key_control_hex")),
    _optional("nest_tags", "00000e0f", credentials=True),
    _optional("time_zone", "00001103", top=("timezone_name", "utc_offset_minutes")),
    _optional("arm_settings", "235a0304", top=("exit_allowance_sec", "arming_requires_auth")),
    _optional("alarm_settings", "235a0302", top=("prealarm_home_sec", "prealarm_away_sec")),
    _optional("motion", "235a020b", top=("motion_detection_enabled",)),
    _optional("intrusion", "235a0212", detects=True, top=(
        "motion_detection_enabled", "home_motion_enabled", "away_motion_enabled", "microphone_enabled",
        "home_glass_break_enabled", "away_glass_break_enabled"),
        detect=("major_fixture_type", "motion_enabled", "home_enabled", "away_enabled")),
    _optional("detects", "00001301", detects=True),
    _optional("security_030c", "235a030c", top=("bypass_feature_enabled",)),
    _optional("location", "235a2103", detects=True, top=("where_id", "guard_room"), detect=(
        "major_fixture_type", "minor_fixture_type", "where_id", "where_label", "fixture_label")),
    _optional("chimes", "235a0250", detects=True, detect=("chime_sound",)),
)
BY_NAME = {g.name: g for g in GROUPS}

# Read by the gateway, but only for a Detect's own settings (step D of the design).
DETECT_ONLY_TOP = frozenset({"pet_rejection_enabled"})
DETECT_ONLY = frozenset({"quiet_open_enabled", "pathlight_brightness"})
# Not settings of the Guard: bookkeeping, labels for people, and values derived from others.
# `pin` and `user_id` repeat the first user, and the gateway uses them only without users.
IGNORED_TOP = frozenset({"version", "updated_at_utc", "guard_label", "pin", "user_id"})
IGNORED_DETECT = frozenset({"placement", "pathlight_mode", "chime_mode"})
IGNORED_USER = frozenset({"id", "name", "role", "user_enabled", "schedule", "schedule_active",
                          "schedule_label"})
IGNORED_TAG = frozenset({"serial", "label", "tag_on", "added_utc"})


def _rows(value: Any) -> list[dict]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _pick(row: dict, keys: tuple[str, ...]) -> list:
    return [row.get(k) for k in keys]


def _inputs(group: Group, settings: dict) -> list:
    """Everything the trait is made from. Lists are sorted: their order does not reach the Guard."""
    parts: list = [_pick(settings, group.top)]
    if group.name == CORE:
        parts.append(sorted(json.dumps(_pick(u, USER_KEYS)) for u in _rows(settings.get("users"))))
    if group.name == "nest_tags":
        parts.append(sorted(json.dumps(_pick(t, TAG_KEYS)) for t in _rows(settings.get("nfc_tokens"))))
    if group.detects:
        parts.append(sorted(json.dumps(_pick(d, ("node_id", *group.detect)))
                            for d in _rows(settings.get("detects"))))
    return parts


def _mac(key: bytes, label: str, value: Any) -> str:
    # Keyed: a PIN has at most 8 digits, so a plain hash of it could be reversed by trying them all.
    return hmac.new(key, f"{label}\0{json.dumps(value)}".encode(), hashlib.sha256).hexdigest()


def fingerprints(settings: dict, key: bytes) -> dict[str, str]:
    return {g.name: _mac(key, f"{g.name}/{g.encoding}", _inputs(g, settings)) for g in GROUPS}


def user_marks(settings: dict, key: bytes) -> list[dict]:
    """One entry per user on the Guard's list: id, name, enabled and a fingerprint."""
    return [{"id": str(u.get("id") or u.get("user_id") or ""), "name": str(u.get("name") or ""),
             "enabled": bool(u.get("enabled", True)), "fp": _mac(key, "user/1", _pick(u, USER_KEYS))}
            for u in _rows(settings.get("users"))]
````

- [ ] **Step 4: Run them and confirm they pass.** Run the same command, then `python -m pytest -q`. Expected: all pass.

- [ ] **Step 5: Commit:** `feat: map saved settings to Guard pushes`

---

### Task 2: One push as a unit

Today `SettingsPush.run` sends all stages in one loop. The outbox needs to send one. `GatewayPush.send` is that loop's body. `SettingsPush` inherits the shared parts until Task 4 removes it, so its tests stay green here. The version now also stays above the last one the gateway reported, which covers a clock that was set back.

**Files:**
- Modify: `app/secure_alarm_companion/controller/sac_controller/settings_push.py`
- Test: `tests/app/test_gateway_push.py`


**Interfaces:**
- Consumes: `write_gateway_file`, `remove_gateway_file`, `is_live` (existing)
- Produces: `GatewayPush(layout, *, read_state, clock, sleep)` with `send(settings: dict, traits: str) -> tuple[str, str]` (verdict `accepted`, `refused`, `no_reply`, `resubscribed` or `lost_subscription`, and a detail), `live() -> bool`, `subscribed_at()`, `running() -> bool`

- [ ] **Step 1: Write the failing tests.**

`tests/app/test_gateway_push.py`:

````python
import json
import os
import stat
import time

import pytest

from sac_controller import settings_push as sp
from sac_controller.settings_push import GatewayPush

T0 = 1_800_000_000
OK = ("0x00000000", "0x0000")
SETTINGS = {"fabric_secret_hex": "s3cr3tfabric", "users": [{"name": "a", "pin": "424242"}], "version": 3}


def iso(e):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(e))


class FakeGuard:
    def __init__(
        self,
        layout,
        answer=lambda v, age: ("complete", OK),
        live=lambda t: True,
        sub=lambda t: "s1",
        used=None,
    ):
        self.layout, self.t = layout, float(T0)
        self.answer, self.is_live, self.sub, self.used = answer, live, sub, used
        self.seen, self.wrote = [], None
        self.push = GatewayPush(layout, read_state=self.state, clock=lambda: self.t, sleep=self.sleep)

    def sleep(self, s):
        self.t += s

    def state(self):
        rel = self.t - T0
        out = {
            "counter_sub_confirmed": self.is_live(rel),
            "subscribed_at_utc": self.sub(rel),
            "last_notify_utc": iso(self.t - 1),
        }
        if self.used is not None:
            out["settings_push"] = {"data_version": self.used}
        try:
            f = json.loads(self.layout.gateway_settings_file.read_text())
        except FileNotFoundError:
            return out
        if self.wrote is None:
            self.wrote = self.t
            self.seen.append(
                (f, stat.S_IMODE(os.stat(self.layout.gateway_settings_file).st_mode), self.push.running())
            )
        got = self.answer(f["version"], self.t - self.wrote)
        if got:
            kind, ack = got
            out["settings_push"] = {
                "data_version": f["version"] - (kind == "stale"),
                "complete": kind in ("complete", "stale"),
                "ack_profile": ack[0],
                "ack_code": ack[1],
                "phase": "p1-timeout" if kind == "timeout" else "p1",
            }
        return out

    def send(self, traits="00001401"):
        self.wrote = None
        return self.push.send(dict(SETTINGS), traits)


@pytest.mark.parametrize(
    "answer,want",
    [
        (lambda v, a: ("complete", OK), "accepted"),
        (lambda v, a: ("complete", ("0x0000000b", "0x0020")), "refused"),
        (lambda v, a: ("timeout", OK), "no_reply"),
        (lambda v, a: None, "no_reply"),
        (lambda v, a: ("stale", OK), "no_reply"),
        (lambda v, a: ("partial", OK), "no_reply"),
    ],
)
def test_verdicts(layout, answer, want):
    g = FakeGuard(layout, answer)
    assert g.send()[0] == want
    assert not layout.gateway_settings_file.exists() and g.push.running() is False


def test_resubscribed_and_lost(layout):
    assert (
        FakeGuard(layout, lambda v, a: None, sub=lambda t: "s1" if t < 5 else "s2").send()[0]
        == "resubscribed"
    )
    assert FakeGuard(layout, lambda v, a: None, live=lambda t: t < 1).send()[0] == "lost_subscription"


def test_file(layout):
    g = FakeGuard(layout)
    g.send("00001401,0000001d")
    f, mode, running = g.seen[0]
    assert f["sac_push_traits"] == "00001401,0000001d" and mode == 0o600 and running is True
    assert set(f) == set(SETTINGS) | {"sac_push_traits"}


def test_versions_climb_even_if_the_clock_goes_back(layout):
    g = FakeGuard(layout, used=T0 + 500)
    g.send()
    g.t = T0 - 1000
    g.used = None
    g.send()
    assert [f["version"] for f, _, _ in g.seen] == [T0 + 501, T0 + 502]


def test_file_removed_when_the_wait_raises(layout, monkeypatch):
    monkeypatch.setattr(GatewayPush, "_await_verdict", lambda *a: 1 / 0)
    g = FakeGuard(layout)
    with pytest.raises(ZeroDivisionError):
        g.push.send(dict(SETTINGS), "00001401")
    assert not layout.gateway_settings_file.exists() and g.push.running() is False


def test_cleanup_gateway_file_respects_a_running_push(layout):
    layout.gateway_settings_file.parent.mkdir(parents=True, exist_ok=True)
    layout.gateway_settings_file.write_text("{}")
    assert sp.cleanup_gateway_file(layout, lambda: True) is False
    assert layout.gateway_settings_file.exists()
    assert sp.cleanup_gateway_file(layout, lambda: False) is True
    assert not layout.gateway_settings_file.exists()
    assert sp.cleanup_gateway_file(layout, lambda: False) is False
````

- [ ] **Step 2: Run them and confirm they fail.** Run: `python -m pytest tests/app/test_gateway_push.py tests/app/test_settings_push.py -q`. Expected: FAIL (no `GatewayPush`).

- [ ] **Step 3: Implement.** `_state`, `_await_verdict` and `_gateway_verdict` move without changes.

````diff
diff --git a/app/secure_alarm_companion/controller/sac_controller/settings_push.py b/app/secure_alarm_companion/controller/sac_controller/settings_push.py
--- a/app/secure_alarm_companion/controller/sac_controller/settings_push.py
+++ b/app/secure_alarm_companion/controller/sac_controller/settings_push.py
@@ -180,13 +180,18 @@ def load_result(layout: Layout) -> dict:
 
 
-class SettingsPush:
-    def __init__(self, layout: Layout, *, read_settings: Callable[[], dict],
-                 read_state: Callable[[], dict], clock: Callable[[], float] = time.time,
-                 sleep: Callable[[float], None] = time.sleep):
+class GatewayPush:
+    """Sends one set of traits to the Guard and waits for its answer."""
+
+    def __init__(self, layout: Layout, *, read_state: Callable[[], dict],
+                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
         self._layout = layout
-        self._read_settings = read_settings
         self._read_state = read_state
         self._clock = clock
         self._sleep = sleep
+        self._last_version = 0
+        self._running = False
+
+    def running(self) -> bool:
+        return self._running
 
     def _state(self) -> dict:
@@ -198,4 +203,79 @@ class SettingsPush:
         return state if isinstance(state, dict) else {}
 
+    def live(self) -> bool:
+        return is_live(self._state(), self._clock())
+
+    def subscribed_at(self):
+        return self._state().get("subscribed_at_utc")
+
+    def _next_version(self, state: dict) -> int:
+        """Above everything the gateway has used, even after the clock was set back."""
+        push = state.get("settings_push")
+        used = push.get("data_version") if isinstance(push, dict) else None
+        self._last_version = max(int(self._clock()), self._last_version + 1,
+                                 used + 1 if type(used) is int else 0)
+        return self._last_version
+
+    def send(self, settings: dict, traits: str) -> tuple[str, str]:
+        """(verdict, detail). The caller has checked that the Guard is connected."""
+        state = self._state()
+        version = self._next_version(state)
+        self._running = True
+        try:
+            with _file_lock:
+                write_gateway_file(self._layout, settings, traits, version)
+            return self._await_verdict(version, state.get("subscribed_at_utc"))
+        finally:
+            try:
+                remove_gateway_file(self._layout)
+            finally:
+                self._running = False
+
+    def _await_verdict(self, version: int, subscribed_at=None) -> tuple[str, str]:
+        verdict, detail = self._gateway_verdict(version)
+        if verdict == "no_reply":
+            now_at = self._state().get("subscribed_at_utc")
+            if subscribed_at is not None and now_at is not None and now_at != subscribed_at:
+                return "resubscribed", "The Guard restarted its connection instead of answering"
+        return verdict, detail
+
+    def _gateway_verdict(self, version: int) -> tuple[str, str]:
+        deadline = self._clock() + ACK_WAIT_S
+        lost_since: Optional[float] = None
+        while True:
+            state = self._state()
+            now = self._clock()
+            push = state.get("settings_push")
+            push = push if isinstance(push, dict) else {}
+            if push.get("data_version") == version:
+                ack = (push.get("ack_profile"), push.get("ack_code"))
+                phase = str(push.get("phase") or "")
+                if phase.endswith("-timeout"):
+                    return "no_reply", "No answer from the Guard"
+                if push.get("complete") is True and ack == ACK_OK:
+                    return "accepted", ""
+                if ack != ACK_OK and ack != (None, None):
+                    return "refused", f"Guard answered {ack[0]}:{ack[1]}"
+            if is_live(state, now):
+                lost_since = None
+            else:
+                lost_since = now if lost_since is None else lost_since
+                if now - lost_since > LOST_GRACE_S:
+                    return "lost_subscription", "The Guard dropped its connection"
+            if now >= deadline:
+                return "no_reply", "No answer from the Guard"
+            self._sleep(POLL_S)
+
+
+class SettingsPush(GatewayPush):
+    def __init__(self, layout: Layout, *, read_settings: Callable[[], dict],
+                 read_state: Callable[[], dict], clock: Callable[[], float] = time.time,
+                 sleep: Callable[[float], None] = time.sleep):
+        self._layout = layout
+        self._read_settings = read_settings
+        self._read_state = read_state
+        self._clock = clock
+        self._sleep = sleep
+
     def _wait_live(self, limit: float, since: Optional[float] = None) -> bool:
         deadline = self._clock() + limit
@@ -266,36 +346,2 @@ class SettingsPush:
         return finish()
 
-    def _await_verdict(self, version: int, subscribed_at=None) -> tuple[str, str]:
-        verdict, detail = self._gateway_verdict(version)
-        if verdict == "no_reply":
-            now_at = self._state().get("subscribed_at_utc")
-            if subscribed_at is not None and now_at is not None and now_at != subscribed_at:
-                return "resubscribed", "The Guard restarted its connection instead of answering"
-        return verdict, detail
-
-    def _gateway_verdict(self, version: int) -> tuple[str, str]:
-        deadline = self._clock() + ACK_WAIT_S
-        lost_since: Optional[float] = None
-        while True:
-            state = self._state()
-            now = self._clock()
-            push = state.get("settings_push")
-            push = push if isinstance(push, dict) else {}
-            if push.get("data_version") == version:
-                ack = (push.get("ack_profile"), push.get("ack_code"))
-                phase = str(push.get("phase") or "")
-                if phase.endswith("-timeout"):
-                    return "no_reply", "No answer from the Guard"
-                if push.get("complete") is True and ack == ACK_OK:
-                    return "accepted", ""
-                if ack != ACK_OK and ack != (None, None):
-                    return "refused", f"Guard answered {ack[0]}:{ack[1]}"
-            if is_live(state, now):
-                lost_since = None
-            else:
-                lost_since = now if lost_since is None else lost_since
-                if now - lost_since > LOST_GRACE_S:
-                    return "lost_subscription", "The Guard dropped its connection"
-            if now >= deadline:
-                return "no_reply", "No answer from the Guard"
-            self._sleep(POLL_S)
````

- [ ] **Step 4: Run them and confirm they pass.** Run the same command, then `python -m pytest -q`. Expected: all pass.

- [ ] **Step 5: Commit:** `refactor: send one set of traits to the Guard as a unit`

---

### Task 3: The outbox

The decisions, the record and the worker. Nothing starts it yet. `tick()` does at most one push and holds no lock while it waits for the Guard, which can take 150 s.

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/outbox.py`
- Modify: `app/secure_alarm_companion/controller/sac_controller/paths.py`
- Test: `tests/app/test_outbox.py`


**Interfaces:**
- Consumes: Task 1; `GatewayPush.send/live/subscribed_at` (Task 2); `GuardApi.arm_state()` and `status()`; `write_private_json`; `Provisioning`
- Produces: `Outbox(layout, push, *, read_settings, target, gate, clock, mono, sleep)` with `tick() -> bool`, `run_forever()`, `status() -> dict` (`state`, `core`, `groups`, `users`, `pins`; has names), `summary() -> dict` (`state`, `pins`; no names), `resend_all()`, `retry_now()`; `make_gate(layout, push, api, *, clock)`; reasons `OFFLINE`, `ARMED`, `BUSY`, `RETRYING`, `AFTER_PASSCODES`; `Layout.delivery_file`

- [ ] **Step 1: Write the failing tests.**

`tests/app/test_outbox.py`:

````python
import copy
import json
import stat

import pytest

from sac_controller import outbox as ob
from sac_controller.arm_decision import ArmState
from sac_controller.guard_api import GuardApiError
from sac_controller.outbox import Outbox, load_record, make_gate
from sac_controller.provisioning import Provisioning
from sac_controller.settings_groups import CORE_TRAITS, GROUPS

GUARD = Provisioning("18b4300000000001", "0d4f000000000001", "192.168.1.42")
ANN = {"id": "1", "dict_key": 1, "user_id": "18b4300000000001", "name": "Ann", "pin": "424242",
       "role": "Owner", "enabled": True}
BOB = {"id": "2", "dict_key": 2, "user_id": "18b4300000000002", "name": "Bob", "pin": "535353",
       "role": "Guest", "enabled": True}
BASE = {"users": [ANN], "detects": [], "nfc_tokens": [], "fabric_secret_hex": "ab" * 36,
        "timezone_name": "UTC", "utc_offset_minutes": 0, "exit_allowance_sec": 60}
OPTIONAL = [g.name for g in GROUPS[1:]]


class World:
    """An outbox, its saved settings, a clock and a scripted Guard."""

    def __init__(self, layout):
        self.layout, self.t = layout, 1_800_000_000.0
        self.settings, self.guard = copy.deepcopy(BASE), GUARD
        self.hold, self.sub = (None, None), "s1"
        self.sent, self.answer = [], lambda settings, traits: ("accepted", "")
        self.box = self.start()

    def start(self):
        return Outbox(self.layout, self, read_settings=lambda: copy.deepcopy(self.settings),
                      target=lambda: self.guard, gate=lambda: self.hold, clock=lambda: self.t,
                      mono=lambda: self.t, sleep=lambda s: None)

    # what Outbox needs of GatewayPush
    def subscribed_at(self):
        return self.sub

    def send(self, settings, traits):
        self.sent.append((traits, copy.deepcopy(settings)))
        return self.answer(settings, traits)

    def run(self, seconds=10):
        """Pass time in 2 s steps, as the worker does. Returns the traits sent."""
        before, end = len(self.sent), self.t + seconds
        while self.t < end:
            while self.box.tick():
                self.t += 1
            self.t += ob.TICK_S
        return [t for t, _ in self.sent[before:]]

    def group(self, name):
        return next(g for g in self.box.status()["groups"] if g["name"] == name)

    def user(self, name):
        return next(u["state"] for u in self.box.status()["users"] if u["name"] == name)


@pytest.fixture
def world(layout):
    return World(layout)


@pytest.fixture
def settled(world):
    world.run()
    assert world.box.status()["state"] == "delivered"
    world.sent.clear()
    return world


def traits(name):
    return next(g.traits for g in GROUPS if g.name == name)


def test_first_run_sends_the_core_in_steps_then_each_group(world):
    assert world.run() == ["00001401", "00001401,0000001d", CORE_TRAITS, *map(traits, OPTIONAL)]
    assert world.box.status()["state"] == "delivered"
    assert world.run(3600) == []  # and then nothing


def test_nothing_happens_before_setup(world):
    world.guard = None
    assert world.run() == [] and world.box.status()["state"] == "inactive"


def test_one_change_sends_one_push(settled):
    settled.settings["exit_allowance_sec"] = 30
    assert settled.run() == [traits("arm_settings")]


def test_pin_change_goes_at_once_and_options_settle(settled):
    settled.settings["exit_allowance_sec"] = 30
    settled.settings["users"].append(BOB)
    assert settled.box.tick() is True
    assert settled.sent[-1][0] == CORE_TRAITS
    assert settled.box.tick() is False  # the option has not settled yet
    settled.t += ob.SETTLE_S
    assert settled.box.tick() is True and settled.sent[-1][0] == traits("arm_settings")


def test_a_burst_is_one_push(settled):
    for value in (10, 15, 30):
        settled.settings["exit_allowance_sec"] = value
        settled.box.tick()
        settled.t += 1
    assert settled.run() == [traits("arm_settings")]
    assert settled.sent[-1][1]["exit_allowance_sec"] == 30


def test_a_change_undone_sends_nothing(settled):
    settled.settings["exit_allowance_sec"] = 30
    settled.box.tick()
    settled.settings["exit_allowance_sec"] = 60
    assert settled.run() == []


def test_a_change_during_a_push_is_sent_after_it(settled):
    def answer(sent, _traits):
        settled.settings["users"] = [ANN]  # Bob is removed while his PIN is on its way
        return "accepted", ""
    settled.answer = answer
    settled.settings["users"] = [ANN, BOB]
    settled.box.tick()
    assert settled.user("Bob") == "removing"
    settled.run()
    assert [len(s["users"]) for _, s in settled.sent] == [2, 1]
    assert [u["name"] for u in settled.box.status()["users"]] == ["Ann"]


def test_schedule_opening_while_armed_is_sent(settled):
    settled.hold = (None, ob.ARMED)
    settled.settings["users"] = [ANN, {**BOB, "enabled": False}]
    settled.settings["exit_allowance_sec"] = 30
    assert settled.run() == [CORE_TRAITS]
    assert settled.user("Bob") == "off"
    settled.settings["users"][1]["enabled"] = True
    assert settled.run() == [CORE_TRAITS] and settled.user("Bob") == "active"
    assert settled.group("arm_settings")["reason"] == ob.ARMED
    settled.hold = (None, None)
    assert settled.run() == [traits("arm_settings")]


def test_the_first_push_waits_for_disarm(world):
    world.hold = (None, ob.ARMED)
    assert world.run(60) == [] and world.group("passcodes")["reason"] == ob.ARMED


def test_removed_user_stays_listed_until_the_guard_confirms(settled):
    settled.settings["users"] = [ANN, BOB]
    settled.run()
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.settings["users"] = [ANN]
    settled.run()
    assert settled.user("Bob") == "removing"
    assert settled.box.summary()["pins"] == {"delivered": False, "refused": False, "overdue": False}
    settled.run(ob.OVERDUE_S)
    assert settled.box.summary()["pins"]["overdue"] is True
    settled.hold = (None, None)
    settled.run()
    assert settled.box.summary()["pins"] == {"delivered": True, "refused": False, "overdue": False}
    assert [u["name"] for u in settled.box.status()["users"]] == ["Ann"]


def test_a_changed_pin_is_changing_not_active(settled):
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.settings["users"] = [{**ANN, "pin": "999999"}]
    settled.run()
    assert settled.user("Ann") == "changing"


def test_an_id_given_to_someone_else(settled):
    # Upstream gives a deleted user's ID to the next new user.
    settled.settings["users"] = [ANN, BOB]
    settled.run()
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.settings["users"] = [ANN, {**BOB, "name": "Cleo", "pin": "616161"}]
    settled.run()
    assert (settled.user("Cleo"), settled.user("Bob")) == ("not_yet_active", "removing")


def test_refused_group_stops_until_its_value_changes(settled):
    settled.answer = lambda s, t: ("refused", "Guard answered x") if t == traits("arm_settings") else ("accepted", "")
    settled.settings["exit_allowance_sec"] = 30
    settled.settings["timezone_name"] = "Europe/Paris"
    assert sorted(settled.run(7200)) == sorted([traits("arm_settings"), traits("time_zone")])
    assert settled.group("arm_settings")["state"] == "refused"
    settled.box = settled.start()  # a restart must not try it again either
    assert settled.run(7200) == []
    settled.answer = lambda s, t: ("accepted", "")
    settled.settings["exit_allowance_sec"] = 45
    assert settled.run() == [traits("arm_settings")]


def test_refused_passcodes_stop_everything(settled):
    settled.answer = lambda s, t: ("refused", "no")
    settled.settings["users"] = [ANN, BOB]
    settled.settings["exit_allowance_sec"] = 30
    assert settled.run(7200) == [CORE_TRAITS]
    assert settled.box.summary()["pins"]["refused"] is True
    assert settled.group("arm_settings")["reason"] == ob.AFTER_PASSCODES
    settled.answer = lambda s, t: ("accepted", "")
    settled.box.retry_now()
    assert settled.run() == [CORE_TRAITS, traits("arm_settings")]


def test_no_reply_backs_off(settled):
    times = []
    settled.answer = lambda s, t: (times.append(settled.t), ("no_reply", "No answer"))[1]
    settled.settings["exit_allowance_sec"] = 30
    settled.run(9000)
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert [round(g / 60, 1) for g in gaps[:5]] == pytest.approx([0.5, 2, 10, 60, 60], abs=0.2)
    assert settled.group("arm_settings")["reason"] == ob.RETRYING


def test_a_reconnect_brings_the_retry_forward(settled):
    settled.answer = lambda s, t: ("lost_subscription", "gone")
    settled.settings["exit_allowance_sec"] = 30
    settled.run(1000)  # now waiting for an hour
    settled.sent.clear()
    settled.sub = "s2"
    settled.answer = lambda s, t: ("accepted", "")
    assert settled.run(120) == [traits("arm_settings")]


def test_resubscribing_three_times_counts_as_refused(settled):
    settled.answer = lambda s, t: ("resubscribed", "restarted")
    settled.settings["exit_allowance_sec"] = 30
    assert len(settled.run(7200)) == ob.RESUBSCRIBES_MAX
    assert settled.group("arm_settings")["state"] == "refused"


def test_restart_resumes_from_the_record(world):
    world.answer = lambda s, t: ("accepted", "") if len(world.sent) <= 4 else ("no_reply", "")
    world.run()
    world.answer = lambda s, t: ("accepted", "")
    world.box = world.start()
    assert world.run() == [traits(n) for n in OPTIONAL[1:]]


def test_a_crash_before_the_answer_is_saved_only_sends_again(settled):
    def crash(s, t):
        raise RuntimeError("PIN 535353")
    settled.answer = crash
    settled.settings["users"] = [ANN, BOB]
    with pytest.raises(RuntimeError):
        settled.box.tick()
    settled.answer = lambda s, t: ("accepted", "")
    settled.box = settled.start()
    assert settled.run() == [CORE_TRAITS]


def test_the_worker_survives_and_does_not_log_the_message(settled, caplog):
    class Stop(BaseException):
        pass

    def sleep(_s):
        raise Stop
    settled.box._sleep = sleep
    settled.answer = lambda s, t: (_ for _ in ()).throw(RuntimeError("PIN 535353"))
    settled.settings["users"] = [ANN, BOB]
    with pytest.raises(Stop):
        settled.box.run_forever()
    assert "RuntimeError" in caplog.text and "535353" not in caplog.text


def test_another_guard_or_fabric_starts_from_nothing(settled):
    settled.guard = Provisioning(GUARD.guard_node_id, "0d4f000000000002", "192.168.1.42")
    assert settled.run()[:3] == ["00001401", "00001401,0000001d", CORE_TRAITS]


def test_resend_all_keeps_the_people(settled):
    settled.settings["users"] = [ANN, BOB]
    settled.run()
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.settings["users"] = [ANN]
    settled.box.resend_all()
    assert settled.user("Bob") == "removing"
    settled.sent.clear()
    settled.hold = (None, None)
    assert len(settled.run()) == 3 + len(OPTIONAL)


def test_resend_during_a_push_ignores_its_answer(settled):
    def answer(s, t):
        if len(settled.sent) == 1:
            settled.box.resend_all()
        return "accepted", ""
    settled.answer = answer
    settled.settings["users"] = [ANN, BOB]
    assert len(settled.run()) == 1 + 3 + len(OPTIONAL)


@pytest.mark.parametrize("text", ["", "{nope", "[]", '{"key": "zz"}', '{"key": 5}',
                                  json.dumps({"key": "ab" * 32, "core": "2", "groups": {}, "refused": {}, "users": [], "maybe": []})])
def test_a_damaged_record_sends_everything(layout, text):
    layout.sac_dir.mkdir(parents=True)
    layout.delivery_file.write_text(text)
    assert load_record(layout)["groups"] == {}
    assert len(World(layout).run()) == 3 + len(OPTIONAL)


def test_a_full_disk_does_not_stop_delivery(world, monkeypatch, caplog):
    def full(*a):
        raise OSError("/secret/path")
    monkeypatch.setattr(ob, "write_private_json", full)
    assert len(world.run()) == 3 + len(OPTIONAL)
    assert "OSError" in caplog.text and "/secret/path" not in caplog.text


def test_no_pin_or_fingerprint_leaves(settled):
    settled.settings["users"] = [ANN, BOB]
    settled.run()
    text = layout_text = settled.layout.delivery_file.read_text()
    assert "424242" not in text and "535353" not in text and "ab" * 36 not in layout_text
    assert stat.S_IMODE(settled.layout.delivery_file.stat().st_mode) == 0o600
    record, shown = json.loads(text), json.dumps(settled.box.status())
    for secret in ("424242", "535353", record["key"], *record["groups"].values(),
                   *(u["fp"] for u in record["users"])):
        assert secret not in shown
    assert "Ann" not in json.dumps(settled.box.summary())


def test_undoing_a_change_the_guard_may_have_applied_is_sent(settled):
    settled.answer = lambda s, t: ("no_reply", "No answer")
    settled.settings["users"] = [ANN, BOB]
    settled.box.tick()
    settled.box = settled.start()  # a restart must not forget it
    settled.settings["users"] = [ANN]
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.box.tick()
    assert settled.user("Bob") == "removing" and settled.user("Ann") == "active"
    settled.hold = (None, None)
    settled.answer = lambda s, t: ("accepted", "")
    assert settled.run() == [CORE_TRAITS]
    assert [u["name"] for u in settled.box.status()["users"]] == ["Ann"]


def test_a_pin_changed_back_without_an_answer_is_in_doubt(settled):
    settled.answer = lambda s, t: ("no_reply", "No answer")
    settled.settings["users"] = [{**ANN, "pin": "999999"}]
    settled.box.tick()
    settled.settings["users"] = [ANN]
    settled.hold = (ob.OFFLINE, ob.OFFLINE)
    settled.box.tick()
    assert settled.user("Ann") == "changing"


def test_pins_still_go_while_armed_after_send_everything(settled):
    settled.hold = (None, ob.ARMED)
    settled.box.resend_all()
    assert settled.run() == ["00001401", "00001401,0000001d", CORE_TRAITS, traits("nest_tags")]


class Api:
    def __init__(self, mode=1, ready=True, **status):
        self.arm = ArmState(ready=ready, mode=mode, counter=1, heard_at=1.0)
        self.body = {"combined_alarm_state": "NOT_ALARMING", "arm_state": "DISARMED", **status}

    def arm_state(self):
        return self.arm

    def status(self):
        if self.body.get("down"):
            raise GuardApiError(503, "x")
        return self.body


class Live:
    def __init__(self, live=True):
        self._live = live

    def live(self):
        return self._live


@pytest.mark.parametrize("api,live,want", [
    (Api(), True, (None, None)),
    (Api(mode=2), True, (None, ob.ARMED)),
    (Api(mode=3), True, (None, ob.ARMED)),
    (Api(mode=3, arm_state="ARMING"), True, (ob.BUSY, ob.BUSY)),
    (Api(mode=3, combined_alarm_state="PREALARMING"), True, (ob.BUSY, ob.BUSY)),
    (Api(mode=3, combined_alarm_state="ALARMING"), True, (ob.BUSY, ob.BUSY)),
    (Api(ready=False), True, (ob.OFFLINE, ob.OFFLINE)),
    (Api(down=True), True, (ob.OFFLINE, ob.OFFLINE)),
    (Api(), False, (ob.OFFLINE, ob.OFFLINE)),
])
def test_gate(layout, api, live, want):
    assert make_gate(layout, Live(live), api)() == want


def test_gate_waits_after_a_command(layout):
    layout.command_result_file.parent.mkdir(parents=True)
    layout.command_result_file.write_text("{}")
    at = layout.command_result_file.stat().st_mtime
    assert make_gate(layout, Live(), Api(), clock=lambda: at + 9)() == (ob.BUSY, ob.BUSY)
    assert make_gate(layout, Live(), Api(), clock=lambda: at + 10)() == (None, None)
````

- [ ] **Step 2: Run them and confirm they fail.** Run: `python -m pytest tests/app/test_outbox.py -q`. Expected: FAIL (no module `outbox`).

- [ ] **Step 3: Implement.** Two parts are easy to get wrong. `_doubt` runs before each push, because an unanswered push may still have been applied. `_record` stores the fingerprints taken when the push started, not current ones.

````diff
diff --git a/app/secure_alarm_companion/controller/sac_controller/paths.py b/app/secure_alarm_companion/controller/sac_controller/paths.py
--- a/app/secure_alarm_companion/controller/sac_controller/paths.py
+++ b/app/secure_alarm_companion/controller/sac_controller/paths.py
@@ -119,4 +119,9 @@ class Layout:
         return self.sac_dir / "gateway-settings.json"
 
+    @property
+    def delivery_file(self) -> Path:
+        # What the Guard has accepted; written by outbox. Holds a key, never a PIN.
+        return self.sac_dir / "delivery.json"
+
     @property
     def push_result_file(self) -> Path:
````

`app/secure_alarm_companion/controller/sac_controller/outbox.py`:

````python
"""Keep the Guard's settings the same as the saved ones.

Nothing records that a setting changed. Each pass compares fingerprints of the saved
settings with those of what the Guard last accepted, and sends one group that differs.
So every writer is covered, a crash loses nothing, and a change made during a push still
differs afterwards, because the fingerprint kept is of what was sent.
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from typing import Any, Callable, Optional

from .arm_decision import DISARMED_MODE
from .guard_api import GuardApiError
from .paths import Layout
from .provisioning import Provisioning, write_private_json
from .settings_groups import BY_NAME, CORE, CORE_STEPS, GROUPS, Group, fingerprints, user_marks
from .settings_push import GatewayPush

log = logging.getLogger("sac.outbox")
TICK_S = 2.0
SETTLE_S = 3.0           # let a burst of option changes become one push
RETRY_S = (30.0, 120.0, 600.0, 3600.0)
RECONNECT_GAP_S = 60.0   # after a reconnect, retry early, but not sooner than this
RESUBSCRIBES_MAX = 3     # then the trait itself is taken to be the cause
OVERDUE_S = 900.0

COMMAND_GAP_S = 10.0     # leave the Guard alone just after a command
# Why a group is not being sent now.
OFFLINE, ARMED, BUSY = "guard_offline", "armed", "busy"
RETRYING, AFTER_PASSCODES = "retrying", "after_passcodes"
Hold = tuple[Optional[str], Optional[str]]  # for PINs and Tags, for everything else; None allows


def make_gate(layout: Layout, push: GatewayPush, api: Any, *,
              clock: Callable[[], float] = time.time) -> Callable[[], Hold]:
    """What the Guard's state allows. Anything unclear holds everything."""
    def command_age() -> float:
        ages = [COMMAND_GAP_S]
        for path in (layout.command_file, layout.command_result_file):
            try:
                ages.append(abs(clock() - path.stat().st_mtime))
            except OSError:
                pass
        return min(ages)

    def gate() -> Hold:
        if not push.live():
            return OFFLINE, OFFLINE
        if command_age() < COMMAND_GAP_S:
            return BUSY, BUSY
        try:
            arm, status = api.arm_state(), api.status()
        except GuardApiError:
            return OFFLINE, OFFLINE
        # `ready` matters: without a report, upstream's status says "DISARMED".
        if not arm.ready:
            return OFFLINE, OFFLINE
        if status.get("combined_alarm_state") != "NOT_ALARMING" or status.get("arm_state") == "ARMING":
            return BUSY, BUSY
        return (None, None) if arm.mode == DISARMED_MODE else (None, ARMED)

    return gate


def empty_record() -> dict:
    return {"key": secrets.token_hex(32), "guard": None, "core": 0, "groups": {}, "refused": {},
            "users": [], "maybe": [], "pending_since": None}


def load_record(layout: Layout) -> dict:
    """The saved record. Unreadable or incomplete counts as none: everything is sent again."""
    fresh = empty_record()
    try:
        data = json.loads(layout.delivery_file.read_text(encoding="utf-8"))
        bytes.fromhex(data["key"])
        if len(data["key"]) != 64 or any(type(data[k]) is not type(fresh[k])
                                         for k in ("core", "groups", "refused", "users", "maybe")):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        return fresh
    return {**fresh, **{k: data.get(k) for k in fresh}}


class Outbox:
    def __init__(self, layout: Layout, push: GatewayPush, *, read_settings: Callable[[], dict],
                 target: Callable[[], Optional[Provisioning]], gate: Callable[[], Hold],
                 clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._layout, self._push = layout, push
        self._read_settings, self._target, self._gate = read_settings, target, gate
        self._clock, self._mono, self._sleep = clock, mono, sleep
        self._lock = threading.RLock()  # guards everything below; never held during a push
        self._rec = load_record(layout)
        self._seen: dict[str, tuple[str, float]] = {}   # group -> fingerprint, first seen at
        self._retry: dict[str, dict] = {}               # group -> attempts, resubscribes, at, sub, detail
        self._sending: Optional[str] = None
        self._held: Hold = (None, None)
        self._again = 0  # raised by resend_all and retry_now, so an older answer is not recorded
        self._view: dict = {"state": "inactive", "core": 0, "groups": [], "users": [], "pins": None}

    # -- for the page and the integration --

    def status(self) -> dict:
        """Group and user states, without fingerprints. Has names: for administrators only."""
        return json.loads(json.dumps(self._view))  # replaced whole, so no lock: a push may be waiting

    def summary(self) -> dict:
        view = self.status()
        return {"state": view["state"], "pins": view["pins"]}

    def resend_all(self) -> None:
        """Send everything again. Users stay listed: a removed one may still be on the Guard."""
        with self._lock:
            self._again += 1
            self._rec.update(core=0, groups={}, refused={})
            self._retry.clear()
            self._save()
            self._refresh()

    def retry_now(self) -> None:
        """Forget waits and refusals, for a person who asks to try again."""
        with self._lock:
            self._again += 1
            self._rec["refused"] = {}
            self._retry.clear()
            self._save()
            self._refresh()

    # -- the worker --

    def run_forever(self) -> None:
        while True:
            try:
                sent = self.tick()
            except Exception as err:  # never the message: it could quote a setting
                log.error("settings outbox failed: %s", type(err).__name__)
                sent = False
            if not sent:
                self._sleep(TICK_S)

    def tick(self) -> bool:
        """Send at most one push. True if one was sent."""
        with self._lock:
            settings = self._refresh()
            choice = self._choose() if settings else None
            if choice is None:
                return False
            name, traits, fps, marks = choice
            again, self._sending = self._again, name
            self._doubt(name, traits, fps, marks)
            self._refresh_view()
            subscribed = self._push.subscribed_at()
        verdict, detail = "no_reply", "The settings could not be sent"
        try:
            verdict, detail = self._push.send(settings, traits)
        finally:
            with self._lock:
                self._sending = None
                if again == self._again:
                    self._record(name, verdict, detail, fps, marks, subscribed)
                self._refresh()
        return True

    # -- everything below runs with the lock held --

    def _save(self) -> None:
        try:
            write_private_json(self._layout.delivery_file, self._rec)
        except OSError as err:  # kept in memory; after a restart it is sent again, which is harmless
            log.error("cannot save the delivery record: %s", type(err).__name__)

    def _refresh(self) -> Optional[dict]:
        """Read the saved settings and work out what is left. None when there is nothing to do yet."""
        target = self._target()
        settings = self._read_settings() if target else None
        if not target or not settings:
            self._fps, self._marks = {}, []
            self._view = {"state": "inactive", "core": 0, "groups": [], "users": [], "pins": None}
            return None
        guard = f"{target.guard_node_id}/{target.fabric_id}"
        if self._rec["guard"] != guard:  # another Guard, or the same one after a reset
            self._rec.update(guard=guard, core=0, groups={}, refused={}, users=[], maybe=[], pending_since=None)
            self._retry.clear()
            self._save()
        key = bytes.fromhex(self._rec["key"])
        self._fps, self._marks = fingerprints(settings, key), user_marks(settings, key)
        now = self._mono()
        for name, fp in self._fps.items():
            if self._seen.get(name, ("",))[0] != fp:
                self._seen[name] = (fp, now)
                self._retry.pop(name, None)  # a new value starts afresh
        waiting = self._rec["groups"].get(CORE) != self._fps[CORE]
        if any(not self._delivered(g.name) for g in GROUPS):
            self._held = self._gate()  # asks the Guard API, so once per pass and only when needed
        if waiting != (self._rec["pending_since"] is not None):
            self._rec["pending_since"] = self._clock() if waiting else None
            self._save()
        self._refresh_view()
        return settings

    def _doubt(self, name: str, traits: str, fps: dict, marks: list) -> None:
        """Before a push: the Guard may apply it and its answer get lost.

        So what it changes no longer counts as delivered, or undoing the change would look
        finished and leave, say, a removed PIN on the Guard. Saved first, in case of a crash.
        """
        if traits in (step for _, step in CORE_STEPS):
            return
        for group in {CORE, name}:
            if self._rec["groups"].get(group) != fps[group]:
                self._rec["groups"].pop(group, None)
        known = {u["fp"] for u in self._rec["users"] + self._rec["maybe"]}
        self._rec["maybe"] += [u for u in marks if u["fp"] not in known]
        self._save()

    def _delivered(self, name: str) -> bool:
        return self._rec["groups"].get(name) == self._fps[name]

    def _refused(self, name: str) -> Optional[str]:
        entry = self._rec["refused"].get(name)
        return entry["detail"] if entry and entry["fp"] == self._fps[name] else None

    def _due(self, name: str) -> bool:
        wait = self._retry.get(name)
        if wait is None:
            return True
        now = self._mono()
        reconnected = self._push.subscribed_at() != wait["sub"] and now >= wait["failed"] + RECONNECT_GAP_S
        return now >= wait["at"] or reconnected

    def _hold(self, group: Group) -> Optional[str]:
        """Why this group cannot go now. The first push for a Guard is not a PIN change."""
        first = not self._rec["users"]
        return self._held[0 if group.credentials and not first else 1]

    def _choose(self) -> Optional[tuple]:
        if self._refused(CORE) is not None or not (self._delivered(CORE) or self._due(CORE)):
            return None  # every push carries the core traits, so nothing else can work either
        for group in GROUPS:
            name = group.name
            if self._delivered(name) or self._refused(name) is not None or not self._due(name):
                continue
            settling = self._mono() < self._seen[name][1] + SETTLE_S
            if settling and not group.credentials:
                continue
            if self._hold(group) is None:
                traits = group.traits
                if name == CORE and self._rec["core"] < len(CORE_STEPS):
                    traits = CORE_STEPS[self._rec["core"]][1]
                return name, traits, dict(self._fps), list(self._marks)
            if name == CORE:
                return None
        return None

    def _record(self, name: str, verdict: str, detail: str, fps: dict, marks: list, subscribed: Any) -> None:
        log.info("settings %s: %s", name, verdict)
        if verdict == "accepted":
            self._retry.pop(name, None)
            if name == CORE and self._rec["core"] < len(CORE_STEPS):
                self._rec["core"] += 1  # an opening step: the PINs were not in it
            else:
                # Every push carries the core traits, so the PINs were accepted too.
                self._rec["groups"].update({CORE: fps[CORE], name: fps[name]})
                self._rec.update(users=marks, maybe=[])
                self._rec["refused"].pop(name, None)
            self._save()
            return
        wait = self._retry.get(name, {"attempts": 0, "resubscribes": 0})
        resubscribes = wait["resubscribes"] + (verdict == "resubscribed")
        if verdict == "refused" or resubscribes >= RESUBSCRIBES_MAX:
            self._rec["refused"][name] = {"fp": fps[name], "detail": detail}
            self._retry.pop(name, None)
            self._save()
            return
        now = self._mono()
        self._retry[name] = {"attempts": wait["attempts"] + 1, "resubscribes": resubscribes, "failed": now,
                             "at": now + RETRY_S[min(wait["attempts"], len(RETRY_S) - 1)],
                             "sub": subscribed, "detail": detail}

    def _refresh_view(self) -> None:
        groups = []
        for group in GROUPS:
            name, state, reason, detail = group.name, "pending", None, ""
            refused = self._refused(name)
            if self._sending == name:
                state = "sending"
            elif self._delivered(name):
                state = "delivered"
            elif refused is not None:
                state, detail = "refused", refused
            else:
                reason = self._hold(group)
                if reason is None and not self._due(name):
                    reason, detail = RETRYING, self._retry[name]["detail"]
                if reason is None and name != CORE and not self._delivered(CORE):
                    reason = AFTER_PASSCODES
            groups.append({"name": name, "state": state, "reason": reason, "detail": detail})
        states = {g["state"] for g in groups}
        core = groups[0]["state"]
        pins = {"delivered": core == "delivered", "refused": core == "refused",
                "overdue": self._overdue()}
        state = "refused" if "refused" in states else "delivered" if states == {"delivered"} else "pending"
        self._view = {"state": state, "core": self._rec["core"], "groups": groups,
                      "users": self._users(), "pins": pins}

    def _overdue(self) -> bool:
        since = self._rec["pending_since"]  # says nothing until this Guard has accepted PINs once
        return since is not None and bool(self._rec["users"]) and self._clock() - since >= OVERDUE_S

    def _users(self) -> list[dict]:
        def who(entry: dict) -> tuple:  # upstream gives a deleted user's ID to the next new one
            return entry["id"], entry["name"]

        confirmed = {u["fp"] for u in self._rec["users"]}
        held = self._rec["users"] + self._rec["maybe"]
        out = []
        for u in self._marks:
            others = any(who(h) == who(u) and h["fp"] != u["fp"] for h in held)
            if u["fp"] in confirmed and not others:
                state = "active" if u["enabled"] else "off"
            else:
                state = "changing" if others else "not_yet_active"
            out.append({"id": u["id"], "name": u["name"], "state": state})
        gone = dict.fromkeys(who(h) for h in held if who(h) not in {who(u) for u in self._marks})
        return out + [{"id": i, "name": name, "state": "removing"} for i, name in gone]
````

- [ ] **Step 4: Run them and confirm they pass.** Run the same command, then `python -m pytest -q`. Expected: all pass.

- [ ] **Step 5: Commit:** `feat: settings outbox for the Guard`

---

### Task 4: Start it, and let Finish setup wait for it

From here the outbox is the only sender. Finish setup's last step asks it to try now and waits. `ready_target` keeps the outbox off until there is an owner and a keypad secret, because the gateway sends no passcodes without them.

**Files:**
- Modify: `app/secure_alarm_companion/controller/sac_controller/finish_setup.py`, `app/secure_alarm_companion/controller/sac_controller/main.py`, `app/secure_alarm_companion/controller/sac_controller/settings_push.py`
- Test: `tests/app/test_finish_setup.py`
- Delete: `tests/app/test_settings_push.py` (its verdict tests are in `test_gateway_push.py`; it tests `SettingsPush`, which goes)


**Interfaces:**
- Consumes: `Outbox`, `make_gate` (Task 3), `GatewayPush.running` (Task 2)
- Produces: `FinishSetup(layout, api, *, timezone, outbox, spawn, mono, sleep)`; `ready_target(layout) -> Optional[Provisioning]`; `checklist(layout, view: dict) -> dict` without `settings_ack`; the job status has no `push` any more

- [ ] **Step 1: Write the failing tests.**

````diff
diff --git a/tests/app/test_finish_setup.py b/tests/app/test_finish_setup.py
--- a/tests/app/test_finish_setup.py
+++ b/tests/app/test_finish_setup.py
@@ -3,8 +3,9 @@ import json
 import pytest
 
-from sac_controller import finish_setup, provisioning, settings_push
+from sac_controller import finish_setup, outbox as ob, provisioning
 from sac_controller.controller import InvalidRequest, NotReady
 from sac_controller.guard_api import GuardApiError
 from sac_controller.provisioning import Provisioning
+from tests.app.test_outbox import ANN, World, traits
 
 PIN = "482915"
@@ -51,42 +52,19 @@ def enrolled(layout):
 
 
-ALL_NAMES = tuple(name for name, _ in settings_push.STAGES)
+class FakeOutbox:
+    """An outbox that has delivered everything."""
 
+    def retry_now(self):
+        pass
 
-def push_result(accepted, refused=None, detail="Guard answered 0x0000000b:0x0020"):
-    """A scripted SettingsPush result: stages up to `accepted` pass, `refused` fails."""
-    upto = ALL_NAMES.index(accepted) if accepted else -1
-    stages = []
-    for i, name in enumerate(ALL_NAMES):
-        if i <= upto:
-            stages.append({"stage": name, "state": "accepted", "detail": ""})
-        elif name == refused:
-            stages.append({"stage": name, "state": "refused", "detail": detail})
-        else:
-            stages.append({"stage": name, "state": "skipped", "detail": ""})
-    complete = accepted == ALL_NAMES[-1]
-    core = accepted if accepted in ("setup_complete", "app_keys", "passcodes") else (
-        "passcodes" if accepted else None)
-    return {"stages": stages, "accepted": core, "complete": complete, "live_after": True,
-            "finished_at": 1}
+    def status(self):
+        return {"state": "delivered", "core": 2, "users": [],
+                "groups": [{"name": "passcodes", "state": "delivered", "reason": None, "detail": ""}],
+                "pins": {"delivered": True, "refused": False, "overdue": False}}
 
 
-class FakePush:
-    def __init__(self, result, seen=None, boom=None):
-        self.result, self.seen, self.boom = result, seen, boom
-
-    def run(self, on_progress=lambda stages: None):
-        on_progress([dict(s) for s in self.result["stages"]])
-        if self.seen is not None:
-            self.seen()
-        if self.boom:
-            raise self.boom
-        return self.result
-
-
-def make(layout, api, tz="Australia/Sydney", push=None):
-    push = push or FakePush(push_result(ALL_NAMES[-1]))
+def make(layout, api, tz="Australia/Sydney", outbox=None, **kw):
     return finish_setup.FinishSetup(layout, api, timezone=lambda: tz, spawn=lambda fn, *a: fn(*a),
-                                    push_factory=lambda: push)
+                                    outbox=outbox or FakeOutbox(), **kw)
 
 
@@ -168,5 +146,5 @@ def test_one_job_at_a_time(layout):
     job = finish_setup.FinishSetup(layout, FakeApi(layout), timezone=lambda: "UTC",
                                    spawn=lambda fn, *a: pending.append((fn, a)),
-                                   push_factory=lambda: FakePush(push_result(ALL_NAMES[-1])))
+                                   outbox=FakeOutbox())
     job.start("Tim", PIN)
     with pytest.raises(finish_setup.SetupBusy):
@@ -174,9 +152,4 @@ def test_one_job_at_a_time(layout):
 
 
-def write_result(layout, result):
-    layout.push_result_file.parent.mkdir(parents=True, exist_ok=True)
-    layout.push_result_file.write_text(json.dumps(result))
-
-
 def write_files(layout, secret="ab" * 36, owner=True):
     raw = {"users": [{"role": "owner"}] if owner else []}
@@ -187,71 +160,9 @@ def write_files(layout, secret="ab" * 36, owner=True):
 
 
-def test_checklist_without_a_push_result_is_unknown(layout):
-    assert finish_setup.checklist(layout) == {
-        "settings_saved": False, "fabric_secret": False, "owner": False,
-        "config_done": None, "pincodes_configured": None, "settings_ack": None,
-        "settings_accepted": None}
-
-
-def test_checklist_reads_push_result(layout):
-    write_files(layout)
-    write_result(layout, push_result(ALL_NAMES[-1]))
-    c = finish_setup.checklist(layout)
-    assert c["config_done"] is True and c["pincodes_configured"] is True
-    assert c["settings_accepted"] is True and c["settings_ack"] == "0x00000000:0x0000"
-    assert c["settings_saved"] and c["owner"] and c["fabric_secret"]
-
-    write_result(layout, push_result("app_keys", refused="passcodes"))
-    c = finish_setup.checklist(layout)
-    assert c["config_done"] is True and c["pincodes_configured"] is False
-    assert c["settings_accepted"] is False
-    assert c["settings_ack"] == "Guard answered 0x0000000b:0x0020"
-
-    write_result(layout, push_result("passcodes", refused="time_zone"))
-    c = finish_setup.checklist(layout)
-    assert c["pincodes_configured"] is True and c["settings_accepted"] is False
-
-    write_result(layout, push_result(None, refused="setup_complete"))
-    c = finish_setup.checklist(layout)
-    assert c["config_done"] is False and c["pincodes_configured"] is False
-    assert c["settings_accepted"] is False
-
-
 def test_checklist_secret_must_be_72_hex(layout):
     write_files(layout, secret="zz" * 36)
-    assert finish_setup.checklist(layout)["fabric_secret"] is False
+    assert finish_setup.checklist(layout, FakeOutbox().status())["fabric_secret"] is False
     write_files(layout, secret="AB" * 36)
-    assert finish_setup.checklist(layout)["fabric_secret"] is False
-
-
-def test_send_step_runs_push_and_reports_partial(layout):
-    enrolled(layout)
-    job = make(layout, FakeApi(layout), push=FakePush(push_result("setup_complete", refused="app_keys")))
-    job.start("Tim", PIN)
-    s = job.status()
-    assert s["state"] == "partial"
-    assert job.push_running() is False
-    assert s["steps"][3] == {"name": "send", "state": "partial",
-                             "detail": "setup_complete accepted; app_keys: Guard answered 0x0000000b:0x0020"}
-    assert [p["stage"] for p in s["push"]] == list(ALL_NAMES)
-
-
-def test_send_step_fails_when_nothing_accepted(layout):
-    enrolled(layout)
-    job = make(layout, FakeApi(layout), push=FakePush(push_result(None, refused="setup_complete")))
-    job.start("Tim", PIN)
-    s = job.status()
-    assert s["state"] == "failed" and s["steps"][3]["state"] == "failed"
-    assert "setup_complete" in s["steps"][3]["detail"]
-
-
-def test_send_step_survives_push_exception_with_type_name_only(layout):
-    enrolled(layout)
-    job = make(layout, FakeApi(layout), push=FakePush(push_result(ALL_NAMES[-1]), boom=OSError("No space /secret/path")))
-    job.start("Tim", PIN)
-    s = job.status()
-    assert s["state"] == "failed"
-    assert s["steps"][3] == {"name": "send", "state": "failed", "detail": "OSError"}
-    assert job.push_running() is False
+    assert finish_setup.checklist(layout, FakeOutbox().status())["fabric_secret"] is False
 
 
@@ -265,43 +176,4 @@ def test_send_step_runs_even_when_earlier_steps_skipped(layout):
 
 
-def test_send_step_waits_when_an_earlier_step_failed(layout):
-    enrolled(layout)
-    ran = []
-    job = make(layout, FakeApi(layout, fail={"settings": GuardApiError(500, "no")}),
-               push=FakePush(push_result(ALL_NAMES[-1]), seen=lambda: ran.append(1)))
-    job.start("Tim", PIN)
-    assert ran == [] and job.status()["steps"][3]["state"] == "pending"
-
-
-def test_push_running_true_only_during_send(layout):
-    enrolled(layout)
-    seen = []
-    holder = {}
-    push = FakePush(push_result(ALL_NAMES[-1]), seen=lambda: seen.append(holder["job"].push_running()))
-    job = make(layout, FakeApi(layout), push=push)
-    holder["job"] = job
-    assert job.push_running() is False
-    job.start("Tim", PIN)
-    assert seen == [True] and job.push_running() is False
-
-
-def test_pin_never_in_push_detail_or_status(layout):
-    enrolled(layout)
-    job = make(layout, FakeApi(layout),
-               push=FakePush(push_result("setup_complete", refused="app_keys", detail=f"Guard said {PIN}")))
-    job.start("Tim", PIN)
-    assert PIN not in json.dumps(job.status())
-
-
-def test_cleanup_gateway_file_respects_a_running_push(layout):
-    layout.gateway_settings_file.parent.mkdir(parents=True, exist_ok=True)
-    layout.gateway_settings_file.write_text("{}")
-    assert settings_push.cleanup_gateway_file(layout, lambda: True) is False
-    assert layout.gateway_settings_file.exists()
-    assert settings_push.cleanup_gateway_file(layout, lambda: False) is True
-    assert not layout.gateway_settings_file.exists()
-    assert settings_push.cleanup_gateway_file(layout, lambda: False) is False
-
-
 def test_pin_is_redacted_from_failure_details(layout):
     enrolled(layout)
@@ -326,5 +198,5 @@ def test_owner_with_dict_key_1_counts(layout):
     raw["users"] = [{"name": "A", "role": "guest", "dict_key": 1}]
     layout.settings_file.write_text(json.dumps(raw))
-    assert finish_setup.checklist(layout)["owner"] is True
+    assert finish_setup.checklist(layout, FakeOutbox().status())["owner"] is True
     enrolled(layout)
     api = FakeApi(layout, users=raw["users"])
@@ -338,5 +210,5 @@ def test_busy_reported_before_validation(layout):
     job = finish_setup.FinishSetup(layout, FakeApi(layout), timezone=lambda: "UTC",
                                    spawn=lambda fn, *a: None,
-                                   push_factory=lambda: FakePush(push_result(ALL_NAMES[-1])))
+                                   outbox=FakeOutbox())
     job.start("Tim", PIN)
     with pytest.raises(finish_setup.SetupBusy):
@@ -368,28 +240,81 @@ def test_name_containing_the_pin_is_redacted(layout):
 
 
-def test_partial_lists_every_optional_stage_not_accepted(layout):
+# -- the last step, with a real outbox and a scripted Guard --
+
+@pytest.fixture
+def world(layout):
+    """`world.setup` runs Finish setup; waiting in it gives the outbox's worker time to work."""
     enrolled(layout)
-    result = push_result(ALL_NAMES[-1])
-    result["complete"] = False
-    for st in result["stages"]:
-        if st["stage"] in ("time_zone", "nest_tags"):
-            st.update(state="resubscribed", detail="The Guard restarted its connection instead of answering")
-    job = make(layout, FakeApi(layout), push=FakePush(result))
-    job.start("Tim", PIN)
-    s = job.status()
-    assert s["state"] == "partial"
-    assert s["steps"][3]["detail"] == (
-        "passcodes accepted; time_zone: The Guard restarted its connection instead of answering; "
-        "nest_tags: The Guard restarted its connection instead of answering")
-    write_result(layout, result)  # the real push writes its result file
-    c = finish_setup.checklist(layout)
-    assert c["pincodes_configured"] is True and c["settings_accepted"] is False
-    assert c["settings_ack"] == "The Guard restarted its connection instead of answering"
+    w = World(layout)
+    w.box._target = lambda: finish_setup.ready_target(layout)
+    w.box._read_settings = lambda: finish_setup._read_json(layout.settings_file)
+
+    def sleep(seconds):
+        while w.box.tick():
+            pass
+        w.t += seconds
+
+    w.setup = make(layout, FakeApi(layout), outbox=w.box, mono=lambda: w.t, sleep=sleep)
+    return w
 
 
-def test_checklist_reads_a_0_3_3_result(layout):
+def finish(world):
+    world.setup.start("Tim", PIN)
+    status = world.setup.status()
+    assert PIN not in json.dumps(status)
+    return status["state"], status["steps"][3]["detail"], status["checklist"]
+
+
+def test_send_waits_until_everything_is_delivered(world):
+    before = world.setup.status()["checklist"]
+    assert before["config_done"] is before["pincodes_configured"] is before["settings_accepted"] is None
+    state, detail, checks = finish(world)
+    assert (state, detail) == ("succeeded", "All settings accepted") and all(checks.values())
+
+
+def test_send_is_partial_when_an_optional_group_is_refused(world):
+    world.answer = lambda s, t: ("refused", "Guard answered x") if t == traits("motion") else ("accepted", "")
+    state, detail, checks = finish(world)
+    assert state == "partial"
+    assert detail == "motion: Guard answered x. The app keeps trying; see Settings on the Guard"
+    assert checks["pincodes_configured"] is True and checks["settings_accepted"] is False
+
+
+def test_send_fails_when_the_core_is_refused(world):
+    world.answer = lambda s, t: ("refused", "Guard answered x")
+    state, detail, checks = finish(world)
+    assert state == "failed" and detail.startswith("passcodes: Guard answered x.")
+    assert checks["config_done"] is False and len(world.sent) == 1
+
+
+def test_send_gives_up_waiting_but_the_outbox_does_not(world):
+    world.hold, started = (ob.OFFLINE, ob.OFFLINE), world.t
+    state, detail, _ = finish(world)
+    assert state == "failed" and "guard_offline" in detail
+    assert finish_setup.SEND_IDLE_S <= world.t - started < finish_setup.SEND_IDLE_S + 10
+    world.hold = (None, None)
+    world.run()
+    assert world.setup.status()["checklist"]["settings_accepted"] is True
+
+
+def test_send_says_so_when_the_guard_is_armed(world):
+    world.hold = (None, ob.ARMED)
+    state, detail, _ = finish(world)
+    assert state == "failed" and detail.startswith("passcodes: armed")
+
+
+def test_nothing_is_sent_before_an_owner_exists(world):
+    world.setup._api.fail["owner"] = GuardApiError(500, "no")
+    state, _, _ = finish(world)
+    assert state == "failed" and world.run() == []
+
+
+@pytest.mark.parametrize("change", [{"users": []}, {"users": [{**ANN, "role": "Guest", "dict_key": 2}]},
+                                    {"fabric_secret_hex": "ab"}, {"fabric_secret_hex": None}])
+def test_ready_target_needs_an_owner_and_the_secret(layout, change):
+    enrolled(layout)
     write_files(layout)
-    write_result(layout, {"stages": [{"stage": "all", "state": "accepted", "detail": ""}],
-                          "accepted": "all", "live_after": None})
-    c = finish_setup.checklist(layout)
-    assert c["settings_accepted"] is True and c["pincodes_configured"] is True
+    assert finish_setup.ready_target(layout).guard_node_id == "18b43000004052c7"
+    raw = json.loads(layout.settings_file.read_text())
+    layout.settings_file.write_text(json.dumps({**raw, **change}))
+    assert finish_setup.ready_target(layout) is None
````

- [ ] **Step 2: Run them and confirm they fail.** Run: `python -m pytest tests/app/test_finish_setup.py tests/app/test_lock_link_flow.py tests/app/test_lifecycle.py -q`. Expected: FAIL (`FinishSetup` has no argument `outbox`).

- [ ] **Step 3: Implement.** In `main.py` the leftover gateway file must be removed *before* the outbox thread starts. The gate gets its own `GuardApi` with a 3 s timeout, so a hanging API delays the worker and not Finish setup.

````diff
diff --git a/app/secure_alarm_companion/controller/sac_controller/finish_setup.py b/app/secure_alarm_companion/controller/sac_controller/finish_setup.py
--- a/app/secure_alarm_companion/controller/sac_controller/finish_setup.py
+++ b/app/secure_alarm_companion/controller/sac_controller/finish_setup.py
@@ -14,4 +14,5 @@ import logging
 import re
 import threading
+import time
 from typing import Any, Callable, Optional
 
@@ -21,9 +22,13 @@ from .enrolment import thread_spawn
 from .guard_api import GuardApiError
 from .paths import Layout
-from .settings_push import SettingsPush, load_result
+from .provisioning import Provisioning
+from .outbox import AFTER_PASSCODES, ARMED, RETRYING, Outbox
+from .settings_groups import CORE
 
 log = logging.getLogger("sac.finish_setup")
 STEPS = ("settings", "fabric_secret", "owner", "send")
 OWNER_ROLE = "Owner"
+SEND_IDLE_S = 300.0  # give up waiting, not sending, after this long without progress
+SEND_POLL_S = 1.0
 _PIN = re.compile(r"[0-9]{4,8}")
 
@@ -42,5 +47,4 @@ def _read_json(path) -> dict:
 
 _SECRET = re.compile(r"[0-9a-f]{72}")
-_ACK_OK = "0x00000000:0x0000"
 
 
@@ -51,33 +55,33 @@ def _has_owner(users: Any) -> bool:
 
 
-def _complete(result: dict) -> bool:
-    """Every stage accepted (0.3.3 results recorded this as accepted == "all")."""
-    return result.get("complete") is True or result.get("accepted") == "all"
+def ready_target(layout: Layout) -> Optional[Provisioning]:
+    """The Guard to keep up to date, or None while setup is unfinished.
 
+    Without an owner the gateway sends no passcodes at all, so nothing goes out before then.
+    """
+    settings = _read_json(layout.settings_file)
+    secret = settings.get("fabric_secret_hex")
+    if not (isinstance(secret, str) and _SECRET.fullmatch(secret) and _has_owner(settings.get("users"))):
+        return None
+    if not layout.enrolled_file.exists():
+        return None
+    try:
+        return provisioning.load(layout)
+    except provisioning.CorruptRecord:
+        return None
 
-def checklist(layout: Layout) -> dict:
+
+def checklist(layout: Layout, view: dict) -> dict:
+    """The setup steps. The last three are None until there is something to send."""
     settings = _read_json(layout.settings_file)
-    result = load_result(layout)
     secret = settings.get("fabric_secret_hex")
-    fabric_secret = isinstance(secret, str) and _SECRET.fullmatch(secret) is not None
-    owner = _has_owner(settings.get("users"))
-    if result:
-        accepted = result.get("accepted")
-        stages = [s for s in result.get("stages", []) if isinstance(s, dict)]
-        first_open = next((s for s in stages if s.get("state") != "accepted"), None)
-        all_ok = _complete(result)
-        config_done = accepted is not None or all_ok
-        pincodes = accepted in ("passcodes", "all") or all_ok
-        ack = _ACK_OK if first_open is None else (first_open.get("detail") or first_open.get("state") or None)
-    else:
-        config_done = pincodes = all_ok = ack = None
+    sent = view["state"] != "inactive"
     return {
         "settings_saved": layout.settings_file.exists(),
-        "fabric_secret": fabric_secret,
-        "owner": owner,
-        "settings_accepted": all_ok,
-        "config_done": config_done,
-        "pincodes_configured": pincodes,
-        "settings_ack": ack,
+        "fabric_secret": isinstance(secret, str) and _SECRET.fullmatch(secret) is not None,
+        "owner": _has_owner(settings.get("users")),
+        "config_done": view["core"] >= 1 if sent else None,
+        "pincodes_configured": view["pins"]["delivered"] if sent else None,
+        "settings_accepted": view["state"] == "delivered" if sent else None,
     }
 
@@ -98,20 +102,27 @@ def _redact(detail: str, pin: str) -> str:
 
 
+def _stuck(left: list[dict]) -> bool:
+    """Nothing more will happen soon: each group left was refused, or waits for a retry or a disarm."""
+    return bool(left) and all(g["state"] == "refused" or g["reason"] in (ARMED, RETRYING, AFTER_PASSCODES)
+                              for g in left)
+
+
 class FinishSetup:
     def __init__(self, layout: Layout, api, *, timezone: Callable[[], Optional[str]],
-                 push_factory: Callable[[], SettingsPush], spawn: Callable = thread_spawn):
+                 outbox: Outbox, spawn: Callable = thread_spawn,
+                 mono: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
         self._layout = layout
         self._api = api
         self._timezone = timezone
-        self._push_factory = push_factory
+        self._outbox = outbox
+        self._mono, self._sleep = mono, sleep
         self._spawn = spawn
         self._lock = threading.Lock()
-        self._job: dict = {"state": "idle", "steps": [], "push": []}
+        self._job: dict = {"state": "idle", "steps": []}
 
     def status(self) -> dict:
         with self._lock:
-            job = {"state": self._job["state"], "steps": [dict(s) for s in self._job["steps"]],
-                   "push": [dict(s) for s in self._job["push"]]}
-        job["checklist"] = checklist(self._layout)
+            job = {"state": self._job["state"], "steps": [dict(s) for s in self._job["steps"]]}
+        job["checklist"] = checklist(self._layout, self._outbox.status())
         return job
 
@@ -120,36 +131,34 @@ class FinishSetup:
             if self._job["state"] == "running":
                 raise SetupBusy("Setup is already running")
-            name, pin = _validate(owner_name, pin, checklist(self._layout)["owner"])
+            name, pin = _validate(owner_name, pin, _has_owner(_read_json(self._layout.settings_file).get("users")))
             if provisioning.load(self._layout) is None or not self._layout.enrolled_file.exists():
                 raise NotReady("Enrol the Guard first")
             self._job = {"state": "running",
                          "steps": [{"name": n, "state": "pending", "detail": ""} for n in STEPS],
-                         "push": []}
+                         }
         log.info("finish setup started")
         self._spawn(self._run, name, pin)
         return self.status()
 
-    def push_running(self) -> bool:
-        with self._lock:
-            return any(st["name"] == "send" and st["state"] == "running" for st in self._job["steps"])
-
-    def _send(self, index: int, pin: str) -> None:
-        def progress(stages: list) -> None:
-            clean = [{**st, "detail": _redact(str(st.get("detail", "")), pin)} for st in stages]
-            with self._lock:
-                self._job["push"] = clean
-
+    def _send(self, index: int) -> None:
+        """Wait for the outbox, which does the sending, and keeps trying after this gives up."""
         self._set(index, "running")
-        result = self._push_factory().run(on_progress=progress)
-        stages = [s for s in result.get("stages", []) if isinstance(s, dict)]
-        accepted = result.get("accepted")
-        open_ = [s for s in stages if s.get("state") not in ("accepted", "skipped")]
-        why = "; ".join(f"{s.get('stage')}: {s.get('detail') or s.get('state')}" for s in open_)
-        if _complete(result):
-            self._set(index, "done", "All settings accepted")
-        elif accepted is None:
-            self._set(index, "failed", _redact(why or "Nothing was sent", pin))
-        else:
-            self._set(index, "partial", _redact(f"{accepted} accepted; {why or 'some settings were not sent'}", pin))
+        self._outbox.retry_now()
+        last, since = None, self._mono()
+        while True:
+            groups = self._outbox.status()["groups"]
+            left = [g for g in groups if g["state"] != "delivered"]
+            if groups != last:
+                last, since = groups, self._mono()
+            if (groups and not left) or _stuck(left) or self._mono() - since >= SEND_IDLE_S:
+                break
+            self._sleep(SEND_POLL_S)
+        if groups and not left:
+            return self._set(index, "done", "All settings accepted")
+        why = "; ".join(f"{g['name']}: {g['detail'] or g['reason'] or g['state']}" for g in left
+                        if g["reason"] != AFTER_PASSCODES) or "Nothing was sent"
+        core_left = not groups or any(g["name"] == CORE for g in left)
+        self._set(index, "failed" if core_left else "partial",
+                  f"{why}. The app keeps trying; see Settings on the Guard")
 
     def _set(self, index: int, state: str, detail: str = "") -> None:
@@ -163,5 +172,5 @@ class FinishSetup:
             self._set(index, "done", f"Time zone {tz}" if tz else "Time zone unchanged")
         elif STEPS[index] == "fabric_secret":
-            if checklist(self._layout)["fabric_secret"]:
+            if _SECRET.fullmatch(str(_read_json(self._layout.settings_file).get("fabric_secret_hex"))):
                 self._set(index, "skipped", "Already synced")
             else:
@@ -169,5 +178,5 @@ class FinishSetup:
                 self._set(index, "done", "Synced from the Guard")
         elif STEPS[index] == "send":
-            self._send(index, pin)
+            self._send(index)
         else:
             if _has_owner(self._api.list_users()):
diff --git a/app/secure_alarm_companion/controller/sac_controller/main.py b/app/secure_alarm_companion/controller/sac_controller/main.py
--- a/app/secure_alarm_companion/controller/sac_controller/main.py
+++ b/app/secure_alarm_companion/controller/sac_controller/main.py
@@ -22,5 +22,5 @@ from .controller import Controller
 from .disarm_job import DisarmJobs
 from .enrolment import Enrolment
-from .finish_setup import FinishSetup, _read_json
+from .finish_setup import FinishSetup, _read_json, ready_target
 from .guard_api import GuardApi, fetch_timezone
 from .ha_client import HaClient, call_service, open_websocket
@@ -31,5 +31,6 @@ from .options import DEFAULT_OPTIONS_FILE, load_options
 from .paths import Layout
 from .server import make_server
-from .settings_push import SettingsPush, safe_cleanup
+from .outbox import Outbox, make_gate
+from .settings_push import GatewayPush, safe_cleanup
 
 GUARD_API_URL = "http://127.0.0.1:8420"
@@ -137,9 +138,10 @@ def main() -> int:
     )
     token = partial(read_token, layout.token_file)
+    push = GatewayPush(layout, read_state=partial(_read_json, layout.state_file))
+    outbox = Outbox(layout, push, read_settings=partial(_read_json, layout.settings_file),
+                    target=partial(ready_target, layout),
+                    gate=make_gate(layout, push, GuardApi(GUARD_API_URL, token, timeout=3.0)))
     setup = FinishSetup(layout, GuardApi(GUARD_API_URL, token),
-                        timezone=lambda: fetch_timezone(supervisor_token),
-                        push_factory=lambda: SettingsPush(
-                            layout, read_settings=partial(_read_json, layout.settings_file),
-                            read_state=partial(_read_json, layout.state_file)))
+                        timezone=lambda: fetch_timezone(supervisor_token), outbox=outbox)
     try:
         lock_link = start_lock_link(layout, supervisor_token, GuardApi(GUARD_API_URL, token))
@@ -162,7 +164,9 @@ def main() -> int:
         log.warning("SUPERVISOR_TOKEN not set; not announcing discovery")
 
-    safe_cleanup(layout, lambda: False)
+    safe_cleanup(layout, lambda: False)  # before the outbox starts, or it could remove its file
+    layout.push_result_file.unlink(missing_ok=True)  # written by 0.5.3 and older
+    threading.Thread(target=outbox.run_forever, name="outbox", daemon=True).start()
     while True:
-        safe_cleanup(layout, setup.push_running)
+        safe_cleanup(layout, push.running)
         refresh_once(controller)
         time.sleep(5)
diff --git a/app/secure_alarm_companion/controller/sac_controller/settings_push.py b/app/secure_alarm_companion/controller/sac_controller/settings_push.py
--- a/app/secure_alarm_companion/controller/sac_controller/settings_push.py
+++ b/app/secure_alarm_companion/controller/sac_controller/settings_push.py
@@ -28,35 +28,11 @@ from .provisioning import fsync_dir
 log = logging.getLogger("sac.settings_push")
 
-CORE_STAGES: tuple[tuple[str, str], ...] = (
-    ("setup_complete", "00001401"),
-    ("app_keys", "00001401,0000001d"),
-    ("passcodes", "00001401,0000001d,00000e01,00000d02"),
-)
-CORE_TRAITS = CORE_STAGES[-1][1]
-# On the real Guard, sending these together with part 2 made it restart its
-# subscription instead of answering, so each one goes on its own.
-OPTIONAL_STAGES: tuple[tuple[str, str], ...] = (
-    ("time_zone", "00001103"),
-    ("arm_settings", "235a0304"),
-    ("alarm_settings", "235a0302"),
-    ("motion", "235a020b"),
-    ("intrusion", "235a0212"),  # the gateway sends it as part 2, after the core traits
-    ("detects", "00001301"),
-    ("nest_tags", "00000e0f"),
-    ("security_030c", "235a030c"),
-    ("location", "235a2103"),  # only sent once the Guard or a Detect has a room set
-    ("chimes", "235a0250"),  # one per paired Detect
-)
 # Never sent. 0x235a0802 is the Guard's built-in Google Assistant: the gateway
 # would only ever send it switched off, Assistant cannot work without Google's
 # servers, and on the real Guard it made the Guard restart its connection.
 NEVER_SENT: tuple[str, ...] = ("235a0802",)
-STAGES: tuple[tuple[str, str], ...] = CORE_STAGES + tuple(
-    (name, f"{CORE_TRAITS},{trait}") for name, trait in OPTIONAL_STAGES)
 ACK_OK = ("0x00000000", "0x0000")
-LIVE_WAIT_S = 300
 ACK_WAIT_S = 150  # 30 s per part; location and chimes span 1 + ceil(detects/4) parts
 LOST_GRACE_S = 20
-RECOVER_WAIT_S = 600
 POLL_S = 2
 STALE_S = 300  # upstream's STALE_THRESHOLD_SECONDS
@@ -172,12 +148,4 @@ def write_gateway_file(layout: Layout, settings: dict, traits: Optional[str], ve
 
 
-def load_result(layout: Layout) -> dict:
-    try:
-        data = json.loads(layout.push_result_file.read_text(encoding="utf-8"))
-    except (OSError, ValueError):
-        return {}
-    return data if isinstance(data, dict) else {}
-
-
 class GatewayPush:
     """Sends one set of traits to the Guard and waits for its answer."""
@@ -266,82 +234,2 @@ class GatewayPush:
                 return "no_reply", "No answer from the Guard"
             self._sleep(POLL_S)
-
-
-class SettingsPush(GatewayPush):
-    def __init__(self, layout: Layout, *, read_settings: Callable[[], dict],
-                 read_state: Callable[[], dict], clock: Callable[[], float] = time.time,
-                 sleep: Callable[[float], None] = time.sleep):
-        self._layout = layout
-        self._read_settings = read_settings
-        self._read_state = read_state
-        self._clock = clock
-        self._sleep = sleep
-
-    def _wait_live(self, limit: float, since: Optional[float] = None) -> bool:
-        deadline = self._clock() + limit
-        while True:
-            if is_live(self._state(), self._clock(), since):
-                return True
-            if self._clock() >= deadline:
-                return False
-            self._sleep(POLL_S)
-
-    def run(self, on_progress: Callable[[list], None] = lambda s: None) -> dict:
-        stages = [{"stage": name, "state": "pending", "detail": ""} for name, _ in STAGES]
-        result = {"stages": stages, "accepted": None, "complete": False, "live_after": None}
-
-        def progress():
-            on_progress([dict(s) for s in stages])
-
-        def finish() -> dict:
-            result["complete"] = all(s["state"] == "accepted" for s in stages)
-            result["finished_at"] = int(self._clock())
-            _write_atomic(self._layout.push_result_file, json.dumps(result))
-            progress()
-            return result
-
-        def skip_rest(start: int) -> None:
-            for s in stages[start:]:
-                s["state"] = "skipped"
-
-        progress()
-        settings = self._read_settings()
-        if not settings:
-            skip_rest(0)
-            stages[0]["detail"] = "No settings saved yet"
-            return finish()
-        stages[0]["detail"] = "Waiting for the Guard to connect (up to 5 minutes)"
-        progress()
-        if not self._wait_live(LIVE_WAIT_S):
-            stages[0].update(state="not_live", detail="The Guard is not connected")
-            skip_rest(1)
-            return finish()
-        stages[0]["detail"] = ""
-
-        last_version = 0
-        for i, (name, traits) in enumerate(STAGES):
-            # Wall-clock based so it exceeds the gateway's counter. A clock near the
-            # epoch, or stepped backwards, would make every stage no_reply, which fails safe.
-            version = max(int(self._clock()), last_version + 1)
-            last_version = version
-            subscribed_at = self._state().get("subscribed_at_utc")
-            try:
-                with _file_lock:
-                    write_gateway_file(self._layout, settings, traits, version)
-                verdict, detail = self._await_verdict(version, subscribed_at)
-            finally:
-                remove_gateway_file(self._layout)
-            stages[i].update(state=verdict, detail=detail)
-            log.info("settings push stage %s: %s", name, verdict)
-            if verdict == "accepted":
-                if i < len(CORE_STAGES):
-                    result["accepted"] = name
-                progress()
-                continue
-            progress()
-            result["live_after"] = self._wait_live(RECOVER_WAIT_S, since=self._clock())
-            if i < len(CORE_STAGES) or not result["live_after"]:
-                skip_rest(i + 1)
-                return finish()
-        return finish()
-
````

- [ ] **Step 4: Run them and confirm they pass.** Run the same command, then `python -m pytest -q`. Expected: all pass.

- [ ] **Step 5: Commit:** `feat: settings reach the Guard without Finish setup`

---

### Task 5: Routes and contract

The integration reads `state`, so it gets only the summary. Names and per-group details stay on ingress routes.

**Files:**
- Modify: `app/secure_alarm_companion/controller/sac_controller/server.py`, `app/secure_alarm_companion/controller/sac_controller/main.py`, `contract/openapi.yaml`
- Test: `tests/app/test_server.py`


**Interfaces:**
- Consumes: `Outbox.status/summary/retry_now/resend_all`
- Produces: `make_server(..., outbox=None)`; `settings: {state, pins}` in `GET /controller/v1/state`; ingress only: `GET /controller/v1/settings`, `POST /controller/v1/settings/retry`, `POST /controller/v1/settings/resend`

- [ ] **Step 1: Write the failing tests.**

````diff
diff --git a/tests/app/test_server.py b/tests/app/test_server.py
--- a/tests/app/test_server.py
+++ b/tests/app/test_server.py
@@ -25,5 +25,5 @@ def serve(layout, tmp_path):
 
     def start(ingress: bool, host="192.168.1.20", stage_fn=None, detected=None, enrol=None, setup=None,
-              lock_link=None):
+              lock_link=None, outbox=None):
         c = Controller(layout, options_loader=lambda: Options(host, "info"),
                        generate_pki=lambda lay, h: fake_identity(lay),
@@ -33,5 +33,5 @@ def serve(layout, tmp_path):
         srv = make_server(c, host="127.0.0.1", port=0, token_reader=lambda: TOKEN,
                           ingress_peers=frozenset({"127.0.0.1"}) if ingress else frozenset(),
-                          enrolment=enrol, setup=setup, lock_link=lock_link)
+                          enrolment=enrol, setup=setup, lock_link=lock_link, outbox=outbox)
         threading.Thread(target=srv.serve_forever, daemon=True).start()
         servers.append(srv)
@@ -412,2 +412,45 @@ def test_a_failed_save_answers_with_an_error(serve, locks, monkeypatch):
     status, answer = post_link(base, {"device_id": "front", "linked": True})
     assert status == 500 and "not saved" in answer["error"] and "private" not in answer["error"]
+
+
+class FakeOutbox:
+    def __init__(self):
+        self.calls = []
+
+    def status(self):
+        return {"state": "pending", "users": [{"id": "1", "name": "Ann", "state": "active"}], "groups": []}
+
+    def summary(self):
+        return {"state": "pending", "pins": {"delivered": False, "refused": False, "overdue": True}}
+
+    def retry_now(self):
+        self.calls.append("retry")
+
+    def resend_all(self):
+        self.calls.append("resend")
+
+
+def test_state_has_the_settings_summary_without_names(serve):
+    status, _, body = call(serve(ingress=False, outbox=FakeOutbox()) + "/controller/v1/state", token=TOKEN)
+    assert status == 200 and json.loads(body)["settings"]["pins"]["overdue"] is True
+    assert "Ann" not in body
+    assert "settings" not in json.loads(call(serve(ingress=True) + "/controller/v1/state")[2])
+
+
+def test_settings_status_and_actions(serve):
+    box = FakeOutbox()
+    base = serve(ingress=True, outbox=box) + "/controller/v1/settings"
+    assert json.loads(call(base)[2])["users"][0]["name"] == "Ann"
+    for action in ("retry", "resend"):
+        status, _, body = call(f"{base}/{action}", "POST", {})
+        assert status == 200 and json.loads(body)["state"] == "pending"
+    assert box.calls == ["retry", "resend"]
+
+
+def test_settings_are_ingress_only(serve):
+    box = FakeOutbox()
+    base = serve(ingress=False, outbox=box) + "/controller/v1/settings"
+    assert call(base, token=TOKEN)[0] == 403
+    for action in ("retry", "resend"):
+        assert call(f"{base}/{action}", "POST", {}, token=TOKEN)[0] == 403
+    assert box.calls == []
````

- [ ] **Step 2: Run them and confirm they fail.** Run: `python -m pytest tests/app/test_server.py -q`. Expected: FAIL (`make_server` has no argument `outbox`).

- [ ] **Step 3: Implement.** `settings` is missing when there is no outbox, as in older apps.

````diff
diff --git a/app/secure_alarm_companion/controller/sac_controller/main.py b/app/secure_alarm_companion/controller/sac_controller/main.py
--- a/app/secure_alarm_companion/controller/sac_controller/main.py
+++ b/app/secure_alarm_companion/controller/sac_controller/main.py
@@ -151,5 +151,6 @@ def main() -> int:
     server = make_server(controller, host="0.0.0.0", port=INGRESS_PORT, token_reader=token,
                          enrolment=Enrolment(layout), setup=setup,
-                         guard_logs=partial(guard_logs.build_zip, layout), lock_link=lock_link)
+                         guard_logs=partial(guard_logs.build_zip, layout), lock_link=lock_link,
+                         outbox=outbox)
     threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
 
diff --git a/app/secure_alarm_companion/controller/sac_controller/server.py b/app/secure_alarm_companion/controller/sac_controller/server.py
--- a/app/secure_alarm_companion/controller/sac_controller/server.py
+++ b/app/secure_alarm_companion/controller/sac_controller/server.py
@@ -28,5 +28,5 @@ def make_server(controller: Controller, *, host: str, port: int, token_reader: C
                 ingress_peers: frozenset = INGRESS_PEERS, enrolment=None,
                 setup=None, guard_logs: Callable[[], bytes] | None = None,
-                lock_link=None) -> ControllerHTTPServer:
+                lock_link=None, outbox=None) -> ControllerHTTPServer:
     page = resources.files("sac_controller").joinpath("page.html").read_bytes()
 
@@ -72,5 +72,12 @@ def make_server(controller: Controller, *, host: str, port: int, token_reader: C
                 if not (self._ingress() or self._bearer_ok()):
                     return self._json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
-                return self._json(HTTPStatus.OK, controller.snapshot())
+                state = controller.snapshot()
+                if outbox is not None:
+                    state["settings"] = outbox.summary()  # no names: the integration reads this too
+                return self._json(HTTPStatus.OK, state)
+            if path == "/controller/v1/settings" and outbox is not None:
+                if not self._ingress():
+                    return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
+                return self._json(HTTPStatus.OK, outbox.status())
             if path == "/controller/v1/enrol" and enrolment is not None:
                 if not self._ingress():
@@ -127,4 +134,8 @@ def make_server(controller: Controller, *, host: str, port: int, token_reader: C
             return self._INVALID
 
+        def _settings(self, action) -> None:
+            action()
+            self._json(HTTPStatus.OK, outbox.status())
+
         def do_POST(self) -> None:  # noqa: N802
             path = urlparse(self.path).path
@@ -136,4 +147,7 @@ def make_server(controller: Controller, *, host: str, port: int, token_reader: C
             if lock_link is not None:
                 routes["/controller/v1/lock-links"] = self._lock_links
+            if outbox is not None:
+                routes["/controller/v1/settings/retry"] = lambda body: self._settings(outbox.retry_now)
+                routes["/controller/v1/settings/resend"] = lambda body: self._settings(outbox.resend_all)
             route = routes.get(path)
             if route is None:
diff --git a/contract/openapi.yaml b/contract/openapi.yaml
--- a/contract/openapi.yaml
+++ b/contract/openapi.yaml
@@ -215,3 +215,13 @@ components:
         advertise_host: {type: [string, "null"]}
         advertise_host_source: {enum: [recorded, option, detected, none]}
+        settings:
+          description: Delivery of the settings to the Guard. Missing before app 0.6.0.
+          type: object
+          required: [state, pins]
+          properties:
+            state: {enum: [inactive, pending, delivered, refused]}
+            pins:
+              type: [object, "null"]
+              required: [delivered, refused, overdue]
+              properties: {delivered: {type: boolean}, refused: {type: boolean}, overdue: {type: boolean}}
         version: {type: string}
````

- [ ] **Step 4: Run them and confirm they pass.** Run the same command, then `python -m pytest -q`. Expected: all pass.

- [ ] **Step 5: Commit:** `feat: report settings delivery`

---

### Task 6: The page

A new panel under Finish setup. The stage list and the raw acknowledgement leave the setup panel, because the new one replaces them. The step-by-step page the user asked for earlier is separate work.

**Files:**
- Modify: `app/secure_alarm_companion/controller/sac_controller/page.html`
- Test: `tests/app/test_page_script.py`, `tests/app/test_server.py`


**Interfaces:**
- Consumes: the routes from Task 5
- Produces: nothing for later tasks

- [ ] **Step 1: Write the failing tests.**

````diff
diff --git a/tests/app/test_page_script.py b/tests/app/test_page_script.py
--- a/tests/app/test_page_script.py
+++ b/tests/app/test_page_script.py
@@ -90,4 +90,5 @@ const lock = (device_id, name, more = {}) =>
   ({ device_id, name, area: null, supported: true, linked: false, found: true, ...more });
 const server = {
+  settings: null, settingsDown: false, settingsCalls: [],
   state: "ENROLLED", route: 200, get: null, post: null, hold: null, posts: [], gets: 0,
   locks: {
@@ -106,4 +107,9 @@ const fetch = async (url, options = {}) => {
     return reply(200, { state: server.state, problems: [], version: "1" });
   }
+  if (url.startsWith("controller/v1/settings")) {
+    server.settingsCalls.push(url.slice(22));
+    if (server.settingsDown) throw new Error("down");
+    return server.settings ? reply(200, server.settings) : reply(404, { error: "Not found" });
+  }
   if (url !== "controller/v1/lock-links") return reply(404, { error: "Not found" });
   if (options.method === "POST") {
@@ -416,2 +422,35 @@ def test_page_copy_matches_the_spec():
     assert ("The Guard will be told to connect to ${s.advertise_host} (${src}). The Guard is given "
             "this address once. If this host's address ever changes, the Guard must be enrolled again.") in page
+
+
+def test_the_settings_panel(tmp_path):
+    in_stub_browser(tmp_path, """
+const lines = (id) => elements[id].children.map((li) => li.textContent);
+const group = (name, state, reason = null, detail = "") => ({ name, state, reason, detail });
+run(async () => {
+  server.settings = { state: "inactive", groups: [], users: [], pins: null };
+  await delivery("", "GET");
+  assert.strictEqual(elements.delivery.hidden, true);
+  server.settings = { state: "pending", pins: {},
+    users: [{ id: "1", name: "<b>Ann</b>", state: "active" }, { id: "2", name: "Bob", state: "removing" }],
+    groups: [group("passcodes", "delivered"), group("motion", "pending", "armed"), group("chimes", "sending"),
+             group("location", "refused", null, "Guard answered x"), group("detects", "pending"),
+             group("new_one", "pending", "retrying", "No answer")] };
+  await delivery("", "GET");
+  assert.strictEqual(elements.delivery.hidden, false);
+  assert.deepStrictEqual(lines("deliveryusers"),
+    ["<b>Ann</b>: PIN works", "Bob: removed, but the PIN may still work"]);
+  assert.deepStrictEqual(lines("deliverygroups"), ["PINs and keys: on the Guard",
+    "Guard motion sensing: waiting until the alarm is off", "Chimes: sending",
+    "Rooms and names: the Guard refused it (Guard answered x)", "List of Detects: about to be sent",
+    "new_one: will try again (No answer)"]);
+  server.settingsCalls.length = 0;
+  elements.deliveryretry.listeners.click(); await settle();
+  elements.deliveryresend.listeners.click(); await settle();
+  assert.deepStrictEqual(server.settingsCalls, ["/retry", "/resend"]);
+  assert.strictEqual(text("deliveryerror"), "");
+  server.settingsDown = true;
+  elements.deliveryretry.listeners.click(); await settle();
+  assert.strictEqual(text("deliveryerror"), "Could not reach the app. Try again.");
+});
+""")
diff --git a/tests/app/test_server.py b/tests/app/test_server.py
--- a/tests/app/test_server.py
+++ b/tests/app/test_server.py
@@ -288,7 +288,6 @@ def test_page_setup_checklist_and_single_timer(serve):
     _, _, body = call(serve(ingress=True) + "/")
     assert "not needed if an owner exists" in body
-    assert "Guard acknowledged settings:" in body and "Then test the Master Passcode at the Guard's keypad." in body
+    assert "Then test the Master Passcode at the Guard's keypad." in body
     assert "Guard left setup mode" in body and "All settings accepted" in body
-    assert 'id="setuppush"' in body
     assert "setTimeout(pollSetup" not in body and body.count("setTimeout(() => { setupTimer = null") == 1
 
````

- [ ] **Step 2: Run them and confirm they fail.** Run: `python -m pytest tests/app/test_page_script.py tests/app/test_server.py -q`. Expected: FAIL (`delivery` is not defined).

- [ ] **Step 3: Implement.** Only `textContent`, never `innerHTML`: user names are free text, and the stub browser throws on `innerHTML`.

````diff
diff --git a/app/secure_alarm_companion/controller/sac_controller/page.html b/app/secure_alarm_companion/controller/sac_controller/page.html
--- a/app/secure_alarm_companion/controller/sac_controller/page.html
+++ b/app/secure_alarm_companion/controller/sac_controller/page.html
@@ -63,5 +63,5 @@
 <div id="setup" class="panel" role="group" aria-labelledby="setuptitle" hidden>
   <strong id="setuptitle">Finish setup</strong>
-  <span class="note">Saves the Guard's settings (with Home Assistant's time zone), copies its keypad secret, creates the owner, and sends the settings to the Guard in stages. The first three stop at the first one the Guard does not accept; each remaining setting then goes on its own, and one the Guard does not accept is skipped. Stages it accepted stay applied. The Guard then leaves setup mode and accepts the Master Passcode at its keypad.</span>
+  <span class="note">Saves the Guard's settings (with Home Assistant's time zone), copies its keypad secret, creates the owner, and waits for the settings to reach the Guard. The Guard then leaves setup mode and accepts the Master Passcode at its keypad.</span>
   <ul id="setupchecklist" class="note"></ul>
   <input id="ownername" type="text" aria-label="Owner's name" placeholder="Owner's name" maxlength="32"
@@ -75,5 +75,13 @@
   <button id="setupbutton" type="button">Finish setup</button>
   <ol id="setupsteps" class="note"></ol>
-  <ul id="setuppush" class="note"></ul>
+</div>
+<div id="delivery" class="panel" role="group" aria-labelledby="deliverytitle" hidden>
+  <strong id="deliverytitle">Settings on the Guard</strong>
+  <span class="note">Changes reach the Guard by themselves. "On the Guard" means that the Guard confirmed it.</span>
+  <ul id="deliveryusers" class="note"></ul>
+  <ul id="deliverygroups" class="note"></ul>
+  <button id="deliveryretry" type="button">Try again now</button>
+  <button id="deliveryresend" type="button">Send everything again</button>
+  <span id="deliveryerror" class="note"></span>
 </div>
 <div id="locks" class="panel" role="group" aria-labelledby="lockstitle" hidden>
@@ -188,9 +196,7 @@ function renderSetup(j) {
     return li;
   });
-  const ack = document.createElement("li");
-  ack.textContent = `Guard acknowledged settings: ${c.settings_ack || "not yet"}`;
   const hint = document.createElement("li");
   hint.textContent = "Then test the Master Passcode at the Guard's keypad.";
-  $("setupchecklist").replaceChildren(...items, ack, hint);
+  $("setupchecklist").replaceChildren(...items, hint);
   $("setupsteps").replaceChildren(...(j.steps || []).map((st) => {
     const li = document.createElement("li");
@@ -198,9 +204,4 @@ function renderSetup(j) {
     return li;
   }));
-  $("setuppush").replaceChildren(...(j.push || []).map((st) => {
-    const li = document.createElement("li");
-    li.textContent = `${st.stage}: ${st.state}${st.detail ? " (" + st.detail + ")" : ""}`;
-    return li;
-  }));
   $("setupbutton").disabled = j.state === "running";
   if (j.state === "running") schedulePoll(2000);
@@ -235,4 +236,39 @@ for (const id of ["ownername", "ownerpin"]) {
   $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); finishSetup(); } });
 }
+const GROUP_LABELS = { passcodes: "PINs and keys", nest_tags: "Tags", time_zone: "Time zone",
+  arm_settings: "Arming countdown", alarm_settings: "Entry delays", motion: "Guard motion sensing",
+  intrusion: "What sets off the alarm", detects: "List of Detects", security_030c: "Quiet Open",
+  location: "Rooms and names", chimes: "Chimes" };
+const REASONS = { guard_offline: "waiting for the Guard to connect", armed: "waiting until the alarm is off",
+  busy: "waiting for the Guard to be free", retrying: "will try again", after_passcodes: "after the PINs" };
+const USER_STATES = { active: "PIN works", off: "PIN switched off", not_yet_active: "PIN does not work yet",
+  changing: "the old PIN may still work", removing: "removed, but the PIN may still work" };
+function groupText(g) {
+  const state = { delivered: "on the Guard", sending: "sending", refused: "the Guard refused it" }[g.state]
+    || REASONS[g.reason] || "about to be sent";
+  return `${GROUP_LABELS[g.name] || g.name}: ${state}${g.detail ? ` (${g.detail})` : ""}`;
+}
+function renderDelivery(d) {
+  $("delivery").hidden = d.state === "inactive";
+  const items = (list, text) => list.map((x) => {
+    const li = document.createElement("li");
+    li.textContent = text(x);
+    return li;
+  });
+  $("deliveryusers").replaceChildren(...items(d.users, (u) => `${u.name}: ${USER_STATES[u.state] || u.state}`));
+  $("deliverygroups").replaceChildren(...items(d.groups, groupText));
+}
+async function delivery(path, method) {
+  try {
+    const r = await fetch(`controller/v1/settings${path}`, { method, cache: "no-store",
+      ...(method === "POST" ? { headers: { "Content-Type": "application/json" }, body: "{}" } : {}) });
+    if (r.ok) renderDelivery(await r.json());
+    if (method === "POST") $("deliveryerror").textContent = r.ok ? "" : "That did not work. Try again.";
+  } catch (err) {
+    if (method === "POST") $("deliveryerror").textContent = "Could not reach the app. Try again.";
+  }
+}
+$("deliveryretry").addEventListener("click", () => delivery("/retry", "POST"));
+$("deliveryresend").addEventListener("click", () => delivery("/resend", "POST"));
 let enrolled = false;
 let lockData = null;     // the last status; null until there is one, or if the app has no lock link
@@ -378,4 +414,5 @@ setInterval(pollLocks, 5000);
 setInterval(() => { if (!setupTimer && !$("setup").hidden) pollSetup(); }, 5000);
 pollSetup();
+delivery("", "GET"); setInterval(() => delivery("", "GET"), 5000);
 pollEnrol();
 load(); setInterval(load, 5000);
````

- [ ] **Step 4: Run them and confirm they pass.** Run the same command, then `python -m pytest -q`. Expected: all pass.

- [ ] **Step 5: Commit:** `feat: show what the Guard has on the app page`

---

### Task 7: The Repair issue

The app state is polled every 30 s already, so no new request is needed. The issue names nobody.

**Files:**
- Modify: `custom_components/secure_alarm_companion/coordinator.py`, `custom_components/secure_alarm_companion/strings.json`, `custom_components/secure_alarm_companion/translations/en.json`
- Test: `tests/integration/test_sensors.py`


**Interfaces:**
- Consumes: `settings.pins` in the `state` answer (Task 5): `refused`, `overdue`
- Produces: the issue `guard_pins_not_updated`

- [ ] **Step 1: Write the failing tests.**

````diff
diff --git a/tests/integration/test_sensors.py b/tests/integration/test_sensors.py
--- a/tests/integration/test_sensors.py
+++ b/tests/integration/test_sensors.py
@@ -99,2 +99,36 @@ async def test_app_state_sensor_without_guard(hass, empty_sim):
     finally:
         await server.close()
+
+
+async def test_pin_issue_follows_the_app_state(hass, empty_sim):
+    from aiohttp import web
+    from aiohttp.test_utils import TestServer
+    from homeassistant.helpers import issue_registry as ir
+
+    answer = {"state": "ENROLLED", "problems": []}
+
+    async def handler(request):
+        return web.json_response(answer)
+
+    app = web.Application()
+    app.router.add_get("/controller/v1/state", handler)
+    server = TestServer(app, host="127.0.0.1")
+    await server.start_server()
+
+    def issue():
+        return ir.async_get(hass).async_get_issue("secure_alarm_companion", "guard_pins_not_updated")
+
+    try:
+        entry = await setup(hass, empty_sim, controller_port=server.port)
+        assert issue() is None  # an older app sends no settings
+        for pins, raised in [({"delivered": False, "refused": False, "overdue": False}, False),
+                             ({"delivered": False, "refused": False, "overdue": True}, True),
+                             ({"delivered": True, "refused": False, "overdue": False}, False),
+                             ({"delivered": False, "refused": True, "overdue": False}, True),
+                             (None, False)]:
+            answer["settings"] = {"state": "pending", "pins": pins}
+            await entry.runtime_data.app_state.async_refresh()
+            assert (issue() is not None) is raised, pins
+        await hass.config_entries.async_unload(entry.entry_id)
+    finally:
+        await server.close()
````

- [ ] **Step 2: Run them and confirm they fail.** Run: `python -m pytest -c tests/integration/pytest.ini tests/integration/test_sensors.py -q`. Expected: FAIL (the issue is never created).

- [ ] **Step 3: Implement.** If the app cannot be reached, the issue stays as it is.

````diff
diff --git a/custom_components/secure_alarm_companion/coordinator.py b/custom_components/secure_alarm_companion/coordinator.py
--- a/custom_components/secure_alarm_companion/coordinator.py
+++ b/custom_components/secure_alarm_companion/coordinator.py
@@ -10,4 +10,5 @@ from homeassistant.config_entries import ConfigEntry
 from homeassistant.core import HomeAssistant, callback
 from homeassistant.exceptions import ConfigEntryAuthFailed
+from homeassistant.helpers import issue_registry as ir
 from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
 
@@ -19,4 +20,7 @@ MAX_BACKOFF_S = 30.0
 
 
+PINS_ISSUE = "guard_pins_not_updated"
+
+
 class SacCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
     """Holds the latest status. None means the app has no Guard yet (spec §5.6)."""
@@ -89,7 +93,19 @@ class AppStateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
     async def _async_update_data(self) -> dict[str, Any]:
         try:
-            return await self.client.get_controller_state()
+            state = await self.client.get_controller_state()
         except SacAuthError as err:
             raise ConfigEntryAuthFailed(str(err)) from err
         except SacError as err:
             raise UpdateFailed(str(err)) from err
+        self._report_pins(state.get("settings"))
+        return state
+
+    def _report_pins(self, settings: Any) -> None:
+        """Raise or clear the PIN repair issue. App versions before 0.6.0 send no `settings`."""
+        pins = settings.get("pins") if isinstance(settings, dict) else None
+        pins = pins if isinstance(pins, dict) else {}
+        if pins.get("refused") or pins.get("overdue"):
+            ir.async_create_issue(self.hass, DOMAIN, PINS_ISSUE, is_fixable=False,
+                                  severity=ir.IssueSeverity.WARNING, translation_key=PINS_ISSUE)
+        else:
+            ir.async_delete_issue(self.hass, DOMAIN, PINS_ISSUE)
diff --git a/custom_components/secure_alarm_companion/strings.json b/custom_components/secure_alarm_companion/strings.json
--- a/custom_components/secure_alarm_companion/strings.json
+++ b/custom_components/secure_alarm_companion/strings.json
@@ -53,4 +53,8 @@
       "title": "The Home Assistant Guard user was recreated",
       "description": "The Guard user named \"Home Assistant\" was missing or its passcode was changed outside Home Assistant, so a new one was created. If you did not remove it yourself, check who has access to the Guard's users."
+    },
+    "guard_pins_not_updated": {
+      "title": "A PIN change has not reached the Guard",
+      "description": "The Guard still has the previous list of PINs, so a removed or changed PIN may still work at its keypad, and a new one may not work yet. Open the Secure Alarm Companion app and look under \"Settings on the Guard\" for the reason. This message goes away once the Guard confirms the change."
     }
   },
diff --git a/custom_components/secure_alarm_companion/translations/en.json b/custom_components/secure_alarm_companion/translations/en.json
--- a/custom_components/secure_alarm_companion/translations/en.json
+++ b/custom_components/secure_alarm_companion/translations/en.json
@@ -53,4 +53,8 @@
       "title": "The Home Assistant Guard user was recreated",
       "description": "The Guard user named \"Home Assistant\" was missing or its passcode was changed outside Home Assistant, so a new one was created. If you did not remove it yourself, check who has access to the Guard's users."
+    },
+    "guard_pins_not_updated": {
+      "title": "A PIN change has not reached the Guard",
+      "description": "The Guard still has the previous list of PINs, so a removed or changed PIN may still work at its keypad, and a new one may not work yet. Open the Secure Alarm Companion app and look under \"Settings on the Guard\" for the reason. This message goes away once the Guard confirms the change."
     }
   },
````

- [ ] **Step 4: Run them and confirm they pass.** Run the same command, then `python -m pytest -c tests/integration/pytest.ini tests/integration -q`. Expected: all pass.

- [ ] **Step 5: Commit:** `feat: repair issue when a PIN change has not reached the Guard`

---

### Task 8: Test script, documentation and versions

**Files:**
- Create: `scripts/hw/guard_users.py`
- Modify: `app/secure_alarm_companion/DOCS.md`, `CHANGELOG.md`, `config.yaml`, `controller/sac_controller/__init__.py` (same folder); `docs/integration-changelog.md`; `custom_components/secure_alarm_companion/manifest.json`; `tests/app/test_controller.py`

**Interfaces:**
- Consumes: the Guard API's `/api/v1/users` routes, and the integration's saved entry for address and token.
- Produces: `guard_users.py list | add NAME [--minutes N] | pin ID | remove ID`.

- [ ] **Step 1: Agree the versions.** This plan uses app 0.6.0 and integration 0.1.6. Check `origin/main` and the lock link stream first, and use the next free numbers. The new texts name app 0.6.0 in the integration changelog, `contract/openapi.yaml` and `coordinator.py`.

- [ ] **Step 2: Add the script.** There is no page for users yet, and the hardware checks need one. PINs are typed at a prompt, so they do not end up in the shell history.

`scripts/hw/guard_users.py`:

````python
"""Add, change and remove Guard users, for the hardware checks of the settings outbox.

Run it on the Home Assistant machine, for example in the Terminal & SSH app. It takes the
Guard API's address and token from the integration's saved entry and never prints them.
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DOMAIN = "secure_alarm_companion"


def connection(config: Path) -> tuple[str, str]:
    entries = json.loads((config / ".storage/core.config_entries").read_text())["data"]["entries"]
    data = next((e["data"] for e in entries if e["domain"] == DOMAIN), None)
    if data is None:
        sys.exit("The integration is not set up in Home Assistant")
    return f"http://{data['host']}:{data['port']}", data["token"]


def call(base: str, token: str, method: str, path: str, body: dict | None = None, pin: str = "") -> dict:
    req = urllib.request.Request(base + path, method=method,
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    if pin:
        req.add_header("X-Auth-Pin", pin)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as err:
        with err:
            sys.exit(f"HTTP {err.code}: {err.read().decode(errors='replace')[:200]}")


def ending_in(minutes: int) -> dict:
    now = time.localtime()
    start = now.tm_hour * 60 + now.tm_min
    if start + minutes >= 1440:
        sys.exit("Too close to midnight for this check")
    return {"mode": "scheduled", "days": [1, 2, 3, 4, 5, 6, 7], "start_min": 0, "end_min": start + minutes}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/config"), help="Home Assistant's config folder")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    add = sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--minutes", type=int, help="let the PIN work for this long only")
    for name in ("pin", "remove"):
        sub.add_parser(name).add_argument("id", help="as shown by list")
    args = parser.parse_args()
    base, token = connection(args.config)

    if args.action != "list":
        master = getpass.getpass("Master Passcode: ")
        if args.action == "remove":
            call(base, token, "DELETE", f"/api/v1/users/{args.id}", pin=master)
        elif args.action == "pin":
            call(base, token, "PUT", f"/api/v1/users/{args.id}", {"pin": getpass.getpass("New PIN: ")}, master)
        else:
            body = {"name": args.name, "role": "Guest", "pin": getpass.getpass("PIN for the new user: ")}
            if args.minutes:
                body["schedule"] = ending_in(args.minutes)
            call(base, token, "POST", "/api/v1/users", body, master)
        print("Saved at", time.strftime("%H:%M:%S"))
    for user in call(base, token, "GET", "/api/v1/users")["users"]:
        print(f"{user['id']:10} {user['name']:20} {'on' if user.get('enabled') else 'off'}")


if __name__ == "__main__":
    main()
````

- [ ] **Step 3: Try it against the simulator.** Start `python -m contract.simulator --port 18420 --workdir /tmp/sac-sim`. Put its address and token in `/tmp/sac-cfg/.storage/core.config_entries` as `{"data": {"entries": [{"domain": "secure_alarm_companion", "data": {"host": "127.0.0.1", "port": 18420, "token": "…"}}]}}`. Run `python scripts/hw/guard_users.py --config /tmp/sac-cfg add Test --minutes 5` with the owner PIN the simulator prints, then `pin` and `remove`. Expected: `Test` appears and goes again.

- [ ] **Step 4: Documentation and versions.**

````diff
diff --git a/app/secure_alarm_companion/CHANGELOG.md b/app/secure_alarm_companion/CHANGELOG.md
--- a/app/secure_alarm_companion/CHANGELOG.md
+++ b/app/secure_alarm_companion/CHANGELOG.md
@@ -1,4 +1,11 @@
 # Changelog
 
+## 0.6.0
+
+- Changes to users, PINs and settings now reach the Guard by themselves. You no longer need to press *Finish setup* again, and a removed user's PIN stops working once the Guard confirms it.
+- PIN changes are also sent while the alarm is armed. Other settings wait until it is off.
+- The page shows, for each user and setting, whether the Guard has it, and why not if it does not.
+- After this update the app sends everything to the Guard once. That starts when the alarm is off, and live data can drop for a few minutes.
+
 ## 0.5.3
 
diff --git a/app/secure_alarm_companion/DOCS.md b/app/secure_alarm_companion/DOCS.md
--- a/app/secure_alarm_companion/DOCS.md
+++ b/app/secure_alarm_companion/DOCS.md
@@ -40,13 +40,23 @@ The app listens on ports 11095 to 11097, TCP and UDP, on the LAN. Never forward
 2. **IDs.** Enter both IDs on the app's page and press *Provision*. The app saves them once.
 3. **Enrol.** When the page shows `PROVISIONED`, enter the Guard's IP address (from your router) and the Entry Key, and press *Enrol*. It can take two minutes. If it fails, open *Details* and include its contents in a bug report; they never contain the Entry Key.
-4. **Finish setup.** When the page shows `ENROLLED`, enter the owner's name and a Master Passcode (4 to 8 digits) under *Finish setup* and press it. The app saves the Guard's settings with Home Assistant's time zone, copies the Guard's keypad secret, creates the owner, and then sends the settings to the Guard in stages. The Guard then stops asking for the Nest app, and the Master Passcode works at its keypad. Test it at the Guard's keypad afterwards.
+4. **Finish setup.** When the page shows `ENROLLED`, enter the owner's name and a Master Passcode (4 to 8 digits) under *Finish setup* and press it. The app saves the Guard's settings with Home Assistant's time zone, copies the Guard's keypad secret, creates the owner, and waits for the settings to reach the Guard. The Guard then stops asking for the Nest app, and the Master Passcode works at its keypad. Test it at the Guard's keypad afterwards.
 
-   The stages, in order: `setup_complete` (the Guard leaves setup mode), `app_keys` (the keys the Guard needs to talk to the app) and `passcodes` (the owner and the keypad secret). After each one the app waits for the Guard to accept it. If the Guard refuses one of these, or stops answering, the app stops sending. Stages the Guard already accepted stay applied, the refused stage was not applied, and live data then returns on its own. Then each remaining setting goes on its own: `time_zone`, `arm_settings`, `alarm_settings`, `motion`, `intrusion`, `detects`, `nest_tags`, `security_030c`, `location` and `chimes`. The Guard's built-in Google Assistant setting is never sent: Assistant cannot work without Google's servers, and sending it (switched off) made the Guard restart its connection. One the Guard does not accept is marked (`refused`, `no_reply`, or `resubscribed` when the Guard restarted its connection instead of answering) and skipped; once the Guard is connected again the app carries on with the next. Live data can drop for a few minutes while a stage is refused. If only some stages were accepted, the send step shows *partial*. The page lists each stage under the steps, and the checklist ticks *Guard left setup mode*, *Passcodes sent to the Guard* and *All settings accepted* as they happen.
+   If the step gives up, because the Guard is not connected, is armed or refused something, the reason is shown and the app keeps trying by itself.
 
-   Settings and user changes, including adding or removing users, reach the Guard only when you press *Finish setup* again. A removed user's keypad passcode keeps working until then.
+After enrolment the app follows the Guard's address automatically. This host's address must not change after enrolment; if it does, enrol the Guard again.
 
-   Pressing *Finish setup* again always sends the stages again and skips the keypad-secret and owner steps once they are done; that is the fix if a stage was refused (an owner already exists, so the passcode can then be left empty).
+## Settings on the Guard
 
-After enrolment the app follows the Guard's address automatically. This host's address must not change after enrolment; if it does, enrol the Guard again.
+The app keeps the Guard's settings the same as the saved ones. You never need to press anything after a change: *Finish setup* is only for the first time.
+
+- **PINs** (new, changed, removed, or switched by a schedule) go out within seconds, also while the alarm is armed. The Guard takes them one push at a time, so allow a minute.
+- **Other settings** wait until the alarm is off.
+- **Nothing** is sent during the arming countdown, an entry delay or an alarm, or while the Guard is not connected. It goes out afterwards.
+
+The app's page lists every user and every group of settings under *Settings on the Guard*. "On the Guard" means that the Guard confirmed it. Until the Guard confirms a removal, the page says that the PIN may still work. If a PIN change is refused, or is not confirmed within 15 minutes, Home Assistant shows a repair issue.
+
+A setting the Guard refuses is tried again only when it changes or when you press *Try again now*. *Send everything again* is for when the Guard's settings seem wrong although the page says that all of them arrived. After an update from 0.5.3 or older, everything is sent once, because the app does not know what the Guard has.
+
+The Guard's built-in Google Assistant setting is never sent: Assistant cannot work without Google's servers, and sending it made the Guard restart its connection.
 
 ## Locks that disarm the Guard
diff --git a/app/secure_alarm_companion/config.yaml b/app/secure_alarm_companion/config.yaml
--- a/app/secure_alarm_companion/config.yaml
+++ b/app/secure_alarm_companion/config.yaml
@@ -1,4 +1,4 @@
 name: Secure Alarm Companion
-version: "0.5.3"
+version: "0.6.0"
 slug: secure_alarm_companion
 description: Local service for Nest Secure alarm hardware (Guard, Detect, Tag). Not affiliated with Google.
diff --git a/app/secure_alarm_companion/controller/sac_controller/__init__.py b/app/secure_alarm_companion/controller/sac_controller/__init__.py
--- a/app/secure_alarm_companion/controller/sac_controller/__init__.py
+++ b/app/secure_alarm_companion/controller/sac_controller/__init__.py
@@ -1,3 +1,3 @@
 """Secure Alarm Companion controller."""
 
-__version__ = "0.5.3"
+__version__ = "0.6.0"
diff --git a/custom_components/secure_alarm_companion/manifest.json b/custom_components/secure_alarm_companion/manifest.json
--- a/custom_components/secure_alarm_companion/manifest.json
+++ b/custom_components/secure_alarm_companion/manifest.json
@@ -10,4 +10,4 @@
   "issue_tracker": "https://github.com/timmead/nest-secure-home-assistant/issues",
   "requirements": [],
-  "version": "0.1.5"
+  "version": "0.1.6"
 }
diff --git a/docs/integration-changelog.md b/docs/integration-changelog.md
--- a/docs/integration-changelog.md
+++ b/docs/integration-changelog.md
@@ -3,4 +3,8 @@
 Release notes for the Home Assistant integration (`custom_components/secure_alarm_companion`). The app has its own changelog, `app/secure_alarm_companion/CHANGELOG.md`. Each `## <version>` section becomes the notes of the GitHub release `v<version>` that HACS offers. See [releasing.md](releasing.md).
 
+## 0.1.6
+
+- New: a repair issue appears when the Guard has refused a PIN change, or has not confirmed one within 15 minutes, because a removed or changed PIN may still work at its keypad. This needs app 0.6.0.
+
 ## 0.1.5
 
diff --git a/tests/app/test_controller.py b/tests/app/test_controller.py
--- a/tests/app/test_controller.py
+++ b/tests/app/test_controller.py
@@ -58,5 +58,5 @@ def test_unprovisioned_snapshot(layout, tmp_path):
     assert snap["guard_node_id"] is None and snap["fabric_id"] is None
     assert "advertise_host" in snap["problems"][0]
-    assert snap["version"] == "0.5.3"
+    assert snap["version"] == "0.6.0"
 
 
````

- [ ] **Step 5: Run everything.** `python -m pytest -q`, `python -m pytest -c tests/integration/pytest.ini tests/integration -q`, `app/tests/smoke.sh` and `app/tests/container.sh`. The container runs Python 3.10, which the other tests do not. Expected: all pass, and `grep -rn "SettingsPush\|push_factory\|settings_ack" app tests` finds nothing in source files.

- [ ] **Step 6: Commit:** `release: app 0.6.0 and integration 0.1.6 (settings outbox)`

---

## Hardware checkpoint (after merge and update, with the user)

Do these with the alarm off unless a step says otherwise, and tell the household first. Copy `scripts/hw/guard_users.py` to Home Assistant's `/config` folder and run it in the Terminal & SSH app with `python3 /config/guard_users.py …`. **[UNVERIFIED]** that this app has Python and can reach the Guard API's address; if Python is missing, try `apk add python3`.

1. **First push.** Update the app and open its page. All groups become *on the Guard*. Note how long it takes and whether live data drops.
2. **Add.** `add Test`. The page says *PIN works* and the PIN disarms at the keypad within a minute, without *Finish setup*.
3. **Remove.** `remove <id>`. The PIN stops working. The page lists the user until the Guard confirms.
4. **While armed.** Add a second test user and wait for *PIN works*. Arm Away, wait for the countdown to end, then remove that user from the Terminal. The alarm must stay armed. During the push, disarm at the keypad with the Master Passcode: it must work. Arm again, and check that the removed PIN does not disarm.
5. **Schedule.** `add Timed --minutes 5`. The PIN works now, and stops within about a minute after the 5 minutes.
6. **Offline.** Block the Guard in your router, change a PIN with `pin <id>`, wait 15 minutes and check that the Repair issue appears. Unblock it. The change arrives and the issue goes away.

Afterwards remove the test users and `/config/guard_users.py`.

**If check 4 fails,** set `credentials=False` on `passcodes` and `nest_tags` in `settings_groups.py`, and adjust the tests that expect PINs while armed. PIN changes then wait for disarm, and the page says so. Change `DOCS.md` and the changelog with it.

**If check 5 fails,** the Guard ignores the *enabled* flag. Switched-off users then have to be left out of the push, which needs its own change to the gateway.
