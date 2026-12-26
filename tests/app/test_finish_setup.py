import json

import pytest

from sac_controller import finish_setup, outbox as ob, provisioning
from sac_controller.controller import InvalidRequest, NotReady
from sac_controller.guard_api import GuardApiError
from sac_controller.jobs import Hardware, Jobs
from sac_controller.provisioning import Provisioning
from tests.app.test_outbox import ANN, World, traits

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


class FakeOutbox:
    """An outbox that has delivered everything."""

    def retry_now(self):
        pass

    def status(self):
        return {"state": "delivered", "core": 2, "users": [],
                "groups": [{"name": "passcodes", "state": "delivered", "reason": None, "detail": ""}],
                "pins": {"delivered": True, "refused": False, "overdue": False}}


class Runner:
    """Finish setup with its jobs. `status()` is the job, and the checklist beside it."""

    def __init__(self, layout, api, tz, outbox, spawn, **kw):
        self.api, self.jobs = api, Jobs(layout, spawn=spawn)
        self.setup = finish_setup.FinishSetup(layout, api, self.jobs, Hardware(), timezone=lambda: tz,
                                              outbox=outbox or FakeOutbox(), **kw)

    def start(self, name, pin):
        return self.setup.start(name, pin)

    def status(self):
        return {**(self.jobs.latest() or {"state": "idle"}), "checklist": self.setup.checklist()}


def make(layout, api, tz="Australia/Sydney", outbox=None, spawn=lambda fn, *a: fn(*a), **kw):
    return Runner(layout, api, tz, outbox, spawn, **kw)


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


def test_a_second_start_joins_the_first(layout):
    enrolled(layout)
    job = make(layout, FakeApi(layout), spawn=lambda *a: None)
    first = job.start("Tim", PIN)
    second = job.start("", "")  # ignored, so not checked either
    assert second["attached"] is True and second["id"] == first["id"]


def write_files(layout, secret="ab" * 36, owner=True):
    raw = {"users": [{"role": "owner"}] if owner else []}
    if secret is not None:
        raw["fabric_secret_hex"] = secret
    layout.settings_file.parent.mkdir(parents=True, exist_ok=True)
    layout.settings_file.write_text(json.dumps(raw))


def test_checklist_secret_must_be_72_hex(layout):
    write_files(layout, secret="zz" * 36)
    assert finish_setup.checklist(layout, FakeOutbox().status())["fabric_secret"] is False
    write_files(layout, secret="AB" * 36)
    assert finish_setup.checklist(layout, FakeOutbox().status())["fabric_secret"] is False


def test_send_step_runs_even_when_earlier_steps_skipped(layout):
    enrolled(layout)
    api = FakeApi(layout)
    make(layout, api).start("Tim", PIN)
    job = make(layout, api)
    job.start("Tim", PIN)
    assert [st["state"] for st in job.status()["steps"]] == ["done", "skipped", "skipped", "done"]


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
    assert finish_setup.checklist(layout, FakeOutbox().status())["owner"] is True
    enrolled(layout)
    api = FakeApi(layout, users=raw["users"])
    job = make(layout, api)
    job.start("Tim", PIN)
    assert job.status()["steps"][2]["state"] == "skipped"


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


# -- the last step, with a real outbox and a scripted Guard --

@pytest.fixture
def world(layout):
    """`world.setup` runs Finish setup; waiting in it gives the outbox's worker time to work."""
    enrolled(layout)
    w = World(layout)
    w.box._target = lambda: finish_setup.ready_target(layout)
    w.box._read_settings = lambda: finish_setup._read_json(layout.settings_file)

    def sleep(seconds):
        while w.box.tick():
            pass
        w.t += seconds

    w.setup = make(layout, FakeApi(layout), outbox=w.box, mono=lambda: w.t, sleep=sleep)
    return w


def finish(world):
    world.setup.start("Tim", PIN)
    status = world.setup.status()
    assert PIN not in json.dumps(status)
    return status["state"], status["steps"][3]["detail"], status["checklist"]


def test_send_waits_until_everything_is_delivered(world):
    before = world.setup.status()["checklist"]
    assert before["config_done"] is before["pincodes_configured"] is before["settings_accepted"] is None
    state, detail, checks = finish(world)
    assert (state, detail) == ("succeeded", "All settings accepted") and all(checks.values())


def test_send_is_partial_when_an_optional_group_is_refused(world):
    world.answer = lambda s, t: ("refused", "Guard answered x") if t == traits("motion") else ("accepted", "")
    state, detail, checks = finish(world)
    assert state == "partial"
    assert detail == "motion: Guard answered x. The app keeps trying; see Settings on the Guard"
    assert checks["pincodes_configured"] is True and checks["settings_accepted"] is False


def test_send_fails_when_the_core_is_refused(world):
    world.answer = lambda s, t: ("refused", "Guard answered x")
    state, detail, checks = finish(world)
    assert state == "failed" and detail.startswith("passcodes: Guard answered x.")
    assert checks["config_done"] is False and len(world.sent) == 1


def test_send_gives_up_waiting_but_the_outbox_does_not(world):
    world.hold, started = (ob.OFFLINE, ob.OFFLINE), world.t
    state, detail, _ = finish(world)
    assert state == "failed" and "guard_offline" in detail
    assert finish_setup.SEND_IDLE_S <= world.t - started < finish_setup.SEND_IDLE_S + 10
    world.hold = (None, None)
    world.run()
    assert world.setup.status()["checklist"]["settings_accepted"] is True


def test_send_says_so_when_the_guard_is_armed(world):
    world.hold = (None, ob.ARMED)
    state, detail, _ = finish(world)
    assert state == "failed" and detail.startswith("passcodes: armed")


def test_nothing_is_sent_before_an_owner_exists(world):
    world.setup.api.fail["owner"] = GuardApiError(500, "no")
    state, _, _ = finish(world)
    assert state == "failed" and world.run() == []


@pytest.mark.parametrize("change", [{"users": []}, {"users": [{**ANN, "role": "Guest", "dict_key": 2}]},
                                    {"fabric_secret_hex": "ab"}, {"fabric_secret_hex": None}])
def test_ready_target_needs_an_owner_and_the_secret(layout, change):
    enrolled(layout)
    write_files(layout)
    assert finish_setup.ready_target(layout).guard_node_id == "18b43000004052c7"
    raw = json.loads(layout.settings_file.read_text())
    layout.settings_file.write_text(json.dumps({**raw, **change}))
    assert finish_setup.ready_target(layout) is None
