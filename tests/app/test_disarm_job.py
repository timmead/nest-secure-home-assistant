import json
import logging
import threading

import pytest

from sac_controller import disarm_job
from sac_controller.arm_decision import ArmState
from sac_controller.arm_history import ArmHistory
from sac_controller.disarm_job import DisarmJobs, Unlock
from sac_controller.guard_api import GuardApiError

T0 = 1000.0
TIMEOUT = 10  # generous: only a failing test waits this long


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


def answer(outcome, attempt_at=None, heard_at=None):
    state = {"ready": True, "mode": 3, "counter": 7, "heard_at": heard_at}
    return {"outcome": outcome, "attempt_at": attempt_at, "state": state}


class Api:
    """`script` holds one item per call: an outcome, an answer, an exception or a callable."""

    def __init__(self, clock):
        self.clock, self.script, self.requests, self.times = clock, [], [], []
        self.state = ArmState(False)
        self.polls = 0

    def arm_state(self):
        self.polls += 1
        state = self.state() if callable(self.state) else self.state
        if isinstance(state, BaseException):
            raise state
        return state

    def lock_disarm(self, req):
        self.requests.append(req)
        self.times.append(self.clock.t)
        item = self.script.pop(0) if self.script else "waiting"
        if callable(item):
            item = item()
        if isinstance(item, BaseException):
            raise item
        return answer(item) if isinstance(item, str) else item


class Rig:
    def __init__(self, tmp_path):
        self.clock = Clock()
        self.api = Api(self.clock)
        self.path = tmp_path / "sac" / "pending-disarm.json"
        self.history = ArmHistory(tmp_path / "history.json")
        self.history.observe(ArmState(True, 3, 7, heard_at=990.0), now=900.0)
        self.jobs = self.start()

    def start(self):
        return DisarmJobs(self.path, self.history, self.api, clock=self.clock)

    def restart(self):
        self.jobs = self.start()
        return self.jobs

    def unlock(self, at=None, device="front", name="Front Door Lock", slot=2):
        return self.jobs.submit(Unlock(device, name, self.clock.t if at is None else at, slot))

    def inside(self, at=None, device="front", name="Front Door Lock"):
        return self.jobs.submit(Unlock(device, name, self.clock.t if at is None else at, None,
                                       inside=True))

    def see(self, mode=2, alarm=False):
        """The app reads the Guard now."""
        state = ArmState(True, mode, 7, heard_at=self.clock.t, alarm=alarm)
        self.history.observe(state, now=self.clock.t)

    def saved(self):
        return json.loads(self.path.read_text())

    def step_at(self, seconds):
        """Step with the clock this long after T0."""
        self.clock.t = T0 + seconds
        return self.jobs.step()

    def run_until(self, seconds):
        """Step as the worker would, up to and including this long after T0."""
        while self.clock.t <= T0 + seconds:
            delay = self.jobs.step()
            if delay is None:
                return
            self.clock.t += delay or 0.001

    def take_message(self):
        message = self.jobs.snapshot()["message"]
        if message is None:
            return None
        self.jobs.message_sent(message["id"])
        return message["kind"]

    def outcome(self):
        last = self.jobs.snapshot()["last"]
        return None if last is None else last["outcome"]


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_saved_before_the_first_attempt(rig):
    seen = []
    rig.api.script = [lambda: seen.append(rig.saved()) or "waiting"]
    assert rig.unlock() is True
    rig.jobs.step()
    job = seen[0]["job"]
    assert (job["device_id"], job["at"], job["slot"], job["baseline"]) == ("front", T0, 2, 7)
    assert seen[0]["handled"] == [["front", T0, False]]
    assert rig.path.stat().st_mode & 0o777 == 0o600


def test_job_and_handled_entry_go_in_one_write(rig, monkeypatch):
    writes = []
    monkeypatch.setattr(disarm_job, "_write_atomic",
                        lambda path, text: writes.append(json.loads(text)))
    rig.unlock()
    assert len(writes) == 1 and writes[0]["job"] and writes[0]["handled"]


def test_resumes_after_restart(rig):
    rig.unlock()
    rig.history.observe(ArmState(True, 3, 8), now=T0 + 1)  # must not be looked up again
    rig.restart()
    rig.clock.t += 2
    assert rig.jobs.step() == 1
    assert [(r.unlock_at, r.baseline_counter) for r in rig.api.requests] == [(T0, 7)]


def test_baseline_is_looked_up_once_and_none_stays_none(rig):
    rig.unlock(at=800.0)  # before any history
    rig.history.observe(ArmState(True, 3, 7, heard_at=999.0), now=700.0)
    rig.jobs.step()
    req = rig.api.requests[0]
    assert (req.baseline_counter, req.baseline_heard_at) == (None, None)


def test_retry_timing(rig):
    rig.unlock()
    rig.run_until(80)
    after = [t - T0 for t in rig.api.times]
    assert [round(t) for t in after] == list(range(0, 61)) + [65, 70, 75, 80]


def test_a_step_that_is_not_due_does_not_attempt(rig):
    rig.unlock()
    rig.jobs.step()
    rig.clock.t += 0.25
    assert rig.jobs.step() == 0.75
    assert len(rig.api.requests) == 1


def test_clock_set_back_does_not_stall_the_retries(rig):
    rig.unlock()
    rig.step_at(100)
    rig.step_at(50)
    assert len(rig.api.requests) == 2


def test_tries_again_when_the_guard_is_heard_from(rig):
    rig.unlock()
    rig.api.script = [answer("waiting", heard_at=990.0)]
    rig.api.state = ArmState(True, 3, 7, heard_at=990.0)
    rig.step_at(70)
    assert rig.api.polls == 0  # the attempt was due
    assert rig.step_at(71) == 1
    assert (rig.api.polls, len(rig.api.requests)) == (1, 1)
    rig.api.state = GuardApiError(0, "unreachable")
    assert rig.step_at(72) == 1
    assert len(rig.api.requests) == 1
    rig.api.state = ArmState(True, 3, 7, heard_at=T0 + 72.5)
    rig.step_at(73)
    assert len(rig.api.requests) == 2
    assert rig.api.requests[1].last_unanswered_at is None
    rig.step_at(74)  # the same message is not a new one
    assert len(rig.api.requests) == 2
    rig.step_at(78)
    assert len(rig.api.requests) == 3


def test_heard_during_a_failed_attempt_is_not_new_for_ever(rig):
    rig.unlock()
    rig.api.script = [RuntimeError("boom")]
    rig.api.state = ArmState(True, 3, 7, heard_at=T0 + 60)
    rig.step_at(70)
    rig.step_at(71)
    assert len(rig.api.requests) == 1


def test_a_message_during_an_attempt_brings_the_next_forward(rig):
    def slow():
        rig.clock.t += 2
        return answer("waiting", heard_at=T0 + 71)

    rig.api.script = [slow]
    rig.api.state = ArmState(True, 3, 7, heard_at=T0 + 71)
    rig.unlock()
    rig.step_at(70)
    rig.step_at(73)
    assert len(rig.api.requests) == 2


@pytest.mark.parametrize("item", [
    GuardApiError(0, "unreachable"), RuntimeError("boom"), {}, None, [],
    {"outcome": "surprise", "attempt_at": 1.0}, {"outcome": ["disarmed"]},
    answer("no_answer", "soon"), answer("no_answer", float("nan")), answer("no_answer", True),
    answer("no_answer", 10 ** 400),
])
def test_errors_are_retried(rig, item):
    def slow():
        rig.clock.t += 9
        return item

    rig.api.script = [slow]
    rig.unlock()
    assert rig.jobs.step() == 1
    assert rig.jobs.snapshot()["job"]["last_unanswered_at"] == T0 + 9
    rig.clock.t += 1
    rig.jobs.step()
    assert rig.api.requests[1].last_unanswered_at == T0 + 9


def test_unanswered_time_is_passed_on(rig):
    def unanswered():
        rig.clock.t += 9
        return answer("no_answer", T0 + 1)

    rig.api.script = [unanswered, "waiting", "rejected", "waiting"]
    rig.unlock()
    rig.jobs.step()
    for seconds in (11, 12):
        rig.step_at(seconds)
    rig.restart()
    rig.step_at(13)
    # A loaded job may have been cut off during an attempt.
    assert [r.last_unanswered_at for r in rig.api.requests] == [None, T0 + 1, T0 + 1, T0 + 12]
    rig.clock.t = T0 + 14
    rig.unlock()
    rig.jobs.step()
    assert rig.api.requests[-1].last_unanswered_at == T0 + 12
    rig.api.script = [answer("no_answer", T0 - 5)]  # never moves back
    rig.step_at(16)
    assert rig.jobs.snapshot()["job"]["last_unanswered_at"] == T0 + 12


@pytest.mark.parametrize("saved, loaded", [(None, T0 + 30), (T0 - 5, T0 + 30), (T0 + 99, T0 + 99)])
def test_a_loaded_job_counts_as_unanswered_at_the_load(rig, saved, loaded):
    rig.unlock()
    data = rig.saved()
    data["job"]["last_unanswered_at"] = saved
    rig.path.write_text(json.dumps(data))
    rig.clock.t = T0 + 30
    rig.restart()
    rig.clock.t = T0 + 31
    rig.jobs.step()
    assert rig.api.requests[0].last_unanswered_at == loaded


def test_heard_at_is_looked_up_for_each_attempt(rig):
    rig.unlock()
    rig.jobs.step()
    rig.history.observe(ArmState(True, 3, 7, heard_at=1000.5), now=1000.5)
    rig.step_at(1)
    assert [(r.baseline_counter, r.baseline_heard_at) for r in rig.api.requests] == [
        (7, 990.0), (7, 1000.5)]


@pytest.mark.parametrize("outcome", ["disarmed", "armed_again", "order_unknown"])
def test_finishes_on_each_outcome(rig, outcome):
    rig.api.script = [outcome]
    rig.unlock()
    rig.clock.t += 1.5
    assert rig.jobs.step() is None
    assert rig.jobs.snapshot()["job"] is None
    assert rig.saved()["job"] is None
    assert rig.jobs.snapshot()["last"] == {
        "lock_name": "Front Door Lock", "slot": 2, "at": T0, "outcome": outcome, "elapsed_s": 1.5,
        "inside": False}


def test_elapsed_is_never_negative(rig):
    rig.api.script = ["disarmed"]
    rig.unlock(at=T0 + 100)
    rig.jobs.step()
    assert rig.jobs.snapshot()["last"]["elapsed_s"] == 0


@pytest.mark.parametrize("restart", [False, True])
def test_expires_after_15_minutes(rig, restart):
    rig.unlock()
    if restart:
        rig.restart()
    assert rig.step_at(900) is None
    assert rig.api.requests == [] and rig.outcome() == "expired"
    assert rig.jobs.snapshot()["last"]["elapsed_s"] == 900


@pytest.mark.parametrize("message, kept", [(None, None), ("still_trying", None),
                                           ("order_unknown", "order_unknown")])
def test_a_job_from_an_old_backup_is_dropped_without_a_message(rig, message, kept):
    saved = {**GOOD, "job": {**GOOD_JOB, "warned": message == "still_trying"},
             "message": message and {**GOOD_MESSAGE, "kind": message}}
    rig.path.parent.mkdir(parents=True)
    rig.path.write_text(json.dumps(saved))
    rig.clock.t = T0 + 24 * 3600 + 1
    snap = rig.restart().snapshot()
    assert snap["job"] is None and snap["last"] == GOOD_LAST
    assert (snap["message"] or {}).get("kind") == kept
    assert rig.jobs.step() is None and rig.api.requests == []
    assert rig.outcome() == GOOD_LAST["outcome"]
    assert rig.saved()["job"] is None  # also if the clock is set back later
    assert rig.unlock(at=T0) is False  # still handled


def test_a_job_24_hours_old_expires_with_a_message(rig):
    rig.unlock()
    rig.clock.t = T0 + 24 * 3600
    rig.restart()
    assert rig.jobs.step() is None
    assert rig.outcome() == "expired" and rig.take_message() == "expired"


def test_disarmed_from_an_attempt_started_before_expiry_counts(rig):
    def slow():
        rig.clock.t += 9
        return "disarmed"

    rig.api.script = [slow]
    rig.unlock()
    assert rig.step_at(899) is None
    assert rig.outcome() == "disarmed"


def test_expiry_while_reading_the_arm_state_sends_nothing(rig):
    def slow():
        rig.clock.t = T0 + 901
        return ArmState(True, 3, 7, heard_at=T0 + 900)

    rig.unlock()
    rig.step_at(895)
    rig.api.state = slow
    rig.step_at(896)
    assert len(rig.api.requests) == 1
    rig.jobs.step()
    assert rig.outcome() == "expired"


def test_drop_while_reading_the_arm_state_sends_nothing(rig):
    def dropped():
        rig.jobs.drop("front")
        return ArmState(True, 3, 7, heard_at=T0 + 70.5)

    rig.unlock()
    rig.step_at(70)
    rig.api.state = dropped
    rig.step_at(71)
    assert len(rig.api.requests) == 1


def test_a_job_replaced_while_reading_the_arm_state_waits_for_the_next_step(rig):
    def replaced():
        rig.unlock()
        return ArmState(True, 3, 7, heard_at=T0 + 70.5)

    rig.unlock()
    rig.step_at(70)
    rig.api.state = replaced
    rig.api.script = ["order_unknown"]
    assert rig.step_at(71) == 0
    assert len(rig.api.requests) == 1
    rig.jobs.step()
    assert rig.api.requests[1].unlock_at == T0 + 71 and rig.outcome() == "order_unknown"


def test_same_unlock_is_handled_once(rig):
    rig.api.script = ["disarmed"]
    assert rig.unlock() is True
    rig.jobs.step()
    for jobs in (rig.jobs, rig.restart()):
        assert rig.unlock(at=T0 + 2) is False
        assert rig.unlock(at=T0 - 2) is False
        assert jobs.snapshot()["job"] is None
    assert rig.unlock(at=T0, device="back") is True
    assert rig.unlock(at=T0 + 2.5) is True


def test_the_newest_50_handled_unlocks_are_kept(rig):
    for i in range(51):
        rig.unlock(at=T0 - 10 * i)  # later entries are older unlocks
    assert len(rig.saved()["handled"]) == 50
    assert rig.unlock(at=T0 - 500) is False
    assert rig.unlock(at=T0) is True


def test_newer_unlock_replaces_the_time_and_baseline(rig):
    rig.unlock()
    old = rig.jobs.snapshot()["job"]
    rig.history.observe(ArmState(True, 3, 8), now=T0 + 5)
    rig.clock.t = T0 + 10
    assert rig.unlock(name="Back Door", device="back", slot=None) is True
    job = rig.jobs.snapshot()["job"]
    assert (job["at"], job["baseline"], job["device_id"], job["slot"]) == (T0 + 10, 8, "back", None)
    assert job["id"] != old["id"]
    for at in (T0 + 5, T0 + 10):
        assert rig.unlock(at=at) is True
        assert rig.jobs.snapshot()["job"] == job
    assert rig.saved()["handled"][-2:] == [["front", T0 + 5, False], ["front", T0 + 10, False]]


def test_a_job_dated_in_the_future_does_not_block_a_new_unlock(rig):
    rig.unlock(at=T0 + 3600)
    rig.unlock(at=T0 - 1)
    assert rig.jobs.snapshot()["job"]["at"] == T0 - 1


def test_snapshot_returns_copies(rig):
    rig.api.script = ["order_unknown"]
    rig.unlock()
    rig.jobs.snapshot()["job"]["at"] = 0
    assert rig.jobs.snapshot()["job"]["at"] == T0
    rig.jobs.step()
    snap = rig.jobs.snapshot()
    snap["last"]["outcome"] = snap["message"]["kind"] = "x"
    assert rig.outcome() == "order_unknown"
    assert rig.jobs.snapshot()["message"]["kind"] == "order_unknown"


# --- late results -----------------------------------------------------------

def during(rig, action, result, *, takes=9):
    """An API item that runs `action` while the attempt is in progress."""
    def item():
        action()
        rig.clock.t += takes
        return result
    return item


@pytest.mark.parametrize("new_unlock", [False, True])
def test_late_result_for_another_job(rig, new_unlock):
    def drop():
        rig.jobs.drop("front")
        if new_unlock:
            rig.unlock(at=T0 - 1)  # so the attempt did start after it

    rig.api.script = [during(rig, drop, "disarmed")]
    rig.unlock(at=T0 - 5)
    rig.jobs.step()
    assert rig.outcome() is None
    assert (rig.jobs.snapshot()["job"] is not None) == new_unlock


@pytest.mark.parametrize("outcome", ["armed_again", "order_unknown", "waiting", "rejected"])
def test_late_result_after_a_newer_unlock_is_ignored(rig, outcome):
    rig.api.script = [during(rig, lambda: rig.unlock(at=T0 - 1), outcome)]
    rig.unlock(at=T0 - 5)
    assert rig.jobs.step() == 0
    assert rig.outcome() is None
    assert rig.jobs.snapshot()["job"]["at"] == T0 - 1
    rig.jobs.step()  # the new job does not wait for the old one's retry
    assert [r.unlock_at for r in rig.api.requests] == [T0 - 5, T0 - 1]


@pytest.mark.parametrize("offset, finished", [(-1, True), (0, True), (1, False)])
def test_late_disarmed_counts_if_the_attempt_started_after_the_newer_unlock(
        rig, offset, finished):
    rig.api.script = [during(rig, lambda: rig.unlock(at=T0 + offset), "disarmed")]
    rig.unlock(at=T0 - 5)
    rig.jobs.step()
    assert (rig.outcome() == "disarmed") == finished
    assert (rig.jobs.snapshot()["job"] is None) == finished
    if finished:
        assert rig.jobs.snapshot()["last"]["at"] == T0 + offset


@pytest.mark.parametrize("drop_first", [False, True])
def test_late_unanswered_attempt_still_moves_the_time(rig, drop_first):
    def replace():
        if drop_first:
            rig.jobs.drop("front")
        rig.unlock(at=T0 - 1)

    rig.api.script = [during(rig, replace, answer("no_answer", T0))]
    rig.unlock(at=T0 - 5)
    rig.jobs.step()
    assert rig.saved()["job"]["last_unanswered_at"] == T0


def test_unanswered_attempt_after_drop_has_nothing_to_update(rig):
    rig.api.script = [during(rig, lambda: rig.jobs.drop("front"), RuntimeError())]
    rig.unlock()
    assert rig.jobs.step() is None
    assert rig.saved()["job"] is None


def test_drop_clears_the_job_without_a_message(rig):
    rig.unlock()
    rig.jobs.drop("back")
    assert rig.jobs.snapshot()["job"] is not None
    rig.jobs.drop("front")
    assert rig.jobs.snapshot() == {"job": None, "last": None, "message": None}
    assert rig.saved()["job"] is None
    assert rig.jobs.step() is None


# --- messages ---------------------------------------------------------------

def test_messages_still_trying_at_20_seconds(rig):
    rig.unlock()
    rig.clock.t = T0 + 19.9
    assert rig.jobs.snapshot()["message"] is None
    rig.clock.t = T0 + 20
    message = rig.jobs.snapshot()["message"]
    assert (message["kind"], message["lock_name"]) == ("still_trying", "Front Door Lock")
    assert rig.saved()["message"] == message
    rig.jobs.message_sent(message["id"])
    assert rig.take_message() is None  # at most once
    rig.restart()
    assert rig.take_message() is None


def test_messages_still_trying_is_raised_by_step_too(rig):
    rig.unlock()
    rig.step_at(20)
    assert rig.saved()["message"]["kind"] == "still_trying"


@pytest.mark.parametrize("restart", [False, True])
def test_messages_a_late_unlock_is_worked_on_for_10_seconds_first(rig, restart):
    rig.unlock(at=T0 - 100)
    if restart:
        rig.clock.t = T0 + 50
        rig.restart()
    taken_on = rig.clock.t
    rig.clock.t = taken_on + 9.9
    assert rig.take_message() is None
    rig.clock.t = taken_on + 10
    assert rig.take_message() == "still_trying"


def test_messages_never_still_trying_past_expiry(rig):
    rig.unlock(at=T0 - 895)
    rig.clock.t = T0 + 10
    assert rig.take_message() is None


@pytest.mark.parametrize("outcome", ["disarmed", "armed_again"])
def test_messages_after_still_trying(rig, outcome):
    rig.api.script = [outcome]
    rig.unlock()
    rig.clock.t = T0 + 20
    assert rig.take_message() == "still_trying"
    rig.jobs.step()
    assert rig.take_message() == outcome


@pytest.mark.parametrize("outcome", ["disarmed", "armed_again"])
def test_messages_none_for_a_quick_finish_and_an_older_one_stays(rig, outcome):
    rig.api.script = ["order_unknown", outcome]
    rig.unlock()
    rig.jobs.step()
    older = rig.jobs.snapshot()["message"]
    rig.clock.t = T0 + 5
    rig.unlock()
    rig.jobs.step()
    assert rig.jobs.snapshot()["message"] == older


def test_messages_order_unknown_and_expired_always(rig):
    rig.api.script = ["order_unknown"]
    rig.unlock()
    rig.jobs.step()
    first = rig.jobs.snapshot()["message"]
    assert first["kind"] == "order_unknown"
    rig.restart()
    rig.clock.t = T0 + 5
    rig.unlock()
    rig.step_at(905)
    second = rig.jobs.snapshot()["message"]
    assert second["kind"] == "expired" and second["id"] != first["id"]
    rig.jobs.message_sent(first["id"])
    assert rig.jobs.snapshot()["message"] == second
    rig.jobs.message_sent(second["id"])
    assert rig.saved()["message"] is None


def test_messages_that_still_trying_was_raised_survives_restart_and_replacement(rig):
    rig.unlock()
    rig.clock.t = T0 + 20
    assert rig.take_message() == "still_trying"
    rig.restart()
    rig.clock.t = T0 + 30
    rig.unlock()
    rig.clock.t = T0 + 60
    assert rig.take_message() is None
    rig.api.script = ["disarmed"]
    rig.jobs.step()
    assert rig.take_message() == "disarmed"


@pytest.mark.parametrize("sent", [False, True])
def test_messages_drop_after_still_trying_says_it_stopped(rig, sent):
    rig.api.script = ["order_unknown"]
    rig.unlock()
    rig.jobs.step()
    rig.clock.t = T0 + 5
    rig.unlock()
    rig.clock.t = T0 + 25
    still = rig.jobs.snapshot()["message"]
    assert still["kind"] == "still_trying"
    if sent:
        rig.jobs.message_sent(still["id"])
    rig.jobs.drop("front")
    message = rig.jobs.snapshot()["message"]
    assert (message["kind"], message["lock_name"]) == ("dropped", "Front Door Lock")
    assert message["id"] != still["id"]
    assert rig.saved()["message"] == message
    assert rig.outcome() == "order_unknown"  # dropping is not an outcome
    assert rig.restart().snapshot()["message"] == message


def test_messages_drop_of_a_job_that_inherited_still_trying(rig):
    rig.unlock()
    rig.clock.t = T0 + 20
    assert rig.take_message() == "still_trying"
    rig.unlock(at=T0 + 20, device="back", name="Back Door")
    rig.jobs.drop("back")
    message = rig.jobs.snapshot()["message"]
    assert (message["kind"], message["lock_name"]) == ("dropped", "Back Door")


def test_messages_drop_keeps_an_older_message(rig):
    rig.api.script = ["order_unknown"]
    rig.unlock()
    rig.jobs.step()
    older = rig.jobs.snapshot()["message"]
    assert older["kind"] == "order_unknown"
    rig.clock.t = T0 + 5
    rig.unlock()
    rig.jobs.drop("front")  # before still_trying is raised
    assert rig.jobs.snapshot()["job"] is None
    assert rig.jobs.snapshot()["message"] == older
    assert rig.saved()["message"] == older


# --- the Activity entry -----------------------------------------------------

def accepted(mode=3, attempt_at=T0):
    return {"outcome": "disarmed", "attempt_at": attempt_at,
            "state": {"ready": True, "mode": mode, "counter": 7, "heard_at": T0}}


@pytest.mark.parametrize("mode", [2, 3])
def test_activity_after_the_app_disarmed_an_armed_guard(rig, mode):
    rig.api.script = [accepted(mode)]
    rig.unlock()
    assert rig.jobs.take_activity() is None
    rig.jobs.step()
    assert rig.jobs.take_activity() == {"lock_name": "Front Door Lock", "slot": 2, "inside": False}
    assert rig.jobs.take_activity() is None  # once


@pytest.mark.parametrize("result", [
    accepted(mode=1),                  # it was already off
    accepted(attempt_at=None),         # found disarmed, nothing sent
    accepted(mode=None),
    {"outcome": "disarmed", "attempt_at": T0},
    {"outcome": "disarmed", "attempt_at": T0, "state": "odd"},
    {**accepted(), "outcome": "armed_again"},
    {**accepted(), "outcome": "order_unknown"},
])
def test_no_activity_unless_the_app_disarmed_it(rig, result):
    rig.api.script = [result]
    rig.unlock()
    rig.jobs.step()
    assert rig.outcome() == result["outcome"]
    assert rig.jobs.take_activity() is None


@pytest.mark.parametrize("during", [
    lambda rig: rig.unlock(device="back", name="Back Door", slot=5),
    lambda rig: rig.unlock(at=T0 + 3, slot=5),
    lambda rig: rig.jobs.drop("front"),
], ids=["another lock", "a later code", "unticked"])
def test_activity_names_the_unlock_that_was_sent_for(rig, during):
    def accept():
        during(rig)
        return accepted()
    rig.unlock(at=T0 - 5)
    rig.api.script = [accept]
    rig.jobs.step()
    assert rig.jobs.take_activity() == {"lock_name": "Front Door Lock", "slot": 2, "inside": False}


# --- unlocked from inside ---------------------------------------------------

@pytest.mark.parametrize("seen", [None, dict(mode=1), dict(mode=3), dict(alarm=True)])
def test_an_inside_unlock_needs_a_quiet_guard_armed_home(rig, seen):
    if seen is not None:
        rig.see(**seen)
    assert rig.inside() is False
    assert rig.jobs.step() is None
    snapshot = rig.jobs.snapshot()
    assert snapshot["job"] is None and snapshot["message"] is None and rig.api.requests == []


@pytest.mark.parametrize("seen, reason", [
    (None, "the app did not know the Guard's state"),
    (dict(mode=1), "the Guard was not armed Home"),
    (dict(alarm=True), "an alarm was running"),
    ("code", "a code unlock is under way"),
])
def test_an_ignored_inside_unlock_says_why(rig, seen, reason, caplog):
    caplog.set_level(logging.INFO, "sac.disarm_job")
    if seen == "code":
        rig.see()
        rig.unlock(at=T0 - 5)
    elif seen is not None:
        rig.see(**seen)
    rig.inside()
    line = caplog.records[-1]
    assert line.levelno == logging.INFO and line.getMessage().endswith(reason)


def test_an_inside_unlock_without_a_baseline_is_ignored(rig, caplog):
    caplog.set_level(logging.INFO, "sac.disarm_job")
    rig.clock.t = 800.0  # set back to before the counter was first seen
    rig.see()
    assert rig.history.guard_at(800.0) == (2, False) and rig.history.baseline(800.0) is None
    assert rig.inside() is False
    assert rig.jobs.step() is None and rig.api.requests == []
    snapshot = rig.jobs.snapshot()
    assert snapshot["job"] is None and snapshot["message"] is None
    assert caplog.records[-1].getMessage().endswith("the app did not know the Guard's arming history")


def test_an_inside_unlock_becomes_a_job(rig):
    rig.see()
    assert rig.inside() is True
    rig.api.script = [accepted(mode=2)]
    rig.jobs.step()
    assert rig.api.requests[0].inside is True
    assert rig.jobs.snapshot()["last"]["inside"] is True
    assert rig.jobs.take_activity() == {"lock_name": "Front Door Lock", "slot": None,
                                        "inside": True}


def test_countdown_after_the_unlock_does_not_stop_the_retry(rig):
    rig.see()
    rig.inside()
    rig.api.script = ["no_answer", answer("disarmed", attempt_at=T0 + 10)]
    rig.jobs.step()
    rig.clock.t += 10
    rig.see(alarm=True)
    rig.jobs.step()
    assert rig.jobs.snapshot()["last"]["outcome"] == "disarmed"


def test_a_code_within_two_seconds_of_the_knob_counts(rig):
    rig.see()
    rig.inside()
    rig.clock.t += 1
    assert rig.unlock() is True
    assert rig.jobs.snapshot()["job"]["inside"] is False


@pytest.mark.parametrize("offset", [-30, -1, 0])
def test_a_code_replaces_the_knob_whatever_their_order(rig, offset):
    rig.see()
    rig.inside()
    assert rig.unlock(at=T0 + offset) is True
    job = rig.jobs.snapshot()["job"]
    assert (job["inside"], job["at"]) == (False, T0 + offset)


def test_a_code_during_an_inside_attempt_goes_on_after_it(rig):
    rig.see()
    rig.inside(at=T0)
    rig.api.script = [during(rig, lambda: rig.unlock(at=T0 + 3), accepted(mode=2)), "disarmed"]
    assert rig.jobs.step() == 0
    assert rig.jobs.take_activity() == {"lock_name": "Front Door Lock", "slot": None,
                                        "inside": True}
    job = rig.jobs.snapshot()["job"]
    assert (job["inside"], job["at"], rig.outcome()) == (False, T0 + 3, None)
    rig.jobs.step()
    assert [(r.unlock_at, r.inside) for r in rig.api.requests] == [(T0, True), (T0 + 3, False)]
    last = rig.jobs.snapshot()["last"]
    assert (last["outcome"], last["inside"], last["slot"]) == ("disarmed", False, 2)


@pytest.mark.parametrize("outcome", ["armed_again", "order_unknown", "waiting"])
def test_the_end_of_an_inside_attempt_does_not_end_the_code_that_replaced_it(rig, outcome):
    rig.see()
    rig.inside()
    rig.api.script = [during(rig, lambda: rig.unlock(at=T0 - 1), outcome)]  # its report came late
    assert rig.jobs.step() == 0
    assert rig.outcome() is None and rig.jobs.snapshot()["job"]["inside"] is False
    rig.jobs.step()
    assert rig.api.requests[1].inside is False


def test_an_inside_attempt_without_an_answer_counts_for_the_code_that_replaced_it(rig):
    rig.see()
    rig.inside()
    rig.api.script = [during(rig, lambda: rig.unlock(at=T0 + 3), answer("no_answer", T0 + 1))]
    rig.jobs.step()
    assert rig.saved()["job"]["last_unanswered_at"] == T0 + 1
    rig.jobs.step()
    request = rig.api.requests[1]
    assert (request.inside, request.last_unanswered_at) == (False, T0 + 1)


def test_an_inside_job_dropped_during_its_attempt(rig):
    rig.see()
    rig.inside()
    rig.api.script = [during(rig, lambda: rig.jobs.drop("front", inside=True), accepted(mode=2))]
    assert rig.jobs.step() is None
    assert rig.jobs.take_activity() == {"lock_name": "Front Door Lock", "slot": None,
                                        "inside": True}
    assert rig.jobs.snapshot() == {"job": None, "last": None, "message": None}


def test_the_knob_never_replaces_a_code(rig):
    rig.see()
    rig.unlock()
    rig.clock.t += 5
    rig.see()
    assert rig.inside() is False
    assert rig.jobs.snapshot()["job"]["inside"] is False


def test_an_ignored_knob_turn_leaves_the_pending_one(rig):
    rig.see()
    rig.inside()
    job = rig.jobs.snapshot()["job"]
    rig.clock.t += 5
    rig.see(alarm=True)  # the door was opened
    assert rig.inside() is False
    assert rig.jobs.snapshot()["job"] == job


@pytest.mark.parametrize("inside", [False, True])
def test_only_the_setting_turned_off_drops_the_job(rig, inside):
    rig.see()
    assert (rig.inside() if inside else rig.unlock()) is True
    rig.jobs.drop("front", inside=not inside)
    assert rig.jobs.snapshot()["job"] is not None
    rig.jobs.drop("front", inside=inside)
    assert rig.jobs.snapshot()["job"] is None and rig.saved()["job"] is None


def test_an_inside_job_survives_a_restart(rig):
    rig.see()
    rig.inside()
    rig.restart()
    rig.jobs.step()
    assert [(r.unlock_at, r.inside) for r in rig.api.requests] == [(T0, True)]


@pytest.mark.parametrize("first", [dict(mode=2), dict(mode=1)], ids=["taken", "ignored"])
def test_the_same_knob_turn_is_handled_once(rig, first):
    rig.see(**first)
    rig.inside()
    job = rig.jobs.snapshot()["job"]
    rig.see()
    assert rig.inside(at=T0) is False
    assert rig.jobs.snapshot()["job"] == job
    rig.restart()
    rig.see()
    assert rig.inside(at=T0) is False
    assert rig.saved()["handled"] == [["front", T0, True]]


# --- saving and loading -----------------------------------------------------

class Disk:
    def __init__(self, monkeypatch):
        self.broken = True
        real = disarm_job._write_atomic

        def write(path, text):
            if self.broken:
                raise OSError("disk full at /secret")
            real(path, text)

        monkeypatch.setattr(disarm_job, "_write_atomic", write)


def test_save_failure_still_disarms(rig, monkeypatch, caplog):
    rig.unlock()  # on disk
    disk = Disk(monkeypatch)
    rig.api.script = ["disarmed"]
    assert rig.jobs.step() == 1  # not None while the finished job is unsaved
    assert len(rig.api.requests) == 1 and rig.outcome() == "disarmed"
    assert rig.saved()["job"] is not None
    assert "OSError" in caplog.text and "secret" not in caplog.text
    assert rig.jobs.step() == 1
    disk.broken = False
    assert rig.jobs.step() is None
    rig.restart()
    assert rig.jobs.snapshot()["job"] is None and rig.outcome() == "disarmed"


def test_save_failure_is_logged_once_and_so_is_the_recovery(rig, monkeypatch, caplog):
    caplog.set_level(logging.INFO, "sac.disarm_job")

    def lines(text):
        return [r.getMessage() for r in caplog.records if text in r.getMessage()]

    disk = Disk(monkeypatch)
    rig.api.script = ["disarmed"]
    rig.unlock()
    for _ in range(4):
        rig.jobs.step()
    assert len(lines("cannot save")) == 1 and lines("saved again") == []
    disk.broken = False
    rig.jobs.step()
    rig.unlock(at=T0 + 10)  # a later, working save says nothing
    assert len(lines("saved again")) == 1
    disk.broken = True
    rig.jobs.step()
    rig.unlock(at=T0 + 20)
    assert len(lines("cannot save")) == 2


def test_save_failure_on_submit_still_attempts(rig, monkeypatch):
    Disk(monkeypatch)
    assert rig.unlock() is True
    rig.jobs.step()
    assert len(rig.api.requests) == 1


def test_save_failure_outside_step_wakes_the_worker(rig, monkeypatch):
    rig.api.script = ["order_unknown"]
    rig.unlock()
    rig.jobs.step()
    disk = Disk(monkeypatch)
    rig.jobs._wake.clear()
    rig.jobs.message_sent(rig.jobs.snapshot()["message"]["id"])
    assert rig.jobs._wake.is_set()
    disk.broken = False
    assert rig.jobs.step() is None
    assert rig.saved()["message"] is None


def test_save_failure_in_step_does_not_wake_the_worker(rig, monkeypatch):
    rig.unlock()
    Disk(monkeypatch)
    rig.jobs._wake.clear()
    rig.clock.t = T0 + 20
    rig.jobs.step()
    assert not rig.jobs._wake.is_set()


GOOD_JOB = {"id": "a", "device_id": "front", "lock_name": "Door", "at": 1000.0, "slot": 2,
            "baseline": 7, "last_unanswered_at": None, "warned": False, "inside": False}
GOOD_LAST = {"lock_name": "Door", "slot": None, "at": 1.0, "outcome": "disarmed", "elapsed_s": 2,
             "inside": False}
GOOD_MESSAGE = {"id": "m", "kind": "expired", "lock_name": "Door"}
GOOD = {"job": GOOD_JOB, "last": GOOD_LAST, "handled": [["front", 1000.0, False]],
        "message": GOOD_MESSAGE}


def bad(section, **changes):
    return json.dumps({**GOOD, section: {**GOOD[section], **changes}})


def test_files_from_0_13_0_load(rig):
    rig.path.parent.mkdir(parents=True)
    rig.path.write_text(
        '{"job": {"id": "a", "device_id": "front", "lock_name": "Door", "at": 1000.0,'
        ' "slot": 2, "baseline": 7, "last_unanswered_at": null, "warned": false},'
        ' "last": {"lock_name": "Door", "slot": null, "at": 1.0, "outcome": "disarmed",'
        ' "elapsed_s": 2},'
        ' "handled": [["front", 1000.0]], "message": null}')
    snap = rig.restart().snapshot()
    assert snap["job"]["inside"] is False and snap["last"]["inside"] is False
    assert rig.unlock(at=1000.0) is False
    rig.jobs.step()
    assert [(r.unlock_at, r.inside) for r in rig.api.requests] == [(1000.0, False)]


def test_a_well_formed_file_is_loaded(rig):
    rig.path.parent.mkdir(parents=True)
    rig.path.write_text(json.dumps(GOOD))
    snap = rig.restart().snapshot()
    job = {**GOOD_JOB, "last_unanswered_at": T0}
    assert (snap["job"], snap["last"], snap["message"]) == (job, GOOD_LAST, GOOD_MESSAGE)
    assert rig.unlock(at=1000.0) is False


@pytest.mark.parametrize("text", [
    "", "{", "[]", "null", "{}", pytest.param("[" * 1_000_000, id="deep-nesting"), "\xff\xfe",
    json.dumps({**GOOD, "extra": 1}),
    json.dumps({**GOOD, "job": []}),
    json.dumps({**GOOD, "job": {k: v for k, v in GOOD_JOB.items() if k != "warned"}}),
    bad("job", id=1), bad("job", device_id=None), bad("job", lock_name=[]),
    bad("job", at=float("nan")), bad("job", at=True), bad("job", at=None), bad("job", at=10 ** 400),
    bad("job", slot="2"), bad("job", baseline=1.5), bad("job", baseline=False),
    bad("job", last_unanswered_at=float("inf")), bad("job", warned=0),
    bad("last", outcome="waiting"), bad("last", outcome=["disarmed"]), bad("last", elapsed_s=True),
    bad("message", kind={}), bad("message", id=None),
    bad("job", inside="yes"), bad("job", inside=0), bad("last", inside="yes"),
    json.dumps({**GOOD, "handled": {}}), json.dumps({**GOOD, "handled": [["front"]]}),
    json.dumps({**GOOD, "handled": [["front", True]]}), json.dumps({**GOOD, "handled": [[1, 1]]}),
    json.dumps({**GOOD, "handled": [["front", True, False]]}),
    json.dumps({**GOOD, "handled": [[1, 1, False]]}),
    json.dumps({**GOOD, "handled": [["front", 1000.0, "yes"]]}),
    json.dumps({**GOOD, "handled": [["front", 1000.0, 0]]}),
    json.dumps({**GOOD, "handled": ["ab"]}), json.dumps({**GOOD, "handled": "ab"}),
])
def test_a_malformed_file_counts_as_empty(rig, text, caplog):
    rig.path.parent.mkdir(parents=True)
    rig.path.write_bytes(text.encode("latin-1"))
    assert rig.restart().snapshot() == {"job": None, "last": None, "message": None}
    assert "cannot read the disarm job" in caplog.text


def test_a_missing_file_is_empty_without_a_warning(rig, caplog):
    assert rig.restart().snapshot() == {"job": None, "last": None, "message": None}
    assert caplog.text == ""


def test_the_log_has_start_changes_and_end_only(rig, caplog):
    caplog.set_level(logging.INFO, "sac.disarm_job")
    rig.api.script = ["waiting", "waiting", GuardApiError(0, "private"),
                      GuardApiError(0, "private"), "disarmed"]
    rig.unlock()
    for i in range(5):
        rig.step_at(i)
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 4, lines  # start, waiting, no answer, end
    assert "Front Door Lock" in lines[0] and "disarmed" in lines[-1]
    assert "private" not in caplog.text


# --- threads ----------------------------------------------------------------

def run(rig):
    threading.Thread(target=rig.jobs.run_forever, daemon=True).start()


def blocked(rig, result):
    """An API item that waits for `release`."""
    started, release = threading.Event(), threading.Event()

    def item():
        started.set()
        assert release.wait(TIMEOUT)
        return result

    return item, started, release


def test_submit_and_snapshot_do_not_wait_for_an_attempt(rig):
    item, started, release = blocked(rig, "waiting")
    rig.api.script = [item]
    rig.unlock()
    run(rig)
    assert started.wait(TIMEOUT)
    done = threading.Event()

    def other():
        rig.clock.t = T0 + 20
        assert rig.jobs.snapshot()["message"]["kind"] == "still_trying"
        rig.unlock()
        rig.jobs.drop("front")
        done.set()

    threading.Thread(target=other, daemon=True).start()
    try:
        assert done.wait(TIMEOUT)
    finally:
        release.set()


def test_submit_during_an_attempt_starts_the_next_at_once(rig):
    item, started, release = blocked(rig, "waiting")
    second = threading.Event()
    rig.api.script = [item, lambda: second.set() or "disarmed"]
    run(rig)  # idle: submit has to wake it
    rig.unlock()
    assert started.wait(TIMEOUT)
    rig.clock.t = T0 + 5
    rig.unlock()
    release.set()
    assert second.wait(TIMEOUT)  # the clock stands still, so no retry would be due


def test_a_wake_during_a_step_is_not_lost(rig):
    second = threading.Event()
    real = rig.jobs.step
    calls = []

    def step():
        calls.append(1)
        if len(calls) == 1:
            real()
            rig.unlock()  # after the step found nothing, before the wait
            return None
        second.set()
        return None

    rig.jobs.step = step
    run(rig)
    assert second.wait(TIMEOUT)


def test_an_error_in_step_does_not_stop_the_worker(rig, monkeypatch, caplog):
    monkeypatch.setattr(disarm_job, "ERROR_WAIT_S", 0.01)
    again = threading.Event()
    calls = []

    def step():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("private")
        again.set()
        return None

    rig.jobs.step = step
    run(rig)
    assert again.wait(TIMEOUT)
    assert "RuntimeError" in caplog.text and "private" not in caplog.text


class Stop(BaseException):
    """Ends run_forever, which catches Exception only."""


class RecordingWake:
    def __init__(self):
        self.waits = []

    def clear(self):
        pass

    set = clear

    def wait(self, timeout=None):
        self.waits.append(timeout)
        raise Stop


def test_the_worker_waits_after_an_error_instead_of_spinning(rig):
    def step():
        raise RuntimeError

    rig.jobs.step = step
    rig.jobs._wake = wake = RecordingWake()
    with pytest.raises(Stop):
        rig.jobs.run_forever()
    assert wake.waits == [disarm_job.ERROR_WAIT_S] and wake.waits[0] > 0
