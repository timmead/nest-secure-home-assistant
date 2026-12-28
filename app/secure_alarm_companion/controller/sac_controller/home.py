"""What the page's home screen shows: the "guard" section of contract/companion.

The integration builds the same section for the iOS app (companion.py). A test compares the two.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Optional

from .guard_api import GuardApi, GuardApiError
from .rooms import Rooms

MODES = {"DISARMED": "disarmed", "HOME_AND_GUARDING": "home", "AWAY_AND_GUARDING": "away"}
COUNTDOWNS = {"arming": "expected_arm_time_ms", "entry_delay": "prealarm_end_time_ms"}


def _phase(status: dict) -> Optional[str]:
    alarm = {"ALARMING": "alarm", "PREALARMING": "entry_delay"}.get(status.get("combined_alarm_state"))
    mode = MODES.get(status.get("arm_mode"))
    if alarm or mode in (None, "disarmed"):
        return alarm or mode
    return "arming" if status.get("arm_state") == "ARMING" else "armed"  # a real Guard may say "disarmed" here


def _epoch_ms(value: Any) -> Optional[int]:
    if type(value) is not int or value <= 0:
        return None
    return value * 1000 if value < 100_000_000_000 else value  # the real Guard sends seconds


def _lower(value: Any) -> Optional[str]:
    return str(value or "").lower() or None


def plain(text: Any) -> str:
    """Upstream puts the maker's trademark before the names of the devices. We only say "Guard"."""
    return re.sub(r"\bNest (?=(Guard|Detect|Tag)\b)", "", str(text or ""))


def _detect(d: dict) -> dict:
    placement = _lower(d.get("placement"))
    return {"id": d["node_id"], "name": plain(d.get("fixture_label")) or d.get("where_label") or "Detect",
            "room": d.get("where_label") or None, "placement": placement, "online": bool(d.get("online")),
            # On a wall it senses motion only.
            "open": None if placement == "wall" else {"OPEN": True, "CLOSED": False}.get(d.get("open_close_state")),
            "last_motion": d.get("last_motion_utc"), "tampered": d.get("tamper_state") == "TAMPERED",
            "battery": _lower(d.get("battery_health"))}


def guard(status: dict) -> Optional[dict]:
    device = status.get("device") or {}
    node = device.get("node_id")
    if not node:
        return None
    phase, power, heard = _phase(status), status.get("power") or {}, status.get("subscription") or {}
    mains = bool(power.get("ac_present"))
    problems = [{"code": p.get("code"), "label": plain(p.get("label")) or None} for p in status.get("blocking_issues") or []]
    return {
        "id": node, "name": plain(device.get("guard_label")) or "Guard", "online": bool(status.get("online")),
        "stale": False,
        "last_report": max(filter(None, (heard.get("last_notify_utc"), heard.get("last_keepalive_utc"))), default=None),
        "mode": MODES.get(status.get("arm_mode")), "phase": phase,
        "countdown_ends": _epoch_ms(status.get(COUNTDOWNS[phase])) if phase in COUNTDOWNS else None,
        "pin_to_arm": bool((status.get("guard_options") or {}).get("arming_requires_auth")),
        "tampered": status.get("tamper_state") == "TAMPERED",
        "power": {"mains": mains, "battery_pct": power.get("battery_pct"), "battery": _lower(power.get("battery_health"))},
        "problems": problems if mains else [*problems, {"code": None, "label": "Mains power disconnected"}],
        # The Guard can be listed among its own Detects.
        "detects": [_detect(d) for d in status.get("detects") or [] if d.get("node_id") not in (None, node)],
    }


class Home:
    def __init__(self, api: GuardApi, rooms: Rooms, *, clock: Callable[[], float] = time.time):
        self._api, self._rooms, self._clock = api, rooms, clock

    def get(self) -> dict:
        """`guard` is null while the Guard's service does not answer, or has not heard from it yet."""
        try:
            seen = guard(self._api.status())
        except GuardApiError:
            seen = None
        if seen:
            self._add_rooms(seen)
        return {"server_time": int(self._clock() * 1000), "guard": seen}

    def _add_rooms(self, seen: dict) -> None:
        listed = self._rooms.list()
        names = {a["id"]: a["name"] for a in listed["areas"]}
        rooms = {d["id"]: names.get(d["area"]) for d in listed["devices"]}
        seen["room"] = rooms.get(seen["id"])
        for detect in seen["detects"]:
            # Upstream gives a Detect that Home Assistant does not have yet a room of its own choice.
            detect["room"] = rooms.get(detect["id"], None if listed["known"] else detect["room"])
