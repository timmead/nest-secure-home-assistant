import json

import pytest

from sac_controller import finish_setup, provisioning
from sac_controller.controller import InvalidRequest, NotReady
from sac_controller.guard_api import GuardApiError
from sac_controller.provisioning import Provisioning

PIN = "482915"


class FakeApi:
    def __init__(self, layout, *, users=None, fail=None):
        self.layout, self.users, self.fail, self.calls = layout, list(users or []), fail or {}, []

    def _maybe_fail(self, name):
        if name in self.fail:
            raise self.fail[name]

    def put_settings(self, tz):
        self.calls.append(("settings", tz))
        self._maybe_fail("settings")
        self.layout.settings_file.parent.mkdir(parents=True, exist_ok=True)
        raw = json.loads(self.layout.settings_file.read_text()) if self.layout.settings_file.exists() else {}
        self.layout.settings_file.write_text(json.dumps({**raw, "timezone_name": tz, "users": self.users}))
        return {"timezone_name": tz}

    def sync_fabric_secret(self):
        self.calls.append(("fabric_secret",))
        self._maybe_fail("fabric_secret")
        raw = json.loads(self.layout.settings_file.read_text())
        self.layout.settings_file.write_text(json.dumps({**raw, "fabric_secret_hex": "ab" * 36}))
        return {"ok": True}

    def list_users(self):
        return list(self.users)

    def create_user(self, name, pin, role):
        self.calls.append(("owner", name, role))
        self._maybe_fail("owner")
        self.users.append({"name": name, "role": role, "pin": pin})
        raw = json.loads(self.layout.settings_file.read_text())
        self.layout.settings_file.write_text(json.dumps({**raw, "users": self.users}))
        return {"user": {"name": name, "role": role}}


def enrolled(layout):
    provisioning.save(layout, Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.42"))
    provisioning.mark_enrolled(layout)


def make(layout, api, tz="Australia/Sydney"):
    return finish_setup.FinishSetup(layout, api, timezone=lambda: tz, spawn=lambda fn, *a: fn(*a))


def test_runs_all_steps_in_order(layout):
    enrolled(layout)
    api = FakeApi(layout)
    job = make(layout, api)
    job.start(" Tim ", PIN)
    s = job.status()
    assert s["state"] == "succeeded"
    assert [(st["name"], st["state"]) for st in s["steps"]] == [
        ("settings", "done"), ("fabric_secret", "done"), ("owner", "done")]
    assert api.calls == [("settings", "Australia/Sydney"), ("fabric_secret",), ("owner", "Tim", "Owner")]
    assert s["checklist"]["settings_saved"] and s["checklist"]["fabric_secret"] and s["checklist"]["owner"]
    assert PIN not in json.dumps(s)


def test_is_idempotent_on_rerun(layout):
    enrolled(layout)
    api = FakeApi(layout)
    make(layout, api).start("Tim", PIN)
    api.calls.clear()
    job = make(layout, api)
    job.start("Tim", PIN)
    states = {st["name"]: st["state"] for st in job.status()["steps"]}
    assert states == {"settings": "done", "fabric_secret": "skipped", "owner": "skipped"}
    assert api.calls == [("settings", "Australia/Sydney")]


def test_time_zone_unchanged_when_unknown(layout):
    enrolled(layout)
    api = FakeApi(layout)
    job = make(layout, api, tz=None)
    job.start("Tim", PIN)
    assert api.calls[0] == ("settings", None)
    assert job.status()["steps"][0]["detail"] == "Time zone unchanged"


def test_stops_at_first_failure_and_keeps_upstream_message(layout):
    enrolled(layout)
    api = FakeApi(layout, fail={"fabric_secret": GuardApiError(502, "TimeoutError: Timed out waking Guard")})
    job = make(layout, api)
    job.start("Tim", PIN)
    s = job.status()
    assert s["state"] == "failed"
    assert [(st["name"], st["state"]) for st in s["steps"]] == [
        ("settings", "done"), ("fabric_secret", "failed"), ("owner", "pending")]
    assert "Timed out waking Guard" in s["steps"][1]["detail"]
    assert ("owner", "Tim", "Owner") not in api.calls


def test_unexpected_exception_fails_the_step(layout):
    enrolled(layout)
    job = make(layout, FakeApi(layout, fail={"settings": RuntimeError("boom")}))
    job.start("Tim", PIN)
    assert job.status()["steps"][0] == {"name": "settings", "state": "failed", "detail": "RuntimeError: boom"}


@pytest.mark.parametrize("name,pin", [("", PIN), ("x" * 33, PIN), ("Tim", "123"), ("Tim", "123456789"),
                                      ("Tim", "12a4"), ("Tim", "١٢٣٤")])
def test_validates_input_without_echoing_pin(layout, name, pin):
    enrolled(layout)
    with pytest.raises(InvalidRequest) as err:
        make(layout, FakeApi(layout)).start(name, pin)
    assert pin not in str(err.value)


def test_requires_enrolment(layout):
    provisioning.save(layout, Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.42"))
    with pytest.raises(NotReady):
        make(layout, FakeApi(layout)).start("Tim", PIN)


def test_one_job_at_a_time(layout):
    enrolled(layout)
    pending = []
    job = finish_setup.FinishSetup(layout, FakeApi(layout), timezone=lambda: "UTC",
                                   spawn=lambda fn, *a: pending.append((fn, a)))
    job.start("Tim", PIN)
    with pytest.raises(finish_setup.SetupBusy):
        job.start("Tim", PIN)


def test_checklist_reads_settings_push(layout):
    assert finish_setup.checklist(layout) == {
        "settings_saved": False, "fabric_secret": False, "owner": False,
        "config_done": None, "pincodes_configured": None, "settings_ack": None,
        "settings_accepted": None}
    layout.state_file.parent.mkdir(parents=True, exist_ok=True)
    layout.state_file.write_text(json.dumps({"settings_push": {
        "config_done": True, "pincodes_configured": False,
        "ack_profile": "0x00000000", "ack_code": "0x0000"}}))
    layout.settings_file.parent.mkdir(parents=True, exist_ok=True)
    layout.settings_file.write_text(json.dumps({"users": [{"role": "owner"}]}))
    c = finish_setup.checklist(layout)
    assert c["settings_saved"] and c["owner"] and not c["fabric_secret"]
    assert c["config_done"] is True and c["pincodes_configured"] is False
    assert c["settings_ack"] == "0x00000000:0x0000"


def write_state(layout, ack_profile="0x00000000", ack_code="0x0000", secret="ab" * 36, owner=True):
    layout.state_file.parent.mkdir(parents=True, exist_ok=True)
    layout.state_file.write_text(json.dumps({"settings_push": {
        "config_done": True, "pincodes_configured": True,
        "ack_profile": ack_profile, "ack_code": ack_code}}))
    raw = {"users": [{"role": "owner"}] if owner else []}
    if secret is not None:
        raw["fabric_secret_hex"] = secret
    layout.settings_file.parent.mkdir(parents=True, exist_ok=True)
    layout.settings_file.write_text(json.dumps(raw))


def test_checklist_all_accepted(layout):
    write_state(layout)
    c = finish_setup.checklist(layout)
    assert c["settings_accepted"] is True and c["config_done"] is True and c["pincodes_configured"] is True


def test_checklist_rejected_ack_is_not_done(layout):
    write_state(layout, ack_code="0x0001")
    c = finish_setup.checklist(layout)
    assert c["settings_accepted"] is False
    assert c["config_done"] is False and c["pincodes_configured"] is False


def test_checklist_no_secret_means_pincodes_not_configured(layout):
    write_state(layout, secret=None)
    assert finish_setup.checklist(layout)["pincodes_configured"] is False
    write_state(layout, owner=False)
    assert finish_setup.checklist(layout)["pincodes_configured"] is False


def test_checklist_secret_must_be_72_hex(layout):
    write_state(layout, secret="zz" * 36)
    assert finish_setup.checklist(layout)["fabric_secret"] is False
    write_state(layout, secret="AB" * 36)
    assert finish_setup.checklist(layout)["fabric_secret"] is False


def test_pin_is_redacted_from_failure_details(layout):
    enrolled(layout)
    api = FakeApi(layout, fail={"owner": GuardApiError(500, f"bad {PIN} here")})
    job = make(layout, api)
    job.start("Tim", PIN)
    s = job.status()
    assert s["state"] == "failed"
    assert PIN not in json.dumps(s) and "****" in s["steps"][2]["detail"]


def test_pin_is_redacted_from_unexpected_errors(layout):
    enrolled(layout)
    job = make(layout, FakeApi(layout, fail={"owner": RuntimeError(f"oops {PIN}")}))
    job.start("Tim", PIN)
    assert PIN not in json.dumps(job.status())


def test_owner_with_dict_key_1_counts(layout):
    write_state(layout, owner=False)
    raw = json.loads(layout.settings_file.read_text())
    raw["users"] = [{"name": "A", "role": "guest", "dict_key": 1}]
    layout.settings_file.write_text(json.dumps(raw))
    assert finish_setup.checklist(layout)["owner"] is True
    enrolled(layout)
    api = FakeApi(layout, users=raw["users"])
    job = make(layout, api)
    job.start("Tim", PIN)
    assert job.status()["steps"][2]["state"] == "skipped"


def test_busy_reported_before_validation(layout):
    enrolled(layout)
    job = finish_setup.FinishSetup(layout, FakeApi(layout), timezone=lambda: "UTC",
                                   spawn=lambda fn, *a: None)
    job.start("Tim", PIN)
    with pytest.raises(finish_setup.SetupBusy):
        job.start("", "")


def test_rerun_without_passcode_when_owner_exists(layout):
    enrolled(layout)
    api = FakeApi(layout)
    make(layout, api).start("Tim", PIN)
    api.calls.clear()
    job = make(layout, api)
    job.start("", "")
    assert job.status()["state"] == "succeeded"
    assert api.calls == [("settings", "Australia/Sydney")]


def test_empty_passcode_rejected_without_owner(layout):
    enrolled(layout)
    with pytest.raises(InvalidRequest):
        make(layout, FakeApi(layout)).start("Tim", "")


def test_name_containing_the_pin_is_redacted(layout):
    enrolled(layout)
    job = make(layout, FakeApi(layout))
    job.start(f"Tim {PIN}", PIN)
    assert PIN not in json.dumps(job.status())
