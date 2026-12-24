"""Resend an arm/disarm once after the Guard reconnects, unless it already acted.

On a real Guard an arm command timed out while the Guard's link was stalled,
and the Guard carried it out about 30 s later. A blind resend could re-arm
after someone disarmed at the keypad, so a resend is gated on the arm trait's
session counter (0x235a0303 field_2), which changes on every arm-state change:

- only profile 0x235a0303, only after a timeout-like failure;
- at most once, only after a new confirmed subscription within wait_s, and
  SETTLE_S after it (a late delivery of the original lands around then);
- only if the counter is the same as before the first send;
- never if another arm/disarm/panic request reached the API meanwhile (it may
  have been answered ALREADY_APPLIED without reaching the Guard; resending the
  original would then undo it). api_launcher counts those requests.

If the counter moved and the arm mode (field_1) is the one requested, the
command is reported as done ("confirmed_by_state"). The arguments (which carry
the acting user's id) are never logged.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

ARM_PROFILE = "0x235a0303"
RETRYABLE = ("timeout", "guard_not_connected", "gateway_command_timeout")
STATE_FILE_NAME = "guard-wdm-state.json"
SETTLE_S = 3.0

Arm = Tuple[int, int]


def _stderr(line: str) -> None:
    sys.stderr.write(line + "\n")
    sys.stderr.flush()


class CommandRequests:
    """Process-wide count of command requests (arm, disarm, panic) the API received."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._n = 0

    def bump(self) -> None:
        with self._lock:
            self._n += 1

    def value(self) -> int:
        with self._lock:
            return self._n


command_requests = CommandRequests()


def requested_mode(args_tlv_hex: str) -> Optional[int]:
    """The arm mode in the leading `15 24 01 <mode>` (structure, context tag 1, uint8)."""
    head = str(args_tlv_hex or "")[:8].lower()
    if len(head) != 8 or not head.startswith("152401"):
        return None
    try:
        return int(head[6:8], 16)
    except ValueError:
        return None


def _read_sub(state_file: Path) -> Optional[Tuple[Any, bool]]:
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        return data.get("subscribed_at_utc"), bool(data.get("counter_sub_confirmed"))
    except Exception:
        return None


def _is_retryable(res: Any) -> bool:
    return isinstance(res, dict) and not res.get("ok") and res.get("detail") in RETRYABLE


def wrap(dispatch: Callable[..., dict], *, read_arm: Callable[[Path], Optional[Arm]],
         wait_s: float = 20.0, poll_s: float = 0.25, settle_s: float = SETTLE_S,
         clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
         write: Callable[[str], None] = _stderr,
         requests: Optional[CommandRequests] = None) -> Callable[..., dict]:
    def safe_arm(state_file: Path) -> Optional[Arm]:
        try:
            return read_arm(state_file)
        except Exception:
            return None

    def log(line: str) -> None:
        try:
            write(line)
        except Exception:  # a log failure must never change the outcome
            pass

    def retried(*args: Any, **kwargs: Any) -> dict:
        profile = kwargs.get("profile_id")
        if profile != ARM_PROFILE:
            return dispatch(*args, **kwargs)
        entry_requests = requests.value() if requests is not None else None
        command_file = args[0] if args else kwargs.get("command_file")
        state_file = Path(command_file).parent / STATE_FILE_NAME
        before_sub = _read_sub(state_file)
        before_arm = safe_arm(state_file)

        first = dispatch(*args, **kwargs)
        if not _is_retryable(first) or before_arm is None:
            return first  # counter unknown: never resend or confirm
        mode = requested_mode(kwargs.get("args_tlv_hex", ""))

        def other_request() -> bool:
            return requests is not None and requests.value() != entry_requests

        def counter_moved(arm: Optional[Arm]) -> bool:
            return arm is not None and arm[1] != before_arm[1]

        def settle(arm: Arm, res: dict) -> dict:
            if mode is not None and arm[0] == mode and not other_request():
                log(f"[sac-api] guard command confirmed by state profile={profile}")
                return {**res, "ok": True, "detail": "confirmed_by_state"}
            return res

        def is_new(sub: Optional[Tuple[Any, bool]]) -> bool:
            if sub is None or not sub[1]:
                return False
            return before_sub is None or not before_sub[1] or sub[0] != before_sub[0]

        # The window starts after the first send's own timeout (worst case 9 + 20 + 3 + 9 s).
        deadline = clock() + wait_s
        settle_until: Optional[float] = None
        while True:
            if other_request():
                return first
            arm = safe_arm(state_file)
            if counter_moved(arm):
                return settle(arm, first)
            now = clock()
            if settle_until is None:
                if is_new(_read_sub(state_file)):
                    settle_until = now + settle_s
                    deadline = max(deadline, settle_until)
            elif now >= settle_until and arm is not None:
                log(f"[sac-api] guard command retry after reconnect profile={profile}")
                second = dispatch(*args, **kwargs)
                if second.get("ok") if isinstance(second, dict) else True:
                    return second
                after = safe_arm(state_file)
                return settle(after, second) if counter_moved(after) else second
            if now >= deadline:
                return first
            sleep(poll_s)

    retried.__wrapped__ = dispatch  # type: ignore[attr-defined]
    retried.__sac_retry__ = True  # type: ignore[attr-defined]
    return retried


def arm_reader(api: Any) -> Callable[[Path], Optional[Arm]]:
    """(mode, counter) from the arm trait via upstream's read_status, or None."""
    def read_arm(state_file: Path) -> Optional[Arm]:
        try:
            status = api.guard_alarm.read_status(state_file, include_raw=True, allow_stale=True)
            fields = status["security"][ARM_PROFILE]["fields"]
            return int(fields["field_1"]), int(fields["field_2"])
        except Exception:
            return None

    return read_arm


def install(api: Any, **kw: Any) -> None:
    """Wrap the loaded upstream API module's dispatch_guard_command once (idempotent)."""
    if getattr(api.dispatch_guard_command, "__sac_retry__", False):
        return
    kw.setdefault("read_arm", arm_reader(api))
    kw.setdefault("requests", command_requests)
    api.dispatch_guard_command = wrap(api.dispatch_guard_command, **kw)
