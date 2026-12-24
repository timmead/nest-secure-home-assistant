"""Send arm, disarm and panic commands with actor method 5, with fallbacks.

Our pinned upstream sends SecurityArmTrait (0x235a0303) and panic (0x235a0307)
commands with arguments {1: state, 2: actor {1: method 4, 2: user ResourceId}}.
Upstream v1.1.2 (commit 704557c) changed the actor method to 5 ("remote app"). A Guard on firmware
1.0.1 answered every one with Common BadRequest. Its own logs showed why:
`ASSERT: validArmState && validActor` in securityarmtraitdatasource, and the
system error in the answer decodes (Guard numbering: -4999 + n) to
WEAVE_ERROR_INVALID_ARGUMENT (47) with the actor, and MESSAGE_INCOMPLETE (13)
without one. The arm mode is fine; the actor is not. The keypad records
method 2 (no passcode) or 3 (passcode) with the same user ResourceId we send,
so the method is the suspect, which matches upstream's fix.

The first form is upstream's current one (method 5). On a BadRequest answer
this tries the next actor form in FORMS; a form the
Guard accepts is remembered for later commands. A rejected command applies
nothing, so retrying is safe. A form that gets no answer, or any other
refusal, ends the sequence, so it stays inside the integration's 20-second
command timeout (a rejection comes back within a few hundred milliseconds).
"""
from __future__ import annotations

import re
import threading
from typing import Any, Callable, Optional

PROFILES = ("0x235a0303", "0x235a0307")  # arm and disarm; panic
BAD_REQUEST = ("0x00000000", "0x0010")
# (name, actor method, include the originator ResourceId). Remote methods first;
# the keypad methods last, as they would record the command as made at the keypad.
FORMS: tuple[tuple[str, int, bool], ...] = (
    ("method-5", 5, True),  # upstream v1.1.2
    ("method-4", 4, True),  # upstream before v1.1.2
    ("method-6", 6, True),
    ("method-7", 7, True),
    ("method-5-no-originator", 5, False),
    ("method-1", 1, True),
    ("method-3", 3, True),
    ("method-2-no-originator", 2, False),
)
_ARGS = re.compile(r"^152401([0-9a-f]{2})350224010430020a([0-9a-f]{20})1818$")


def _parse(args_hex: str) -> Optional[tuple[str, str]]:
    m = _ARGS.match(args_hex.lower())
    return (m.group(1), m.group(2)) if m else None


def build_args(mode_hex: str, resource_hex: str, method: int, originator: bool) -> str:
    actor = f"2401{method:02x}" + (f"30020a{resource_hex}" if originator else "")
    return f"152401{mode_hex}3502{actor}1818"


class ArmCommandCompat:
    def __init__(self, dispatch: Callable[..., dict], write: Callable[[str], None]):
        self._dispatch = dispatch
        self._write = write
        self._lock = threading.Lock()
        self._preferred = 0  # index into FORMS of the last form the Guard accepted

    def __call__(self, *args: Any, **kwargs: Any) -> dict:
        parsed = _parse(str(kwargs.get("args_tlv_hex") or ""))
        if kwargs.get("profile_id") not in PROFILES or parsed is None:
            return self._dispatch(*args, **kwargs)
        mode_hex, resource_hex = parsed
        with self._lock:
            start = self._preferred
        order = [start] + [i for i in range(len(FORMS)) if i != start]
        res: dict = {}
        for i in order:
            name, method, originator = FORMS[i]
            attempt = dict(kwargs, args_tlv_hex=build_args(mode_hex, resource_hex, method, originator))
            res = self._dispatch(*args, **attempt)
            if isinstance(res, dict) and res.get("ok"):
                with self._lock:
                    self._preferred = i
                if i != 0:
                    self._write(f"[sac-api] command accepted with actor form {name}")
                return res
            answer = (res.get("status_profile"), res.get("status_code")) if isinstance(res, dict) else None
            if answer != BAD_REQUEST:
                return res  # refused for another reason, or no answer: do not try more forms
            self._write(f"[sac-api] command actor form {name} was rejected; trying the next form")
        return res


def wrap(dispatch: Callable[..., dict], write: Callable[[str], None]) -> Callable[..., dict]:
    compat = ArmCommandCompat(dispatch, write)

    def call(*args: Any, **kwargs: Any) -> dict:
        return compat(*args, **kwargs)

    call.__wrapped__ = dispatch  # type: ignore[attr-defined]
    call.compat = compat  # type: ignore[attr-defined]
    return call
