"""What has happened to the alarm lately, from the history the app keeps."""
from __future__ import annotations

import asyncio
from typing import Any

from .api import SacClient
from .companion import epoch_ms
from .mapping import plain

# Motion and doors are left out: they would bury the rest.
CATEGORIES = ("security", "alarms")
MOST = 200
DEFAULT = 50
_UPSTREAM_MOST = 500
_KINDS = {"DISARMED": "disarmed", "ARMED_HOME": "armed_home", "ARMED_AWAY": "armed_away",
          "PREALARM": "entry_delay", "ALARM": "alarm", "PANIC": "panic", "TAMPER": "tampered",
          "GLASS_BREAK": "glass_break", "DEVICE_MOVED": "moved"}
_MODES = ("disarmed", "armed_home", "armed_away")
_NOBODY = ("", "Nest Guard", "Unknown user")
# Upstream keeps how it was done only as the end of a sentence.
_HOW = {"Guard keypad": "keypad", "Passcode": "keypad", "Nest Tag": "tag", "App": "app"}
_ARMING_MS = 10 * 60_000  # longer than the longest arming countdown, 5 minutes
_SAME_ALARM_MS = 5_000


def _entry(row: dict[str, Any]) -> dict[str, Any] | None:
    kind, at = _KINDS.get(row.get("kind")), epoch_ms(row.get("ts_ms"))
    if kind is None or at is None:
        return None
    detail, actor = str(row.get("subtitle") or ""), str(row.get("actor") or "")
    by_someone = kind in _MODES
    return {
        "id": str(row.get("id")),
        "at": at,
        "kind": kind,
        "who": actor if by_someone and actor not in _NOBODY else None,
        "how": _HOW.get(detail.rpartition(" via ")[2]) if by_someone else None,
        "cause": (plain(detail) or None) if kind in ("entry_delay", "alarm") else None,
        "device": (plain(row.get("device_name")) or None) if kind in ("tampered", "glass_break", "moved") else None,
    }


def entries(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Newest first. What the Guard reports in two steps becomes one entry."""
    out: list[dict[str, Any]] = []
    mode: dict[str, Any] | None = None  # the last change of mode
    panic_at = [e["at"] for e in map(_entry, rows) if e and e["kind"] == "panic"]
    for entry in sorted(filter(None, map(_entry, rows)), key=lambda e: (e["at"], int(e["id"]))):
        if entry["kind"] in _MODES:
            # Arming, and armed once the countdown has ended. The first one says when it was done.
            if mode and mode["kind"] == entry["kind"] and entry["at"] - mode["at"] <= _ARMING_MS:
                mode.update({k: entry[k] for k in ("who", "how") if mode[k] is None})
                continue
            mode = entry
        elif entry["kind"] == "alarm" and any(abs(entry["at"] - at) <= _SAME_ALARM_MS for at in panic_at):
            continue
        out.append(entry)
    return out[::-1][:limit]


async def async_activity(client: SacClient, limit: int) -> list[dict[str, Any]]:
    # Twice as many, because two rows can become one entry.
    found = await asyncio.gather(*(client.get_history(c, min(2 * limit + 1, _UPSTREAM_MOST)) for c in CATEGORIES))
    return entries([row for rows in found for row in rows], limit)
