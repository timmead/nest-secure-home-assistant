import pytest

from sac_controller.commands import Commands, NotFound, UnknownCommand
from sac_controller.controller import InvalidRequest
from sac_controller.jobs import Jobs
from tests.app.conftest import ROOT


class Fake:
    """Stands in for the controller, enrolment, setup, outbox and options; notes the calls."""

    def __init__(self):
        self.calls, self.app_state = [], "ENROLLED"
        self.checks = {"owner": True, "fabric_secret": True}

    def snapshot(self):
        return {"state": self.app_state, "problems": []}

    def provision(self, *args, **kw):
        self.calls.append(("provision", args, kw))

    def checklist(self):
        return self.checks

    def start(self, **kw):
        self.calls.append(("start", kw))
        return {"id": "j-1"}

    def status(self):
        return {"state": "delivered"}

    def retry_now(self):
        self.calls.append("retry")

    def refresh(self):
        self.calls.append("refresh")

    def resend_all(self):
        self.calls.append("resend")

    def get(self):
        return {"revision": "r"}

    def set(self, revision, values):
        return {"revision": revision, "values": values}


class FakePeople:
    def __getattr__(self, name):
        return lambda *args, **kw: {"called": name, **kw}


@pytest.fixture
def fake():
    return Fake()


@pytest.fixture
def commands(layout, fake):
    return Commands(controller=fake, enrolment=fake, setup=fake, outbox=fake, options=fake, jobs=Jobs(layout),
                    people=FakePeople(), rooms=FakePeople(), detects=FakePeople(), tags=FakePeople(),
                    alarm=FakePeople(), home=FakePeople())


@pytest.mark.parametrize("state,checks,step", [
    ("UNPROVISIONED", {}, "provision"), ("PROVISIONED", {}, "enrol"), ("FAULT", {}, None),
    ("ENROLLED", {"owner": False, "fabric_secret": True}, "finish"),
    ("ENROLLED", {"owner": True, "fabric_secret": True}, "done"),
])
def test_setup_step(commands, fake, state, checks, step):
    fake.app_state, fake.checks = state, {"owner": False, "fabric_secret": False, **checks}
    assert commands.run("setup/get", {})["setup"]["step"] == step


def test_the_state_document(commands):
    state = commands.state()
    assert set(state) == {"version", "setup", "settings", "job", "people", "rooms", "detects", "tags"} and state["job"] is None


def test_commands_reach_their_part(commands, fake):
    commands.run("setup/provision", {"guard_node_id": "1", "fabric_id": "2"})
    commands.run("setup/enrol", {"guard_ip": "a", "entry_key": "b"})
    commands.run("setup/finish", {"owner_name": "a", "pin": "b"})
    commands.run("settings/retry", {})
    commands.run("settings/resend", {})
    assert fake.calls == [("provision", ("1", "2"), {"advertise_host": None}),
                          ("start", {"guard_ip": "a", "entry_key": "b"}),
                          ("start", {"owner_name": "a", "pin": "b"}), "retry", "resend"]
    assert commands.run("options/set", {"revision": "r", "values": {"a": 1}})["values"] == {"a": 1}
    assert fake.calls[-1] == "refresh"


@pytest.mark.parametrize("name,params,field", [
    ("setup/enrol", {"guard_ip": "a"}, "entry_key"),
    ("setup/enrol", {"guard_ip": 5, "entry_key": "b"}, "guard_ip"),
    ("setup/get", {"extra": 1}, None),
    ("options/set", {"revision": "r", "values": []}, "values"),
    ("setup/get", [], None),
])
def test_wrong_parameters(commands, fake, name, params, field):
    with pytest.raises(InvalidRequest) as err:
        commands.run(name, params)
    assert err.value.field == field and fake.calls == []


def test_only_viewing_a_pin_is_told_who_asks(commands):
    assert commands.run("people/view_pin", {"id": "user:1"}, "u1") == {
        "called": "view_pin", "id": "user:1", "caller": "u1"}
    assert "caller" not in commands.run("people/clear", {"id": "user:1"}, "u1")
    with pytest.raises(InvalidRequest):  # a client cannot say it itself
        commands.run("people/view_pin", {"id": "user:1", "caller": "u2"}, "u1")


def test_unknown(commands):
    with pytest.raises(UnknownCommand):
        commands.run("setup/nope", {})
    with pytest.raises(NotFound):
        commands.run("jobs/get", {"id": "j-0"})


def test_the_version_is_the_apps():
    from sac_controller import __version__
    assert f'version: "{__version__}"' in (ROOT / "app/secure_alarm_companion/config.yaml").read_text().splitlines()
