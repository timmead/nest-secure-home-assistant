"""The simulated app: the app's own controller in front of a simulated Guard."""
import json
import time
import urllib.error
import urllib.request

import pytest

from contract.simulator import AppSimulator
from contract.simulator.app import BAD_ENTRY_KEY, FABRIC_ID, HOST
from contract.simulator.fixtures import GUARD_NODE_ID

PIN = "482915"


@pytest.fixture
def app(tmp_path, request):
    sim = AppSimulator(tmp_path, empty=getattr(request, "param", False))
    sim.start()
    yield sim
    sim.stop()


def command(app, name, **params):
    req = urllib.request.Request(
        f"{app.controller_url}/controller/v2/commands/{name}", data=json.dumps(params).encode(),
        headers={"Authorization": f"Bearer {app.token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())["result"]
    except urllib.error.HTTPError as err:
        return json.loads(err.read())["error"]


def wait(app, name, predicate, timeout=15, **params):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        answer = command(app, name, **params)
        if predicate(answer):
            return answer
        time.sleep(0.05)
    raise AssertionError(answer)


def finished(app, job):
    return wait(app, "jobs/get", lambda j: j["state"] != "running", id=job["id"])


def delivered(settings):
    return settings["state"] == "delivered"


@pytest.mark.parametrize("app", [True], indirect=True)
def test_the_whole_setup(app):
    assert command(app, "setup/get")["setup"]["step"] == "provision"
    assert command(app, "options/get")["code"] == "not_ready"
    ids = {"guard_node_id": GUARD_NODE_ID, "fabric_id": FABRIC_ID, "advertise_host": HOST}
    assert command(app, "setup/provision", **ids)["setup"]["step"] == "enrol"
    job = finished(app, command(app, "setup/enrol", guard_ip="192.168.1.50", entry_key=BAD_ENTRY_KEY))
    assert (job["state"], job["error"]["code"]) == ("failed", "enrol_failed")
    job = finished(app, command(app, "setup/enrol", guard_ip="192.168.1.50", entry_key="AB12CD"))
    assert job["state"] == "succeeded"
    wait(app, "setup/get", lambda s: s["setup"]["step"] == "finish")
    job = finished(app, command(app, "setup/finish", owner_name="Ann", pin=PIN))
    assert job["state"] == "succeeded", job
    setup = command(app, "setup/get")["setup"]
    assert setup["step"] == "done" and setup["checklist"]["owner"]
    assert delivered(command(app, "settings/get"))


def test_options_reach_the_guard(app):
    wait(app, "settings/get", delivered)
    before = command(app, "options/get")
    pushes = len(app.gateway.pushed)
    after = command(app, "options/set", revision=before["revision"], values={"exit_allowance_sec": 30})
    assert after["values"]["exit_allowance_sec"] == 30
    wait(app, "settings/get", lambda s: delivered(s) and len(app.gateway.pushed) > pushes)
    assert command(app, "options/set", revision=before["revision"], values={})["code"] == "conflict"


@pytest.mark.parametrize("mode,state,reason", [
    ("refuse", "refused", None), ("silent", "pending", "retrying"), ("reconnect", "pending", "retrying")])
def test_a_guard_that_does_not_accept(app, mode, state, reason):
    wait(app, "settings/get", delivered)
    app.gateway.set_push(mode=mode)
    options = command(app, "options/get")
    command(app, "options/set", revision=options["revision"], values={"exit_allowance_sec": 30})

    def failed(settings):
        return any((g["state"], g["reason"]) == (state, reason) for g in settings["groups"])
    wait(app, "settings/get", failed)
    app.gateway.set_push()
    command(app, "settings/retry")
    wait(app, "settings/get", delivered)


def test_an_offline_guard_gets_settings_later(app):
    wait(app, "settings/get", delivered)
    app.gateway.set_guard(online=False)
    options = command(app, "options/get")
    command(app, "options/set", revision=options["revision"], values={"exit_allowance_sec": 30})
    wait(app, "settings/get", lambda s: any(g["reason"] == "guard_offline" for g in s["groups"]))
    app.gateway.set_guard(online=True)
    wait(app, "settings/get", delivered)


def test_an_option_does_not_touch_the_pins(app):
    wait(app, "settings/get", delivered)
    app.gateway.set_push(mode="silent")
    options = command(app, "options/get")
    command(app, "options/set", revision=options["revision"], values={"exit_allowance_sec": 30})
    settings = command(app, "settings/get")
    assert settings["pins"]["delivered"] and settings["users"][0]["state"] == "active"
    assert {g["name"] for g in settings["groups"] if g["state"] != "delivered"} == {"arm_settings"}


def test_a_detect_gets_its_settings(app):
    wait(app, "settings/get", delivered)
    [detect] = command(app, "settings/get")["detects"]
    assert detect["state"] == "delivered" and detect["reason"] is None
    app.gateway.set_push(mode="refuse")
    options = command(app, "options/get")
    flipped = not options["values"]["pet_rejection_enabled"]
    command(app, "options/set", revision=options["revision"], values={"pet_rejection_enabled": flipped})
    refused = wait(app, "settings/get", lambda s: s["detects"][0]["state"] == "refused")
    assert refused["state"] == "delivered"  # the Guard itself has no use for this option
    app.gateway.set_push(mode="accept")
    command(app, "settings/retry")
    wait(app, "settings/get", lambda s: s["detects"][0]["state"] == "delivered")
