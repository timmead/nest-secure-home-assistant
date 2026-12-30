"""Whether a lock unlock may still disarm the Guard.

The Guard's arming counter rises by one at each arm and disarm, so a counter that
differs from the one at the time of the unlock means the mode has changed since.
An old unlock must never switch off an alarm that was set after it.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

DISARMED_MODE = 1
HOME_MODE = 2
CONFIRM_WITHIN_S = 120  # how old a disarmed state may be and still be believed
BLIND_RETRY_S = 60  # after an unlock, how long to send without hearing from the Guard
LATE_ARM_S = 60  # how long after its send an arm may still take effect


@dataclass(frozen=True)
class ArmState:
    ready: bool  # confirmed, not from before the API started, mode and counter both ints
    mode: int | None = None
    counter: int | None = None
    heard_at: float | None = None  # newest of notify, keepalive, subscribed
    alarm: bool | None = None  # alarm, entry countdown or panic running; None: not said


@dataclass(frozen=True)
class Request:
    unlock_at: float
    baseline_counter: int | None
    baseline_heard_at: float | None = None  # last time the Guard still had that counter
    last_unanswered_at: float | None = None
    inside: bool = False  # by the knob, not a code: may only disarm a Guard armed Home


class Action(str, Enum):
    DISARMED = "disarmed"
    SEND = "send"
    WAIT = "waiting"
    ARMED_AGAIN = "armed_again"
    ORDER_UNKNOWN = "order_unknown"


def decide(state: ArmState, req: Request, *, arm_asked_at: float | None,
           arm_sent_at: float | None, unanswered_arm: tuple[float, float] | None = None,
           arm_pending: bool = False, panic_before: bool = False, now: float) -> Action:
    """The first matching rule wins.

    An arm through the app may be sent again long after it was asked for: whether it
    came after the unlock depends on the asking, whether a state is news on the sending.
    unanswered_arm is (asked_at, sent_at) of an arm that may be stuck on its way.
    arm_pending: an arm waits to be sent, or one to Away may not be reported yet.
    panic_before: a panic was asked for through the app shortly before the unlock.
    Only an inside unlock minds those two.
    """

    def may_land(sent_at: float) -> bool:
        return 0 <= now - sent_at < LATE_ARM_S  # not while the clock is behind

    if not state.ready:
        return Action.WAIT
    # An older arm on its way would outlive a job that ends on a report: only a disarm
    # that the Guard answers shows that commands get through again.
    old_arm_stuck = (unanswered_arm is not None and unanswered_arm[0] <= req.unlock_at
                     and may_land(unanswered_arm[1]))
    if (not old_arm_stuck and state.mode == DISARMED_MODE and state.heard_at is not None
            and 0 <= now - state.heard_at <= CONFIRM_WITHIN_S
            # A state from before the last arm through the app says nothing about it.
            and (arm_sent_at is None or state.heard_at > arm_sent_at)):
        return Action.DISARMED
    if arm_asked_at is not None and arm_asked_at > req.unlock_at:
        return Action.ARMED_AGAIN
    if req.inside:
        stuck = unanswered_arm is not None and may_land(unanswered_arm[1])
        if panic_before:  # the report may not say so yet
            return Action.ARMED_AGAIN
        return _decide_inside(state, req, arm_sent_at=arm_sent_at,
                              arm_pending=arm_pending or stuck, now=now)
    if req.baseline_counter is None:
        return Action.ORDER_UNKNOWN
    if state.counter is None:
        return Action.WAIT
    if state.counter != req.baseline_counter:
        if state.mode == DISARMED_MODE:
            return Action.WAIT
        # Perhaps an older arm that landed late, perhaps a new one at the keypad.
        if arm_sent_at is not None and may_land(arm_sent_at):
            return Action.ORDER_UNKNOWN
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


def _decide_inside(state: ArmState, req: Request, *, arm_sent_at: float | None,
                   arm_pending: bool, now: float) -> Action:
    """decide() for the knob, a weaker sign than a code: when in doubt, the alarm stays on."""
    if req.baseline_counter is None:
        return Action.ORDER_UNKNOWN
    if state.counter is None:
        return Action.WAIT
    if state.mode == DISARMED_MODE:
        return Action.WAIT
    if state.mode != HOME_MODE or state.counter != req.baseline_counter:
        return Action.ARMED_AGAIN
    if state.heard_at is not None and state.heard_at > now:  # the clock was set back
        return Action.WAIT
    # The report still says Home: an arm to Away may be on its way, or not yet reported.
    unreported = arm_sent_at is not None and (state.heard_at is None or state.heard_at <= arm_sent_at)
    if unreported or arm_pending:
        return Action.WAIT
    if now < req.unlock_at:
        return Action.WAIT
    unanswered_at = req.last_unanswered_at or 0
    if state.heard_at is not None and state.heard_at > max(req.unlock_at, unanswered_at):
        return Action.SEND
    # Only once without hearing from the Guard: it may have been armed Away unseen.
    if unanswered_at < req.unlock_at and now - req.unlock_at < BLIND_RETRY_S:
        return Action.SEND
    return Action.WAIT
