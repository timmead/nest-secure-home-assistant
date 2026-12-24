import pytest

from sac_controller.arm_decision import Action, ArmState, Request, decide

UNLOCK = 1000.0
ARMED = ArmState(True, 3, 7, heard_at=990.0)  # armed Away, counter as at the unlock
REQ = Request(UNLOCK, 7, baseline_heard_at=990.0)


def run(state=ARMED, req=REQ, last_app_arm_at=None, now=UNLOCK + 30):
    return decide(state, req, last_app_arm_at=last_app_arm_at, now=now)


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
    assert run(state, last_app_arm_at=1010.0) is Action.ARMED_AGAIN
    # An arm from before the unlock does not stop the disarm, but the state predates it.
    assert run(ArmState(True, 1, 7, heard_at=998.0), last_app_arm_at=999.0) is Action.SEND


@pytest.mark.parametrize("req", [REQ, Request(UNLOCK, None)])
def test_app_arm_after_unlock(req):
    assert run(req=req, last_app_arm_at=UNLOCK + 1) is Action.ARMED_AGAIN


@pytest.mark.parametrize("app_arm", [None, UNLOCK, UNLOCK - 1])
def test_app_arm_not_after_unlock(app_arm):
    assert run(last_app_arm_at=app_arm) is Action.SEND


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
