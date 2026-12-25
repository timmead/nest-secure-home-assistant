"""One attempt to disarm the Guard after a lock unlock, inside the Guard API process.

The state is read, judged and acted on while holding upstream's command lock, so no
other command can change the Guard between the decision and the send.
"""
from __future__ import annotations

import math
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict
from typing import Any, Callable, Iterator

from . import command_retry
from .arm_decision import DISARMED_MODE, Action, ArmState, Request, decide
from .paths import Layout

ARM_PROFILE = "0x235a0303"
# Upstream's arm args start {1: mode}; this is how they start when the mode is disarmed.
DISARM_ARGS_PREFIX = "15240101"
# How long to wait for another command; a later send could outlive the caller's patience.
LOCK_WAIT_S = 10.0
SERVICE_USER = "Home Assistant"
DEFAULT_USER_ID = "18b4300000000001"  # upstream's own default

REFUSED = "command_rejected"  # the Guard said no
UNCOLLECTED = "gateway_command_timeout"  # upstream gave up; the command file may still be there
# The command never left the gateway. Any other failure may have reached the Guard.
NOT_SENT = ("guard_not_connected", "command_in_flight", "send_failed", "build_failed",
            "invalid_command_json", "detect_not_connected")


def _int_or_none(value: Any) -> int | None:
    return value if type(value) is int else None


def read_arm_state(api: Any, layout: Layout) -> ArmState:
    """Mode, counter and last-heard time, all from one read of the state file."""
    try:
        status = api.guard_alarm.read_status(layout.state_file, allow_stale=True)
    except (RuntimeError, OSError, ValueError):
        return ArmState(ready=False)
    fields = (status["security"].get(ARM_PROFILE) or {}).get("fields") or {}
    mode, counter = _int_or_none(fields.get("field_1")), _int_or_none(fields.get("field_2"))
    heard = []
    for key in ("last_notify_utc", "last_keepalive_utc", "subscribed_at_utc"):
        value = status["subscription"].get(key)
        parsed = api.guard_alarm._parse_utc_timestamp(value) if isinstance(value, str) else None
        if parsed is not None:
            heard.append(parsed.timestamp())
    return ArmState(ready=mode is not None and counter is not None, mode=mode, counter=counter,
                    heard_at=max(heard, default=None))


class ArmWatch:
    """When an arm was last asked for and last sent to each Guard through this process.

    Every send is judged alone, a resend by command_retry included. An arm counts unless
    the Guard refused it or it was never sent, so anything unclear errs towards leaving
    the alarm on.
    """

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._asked: dict[str, float] = {}
        self._sent: dict[str, float] = {}
        self._in_progress: dict[str, list[float]] = {}
        self._request = threading.local()

    @contextmanager
    def request(self, command_file: Any) -> Iterator[None]:
        """Around the whole handling of one arm request, on the thread that sends it."""
        key, asked_at = str(command_file), self._clock()
        self._request.asked_at = asked_at
        with self._lock:
            self._in_progress.setdefault(key, []).append(asked_at)
        try:
            yield
        finally:
            self._request.asked_at = None
            with self._lock:
                self._in_progress[key].remove(asked_at)

    def wrap(self, dispatch: Callable[..., dict]) -> Callable[..., dict]:
        """Goes below command_retry, to see each send."""
        def watched(*args: Any, **kwargs: Any) -> dict:
            started = self._clock()
            try:
                res = dispatch(*args, **kwargs)
            except BaseException:
                self._record(args, kwargs, started)
                raise
            never_acted = (REFUSED, *NOT_SENT)
            if not isinstance(res, dict) or res.get("ok") or res.get("detail") not in never_acted:
                self._record(args, kwargs, started)
            return res

        watched.__wrapped__ = dispatch  # type: ignore[attr-defined]
        return watched

    def _record(self, args: tuple, kwargs: dict, started: float) -> None:
        if kwargs.get("profile_id") != ARM_PROFILE:
            return
        if str(kwargs.get("args_tlv_hex")).startswith(DISARM_ARGS_PREFIX):
            return
        self.note_arm(args[0] if args else kwargs.get("command_file"), started)

    def note_arm(self, command_file: Any, sent_at: float | None = None) -> None:
        """An arm that counts, sent at this time (now if not given)."""
        sent_at = self._clock() if sent_at is None else sent_at
        asked_at = getattr(self._request, "asked_at", None)
        asked_at = sent_at if asked_at is None else asked_at
        key = str(command_file)
        with self._lock:
            self._asked[key] = max(asked_at, self._asked.get(key, asked_at))
            self._sent[key] = max(sent_at, self._sent.get(key, sent_at))

    def last_arm(self, command_file: Any) -> tuple[float | None, float | None]:
        """(when the last arm was asked for, when one was last sent)"""
        key = str(command_file)
        with self._lock:
            return self._asked.get(key), self._sent.get(key)

    def pending_since(self, command_file: Any) -> float | None:
        """When the newest arm still being handled was asked for."""
        with self._lock:
            return max(self._in_progress.get(str(command_file), ()), default=None)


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
    return Request(unlock_at=unlock_at, baseline_counter=counter,
                   baseline_heard_at=seconds("baseline_heard_at"),
                   last_unanswered_at=seconds("last_unanswered_at"))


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
    # A resend of an arm from before the unlock would undo this disarm, and holds the lock.
    # This runs every second or so, so it must not give up an arm newer than the unlock.
    pending = arms.pending_since(ctx.command_file)
    if pending is not None and pending <= req.unlock_at <= clock():
        command_retry.command_requests.bump()
    if not ctx._cmd_lock.acquire(timeout=LOCK_WAIT_S):
        return _answer(Action.WAIT.value, None, ArmState(ready=False))
    try:
        return _attempt_locked(api, ctx, layout, req, arms, clock)
    finally:
        ctx._cmd_lock.release()


def _attempt_locked(api: Any, ctx: Any, layout: Layout, req: Request, arms: ArmWatch,
                    clock: Callable[[], float]) -> dict:
    state = read_arm_state(api, layout)
    asked_at, sent_at = arms.last_arm(ctx.command_file)
    action = decide(state, req, arm_asked_at=asked_at, arm_sent_at=sent_at, now=clock())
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
