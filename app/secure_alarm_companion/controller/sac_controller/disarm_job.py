"""The pending disarm after a lock unlock: saved to disk and retried until it ends.

Whether a disarm may still be sent is decided in the Guard API (arm_decision); this
keeps the job, retries, and records the result and the message for the user.
The lock is held for state and file writes, never during a Guard API call.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .arm_decision import BLIND_RETRY_S, HOME_MODE, Request
from .arm_history import ArmHistory
from .settings_push import _write_atomic

log = logging.getLogger("sac.disarm_job")

EXPIRE_S = 900  # after an unlock, nothing more is sent
FORGET_S = 24 * 3600  # at the start, an older job is dropped: a restored backup
STEP_S = 1.0  # between attempts at first, and between looks at the Guard later
SLOW_RETRY_S = 5.0
WARN_AFTER_S = 20  # after an unlock, when the user hears that it is not disarmed yet
WARN_WORKED_S = 10  # but not before this process has had the job this long
SAME_UNLOCK_S = 2
KEEP_HANDLED = 50
ERROR_WAIT_S = 1.0

FINISHED = ("disarmed", "armed_again", "order_unknown")
UNCHANGED = ("waiting", "rejected")  # nothing was left unanswered
ARMED_MODES = (2, 3)


@dataclass(frozen=True)
class Unlock:
    device_id: str
    lock_name: str
    at: float
    slot: int | None
    inside: bool = False  # by the knob, not a code


def _is_number(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:  # an integer too large for a float
        return False


def _is_text(value: Any) -> bool:
    return type(value) is str


def _is_whole_or_none(value: Any) -> bool:
    return value is None or type(value) is int


def _is_bool(value: Any) -> bool:
    return type(value) is bool


def _is_one_of(*values: str) -> Callable[[Any], bool]:
    return lambda value: _is_text(value) and value in values


_JOB = {"id": _is_text, "device_id": _is_text, "lock_name": _is_text, "at": _is_number,
        "slot": _is_whole_or_none, "baseline": _is_whole_or_none,
        "last_unanswered_at": lambda v: v is None or _is_number(v),
        "warned": _is_bool,  # still_trying was raised
        "inside": _is_bool}
_LAST = {"lock_name": _is_text, "slot": _is_whole_or_none, "at": _is_number,
         "outcome": _is_one_of(*FINISHED, "expired"), "elapsed_s": _is_number,
         "inside": _is_bool}
_MESSAGE = {"id": _is_text, "kind": _is_one_of("still_trying", "dropped", *FINISHED, "expired"),
            "lock_name": _is_text}


def _is_record(value: Any, fields: dict) -> bool:
    return value is None or (isinstance(value, dict) and value.keys() == fields.keys()
                             and all(check(value[k]) for k, check in fields.items()))


def _is_saved(data: Any) -> bool:
    return (isinstance(data, dict) and data.keys() == {"job", "last", "handled", "message"}
            and _is_record(data["job"], _JOB) and _is_record(data["last"], _LAST)
            and _is_record(data["message"], _MESSAGE) and isinstance(data["handled"], list)
            and all(isinstance(e, list) and len(e) == 3 and _is_text(e[0]) and _is_number(e[1])
                    and _is_bool(e[2]) for e in data["handled"]))


def _upgrade(data: Any) -> None:
    """Files from 0.13.0 and older say nothing of the knob: those were code unlocks.

    Anything else that is wrong is left for _is_saved to refuse.
    """
    if not isinstance(data, dict):
        return
    for name in ("job", "last"):
        if isinstance(data.get(name), dict):
            data[name].setdefault("inside", False)
    if isinstance(data.get("handled"), list):
        data["handled"] = [[*e, False] if isinstance(e, list) and len(e) == 2 else e
                           for e in data["handled"]]


def _load(path: Path) -> dict:
    empty = {"job": None, "last": None, "handled": [], "message": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        _upgrade(data)
        if not _is_saved(data):
            raise ValueError("unexpected shape")
    except FileNotFoundError:
        return empty
    except (OSError, ValueError, RecursionError) as err:
        log.warning("cannot read the disarm job: %s", type(err).__name__)
        return empty
    return data


def _classify(answer: Any, ended: float) -> tuple[str, Optional[float]]:
    """(outcome, when an attempt went unanswered).

    Anything unclear counts as unanswered, as late as it can have been.
    """
    if not isinstance(answer, dict):
        return "no_answer", ended
    outcome = answer.get("outcome")
    if _is_text(outcome) and outcome in (*FINISHED, *UNCHANGED):
        return outcome, None
    at = answer.get("attempt_at")
    if outcome == "no_answer" and _is_number(at):
        return "no_answer", at
    return "no_answer", ended


def _switched_off(answer: Any) -> bool:
    """Whether this attempt switched off an armed Guard, rather than finding it off."""
    if not isinstance(answer, dict) or not _is_number(answer.get("attempt_at")):
        return False
    state = answer.get("state")
    return isinstance(state, dict) and state.get("mode") in ARMED_MODES


class DisarmJobs:
    """Thread-safe, but only one thread may call step()."""

    def __init__(self, path: Path, history: ArmHistory, api: Any, *,
                 clock: Callable[[], float] = time.time):
        self._path = Path(path)
        self._history = history
        self._api = api
        self._clock = clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        saved = _load(self._path)
        self._job: Optional[dict] = saved["job"]
        self._last: Optional[dict] = saved["last"]
        self._handled: list = saved["handled"][-KEEP_HANDLED:]
        self._message: Optional[dict] = saved["message"]
        self._activity: Optional[dict] = None  # not saved: written late, its time would be wrong
        self._unsaved = False
        self._drops = 0  # tells a dropped job from a replaced one
        now = clock()
        if self._job is not None and now - self._job["at"] > FORGET_S:
            self._forget()
        if self._job is not None:  # the process may have died during an attempt
            unanswered = self._job["last_unanswered_at"]
            self._job["last_unanswered_at"] = now if unanswered is None else max(unanswered, now)
        self._take_on(now)

    # --- called from other threads -------------------------------------------

    def submit(self, unlock: Unlock) -> bool:
        """False if this unlock was already handled, or is by the knob and does not count."""
        with self._lock:
            # A code entered just after a turn of the knob counts. A turn of the knob just
            # after a code counts only once the code's job has ended.
            if any(device == unlock.device_id and inside == unlock.inside
                   and abs(at - unlock.at) <= SAME_UNLOCK_S
                   for device, at, inside in self._handled):
                return False
            self._handled.append([unlock.device_id, unlock.at, unlock.inside])
            del self._handled[:-KEEP_HANDLED]
            # Judged once, now: an alarm that starts later is the door being opened.
            reason = self._why_not(unlock) if unlock.inside else None
            if reason is None:
                self._replace(unlock)
            else:
                log.info("%s was unlocked from inside: not disarming: %s",
                         unlock.lock_name, reason)
            self._save()
        self._wake.set()
        return reason is None

    def drop(self, device_id: str, inside: bool = False) -> None:
        """The lock's setting for this kind of unlock was turned off."""
        with self._lock:
            job = self._job
            if job is None or job["device_id"] != device_id or job["inside"] != inside:
                return
            self._job = None
            log.info("%s: the setting was turned off: its disarm is dropped", job["lock_name"])
            self._drops += 1
            # "Still trying" must not stay up, and may be on its way out right now.
            if job["warned"]:
                self._tell("dropped", job["lock_name"])
            self._save()
        self._wake.set()

    def snapshot(self) -> dict:
        with self._lock:
            # Here as well as in step(), so that a blocked attempt cannot delay it.
            self._warn_if_due(self._clock())
            result = {name: None if value is None else dict(value) for name, value in
                      (("job", self._job), ("last", self._last), ("message", self._message))}
        return result

    def message_sent(self, message_id: str) -> None:
        with self._lock:
            if self._message is None or self._message["id"] != message_id:
                return
            self._message = None
            self._save()
            failed = self._unsaved
        if failed:
            self._wake.set()

    def take_activity(self) -> Optional[dict]:
        """The lock behind a disarm that the app has just made; only once."""
        with self._lock:
            activity, self._activity = self._activity, None
        return activity

    # --- the worker -----------------------------------------------------------

    def run_forever(self) -> None:
        while True:
            # Cleared before step(), so a submit() during it is not lost.
            self._wake.clear()
            try:
                delay = self.step()
            except Exception as err:
                log.error("the disarm worker failed: %s", type(err).__name__)
                delay = ERROR_WAIT_S
            self._wake.wait(delay)

    def step(self) -> Optional[float]:
        """At most one attempt; the seconds until the next step, None when idle."""
        with self._lock:
            if self._unsaved:
                self._save()
            job = self._job
            if job is None:
                return self._idle()
            now = self._clock()
            if now >= job["at"] + EXPIRE_S:
                self._finish("expired", now)
                return self._idle()
            self._warn_if_due(now)
            job_id, unlock_at = job["id"], job["at"]
            started, ended, next_at = self._started, self._ended, self._next_at
        # An earlier clock than at the last attempt means it was set back: do not wait.
        if next_at is not None and ended <= now < next_at:
            if now - unlock_at < BLIND_RETRY_S:
                return next_at - now
            heard = self._heard_at()
            # Only a message since the last attempt began is news.
            if heard is None or heard <= started:
                return min(STEP_S, next_at - now)
        return self._attempt(job_id)

    def _attempt(self, job_id: str) -> Optional[float]:
        with self._lock:
            # Looking at the Guard takes time: the job may be gone by now.
            if self._job is None or self._job["id"] != job_id:
                return 0
            job, drops = dict(self._job), self._drops
        baseline = job["baseline"]
        heard_at = None if baseline is None else self._history.heard_at(baseline)
        request = Request(unlock_at=job["at"], baseline_counter=baseline,
                          baseline_heard_at=heard_at,
                          last_unanswered_at=job["last_unanswered_at"], inside=job["inside"])
        started = self._clock()
        if started >= job["at"] + EXPIRE_S:
            return 0  # the next step ends it
        answer, error = None, None
        try:
            answer = self._api.lock_disarm(request)
        except Exception as err:
            error = type(err).__name__
        ended = self._clock()
        outcome, unanswered_at = _classify(answer, ended)
        with self._lock:
            # The unlock this was sent for, even if the job was replaced or dropped meanwhile.
            if outcome == "disarmed" and _switched_off(answer):
                self._activity = {"lock_name": job["lock_name"], "slot": job["slot"],
                                  "inside": job["inside"]}
            current = self._job
            changed = False
            # About what was sent, so it counts for whichever job is pending now.
            if unanswered_at is not None and current is not None:
                old = current["last_unanswered_at"]
                current["last_unanswered_at"] = (unanswered_at if old is None
                                                 else max(old, unanswered_at))
                changed = current["last_unanswered_at"] != old
            if current is None or drops != self._drops or current["id"] != job_id:
                # Only a disarm sent after a newer unlock also answers that one.
                if (current is not None and drops == self._drops
                        and outcome == "disarmed" and started >= current["at"]):
                    self._finish(outcome, ended)
                elif changed:
                    self._save()
                return 0 if self._job is not None else self._idle()
            if outcome != self._logged:
                self._logged = outcome
                if outcome not in FINISHED:
                    log.info("%s: not disarmed yet: %s%s", current["lock_name"], outcome,
                             f" ({error})" if error else "")
            if outcome in FINISHED:
                self._finish(outcome, ended)
                return self._idle()
            self._started, self._ended = started, ended
            self._next_at = ended + (STEP_S if ended - current["at"] < BLIND_RETRY_S
                                     else SLOW_RETRY_S)
            if changed:
                self._save()
        return STEP_S

    def _heard_at(self) -> Optional[float]:
        try:
            return self._api.arm_state().heard_at
        except Exception:  # not an attempt; the next step looks again
            return None

    # --- with the lock held ---------------------------------------------------

    def _why_not(self, unlock: Unlock) -> Optional[str]:
        """Why an inside unlock may not become a job; None if it may."""
        if self._job is not None and not self._job["inside"]:
            return "a code unlock is under way"
        seen = self._history.guard_at(unlock.at)
        if seen is None:
            return "the app did not know the Guard's state"
        mode, alarm = seen
        if mode != HOME_MODE:
            return "the Guard was not armed Home"
        if alarm:
            return "an alarm was running"
        # Such a job could only end in doubt. It happens after the clock was set back.
        if self._history.baseline(unlock.at) is None:
            return "the app did not know the Guard's arming history"
        return None

    def _replace(self, unlock: Unlock) -> None:
        """Make this unlock the job, unless the pending one stands for it."""
        now = self._clock()
        old = self._job
        # A code takes over from the knob even if it is the older one: the knob may
        # never take the place of a code. A job dated in the future means the clock
        # was set back since.
        if not (old is None or (old["inside"] and not unlock.inside)
                or unlock.at > old["at"] or old["at"] > now):
            return
        self._job = {
            "id": uuid.uuid4().hex, "device_id": unlock.device_id,
            "lock_name": unlock.lock_name, "at": unlock.at, "slot": unlock.slot,
            "baseline": self._history.baseline(unlock.at),
            "last_unanswered_at": old["last_unanswered_at"] if old else None,
            "warned": old["warned"] if old else False, "inside": unlock.inside}
        self._take_on(now)
        how = "from inside" if unlock.inside else f"(slot {unlock.slot})"
        log.info("%s was unlocked %s: disarming the Guard", unlock.lock_name, how)

    def _forget(self) -> None:
        """Drop an old job without a message, one still waiting to be sent included."""
        log.info("%s: a disarm from over 24 h ago is dropped", self._job["lock_name"])
        self._job = None
        if self._message is not None and self._message["kind"] == "still_trying":
            self._message = None
        self._save()

    def _take_on(self, now: float) -> None:
        """Start the timing of a new or loaded job."""
        self._taken_on = now
        self._started = self._ended = self._next_at = None  # an attempt is due
        self._logged: Optional[str] = None

    def _idle(self) -> Optional[float]:
        return STEP_S if self._unsaved else None

    def _warn_if_due(self, now: float) -> None:
        job = self._job
        if (job is None or job["warned"] or now >= job["at"] + EXPIRE_S
                or now < max(job["at"] + WARN_AFTER_S, self._taken_on + WARN_WORKED_S)):
            return
        job["warned"] = True
        self._tell("still_trying", job["lock_name"])
        self._save()

    def _tell(self, kind: str, lock_name: str) -> None:
        self._message = {"id": uuid.uuid4().hex, "kind": kind, "lock_name": lock_name}

    def _finish(self, outcome: str, now: float) -> None:
        job = self._job
        self._last = {"lock_name": job["lock_name"], "slot": job["slot"], "at": job["at"],
                      "outcome": outcome, "elapsed_s": max(0.0, now - job["at"]),
                      "inside": job["inside"]}
        # Good or harmless news is only worth telling after "still trying".
        if job["warned"] or outcome in ("order_unknown", "expired"):
            self._tell(outcome, job["lock_name"])
        self._job = None
        log.info("%s: the disarm ended: %s", job["lock_name"], outcome)
        self._save()

    def _save(self) -> None:
        data = {"job": self._job, "last": self._last, "handled": self._handled,
                "message": self._message}
        try:
            _write_atomic(self._path, json.dumps(data))
        except OSError as err:
            if not self._unsaved:  # it is tried again every second: say so once
                log.warning("cannot save the disarm job: %s", type(err).__name__)
            self._unsaved = True
        else:
            if self._unsaved:
                log.info("the disarm job is saved again")
            self._unsaved = False
