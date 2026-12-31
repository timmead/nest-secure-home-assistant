from dataclasses import replace

import pytest

from sac_controller.arm_decision import Action, ArmState, Request, decide

UNLOCK = 1000.0
ARMED = ArmState(True, 3, 7, heard_at=990.0)  # armed Away, counter as at the unlock
REQ = Request(UNLOCK, 7, baseline_heard_at=990.0)


def run(state=ARMED, req=REQ, app_arm=None, now=UNLOCK + 30, sent_at=None, stuck=None, **more):
    """app_arm: when an arm through the app was asked for, and sent unless sent_at is given."""
    return decide(state, req, arm_asked_at=app_arm,
                  arm_sent_at=app_arm if sent_at is None else sent_at,
                  unanswered_arm=stuck, now=now, **more)


def test_action_values():
    assert [a.value for a in Action] == ["disarmed", "send", "waiting", "armed_again", "order_unknown"]


@pytest.mark.parametrize("state", [
    ArmState(False),
    ArmState(False, 1, 7, heard_at=1020.0),  # would otherwise be confirmed disarmed
    ArmState(False, 3, 7, heard_at=1020.0),
])
def test_rebuilding_state_waits(state):
    assert run(state) is Action.WAIT


@pytest.mark.parametrize("state,req,app_arm", [
    (ArmState(True, 1, 7, heard_at=1020.0), REQ, None),
    (ArmState(True, 1, 8, heard_at=1020.0), REQ, 1010.0),  # beats a later app arm
    (ArmState(True, 1, 7, heard_at=910.0), REQ, None),     # exactly 120 s ago
    (ArmState(True, 1, None, heard_at=1020.0), Request(UNLOCK, None), None),
])
def test_confirmed_disarmed(state, req, app_arm):
    assert run(state, req, app_arm, now=1030.0) is Action.DISARMED


@pytest.mark.parametrize("heard_at,counter,expected", [
    (909.9, 7, Action.SEND),  # past 120 s: falls through to the unchanged counter
    (None, 7, Action.SEND),
    (909.9, 8, Action.WAIT),
])
def test_old_disarmed_state_is_not_confirmed(heard_at, counter, expected):
    assert run(ArmState(True, 1, counter, heard_at=heard_at), now=1030.0) is expected


@pytest.mark.parametrize("heard_at", [1009.0, 1010.0])  # before the arm, and at the same time
def test_app_arm_not_reported_yet_is_not_confirmed(heard_at):
    state = ArmState(True, 1, 7, heard_at=heard_at)
    assert run(state, app_arm=1010.0) is Action.ARMED_AGAIN
    # An arm from before the unlock does not stop the disarm, but the state predates it.
    assert run(ArmState(True, 1, 7, heard_at=998.0), app_arm=999.0) is Action.SEND


@pytest.mark.parametrize("req", [REQ, Request(UNLOCK, None)])
def test_app_arm_after_unlock(req):
    assert run(req=req, app_arm=UNLOCK + 1) is Action.ARMED_AGAIN


@pytest.mark.parametrize("app_arm", [None, UNLOCK, UNLOCK - 1])
def test_app_arm_not_after_unlock(app_arm):
    assert run(app_arm=app_arm) is Action.SEND


def test_an_arm_asked_for_before_the_unlock_and_sent_again_after_it():
    # It is not "armed again", but a disarmed state from before the last send is no news.
    arm = {"app_arm": UNLOCK - 5, "sent_at": UNLOCK + 10}
    assert run(ArmState(True, 1, 7, heard_at=UNLOCK + 9), **arm) is Action.SEND
    assert run(ArmState(True, 1, 7, heard_at=UNLOCK + 10), **arm) is Action.SEND
    assert run(ArmState(True, 1, 7, heard_at=UNLOCK + 11), **arm) is Action.DISARMED
    assert run(**arm) is Action.SEND


SENT = UNLOCK - 5  # by an arm asked for at UNLOCK - 7


@pytest.mark.parametrize("asked_at,now,expected", [
    (UNLOCK - 7, SENT + 59.9, Action.SEND),
    (UNLOCK - 7, SENT + 60, Action.DISARMED),
    (UNLOCK, SENT + 30, Action.SEND),
    (UNLOCK + 0.1, SENT + 30, Action.DISARMED),  # newer than the unlock: the alarm may come on
])
def test_a_disarmed_report_while_an_older_arm_is_stuck(asked_at, now, expected):
    state = ArmState(True, 1, 7, heard_at=SENT + 20)
    assert run(state, REQ, SENT, now, stuck=(asked_at, SENT)) is expected
    assert run(state, REQ, SENT, now) is Action.DISARMED  # answered


@pytest.mark.parametrize("state,req,expected", [
    (ArmState(True, 1, 7, heard_at=SENT + 20), Request(UNLOCK, None), Action.ORDER_UNKNOWN),
    (ArmState(True, 1, 9, heard_at=SENT + 20), REQ, Action.WAIT),  # armed and disarmed since
    (ArmState(True, 3, 8, heard_at=SENT + 20), REQ, Action.ORDER_UNKNOWN),
])
def test_a_stuck_arm_never_sends_after_the_counter_moved(state, req, expected):
    assert run(state, req, SENT, stuck=(SENT, SENT)) is expected


def test_a_stuck_arm_is_not_feared_for_longer_when_the_clock_is_set_back():
    # The unlock came after the clock was set back; the arm seems to be from later.
    state = ArmState(True, 1, 7, heard_at=UNLOCK + 20)
    assert run(state, sent_at=UNLOCK - 1, stuck=(UNLOCK - 1, UNLOCK + 500)) is Action.DISARMED


@pytest.mark.parametrize("sent_at,now,expected", [
    (SENT, SENT + 59.9, Action.ORDER_UNKNOWN),
    (SENT, SENT + 60, Action.ARMED_AGAIN),
    (UNLOCK + 500, UNLOCK + 30, Action.ARMED_AGAIN),  # the clock was set back
])
def test_armed_after_an_unlock_soon_after_an_app_arm(sent_at, now, expected):
    req = Request(UNLOCK, 7, baseline_heard_at=UNLOCK + 1)
    assert run(ArmState(True, 3, 8), req, SENT, now, sent_at=sent_at) is expected


@pytest.mark.parametrize("state", [
    ARMED,
    ArmState(True, 1, 8),  # beats the stale-disarm row
])
def test_no_baseline_holds_back(state):
    assert run(state, Request(UNLOCK, None, baseline_heard_at=UNLOCK)) is Action.ORDER_UNKNOWN


@pytest.mark.parametrize("baseline_heard_at", [None, UNLOCK])
def test_stale_disarm_waits(baseline_heard_at):
    req = Request(UNLOCK, 7, baseline_heard_at=baseline_heard_at)
    assert run(ArmState(True, 1, 8, heard_at=None), req) is Action.WAIT


@pytest.mark.parametrize("baseline_heard_at", [UNLOCK, UNLOCK + 5])
def test_armed_after_unlock_in_contact(baseline_heard_at):
    req = Request(UNLOCK, 7, baseline_heard_at=baseline_heard_at)
    assert run(ArmState(True, 3, 8), req) is Action.ARMED_AGAIN


@pytest.mark.parametrize("baseline_heard_at", [None, UNLOCK - 0.001])
def test_order_unknown(baseline_heard_at):
    req = Request(UNLOCK, 7, baseline_heard_at=baseline_heard_at)
    assert run(ArmState(True, 3, 8), req) is Action.ORDER_UNKNOWN


@pytest.mark.parametrize("baseline,counter", [(7, 1), (7, 0), (0, 1)])
def test_counter_reset(baseline, counter):
    assert run(ArmState(True, 3, counter), Request(UNLOCK, baseline)) is Action.ORDER_UNKNOWN


@pytest.mark.parametrize("counter,now", [(7, UNLOCK), (7, UNLOCK + 59.9), (0, UNLOCK + 30)])
def test_blind_retry_in_first_minute(counter, now):
    req = Request(UNLOCK, counter, last_unanswered_at=UNLOCK + 20)
    assert run(ArmState(True, 3, counter), req, now=now) is Action.SEND


@pytest.mark.parametrize("heard_at,unanswered", [
    (UNLOCK + 0.001, None),
    (UNLOCK + 71, UNLOCK + 70),
])
def test_sends_once_heard_again(heard_at, unanswered):
    req = Request(UNLOCK, 7, last_unanswered_at=unanswered)
    assert run(ArmState(True, 3, 7, heard_at=heard_at), req, now=UNLOCK + 600) is Action.SEND


@pytest.mark.parametrize("heard_at,unanswered,now", [
    (None, None, UNLOCK + 60),             # exactly 60 s is no longer blind
    (UNLOCK, None, UNLOCK + 60),           # heard at the unlock, not since
    (None, UNLOCK + 70, UNLOCK + 600),
    (UNLOCK + 70, UNLOCK + 70, UNLOCK + 600),
    (UNLOCK + 50, UNLOCK + 70, UNLOCK + 600),
    (UNLOCK - 1, None, UNLOCK + 600),
])
def test_no_blind_retry_after_a_minute(heard_at, unanswered, now):
    req = Request(UNLOCK, 7, last_unanswered_at=unanswered)
    assert run(ArmState(True, 3, 7, heard_at=heard_at), req, now=now) is Action.WAIT


def test_missing_counter_never_sends():
    assert run(ArmState(True, 3, None, heard_at=UNLOCK + 1)) is Action.WAIT


@pytest.mark.parametrize("counter,expected", [(7, Action.WAIT), (8, Action.WAIT)])
def test_heard_in_the_future_is_not_confirmed(counter, expected):
    # The clock went back: the state is from "after" now, so its age is unknown.
    state = ArmState(True, 1, counter, heard_at=900.0)
    assert run(state, now=400.0) is expected


@pytest.mark.parametrize("heard_at,unanswered,now,expected", [
    (None, None, UNLOCK - 0.001, Action.WAIT),
    (None, None, UNLOCK - 600, Action.WAIT),
    (UNLOCK + 80, UNLOCK + 70, UNLOCK - 600, Action.WAIT),  # heard since both, clock behind
    (None, None, UNLOCK, Action.SEND),
])
def test_clock_set_back_waits(heard_at, unanswered, now, expected):
    req = Request(UNLOCK, 7, last_unanswered_at=unanswered)
    assert run(ArmState(True, 3, 7, heard_at=heard_at), req, now=now) is expected


HOME = ArmState(True, 2, 7, heard_at=990.0)
INSIDE = Request(UNLOCK, 7, baseline_heard_at=990.0, inside=True)


@pytest.mark.parametrize("state,kwargs,expected", [
    (HOME, {}, Action.SEND),                                            # the first send
    (replace(HOME, mode=1, counter=8, heard_at=1020.0), {}, Action.DISARMED),
    (replace(HOME, mode=3), {}, Action.ARMED_AGAIN),                    # Away, even with the same counter
    (replace(HOME, mode=3, counter=8), {}, Action.ARMED_AGAIN),         # never order_unknown
    (replace(HOME, counter=8), {}, Action.ARMED_AGAIN),
    (replace(HOME, mode=3, counter=8), {"app_arm": 999.0}, Action.ARMED_AGAIN),
    (replace(HOME, mode=1, heard_at=800.0), {}, Action.WAIT),           # an old "off"
    (HOME, {"app_arm": 995.0}, Action.WAIT),                            # no report since that arm
    (replace(HOME, heard_at=996.0), {"app_arm": 995.0}, Action.SEND),
    (replace(HOME, heard_at=1020.0), {"stuck": (995.0, 995.0)}, Action.WAIT),  # it may still land
    (HOME, {"app_arm": 1001.0}, Action.ARMED_AGAIN),
    (replace(HOME, ready=False), {}, Action.WAIT),
    (HOME, {"now": UNLOCK + 60}, Action.WAIT),                          # silent since the unlock
    (HOME, {"now": UNLOCK - 1}, Action.WAIT),
])
def test_inside(state, kwargs, expected):
    assert run(state, INSIDE, **kwargs) is expected


def test_inside_sends_again_only_after_a_new_report():
    req = replace(INSIDE, last_unanswered_at=1005.0)
    assert run(replace(HOME, heard_at=1004.0), req, now=1015.0) is Action.WAIT
    assert run(replace(HOME, heard_at=1006.0), req, now=1015.0) is Action.SEND


def test_an_alarm_does_not_matter_here():
    assert run(replace(HOME, alarm=True), INSIDE) is Action.SEND


def test_an_inside_unlock_waits_while_an_arm_is_pending():
    assert run(HOME, INSIDE, arm_pending=True) is Action.WAIT
    assert run(replace(HOME, mode=3), INSIDE, arm_pending=True) is Action.ARMED_AGAIN
    assert run(arm_pending=True) is Action.SEND  # a code unlock does not care


@pytest.mark.parametrize("kwargs", [
    {"now": UNLOCK + 5}, {"now": UNLOCK + 80}, {"app_arm": UNLOCK - 1, "now": UNLOCK + 2},
])
def test_inside_does_not_believe_a_report_from_the_future(kwargs):
    assert run(replace(HOME, heard_at=UNLOCK + 500), INSIDE, **kwargs) is Action.WAIT


def test_inside_without_a_baseline_or_a_counter():
    assert run(HOME, replace(INSIDE, baseline_counter=None)) is Action.ORDER_UNKNOWN
    assert run(replace(HOME, counter=None), INSIDE) is Action.WAIT


@pytest.mark.parametrize("req", [INSIDE, replace(INSIDE, baseline_counter=None)])
def test_a_panic_before_an_inside_unlock_ends_it(req):
    assert run(HOME, req, panic_before=True) is Action.ARMED_AGAIN


def test_a_panic_before_a_code_unlock_does_not_matter():
    assert run(HOME, REQ, panic_before=True) is Action.SEND
