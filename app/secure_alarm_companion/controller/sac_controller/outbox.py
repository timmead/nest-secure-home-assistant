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
from .detect_settings import DetectSettings
from .guard_api import GuardApiError
from .jobs import Hardware
from .paths import Layout
from .provisioning import Provisioning, write_private_json
from .settings_groups import CORE, CORE_STEPS, GROUPS, Group, fingerprints, user_marks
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


def make_gate(layout: Layout, push: GatewayPush, api: Any, hardware: Hardware, *,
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
        if hardware.wanted() or command_age() < COMMAND_GAP_S:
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
                 hardware: Optional[Hardware] = None,
                 clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._layout, self._push = layout, push
        self._read_settings, self._target, self._gate = read_settings, target, gate
        self._hardware = hardware or Hardware()
        self._clock, self._mono, self._sleep = clock, mono, sleep
        self._lock = threading.RLock()  # guards everything below; never held during a push
        self._detects = DetectSettings(layout, clock=clock)
        self._saved: dict = {}
        self._rec = load_record(layout)
        self._seen: dict[str, tuple[str, float]] = {}   # group -> fingerprint, first seen at
        self._retry: dict[str, dict] = {}               # group -> attempts, resubscribes, at, sub, detail
        self._sending: Optional[str] = None
        self._held: Hold = (None, None)
        self._again = 0  # raised by resend_all and retry_now, so an older answer is not recorded
        self._view: dict = {"state": "inactive", "core": 0, "groups": [], "users": [], "detects": [],
                          "pins": None}

    # -- for the page and the integration --

    def status(self) -> dict:
        """Group and user states, without fingerprints. Has names: for administrators only."""
        return json.loads(json.dumps(self._view))  # replaced whole, so no lock: a push may be waiting

    def summary(self) -> dict:
        view = self.status()
        return {"state": view["state"], "pins": view["pins"]}

    def refresh(self) -> None:
        """After a save, so that nobody sees the old "delivered" until the next tick."""
        with self._lock:
            self._refresh()

    def resend_all(self) -> None:
        """Send everything again. Users stay listed: a removed one may still be on the Guard."""
        with self._lock:
            self._again += 1
            self._rec.update(core=0, groups={}, refused={})
            self._retry.clear()
            self._save()
            self._detects.update(self._saved, again=True)
            self._refresh()

    def retry_now(self) -> None:
        """Forget waits and refusals, for a person who asks to try again."""
        with self._lock:
            self._again += 1
            self._rec["refused"] = {}
            self._retry.clear()
            self._save()
            if any(d["state"] == "refused" for d in self._detects.status(self._saved)):
                self._detects.update(self._saved, again=True)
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
            if choice is None or not self._hardware.try_push():  # a job may have come first just now
                return False
            again = self._again
        try:
            self._send(settings, again, *choice)
        finally:
            self._hardware.push_done()
        return True

    def _send(self, settings: dict, again: int, name: str, traits: str, fps: dict, marks: list) -> None:
        with self._lock:
            self._sending = name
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
            self._view = {"state": "inactive", "core": 0, "groups": [], "users": [], "detects": [],
                          "pins": None}
            return None
        self._saved = settings
        self._detects.update(settings)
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
                      "users": self._users(), "detects": self._detects.status(self._saved), "pins": pins}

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
        # The same fingerprint under another name is a renamed user, whose PIN should work.
        gone = dict.fromkeys(who(h) for h in held if who(h) not in {who(u) for u in self._marks}
                             and h["fp"] not in {u["fp"] for u in self._marks})
        return out + [{"id": i, "name": name, "state": "removing"} for i, name in gone]
