import json

import pytest

from sac_controller import finish_setup, provisioning, settings_push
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


ALL_NAMES = tuple(name for name, _ in settings_push.STAGES)


def push_result(accepted, refused=None, detail="Guard answered 0x0000000b:0x0020"):
    """A scripted SettingsPush result: stages up to `accepted` pass, `refused` fails."""
    upto = ALL_NAMES.index(accepted) if accepted else -1
    stages = []
    for i, name in enumerate(ALL_NAMES):
        if i <= upto:
            stages.append({"stage": name, "state": "accepted", "detail": ""})
        elif name == refused:
            stages.append({"stage": name, "state": "refused", "detail": detail})
        else:
            stages.append({"stage": name, "state": "skipped", "detail": ""})
    complete = accepted == ALL_NAMES[-1]
    core = accepted if accepted in ("setup_complete", "app_keys", "passcodes") else (
        "passcodes" if accepted else None)
    return {"stages": stages, "accepted": core, "complete": complete, "live_after": True,
            "finished_at": 1}


class FakePush:
    def __init__(self, result, seen=None, boom=None):
        self.result, self.seen, self.boom = result, seen, boom

    def run(self, on_progress=lambda stages: None):
        on_progress([dict(s) for s in self.result["stages"]])
        if self.seen is not None:
            self.seen()
        if self.boom:
            raise self.boom
        return self.result


def make(layout, api, tz="Australia/Sydney", push=None):
    push = push or FakePush(push_result(ALL_NAMES[-1]))
    return finish_setup.FinishSetup(layout, api, timezone=lambda: tz, spawn=lambda fn, *a: fn(*a),
                                    push_factory=lambda: push)


def test_runs_all_steps_in_order(layout):
    enrolled(layout)
    api = FakeApi(layout)
    job = make(layout, api)
    job.start(" Tim ", PIN)
    s = job.status()
    assert s["state"] == "succeeded"
    assert [(st["name"], st["state"]) for st in s["steps"]] == [
        ("settings", "done"), ("fabric_secret", "done"), ("owner", "done"), ("send", "done")]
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
    assert states == {"settings": "done", "fabric_secret": "skipped", "owner": "skipped",
                      "send": "done"}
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
        ("settings", "done"), ("fabric_secret", "failed"), ("owner", "pending"),
        ("send", "pending")]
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
                                   spawn=lambda fn, *a: pending.append((fn, a)),
                                   push_factory=lambda: FakePush(push_result(ALL_NAMES[-1])))
    job.start("Tim", PIN)
    with pytest.raises(finish_setup.SetupBusy):
        job.start("Tim", PIN)


def write_result(layout, result):
    layout.push_result_file.parent.mkdir(parents=True, exist_ok=True)
    layout.push_result_file.write_text(json.dumps(result))


def write_files(layout, secret="ab" * 36, owner=True):
    raw = {"users": [{"role": "owner"}] if owner else []}
    if secret is not None:
        raw["fabric_secret_hex"] = secret
    layout.settings_file.parent.mkdir(parents=True, exist_ok=True)
    layout.settings_file.write_text(json.dumps(raw))


def test_checklist_without_a_push_result_is_unknown(layout):
    assert finish_setup.checklist(layout) == {
        "settings_saved": False, "fabric_secret": False, "owner": False,
        "config_done": None, "pincodes_configured": None, "settings_ack": None,
        "settings_accepted": None}


def test_checklist_reads_push_result(layout):
    write_files(layout)
    write_result(layout, push_result(ALL_NAMES[-1]))
    c = finish_setup.checklist(layout)
    assert c["config_done"] is True and c["pincodes_configured"] is True
    assert c["settings_accepted"] is True and c["settings_ack"] == "0x00000000:0x0000"
    assert c["settings_saved"] and c["owner"] and c["fabric_secret"]

    write_result(layout, push_result("app_keys", refused="passcodes"))
    c = finish_setup.checklist(layout)
    assert c["config_done"] is True and c["pincodes_configured"] is False
    assert c["settings_accepted"] is False
    assert c["settings_ack"] == "Guard answered 0x0000000b:0x0020"

    write_result(layout, push_result("passcodes", refused="time_zone"))
    c = finish_setup.checklist(layout)
    assert c["pincodes_configured"] is True and c["settings_accepted"] is False

    write_result(layout, push_result(None, refused="setup_complete"))
    c = finish_setup.checklist(layout)
    assert c["config_done"] is False and c["pincodes_configured"] is False
    assert c["settings_accepted"] is False


def test_checklist_secret_must_be_72_hex(layout):
    write_files(layout, secret="zz" * 36)
    assert finish_setup.checklist(layout)["fabric_secret"] is False
    write_files(layout, secret="AB" * 36)
    assert finish_setup.checklist(layout)["fabric_secret"] is False


def test_send_step_runs_push_and_reports_partial(layout):
    enrolled(layout)
    job = make(layout, FakeApi(layout), push=FakePush(push_result("setup_complete", refused="app_keys")))
    job.start("Tim", PIN)
    s = job.status()
    assert s["state"] == "partial"
    assert job.push_running() is False
    assert s["steps"][3] == {"name": "send", "state": "partial",
                             "detail": "setup_complete accepted; app_keys: Guard answered 0x0000000b:0x0020"}
    assert [p["stage"] for p in s["push"]] == list(ALL_NAMES)


def test_send_step_fails_when_nothing_accepted(layout):
    enrolled(layout)
    job = make(layout, FakeApi(layout), push=FakePush(push_result(None, refused="setup_complete")))
    job.start("Tim", PIN)
    s = job.status()
    assert s["state"] == "failed" and s["steps"][3]["state"] == "failed"
    assert "setup_complete" in s["steps"][3]["detail"]


def test_send_step_survives_push_exception_with_type_name_only(layout):
    enrolled(layout)
    job = make(layout, FakeApi(layout), push=FakePush(push_result(ALL_NAMES[-1]), boom=OSError("No space /secret/path")))
    job.start("Tim", PIN)
    s = job.status()
    assert s["state"] == "failed"
    assert s["steps"][3] == {"name": "send", "state": "failed", "detail": "OSError"}
    assert job.push_running() is False


def test_send_step_runs_even_when_earlier_steps_skipped(layout):
    enrolled(layout)
    api = FakeApi(layout)
    make(layout, api).start("Tim", PIN)
    job = make(layout, api)
    job.start("Tim", PIN)
    assert [st["state"] for st in job.status()["steps"]] == ["done", "skipped", "skipped", "done"]


def test_send_step_waits_when_an_earlier_step_failed(layout):
    enrolled(layout)
    ran = []
    job = make(layout, FakeApi(layout, fail={"settings": GuardApiError(500, "no")}),
               push=FakePush(push_result(ALL_NAMES[-1]), seen=lambda: ran.append(1)))
    job.start("Tim", PIN)
    assert ran == [] and job.status()["steps"][3]["state"] == "pending"


def test_push_running_true_only_during_send(layout):
    enrolled(layout)
    seen = []
    holder = {}
    push = FakePush(push_result(ALL_NAMES[-1]), seen=lambda: seen.append(holder["job"].push_running()))
    job = make(layout, FakeApi(layout), push=push)
    holder["job"] = job
    assert job.push_running() is False
    job.start("Tim", PIN)
    assert seen == [True] and job.push_running() is False


def test_pin_never_in_push_detail_or_status(layout):
    enrolled(layout)
    job = make(layout, FakeApi(layout),
               push=FakePush(push_result("setup_complete", refused="app_keys", detail=f"Guard said {PIN}")))
    job.start("Tim", PIN)
    assert PIN not in json.dumps(job.status())


def test_cleanup_gateway_file_respects_a_running_push(layout):
    layout.gateway_settings_file.parent.mkdir(parents=True, exist_ok=True)
    layout.gateway_settings_file.write_text("{}")
    assert settings_push.cleanup_gateway_file(layout, lambda: True) is False
    assert layout.gateway_settings_file.exists()
    assert settings_push.cleanup_gateway_file(layout, lambda: False) is True
    assert not layout.gateway_settings_file.exists()
    assert settings_push.cleanup_gateway_file(layout, lambda: False) is False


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
    write_files(layout, owner=False)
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
                                   spawn=lambda fn, *a: None,
                                   push_factory=lambda: FakePush(push_result(ALL_NAMES[-1])))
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


def test_partial_lists_every_optional_stage_not_accepted(layout):
    enrolled(layout)
    result = push_result(ALL_NAMES[-1])
    result["complete"] = False
    for st in result["stages"]:
        if st["stage"] in ("time_zone", "nest_tags"):
            st.update(state="resubscribed", detail="The Guard restarted its connection instead of answering")
    job = make(layout, FakeApi(layout), push=FakePush(result))
    job.start("Tim", PIN)
    s = job.status()
    assert s["state"] == "partial"
    assert s["steps"][3]["detail"] == (
        "passcodes accepted; time_zone: The Guard restarted its connection instead of answering; "
        "nest_tags: The Guard restarted its connection instead of answering")
    write_result(layout, result)  # the real push writes its result file
    c = finish_setup.checklist(layout)
    assert c["pincodes_configured"] is True and c["settings_accepted"] is False
    assert c["settings_ack"] == "The Guard restarted its connection instead of answering"


def test_checklist_reads_a_0_3_3_result(layout):
    write_files(layout)
    write_result(layout, {"stages": [{"stage": "all", "state": "accepted", "detail": ""}],
                          "accepted": "all", "live_after": None})
    c = finish_setup.checklist(layout)
    assert c["settings_accepted"] is True and c["pincodes_configured"] is True
