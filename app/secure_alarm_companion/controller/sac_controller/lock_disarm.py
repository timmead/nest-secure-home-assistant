"""One attempt to disarm the Guard after a lock unlock, inside the Guard API process.

The state is read, judged and acted on while holding upstream's command lock, so no
other command can change the Guard between the decision and the send.
"""
from __future__ import annotations

import json
import math
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Iterator

from . import command_retry
from .arm_decision import DISARMED_MODE, LATE_ARM_S, Action, ArmState, Request, decide
from .paths import Layout

ARM_PROFILE = "0x235a0303"
ALARM_PROFILE = "0x235a0301"
PANIC_PROFILE = "0x235a0307"
QUIET, RUNNING = 1, (2, 3)  # field_1 of those two; 2 is the entry countdown, 3 the alarm
# Upstream's arm args start {1: mode}; this is how they start when the mode is disarmed.
DISARM_ARGS_PREFIX = "15240101"
HOME_ARGS_PREFIX = "15240102"
# The times in the state file that show when the Guard was last heard from.
HEARD_KEYS = ("last_notify_utc", "last_keepalive_utc", "subscribed_at_utc")
# How long to wait for another command; a later send could outlive the caller's patience.
LOCK_WAIT_S = 10.0
PANIC_HOLDS_S = 900  # after a panic through the app, how long an unlock from inside does not count
SERVICE_USER = "Home Assistant"
DEFAULT_USER_ID = "18b4300000000001"  # upstream's own default

REFUSED = "command_rejected"  # the Guard said no
UNCOLLECTED = "gateway_command_timeout"  # upstream gave up; the command file may still be there
# The command never left the gateway. Any other failure may have reached the Guard.
NOT_SENT = ("guard_not_connected", "command_in_flight", "send_failed", "build_failed",
            "invalid_command_json", "detect_not_connected")
# An arm given up for a later unlock. command_retry does not send it again, and upstream
# answers it as any failed command.
SUPERSEDED = "superseded_by_unlock"


def _int_or_none(value: Any) -> int | None:
    return value if type(value) is int else None


def _alarm_running(security: dict) -> bool | None:
    """Whether an alarm, entry countdown or panic is running; None if the report does not say."""
    def state_of(profile: str) -> int | None:
        return _int_or_none(((security.get(profile) or {}).get("fields") or {}).get("field_1"))

    alarm = state_of(ALARM_PROFILE)
    panic = state_of(PANIC_PROFILE) if PANIC_PROFILE in security else QUIET
    if alarm in RUNNING or panic in RUNNING:
        return True
    return False if alarm == panic == QUIET else None


def report_times(state_file: Path) -> tuple | None:
    """The raw times of the report in the state file, to know it again; None if unreadable."""
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return tuple(state.get(key) for key in HEARD_KEYS) if isinstance(state, dict) else None


def read_counter(api: Any, layout: Layout, old_report: tuple | None) -> int | None:
    """The arming counter, if the report can be believed."""
    state = read_arm_state(api, layout, old_report)
    return state.counter if state.ready else None


def read_arm_state(api: Any, layout: Layout, old_report: tuple | None) -> ArmState:
    """Mode, counter, alarm and last-heard time, all from one read of the state file.

    old_report is what report_times() gave when this server started. The gateway writes the
    file again only when the Guard subscribes, so until then it may be out of date. It is not
    compared with a start time: after the clock is set back, no report would count.
    """
    try:
        status = api.guard_alarm.read_status(layout.state_file, allow_stale=True)
    except (RuntimeError, OSError, ValueError):
        return ArmState(ready=False)
    fields = (status["security"].get(ARM_PROFILE) or {}).get("fields") or {}
    mode, counter = _int_or_none(fields.get("field_1")), _int_or_none(fields.get("field_2"))
    times = tuple(status["subscription"].get(key) for key in HEARD_KEYS)
    heard = []
    for value in times:
        parsed = api.guard_alarm._parse_utc_timestamp(value) if isinstance(value, str) else None
        if parsed is not None:
            heard.append(parsed.timestamp())
    ready = mode is not None and counter is not None and bool(heard) and times != old_report
    return ArmState(ready=ready, mode=mode, counter=counter, heard_at=max(heard, default=None),
                    alarm=_alarm_running(status["security"]))  # no part of ready: a code unlocks without


class _ArmRequest:
    def __init__(self, asked_at: float, read_counter: Callable[[], int | None] | None):
        self.asked_at = asked_at
        self.read_counter = read_counter
        self.superseded = False


class _Panic:
    def __init__(self, command_file: str, asked_at: float):
        self.command_file = command_file
        self.asked_at = asked_at
        self.sent = False  # and not refused


def _counter_before(request: _ArmRequest | None) -> int | None:
    """The arming counter just before a send; None if it cannot be read."""
    if request is None or request.read_counter is None:
        return None
    try:
        return request.read_counter()
    except Exception:  # never stops an arm
        return None


class ArmWatch:
    """The arms sent to each Guard through this process, and the requests for them.

    Also the panics, which are only remembered: nothing here gives one up or holds it back.
    Every send is judged alone, a resend by command_retry included. An arm counts unless
    the Guard refused it or it was never sent, so anything unclear errs towards leaving
    the alarm on.
    """

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._asked: dict[str, float] = {}
        self._sent: dict[str, float] = {}
        self._unanswered: dict[str, tuple[float, float]] = {}
        self._away: dict[str, tuple[float, int | None]] = {}  # sent at, counter before
        self._in_progress: dict[str, list[_ArmRequest]] = {}
        self._panics: dict[str, list[_Panic]] = {}
        self._thread = threading.local()

    @contextmanager
    def request(self, command_file: Any,
                counter: Callable[[], int | None] | None = None) -> Iterator[None]:
        """Around the whole handling of one arm request, on the thread that sends it.

        counter reads the arming counter in the Guard's report.
        """
        key = str(command_file)
        with self._lock:  # so that supersede() sees every request from before it
            request = _ArmRequest(self._clock(), counter)
            self._in_progress.setdefault(key, []).append(request)
        self._thread.request = request
        try:
            yield
        finally:
            self._thread.request = None
            with self._lock:
                self._in_progress[key].remove(request)

    @contextmanager
    def panic_request(self, command_file: Any) -> Iterator[None]:
        """Around the whole handling of a request on the panic route, on the thread that sends it."""
        panic = self._thread.panic = _Panic(str(command_file), self._clock())
        try:
            yield
        finally:
            self._thread.panic = None
            if not panic.sent:
                self._forget(panic)

    def note_panic(self) -> None:
        """This thread's request asks for a panic: it counts from when it arrived.

        All are kept, as a later one may be from after the unlock. An unlock is judged for
        about as long as a panic holds it back, so after twice that time none is needed.
        """
        panic = getattr(self._thread, "panic", None)
        if panic is None:
            return
        with self._lock:
            kept = [p for p in self._panics.get(panic.command_file, [])
                    if panic.asked_at - p.asked_at <= 2 * PANIC_HOLDS_S]
            self._panics[panic.command_file] = [*kept, panic]

    def _forget(self, panic: _Panic) -> None:
        with self._lock:
            self._panics[panic.command_file] = [
                p for p in self._panics.get(panic.command_file, []) if p is not panic]

    def panic_before(self, command_file: Any, unlock_at: float) -> bool:
        """Whether a panic asked for shortly before this unlock may be running."""
        with self._lock:
            return any(0 <= unlock_at - p.asked_at < PANIC_HOLDS_S
                       for p in self._panics.get(str(command_file), []))

    def supersede(self, command_file: Any, unlock_at: float) -> bool:
        """Do not send the arms in progress that were asked for before this unlock.

        True if there are any, and no newer one.
        """
        with self._lock:
            requests = self._in_progress.get(str(command_file), [])
            for request in requests:
                if request.asked_at <= unlock_at:
                    request.superseded = True
            return bool(requests) and all(request.superseded for request in requests)

    def wrap(self, dispatch: Callable[..., dict]) -> Callable[..., dict]:
        """Goes below command_retry, to see each send."""
        def watched(*args: Any, **kwargs: Any) -> dict:
            # Here the command lock is held: no lock disarm can come between this and the send.
            request = getattr(self._thread, "request", None)
            if request is not None and request.superseded:
                return {"ok": False, "detail": SUPERSEDED}
            away = (kwargs.get("profile_id") == ARM_PROFILE and not str(
                kwargs.get("args_tlv_hex")).startswith((DISARM_ARGS_PREFIX, HOME_ARGS_PREFIX)))
            counter = _counter_before(request) if away else None
            started = self._clock()
            try:
                res = dispatch(*args, **kwargs)
            except BaseException:
                self._record(args, kwargs, started, None, away, counter)
                raise
            self._record(args, kwargs, started, res, away, counter)
            return res

        watched.__wrapped__ = dispatch  # type: ignore[attr-defined]
        return watched

    def _record(self, args: tuple, kwargs: dict, started: float, res: Any,
                away: bool, counter: int | None) -> None:
        profile = kwargs.get("profile_id")
        if profile not in (ARM_PROFILE, PANIC_PROFILE):
            return
        accepted, detail = (res.get("ok"), res.get("detail")) if isinstance(res, dict) else (False, None)
        if profile == PANIC_PROFILE:
            panic = getattr(self._thread, "panic", None)
            if panic is not None:
                panic.sent = bool(accepted) or detail not in (REFUSED, *NOT_SENT)
                if not panic.sent:  # now, while the command lock is held
                    self._forget(panic)
            return
        if not accepted and detail in NOT_SENT:
            return
        command_file = args[0] if args else kwargs.get("command_file")
        refused = not accepted and detail == REFUSED
        if accepted or refused:  # commands get through, so an earlier arm is not stuck
            key = str(command_file)
            with self._lock:
                stuck = self._unanswered.pop(key, None)
                if stuck is not None and refused:
                    # It may have landed just before the refusal: only a later report is news.
                    self._sent[key] = max(self._clock(), self._sent[key])
        if refused or str(kwargs.get("args_tlv_hex")).startswith(DISARM_ARGS_PREFIX):
            return
        asked_at = self.note_arm(command_file, started)
        if away:
            with self._lock:
                self._away[str(command_file)] = (started, counter)
        if not accepted:
            with self._lock:
                self._unanswered[str(command_file)] = (asked_at, started)

    def note_arm(self, command_file: Any, sent_at: float | None = None) -> float:
        """An arm that counts, sent at this time (now if not given); when it was asked for."""
        sent_at = self._clock() if sent_at is None else sent_at
        request = getattr(self._thread, "request", None)
        asked_at = sent_at if request is None else request.asked_at
        key = str(command_file)
        with self._lock:
            self._asked[key] = max(asked_at, self._asked.get(key, asked_at))
            self._sent[key] = max(sent_at, self._sent.get(key, sent_at))
        return asked_at

    def last_arm(self, command_file: Any) -> tuple[float | None, float | None]:
        """(when the last arm was asked for, when one was last sent or may have landed)"""
        key = str(command_file)
        with self._lock:
            return self._asked.get(key), self._sent.get(key)

    def pending(self, command_file: Any, state: ArmState, now: float) -> bool:
        """Whether an inside disarm must wait: an arm may still undo or be undone by it.

        True while an arm request is in progress, as the command lock is not first come,
        first served. And after an arm to Away: hearing from the Guard does not prove that
        it has reported the arm, so it takes a counter that has moved.
        """
        key = str(command_file)
        with self._lock:
            if self._in_progress.get(key):
                return True
            away = self._away.get(key)
        if away is None:
            return False
        sent_at, before = away
        if now - sent_at < LATE_ARM_S:  # also while the clock is behind
            return True
        if before is None:
            return state.heard_at is None or state.heard_at <= sent_at + LATE_ARM_S
        return state.counter == before

    def unanswered_arm(self, command_file: Any) -> tuple[float, float] | None:
        """(asked for, sent) of the last arm without an answer, if the Guard has answered none since."""
        with self._lock:
            return self._unanswered.get(str(command_file))


def parse_request(body: dict) -> Request:
    """The Request in a lock-disarm body; ValueError if a field is missing or of the wrong type."""

    def seconds(name: str) -> float | None:
        value = body.get(name)
        if value is None:
            return None
        if type(value) not in (int, float):
            raise ValueError(f"{name} must be a number")
        try:
            number = float(value)
        except OverflowError:
            raise ValueError(f"{name} is out of range") from None
        if not math.isfinite(number):
            raise ValueError(f"{name} must be finite")
        return number

    unlock_at = seconds("unlock_at")
    if unlock_at is None:
        raise ValueError("unlock_at is required")
    counter = body.get("baseline_counter")
    if counter is not None and type(counter) is not int:
        raise ValueError("baseline_counter must be an integer")
    inside = body.get("inside", False)
    if type(inside) is not bool:
        raise ValueError("inside must be true or false")
    return Request(unlock_at=unlock_at, baseline_counter=counter,
                   baseline_heard_at=seconds("baseline_heard_at"),
                   last_unanswered_at=seconds("last_unanswered_at"), inside=inside)


def _is_service_user(user: dict) -> bool:
    return user["name"] == SERVICE_USER and user["role"].lower() == "service"


def _actor(api: Any, ctx: Any, *, skip_service: bool) -> tuple[str, bool]:
    """Who the Guard sees disarming: (user id, whether that is the service user).

    The user records hold PINs, so only the id leaves this function.
    """
    users = api._normalize_users_from_settings(api.load_settings_raw(ctx.settings_file))
    service = None if skip_service else next((u for u in users if _is_service_user(u)), None)
    if service is not None:
        return service["user_id"], True
    others = [u for u in users if not _is_service_user(u)]
    user = next((u for u in others if u["role"].lower() == "owner"), others[0] if others else None)
    return (user["user_id"] if user else DEFAULT_USER_ID), False


def _answer(outcome: str, attempt_at: float | None, state: ArmState) -> dict:
    return {"outcome": outcome, "attempt_at": attempt_at, "state": asdict(state)}


def attempt(api: Any, ctx: Any, layout: Layout, req: Request, arms: ArmWatch,
            clock: Callable[[], float] = time.time) -> dict:
    """Decide once and, if the unlock may still disarm, send one disarm."""
    # An arm from before the unlock would undo this disarm. If it waits to be resent, it holds
    # the lock until then. This runs every second or so, so a newer arm must not be given up.
    # The knob gives up no arm: it may be the one to Away of somebody on the way out. Nor does
    # it queue behind one: the caller has a single worker, which a code may need meanwhile.
    if not req.inside and req.unlock_at <= clock() and arms.supersede(ctx.command_file, req.unlock_at):
        command_retry.command_requests.bump()
    if not ctx._cmd_lock.acquire(timeout=0 if req.inside else LOCK_WAIT_S):
        return _answer(Action.WAIT.value, None, ArmState(ready=False))
    try:
        return _attempt_locked(api, ctx, layout, req, arms, clock)
    finally:
        ctx._cmd_lock.release()


def _attempt_locked(api: Any, ctx: Any, layout: Layout, req: Request, arms: ArmWatch,
                    clock: Callable[[], float]) -> dict:
    state = read_arm_state(api, layout, ctx.sac_old_report)
    asked_at, sent_at = arms.last_arm(ctx.command_file)
    now = clock()
    action = decide(state, req, arm_asked_at=asked_at, arm_sent_at=sent_at,
                    unanswered_arm=arms.unanswered_arm(ctx.command_file),
                    arm_pending=req.inside and arms.pending(ctx.command_file, state, now),
                    panic_before=arms.panic_before(ctx.command_file, req.unlock_at), now=now)
    if action is not Action.SEND:
        return _answer(action.value, None, state)
    # ctx is one server's: once the Guard refuses the service user, use the owner.
    user_id, is_service = _actor(api, ctx, skip_service=getattr(ctx, "sac_use_owner", False))
    args_hex = api._build_arm_command_args_hex(DISARMED_MODE, user_id)
    attempt_at = clock()
    try:
        # Below command_retry, whose second send would skip the decision above.
        res = api.sac_dispatch_once(
            ctx.command_file, ctx.command_result_file, profile_id=ARM_PROFILE,
            command_type=1, schema_version=5, args_tlv_hex=args_hex)
    except BaseException:
        # A gateway that was stuck would send a left-over disarm later.
        ctx.command_file.unlink(missing_ok=True)
        raise
    if res.get("ok") is True:
        return _answer(Action.DISARMED.value, attempt_at, state)
    detail = res.get("detail")
    if detail == UNCOLLECTED:
        ctx.command_file.unlink(missing_ok=True)
    if detail in NOT_SENT:
        return _answer(Action.WAIT.value, None, state)
    if detail != REFUSED:
        return _answer("no_answer", attempt_at, state)
    if is_service:
        ctx.sac_use_owner = True
    # Not "disarmed", whatever the state says: it may be older than this attempt.
    return _answer("rejected", attempt_at, state)
