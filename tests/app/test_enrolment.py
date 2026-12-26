import json
import subprocess

import pytest

from sac_controller import enrolment, provisioning
from sac_controller.controller import InvalidRequest, NotReady
from sac_controller.jobs import Hardware, Jobs
from sac_controller.provisioning import Provisioning


def provisioned(layout):
    provisioning.save(layout, Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.20"))


class Child:
    def __init__(self, rc=0, out=None, exc=None):
        self.rc, self.exc, self.calls = rc, exc, []
        self.out = out if out is not None else "weave: connecting\n" + json.dumps(
            {"ok": True, "stage": "done", "error": None})

    def __call__(self, ip, key):
        self.calls.append((ip, key))
        if self.exc:
            raise self.exc
        return self.rc, self.out


def make(layout, child, spawn=lambda fn, *a: fn(*a), hardware=None):
    return enrolment.Enrolment(layout, Jobs(layout, spawn=spawn), hardware or Hardware(), run_child=child)


def test_success(layout):
    provisioned(layout)
    child = Child()
    job = make(layout, child).start(" 192.168.1.159 ", "ab12cd")
    assert job["state"] == "succeeded" and job["error"] is None and job["log"] == ["weave: connecting"]
    assert child.calls == [("192.168.1.159", "AB12CD")]
    assert provisioning.load_guard_ip(layout) == "192.168.1.159"
    assert "NSR_GUARD_IP=192.168.1.159" in layout.nsr_env_file.read_text()
    assert "AB12CD" not in json.dumps(job)


def test_failure_keeps_the_childs_result(layout):
    provisioned(layout)
    out = "boom\n" + json.dumps({"ok": False, "stage": "connect", "error": "RuntimeError: x"})
    job = make(layout, Child(rc=1, out=out)).start("192.168.1.159", "AB12CD")
    assert job["state"] == "failed" and job["log"] == ["boom"]
    assert job["error"] == {"code": "enrol_failed", "message": "connect: RuntimeError: x"}
    assert job["steps"] == [{"name": "enrol", "state": "failed", "detail": "connect: RuntimeError: x"}]


def test_unparseable_output(layout):
    provisioned(layout)
    job = make(layout, Child(rc=-11, out="Segmentation fault\n")).start("192.168.1.159", "AB12CD")
    assert job["error"]["message"].startswith("child: ") and "-11" in job["error"]["message"]
    assert job["log"] == ["Segmentation fault"]


def test_timeout(layout):
    provisioned(layout)
    child = Child(exc=subprocess.TimeoutExpired("enroll_child", 150, output=b"waking\n"))
    job = make(layout, child).start("192.168.1.159", "AB12CD")
    assert job["error"]["message"].startswith("timeout: ") and job["log"] == ["waking"]


def test_it_holds_the_hardware_only_while_it_runs(layout):
    provisioned(layout)
    hardware, seen = Hardware(), []

    def child(ip, key):
        seen.append(hardware.wanted())
        return 0, '{"ok": true}'
    make(layout, child, hardware=hardware).start("192.168.1.159", "AB12CD")
    assert seen == [True] and hardware.wanted() is False


@pytest.mark.parametrize("ip", ["", "guard.local", "127.0.0.1", "8.8.8.8", "192.168.1.300", "fe80::1"])
def test_rejects_bad_ip(layout, ip):
    provisioned(layout)
    with pytest.raises(InvalidRequest):
        make(layout, Child()).start(ip, "AB12CD")


@pytest.mark.parametrize("key", ["", "ABC", "AB12CD7", "AB-2CD"])
def test_rejects_bad_key(layout, key):
    provisioned(layout)
    with pytest.raises(InvalidRequest) as err:
        make(layout, Child()).start("192.168.1.159", key)
    assert key not in str(err.value) or key == ""


def test_requires_provisioning(layout):
    with pytest.raises(NotReady):
        make(layout, Child()).start("192.168.1.159", "AB12CD")


def test_refuses_when_enrolled(layout):
    provisioned(layout)
    provisioning.mark_enrolled(layout)
    with pytest.raises(enrolment.AlreadyEnrolled):
        make(layout, Child()).start("192.168.1.159", "AB12CD")


def test_a_second_start_joins_the_first(layout):
    provisioned(layout)
    e = make(layout, Child(), spawn=lambda *a: None)
    first = e.start("192.168.1.159", "AB12CD")
    second = e.start("not even an address", "")  # ignored, so not checked either
    assert second["attached"] is True and second["id"] == first["id"]


def test_subprocess_child_passes_key_on_stdin(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, **kw)
        return subprocess.CompletedProcess(argv, 0, stdout="{}\n")

    monkeypatch.setattr(enrolment.subprocess, "run", fake_run)
    assert enrolment.subprocess_child("192.168.1.159", "AB12CD") == (0, "{}\n")
    assert "AB12CD" not in " ".join(seen["argv"])
    assert seen["input"] == "AB12CD\n"
    assert seen["argv"][-2:] == ["--guard-ip", "192.168.1.159"]
    assert seen["timeout"] == enrolment.CHILD_TIMEOUT_S
    assert seen["errors"] == "replace"


def test_key_is_redacted_in_any_case(layout):
    provisioned(layout)
    out = "got key ab12cd and AB12CD\n" + json.dumps(
        {"ok": False, "stage": "connect", "error": "bad code Ab12Cd"})
    for child in (Child(rc=1, out=out), Child(exc=RuntimeError("oops AB12CD")),
                  Child(exc=subprocess.TimeoutExpired("c", 150, output=b"key ab12cd\n"))):
        text = json.dumps(make(layout, child).start("192.168.1.159", "AB12CD")).lower()
        assert "ab12cd" not in text and "****" in text


def test_log_tail_keeps_200_lines():
    assert enrolment.LOG_TAIL_LINES == 200
