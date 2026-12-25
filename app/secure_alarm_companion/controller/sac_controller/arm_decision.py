"""Whether a lock unlock may still disarm the Guard.

The Guard's arming counter rises by one at each arm and disarm, so a counter that
differs from the one at the time of the unlock means the mode has changed since.
An old unlock must never switch off an alarm that was set after it.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

DISARMED_MODE = 1
CONFIRM_WITHIN_S = 120  # how old a disarmed state may be and still be believed
BLIND_RETRY_S = 60  # after an unlock, how long to send without hearing from the Guard


@dataclass(frozen=True)
class ArmState:
    ready: bool  # subscription confirmed, mode and counter both ints
    mode: int | None = None
    counter: int | None = None
    heard_at: float | None = None  # newest of notify, keepalive, subscribed


@dataclass(frozen=True)
class Request:
    unlock_at: float
    baseline_counter: int | None
    baseline_heard_at: float | None = None  # last time the Guard still had that counter
    last_unanswered_at: float | None = None


class Action(str, Enum):
    DISARMED = "disarmed"
    SEND = "send"
    WAIT = "waiting"
    ARMED_AGAIN = "armed_again"
    ORDER_UNKNOWN = "order_unknown"


def decide(state: ArmState, req: Request, *, arm_asked_at: float | None,
           arm_sent_at: float | None, now: float) -> Action:
    """The first matching rule wins.

    An arm through the app may be sent again long after it was asked for: whether it
    came after the unlock depends on the asking, whether a state is news on the sending.
    """
    if not state.ready:
        return Action.WAIT
    if (state.mode == DISARMED_MODE and state.heard_at is not None
            and 0 <= now - state.heard_at <= CONFIRM_WITHIN_S
            # A state from before the last arm through the app says nothing about it.
            and (arm_sent_at is None or state.heard_at > arm_sent_at)):
        return Action.DISARMED
    if arm_asked_at is not None and arm_asked_at > req.unlock_at:
        return Action.ARMED_AGAIN
    if req.baseline_counter is None:
        return Action.ORDER_UNKNOWN
    if state.counter is None:
        return Action.WAIT
    if state.counter != req.baseline_counter:
        if state.mode == DISARMED_MODE:
            return Action.WAIT
        if req.baseline_heard_at is not None and req.baseline_heard_at >= req.unlock_at:
            return Action.ARMED_AGAIN
        return Action.ORDER_UNKNOWN
    if now < req.unlock_at:  # the clock was set back: no age can be trusted
        return Action.WAIT
    if now - req.unlock_at < BLIND_RETRY_S:
        return Action.SEND
    if state.heard_at is not None and state.heard_at > max(req.unlock_at, req.last_unanswered_at or 0):
        return Action.SEND
    return Action.WAIT
