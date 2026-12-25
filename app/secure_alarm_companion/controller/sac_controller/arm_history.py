"""Which arming counter the Guard had at a past time, kept across restarts."""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Optional

from .arm_decision import ArmState
from .settings_push import _write_atomic

log = logging.getLogger("sac.arm_history")

KEEP = 20


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_entry(entry) -> bool:
    return (isinstance(entry, dict)
            and type(entry.get("counter")) is int
            and _is_number(entry.get("at"))
            and (entry.get("heard_at") is None or _is_number(entry["heard_at"])))


def _load(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list) or not all(map(_is_entry, data)):
            raise ValueError("unexpected shape")
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError) as err:
        log.warning("cannot read the arming history: %s", type(err).__name__)
        return []
    return data[-KEEP:]


class ArmHistory:
    """Thread-safe. Each entry is a counter value, stamped when it was first seen."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        self._entries = _load(path)  # oldest first

    def observe(self, state: ArmState, now: float) -> None:
        if not state.ready or state.counter is None:
            return
        with self._lock:
            last = self._entries[-1] if self._entries else None
            if last is not None and last["counter"] == state.counter:
                # Not written until the counter changes: a saved heard_at that is too
                # old errs towards leaving the alarm on.
                if state.heard_at is not None:
                    old = last.get("heard_at")
                    last["heard_at"] = state.heard_at if old is None else max(old, state.heard_at)
                return
            self._entries.append({"at": now, "counter": state.counter, "heard_at": state.heard_at})
            del self._entries[:-KEEP]
            try:
                _write_atomic(self._path, json.dumps(self._entries))
            except OSError as err:
                log.warning("cannot save the arming history: %s", type(err).__name__)

    def baseline(self, at: float) -> Optional[int]:
        """The counter of the newest entry first seen at or before `at`."""
        with self._lock:
            return next((e["counter"] for e in reversed(self._entries) if e["at"] <= at), None)

    def heard_at(self, counter: int) -> Optional[float]:
        """When the Guard was last heard with this counter."""
        with self._lock:
            return next((e.get("heard_at") for e in reversed(self._entries)
                         if e["counter"] == counter), None)
