"""Log what the Guard says about commands and its security state, for real-hardware debugging.

Wraps two upstream functions in the Guard API process:
- dispatch_guard_command: logs the Guard's full answer to each command. The
  arguments (which carry the acting user's id) are not logged.
- guard_alarm.read_status: logs the raw fields of the security traits
  (0x235a0301 alarm, 0x235a0303 arm, 0x235a0305 installation, 0x235a0307 panic)
  each time they change. They hold states and node ids, never PINs or keys.
  Also the power traits' raw fields (power_state.py), except when only the
  voltage moved.
"""
from __future__ import annotations

import json
import sys
import threading
from typing import Any, Callable

SECURITY_TRAITS = ("0x235a0301", "0x235a0303", "0x235a0305", "0x235a0307")
RESULT_KEYS = ("ok", "detail", "status_profile", "status_code", "resp_profile", "resp_msg_type", "resp_hex")


def _stderr(line: str) -> None:
    sys.stderr.write(line + "\n")
    sys.stderr.flush()


def wrap_dispatch(dispatch: Callable[..., dict], write: Callable[[str], None] = _stderr) -> Callable[..., dict]:
    def logged(*args: Any, **kwargs: Any) -> dict:
        res = dispatch(*args, **kwargs)
        shown = {k: res.get(k) for k in RESULT_KEYS if isinstance(res, dict) and k in res}
        write(f"[sac-api] guard command profile={kwargs.get('profile_id')} "
              f"type={kwargs.get('command_type')} ver={kwargs.get('schema_version')} "
              f"args_len={len(str(kwargs.get('args_tlv_hex') or '')) // 2} "
              f"result={json.dumps(shown, sort_keys=True)}")
        return res

    logged.__wrapped__ = dispatch  # type: ignore[attr-defined]
    return logged


class SecurityWatch:
    """Logs the security traits' raw fields whenever they differ from the last read."""

    def __init__(self, write: Callable[[str], None] = _stderr):
        self._write = write
        self._lock = threading.Lock()
        self._last: dict[str, Any] = {}

    def _observe_power(self, status: Any) -> None:
        power = status.get("sac_power") if isinstance(status, dict) else None
        if not isinstance(power, dict):
            return
        with self._lock:
            for pid, fields in power.items():
                # The voltage drifts all the time; only whether there is one matters.
                key = {**fields, "2": fields.get("2") is not None}
                if self._last.get(pid) != key:
                    self._last[pid] = key
                    self._write(f"[sac-api] guard power {pid} {json.dumps(fields, sort_keys=True, default=str)}")

    def observe(self, status: Any) -> None:
        self._observe_power(status)
        sec = status.get("security") if isinstance(status, dict) else None
        if not isinstance(sec, dict):
            return
        with self._lock:
            for pid in SECURITY_TRAITS:
                entry = sec.get(pid)
                if not isinstance(entry, dict):
                    continue
                cur = {"schema_version": entry.get("schema_version"), "fields": entry.get("fields")}
                if self._last.get(pid) != cur:
                    self._last[pid] = cur
                    self._write(f"[sac-api] guard security {pid} {json.dumps(cur, sort_keys=True, default=str)}")

    def wrap(self, read_status: Callable[..., dict]) -> Callable[..., dict]:
        def watched(*args: Any, **kwargs: Any) -> dict:
            status = read_status(*args, **kwargs)
            try:
                self.observe(status)
            except Exception:  # diagnostics must never break a status read
                pass
            return status

        watched.__wrapped__ = read_status  # type: ignore[attr-defined]
        return watched


def install(api: Any, write: Callable[[str], None] = _stderr) -> None:
    """Wrap the loaded upstream API module once (idempotent)."""
    if not hasattr(api.dispatch_guard_command, "__wrapped__"):
        api.dispatch_guard_command = wrap_dispatch(api.dispatch_guard_command, write)
    ga = api.guard_alarm
    if not hasattr(ga.read_status, "__wrapped__"):
        ga.read_status = SecurityWatch(write).wrap(ga.read_status)
