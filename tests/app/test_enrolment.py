import json
import subprocess

import pytest

from sac_controller import enrolment, provisioning
from sac_controller.controller import InvalidRequest, NotReady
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


def make(layout, child):
    return enrolment.Enrolment(layout, run_child=child, spawn=lambda fn, *a: fn(*a),
                               clock=iter(range(100, 200)).__next__)


def test_success(layout):
    provisioned(layout)
    child = Child()
    e = make(layout, child)
    assert e.status() == {"state": "idle"}
    e.start(" 192.168.1.159 ", "ab12cd")
    s = e.status()
    assert s["state"] == "succeeded" and s["guard_ip"] == "192.168.1.159"
    assert s["result"]["ok"] is True and s["result"]["exit_code"] == 0
    assert s["result"]["log_tail"] == ["weave: connecting"]
    assert child.calls == [("192.168.1.159", "AB12CD")]
    assert provisioning.load_guard_ip(layout) == "192.168.1.159"
    assert "NSR_GUARD_IP=192.168.1.159" in layout.nsr_env_file.read_text()
    assert "AB12CD" not in json.dumps(s)


def test_failure_keeps_child_result(layout):
    provisioned(layout)
    out = "boom\n" + json.dumps({"ok": False, "stage": "connect", "error": "RuntimeError: x"})
    e = make(layout, Child(rc=1, out=out))
    e.start("192.168.1.159", "AB12CD")
    s = e.status()
    assert s["state"] == "failed" and s["result"]["stage"] == "connect"
    assert s["result"]["exit_code"] == 1


def test_unparseable_output(layout):
    provisioned(layout)
    e = make(layout, Child(rc=-11, out="Segmentation fault\n"))
    e.start("192.168.1.159", "AB12CD")
    r = e.status()["result"]
    assert r["ok"] is False and r["stage"] == "child" and "-11" in r["error"]
    assert r["log_tail"] == ["Segmentation fault"]


def test_timeout(layout):
    provisioned(layout)
    e = make(layout, Child(exc=subprocess.TimeoutExpired("enroll_child", 150, output=b"waking\n")))
    e.start("192.168.1.159", "AB12CD")
    r = e.status()["result"]
    assert r["stage"] == "timeout" and r["log_tail"] == ["waking"]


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


def test_one_job_at_a_time(layout):
    provisioned(layout)
    pending = []
    e = enrolment.Enrolment(layout, run_child=Child(), spawn=lambda fn, *a: pending.append((fn, a)),
                            clock=lambda: 1.0)
    e.start("192.168.1.159", "AB12CD")
    assert e.status()["state"] == "running"
    with pytest.raises(enrolment.EnrolmentBusy):
        e.start("192.168.1.159", "AB12CD")
    fn, a = pending.pop()
    fn(*a)
    assert e.status()["state"] == "succeeded"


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


def test_key_is_redacted_from_output_in_any_case(layout):
    provisioned(layout)
    out = "got key ab12cd and AB12CD\n" + json.dumps(
        {"ok": False, "stage": "connect", "error": "bad code Ab12Cd"})
    e = make(layout, Child(rc=1, out=out))
    e.start("192.168.1.159", "AB12CD")
    blob = json.dumps(e.status()).lower()
    assert "ab12cd" not in blob and "******" in blob


def test_key_is_redacted_on_timeout_and_exception(layout):
    provisioned(layout)
    e = make(layout, Child(exc=subprocess.TimeoutExpired("c", 150, output=b"key ab12cd\n")))
    e.start("192.168.1.159", "AB12CD")
    assert "ab12cd" not in json.dumps(e.status()).lower()
    e2 = make(layout, Child(exc=RuntimeError("oops AB12CD")))
    e2.start("192.168.1.159", "AB12CD")
    assert "ab12cd" not in json.dumps(e2.status()).lower()


def test_log_tail_keeps_200_lines():
    assert enrolment.LOG_TAIL_LINES == 200
