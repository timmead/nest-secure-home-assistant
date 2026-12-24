"""Retry arm and disarm commands in older forms when the Guard calls them malformed.

Upstream sends SecurityArmTrait (0x235a0303) commands as schema version 5, from
Guards on firmware 1.4. A Guard on firmware 1.0.1 answered every one with
Common BadRequest (0x0010), and reports the trait without a schema version (so
version 1). On a BadRequest answer this tries the next form in FORMS; a form
the Guard accepts is remembered for later commands. A rejected command applies
nothing, so retrying is safe. A form that gets no answer (a timeout) is not
followed by another, so the whole sequence stays inside the integration's
20-second command timeout.
"""
from __future__ import annotations

import re
import threading
from typing import Any, Callable

ARM_PROFILE = "0x235a0303"
BAD_REQUEST = ("0x00000000", "0x0010")
# (name, schema version or None to keep the caller's, keep the actor in the arguments)
FORMS: tuple[tuple[str, int | None, bool], ...] = (
    ("v5", None, True),
    ("v1", 1, True),
    ("v1-mode-only", 1, False),
)
_ARGS = re.compile(r"^152401([0-9a-f]{2})")


def _mode_only(args_hex: str) -> str | None:
    m = _ARGS.match(args_hex.lower())
    return f"152401{m.group(1)}18" if m else None


class ArmCommandCompat:
    def __init__(self, dispatch: Callable[..., dict], write: Callable[[str], None]):
        self._dispatch = dispatch
        self._write = write
        self._lock = threading.Lock()
        self._preferred = 0  # index into FORMS of the last form the Guard accepted

    def __call__(self, *args: Any, **kwargs: Any) -> dict:
        if kwargs.get("profile_id") != ARM_PROFILE:
            return self._dispatch(*args, **kwargs)
        with self._lock:
            start = self._preferred
        order = [start] + [i for i in range(len(FORMS)) if i != start]
        res: dict = {}
        for i in order:
            name, version, keep_actor = FORMS[i]
            attempt = dict(kwargs)
            if version is not None:
                attempt["schema_version"] = version
            if not keep_actor:
                short = _mode_only(str(kwargs.get("args_tlv_hex") or ""))
                if short is None:
                    continue
                attempt["args_tlv_hex"] = short
            res = self._dispatch(*args, **attempt)
            if isinstance(res, dict) and res.get("ok"):
                with self._lock:
                    self._preferred = i
                if i != 0:
                    self._write(f"[sac-api] arm command accepted in form {name}")
                return res
            answer = (res.get("status_profile"), res.get("status_code")) if isinstance(res, dict) else None
            if answer != BAD_REQUEST:
                return res  # refused for another reason, or no answer: do not try more forms
            self._write(f"[sac-api] arm command form {name} was called malformed; trying the next form")
        return res


def wrap(dispatch: Callable[..., dict], write: Callable[[str], None]) -> Callable[..., dict]:
    compat = ArmCommandCompat(dispatch, write)

    def call(*args: Any, **kwargs: Any) -> dict:
        return compat(*args, **kwargs)

    call.__wrapped__ = dispatch  # type: ignore[attr-defined]
    call.compat = compat  # type: ignore[attr-defined]
    return call
