import json
import stat
import threading

import pytest

from sac_controller import jobs as mod
from sac_controller.jobs import Busy, Hardware, JobFailed, Jobs


def now(fn, *args):
    fn(*args)


def make(layout, spawn=now):
    return Jobs(layout, spawn=spawn, clock=lambda: 1_800_000_000.0)


def test_a_job_from_start_to_end(layout):
    seen = []

    def work(job):
        job.step("one", "running")
        seen.append(jobs.latest()["steps"][0]["state"])
        job.step("one", "done", "fine")
        job.log(["a line"])
        return "succeeded"

    jobs = make(layout)
    answer = jobs.start("enrol", ("one", "two"), work)
    assert answer == {
        "id": answer["id"], "kind": "enrol", "state": "succeeded", "error": None, "result": None, "log": ["a line"],
        "steps": [{"name": "one", "state": "done", "detail": "fine"},
                  {"name": "two", "state": "pending", "detail": ""}],
        "started_at": "2027-01-15T08:00:00Z", "finished_at": "2027-01-15T08:00:00Z", "attached": False}
    assert seen == ["running"]
    assert jobs.get(answer["id"])["log"] == ["a line"] and "log" not in jobs.latest()
    assert jobs.get("j-other") is None


def test_the_same_kind_attaches_and_another_is_busy(layout):
    waiting = []
    jobs = make(layout, spawn=lambda *a: waiting.append(a))
    first = jobs.start("enrol", ("s",), lambda job: "succeeded")
    second = jobs.start("enrol", ("s",), lambda job: pytest.fail("must not run"))
    assert second["attached"] is True and second["id"] == first["id"] and len(waiting) == 1
    assert jobs.attach("enrol")["attached"] is True
    for call in (lambda: jobs.start("finish_setup", ("s",), None), lambda: jobs.attach("finish_setup")):
        with pytest.raises(Busy) as err:
            call()
        assert err.value.job == first["id"] and err.value.code == "busy"
    fn, *args = waiting[0]
    fn(*args)
    assert jobs.attach("finish_setup") is None


@pytest.mark.parametrize("error,want", [
    (JobFailed("enrol_failed", "connect: AB12CD"), {"code": "enrol_failed", "message": "connect: ****"}),
    (RuntimeError("AB12CD"), {"code": "failed", "message": "RuntimeError"}),
])
def test_failures(layout, error, want):
    def work(job):
        raise error
    answer = make(layout).start("enrol", ("s",), work, secrets=("AB12CD",))
    assert (answer["state"], answer["error"]) == ("failed", want)


def test_secrets_are_removed_everywhere(layout, caplog):
    def work(job):
        job.step("s", "running", "got 482915")
        job.log(["key Ab12Cd"])
        raise JobFailed("x", "482915 ab12cd")
    jobs = make(layout)
    answer = jobs.start("enrol", ("s",), work, secrets=("482915", "AB12CD", ""))
    text = (json.dumps(answer) + layout.jobs_file.read_text() + caplog.text).lower()
    assert "482915" not in text and "ab12cd" not in text
    assert stat.S_IMODE(layout.jobs_file.stat().st_mode) == 0o600


def test_a_restart_ends_a_running_job(layout):
    jobs = make(layout, spawn=lambda fn, job, work: job.step("a", "running"))
    first = jobs.start("enrol", ("a", "b"), None)
    again = make(layout)
    job = again.latest()
    assert job["id"] == first["id"] and job["state"] == "failed" and job["error"]["code"] == "interrupted"
    assert [s["state"] for s in job["steps"]] == ["failed", "pending"]
    assert again.attach("finish_setup") is None  # and nothing is blocked


def test_latest_is_the_one_started_last_also_after_a_restart(layout):
    jobs = make(layout)
    for kind in ("enrol", "finish_setup", "enrol"):  # all in the same second
        jobs.start(kind, ("s",), lambda job: "succeeded")
    assert jobs.latest()["kind"] == "enrol" == make(layout).latest()["kind"]


@pytest.mark.parametrize("text", ["", "{", "{}", "[1]", '[{"kind": "enrol"}]', "null"])
def test_a_damaged_file_is_no_jobs(layout, text):
    layout.jobs_file.parent.mkdir(parents=True)
    layout.jobs_file.write_text(text)
    assert make(layout).latest() is None


def test_a_full_disk_does_not_stop_a_job(layout, monkeypatch):
    def full(*a):
        raise OSError
    monkeypatch.setattr(mod, "write_private_json", full)
    assert make(layout).start("enrol", ("s",), lambda job: "succeeded")["state"] == "succeeded"


def test_a_job_goes_before_the_next_push():
    hardware, order = Hardware(), []
    assert hardware.try_push() is True
    assert hardware.wanted() is False and hardware.try_push() is False
    started, release = threading.Event(), threading.Event()

    def job():
        with hardware.job():
            order.append("job")
            started.set()
            release.wait(5)

    thread = threading.Thread(target=job, daemon=True)
    thread.start()
    while not hardware.wanted():
        pass
    assert order == []  # it waits for the push to end
    hardware.push_done()
    assert started.wait(5) and hardware.try_push() is False
    release.set()
    thread.join(5)
    assert hardware.wanted() is False and hardware.try_push() is True


def test_an_error_in_a_job_frees_the_hardware():
    hardware = Hardware()
    with pytest.raises(ZeroDivisionError):
        with hardware.job():
            1 / 0
    assert hardware.try_push() is True
