"""The contract with the iOS app, checked against the integration in front of the simulated app.

The examples in contract/companion/examples are what a real run answered. After an intended
change, write them again with SAC_RECORD=1 and review the difference.
"""
import asyncio
import json
import logging
import os
import re
import sys
from pathlib import Path

import jsonschema
import pytest
import yaml

from custom_components.secure_alarm_companion.websocket import ADMIN, COMMANDS, FORWARDED
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.helpers import area_registry as ar

from contract.simulator.fixtures import TAGS

from .conftest import OWNER_PIN, make_entry

REPO = Path(__file__).resolve().parents[2]
CONTRACT = REPO / "contract/companion"
SCHEMA = yaml.safe_load((CONTRACT / "schema.yaml").read_text())
SPEC = yaml.safe_load((CONTRACT / "commands.yaml").read_text())
PIN, WRONG_PIN, ENTRY_KEY = "482915", "90817263", "AB12CD"
JO_PIN = "739104"
_VOLATILE = re.compile(r"(_utc|_at|_time|_ends|_report|_motion)$|^(id|at|instance_id|job|revision|integration|app|version)$")


def validate(name, value):
    jsonschema.Draft202012Validator({"$ref": f"#/$defs/{name}", **SCHEMA}).validate(value)


def normalise(value, key=""):
    if isinstance(value, dict):
        return {k: normalise(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [normalise(v) for v in value]
    if value is None or isinstance(value, bool) or not _VOLATILE.search(key):
        return value
    if isinstance(value, str) and value.startswith("j-"):
        return "j-1a2b3c4d"
    if key == "id":
        return value  # Guard, Detect and user ids are the simulator's fixed ones
    # Real-looking values, so that a client can decode the examples.
    return {"revision": "0123456789abcdef", "instance_id": "0123456789abcdef0123456789abcdef"}.get(
        key, 1_800_000_000_000 if isinstance(value, int) and value > 10_000
        else "2027-01-15T08:00:00Z" if isinstance(value, str) and "T" in value
        else "0.0.0" if isinstance(value, str) else value)


class Client:
    def __init__(self, ws):
        self.ws, self.number, self.seen, self.events = ws, 0, [], []

    async def call(self, name, params=None, **extra):
        self.number += 1
        await self.ws.send_json({"id": self.number, "type": f"secure_alarm_companion/{name}",
                                 **({} if params is None else {"params": params}), **extra})
        while True:
            msg = await self.ws.receive_json()
            self.seen.append(msg)
            if msg["type"] == "event":
                self.events.append(msg["event"])
            elif msg["id"] == self.number:
                break
        if msg["success"]:
            validate(SPEC[name]["result"], msg["result"])
            return msg["result"]
        if msg["error"]["code"] in SCHEMA["$defs"]["Error"]["properties"]["code"]["enum"]:
            validate("Error", msg["error"])
        return msg["error"]

    async def until(self, predicate):
        """The merged sections once `predicate` holds for them."""
        while True:
            merged = {}
            for event in self.events:
                validate("Event", event)
                merged.update(event["sections"])
            if merged and predicate(merged):
                return merged
            msg = await self.ws.receive_json(timeout=15)
            self.seen.append(msg)
            self.events.append(msg["event"])


@pytest.fixture
async def client(hass, app_sim, hass_ws_client):
    entry = make_entry(app_sim)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    yield Client(await hass_ws_client(hass))
    if entry.state.recoverable:
        await hass.config_entries.async_unload(entry.entry_id)


class Examples:
    def __init__(self):
        self.taken = {}

    def take(self, name, schema, value):
        validate(schema, value)
        self.taken[name] = {"schema": schema, "value": normalise(value)}

    def check(self):
        for name, example in self.taken.items():
            path = CONTRACT / "examples" / f"{name}.json"
            text = json.dumps(example, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            if os.environ.get("SAC_RECORD"):
                path.write_text(text)
            assert path.read_text() == text, f"{name}: the answer has changed; see the module's text"


def test_the_commands_are_the_same_everywhere():
    who = {POLICY_READ: "view", POLICY_CONTROL: "control", ADMIN: "manage"}
    assert {n: who[permission] for n, (permission, _) in COMMANDS.items()} == {n: c["who"] for n, c in SPEC.items()}
    assert set(FORWARDED) == {n for n, c in SPEC.items() if c["from"] == "app"}
    sys.path.insert(0, str(REPO / "app/secure_alarm_companion/controller"))
    try:
        from sac_controller.commands import Commands
    finally:
        sys.path.pop(0)

    class Anything:
        def __getattr__(self, name):
            return None
    parts = {k: Anything() for k in ("controller", "enrolment", "setup", "jobs", "outbox", "options", "people", "rooms", "detects", "tags", "alarm", "home")}
    table = {name: c for name, c in Commands(**parts).table.items() if not c.internal}
    assert set(table) == set(FORWARDED)
    for name, command in table.items():
        params = SCHEMA["$defs"][SPEC[name]["params"]]
        assert set(command.params) == set(params.get("required", [])), name
        assert set(command.params) | set(command.optional) == set(params.get("properties", {})), name


def test_the_schema_and_examples_are_valid():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    for command in SPEC.values():
        assert {command["params"], command["result"], command.get("event", "Event")} <= set(SCHEMA["$defs"])
    for path in (CONTRACT / "examples").glob("*.json"):
        example = json.loads(path.read_text())
        validate(example["schema"], example["value"])


@pytest.mark.parametrize("app_sim", ["empty"], indirect=True)
async def test_setup_from_nothing(client, app_sim, caplog):
    examples = Examples()
    examples.take("info_before_setup", "Info", await client.call("info"))
    await client.call("subscribe")
    await client.until(lambda s: s.get("setup"))
    examples.take("event_before_setup", "Event", client.events[0] if client.events[0]["sections"]["setup"]
                  else {**client.events[0], "sections": {**client.events[0]["sections"], **client.events[-1]["sections"]}})
    examples.take("error_not_ready", "Error", await client.call("options/get"))
    assert (await client.call("arm", {"mode": "home"}))["code"] == "not_ready"

    ids = {"guard_node_id": "18b4300000000001", "fabric_id": "0011223344556677"}
    examples.take("error_invalid", "Error", await client.call("setup/provision", {**ids, "fabric_id": "x"}))
    examples.take("setup_provision", "SetupAndJob", await client.call("setup/provision", ids))
    assert (await client.call("setup/provision", ids))["code"] == "already_done"

    failed = await client.call("setup/enrol", {"guard_ip": "192.168.1.50", "entry_key": "BADKEY"})
    await client.until(lambda s: s["job"] and s["job"]["state"] == "failed")
    examples.take("job_failed", "Job", await client.call("jobs/get", {"id": failed["id"]}))
    examples.take("job_started", "StartedJob",
                  await client.call("setup/enrol", {"guard_ip": "192.168.1.50", "entry_key": ENTRY_KEY}))
    again = await client.call("setup/enrol", {"guard_ip": "192.168.1.51", "entry_key": "ZZ99ZZ"})
    assert again["attached"] is True
    busy = await client.call("setup/finish", {"owner_name": "Ann", "pin": PIN})
    examples.take("error_busy", "Error", busy)
    await client.until(lambda s: s["setup"]["step"] == "finish")

    await client.call("setup/finish", {"owner_name": "Ann", "pin": PIN})
    done = await client.until(lambda s: s["job"]["kind"] == "finish_setup" and s["job"]["state"] != "running"
                              and s["setup"]["step"] == "done" and s["guard"])
    assert done["job"]["state"] == "succeeded", done["job"]
    examples.take("job_finished", "Job", done["job"])
    examples.check()
    no_secrets(client, caplog, app_sim, PIN, ENTRY_KEY, "ZZ99ZZ", "BADKEY")


def no_secrets(client, caplog, sim, *secrets):
    # At debug level, Home Assistant's own connection logs every message it gets, for every
    # integration. That is documented in contract/companion/README.md; nothing else may do it.
    ours = "\n".join(f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records
                     if not (r.levelno == logging.DEBUG and r.name.startswith("homeassistant.components.websocket_api")))
    log = Path(sim.log.name).read_text().split("Control:")[1]  # it introduces itself with token and PIN
    for secret in (*secrets, sim.token, "aa" * 36, "bb" * 32, "cc" * 32):
        for where, text in (("answers", json.dumps(client.seen)), ("Home Assistant's log", ours),
                            ("the app's log", log)):
            # Not as a part of a longer number: the Guard's own ids have many digits.
            assert not re.search(rf"(?<![0-9a-z]){re.escape(secret)}(?![0-9a-z])", text, re.I), where


async def test_a_day_of_use(hass, client, app_sim, caplog):
    examples = Examples()
    await client.call("subscribe")
    await client.until(lambda s: s["guard"] and s.get("settings") and s["settings"]["state"] == "delivered")
    examples.take("info", "Info", await client.call("info"))
    examples.take("setup", "SetupAndJob", await client.call("setup/get"))
    examples.take("settings", "Settings", await client.call("settings/get"))

    options = await client.call("options/get")
    examples.take("options", "Options", options)
    values = {"exit_allowance_sec": 30}
    await client.call("options/set", {"revision": options["revision"], "values": values})
    examples.take("error_conflict", "Error",
                  await client.call("options/set", {"revision": options["revision"], "values": values}))

    examples.take("arm", "Outcome", await client.call("arm", {"mode": "away", "pin": OWNER_PIN}))
    armed = await client.until(lambda s: s["guard"]["phase"] == "armed")
    examples.take("event_guard", "Event", {"server_time": client.events[-1]["server_time"],
                                           "sections": {"guard": armed["guard"], "app": armed["app"], "me": armed["me"]}})
    wrong = await client.call("disarm", {"pin": WRONG_PIN})
    examples.take("error_pin", "Error", wrong)
    assert wrong["code"] == "pin_invalid"
    assert (await client.call("disarm", {"pin": OWNER_PIN}))["result"] == "confirmed"
    await client.until(lambda s: s["guard"]["phase"] == "disarmed")
    activity = await client.call("activity")
    examples.take("activity", "Activity", activity)
    assert [(e["kind"], e["who"], e["how"]) for e in activity["entries"]] == [
        ("disarmed", "Owner", "app"), ("armed_away", "Owner", "app")]
    assert (await client.call("activity", {"limit": 1}))["entries"] == activity["entries"][:1]
    for limit in (0, 201, True, "5"):
        assert (await client.call("activity", {"limit": limit}))["code"] == "invalid"
    examples.check()
    no_secrets(client, caplog, app_sim, OWNER_PIN, WRONG_PIN)


async def test_people(hass, hass_admin_user, client, app_sim, caplog):
    examples = Examples()
    hass_admin_user.is_owner = True
    jo = await hass.auth.async_create_user("Jo", group_ids=["system-users"])
    await client.call("subscribe")
    listed = await until_people(client, lambda p: any(x["name"] == "Jo" for x in p["people"]))
    key = f"user:{jo.id}"
    person = next(p for p in listed["people"] if p["id"] == key)
    assert person["pin"] is None
    schedule = {"days": [1, 3], "start_min": 540, "end_min": 1020, "start_date": "2099-01-01", "end_date": None}
    values = {"pin": JO_PIN, "schedule": schedule}
    await client.call("people/set", {"id": key, "revision": person["revision"], "values": values})
    owner = next(p for p in (await client.call("people/list"))["people"] if p["owner"])
    examples.take("error_pin_not_unique", "Error", await client.call(
        "people/set", {"id": owner["id"], "revision": owner["revision"], "values": {"pin": JO_PIN}}))
    examples.take("error_owner_required", "Error", await client.call("people/clear", {"id": owner["id"]}))
    listed = await until_people(client, lambda p: all(x["pin"]["state"] in ("active", "off") for x in p["people"]
                                                      if x["pin"]))
    examples.take("people", "People", with_fixed_ids(listed))
    row = next(p for p in listed["people"] if p["owner"])
    for right, code in (("no", "not_allowed"), ("pin", "pin_required")):
        listed = await client.call("people/set", {"id": row["id"], "revision": row["revision"], "values": {"disarm": right}})
        row = next(p for p in listed["people"] if p["owner"])
        examples.take(f"error_{code}", "Error", await client.call("disarm"))
        assert examples.taken[f"error_{code}"]["value"]["code"] == code
    no_secrets(client, caplog, app_sim, JO_PIN, OWNER_PIN)

    assert await client.call("people/view_pin", {"id": key}) == {"pin": JO_PIN}
    viewed = next(p for p in (await client.call("people/list"))["people"] if p["id"] == key)["pin"]["viewed"]
    assert viewed["by"] == owner["name"]
    assert (await client.call("people/sync", {}))["code"] == "unknown_command"
    assert len((await client.call("people/suggest_pin"))["pin"]) == 6
    await hass.auth.async_remove_user(jo)
    await until_people(client, lambda p: "Jo" not in str(p))
    examples.check()


async def test_rooms(hass, client, app_sim):
    areas = ar.async_get(hass)
    areas.async_create("Ensuite")
    areas.async_create("Laundry")
    await client.call("subscribe")
    for _ in range(100):
        listed = await client.call("rooms/list")
        if listed["known"] and len(listed["devices"]) == 2 and len(listed["areas"]) >= 2:
            break
        await asyncio.sleep(0.1)
    examples = Examples()
    examples.take("rooms", "Rooms", listed)
    guard = listed["devices"][0]
    assert guard["kind"] == "guard"
    changed = await client.call("rooms/set", {"device": guard["id"], "area": "ensuite"})
    assert changed["devices"][0]["area"] == "ensuite"
    await client.until(lambda s: s["guard"] and s["guard"]["room"] == "Ensuite")
    assert (await client.call("rooms/set", {"device": guard["id"], "area": "nowhere"}))["code"] == "not_found"
    assert (await client.call("rooms/sync", {}))["code"] == "unknown_command"
    examples.check()


async def test_detects(client, app_sim, caplog):
    examples = Examples()
    await client.call("subscribe")
    await client.until(lambda s: s["guard"] and s.get("settings") and s["settings"]["state"] == "delivered")
    params = {"placement": "window", "name": "Pantry window"}
    bad = await client.call("detects/pair", {**params, "entry_key": "BADKEY"})
    await client.until(lambda s: s["job"] and s["job"]["id"] == bad["id"] and s["job"]["state"] == "failed")
    examples.take("job_detect_not_found", "Job", await client.call("jobs/get", {"id": bad["id"]}))
    job = await client.call("detects/pair", {**params, "entry_key": ENTRY_KEY})
    assert (await client.call("detects/list"))["pairing"]["id"] == job["id"]
    done = await client.until(lambda s: s["job"]["id"] == job["id"] and s["job"]["state"] != "running")
    examples.take("job_detect_paired", "Job", done["job"])
    new = done["job"]["result"]["detect"]
    await client.until(lambda s: any(d["id"] == new for d in s["guard"]["detects"]))
    listed = await client.call("detects/list")
    for _ in range(100):
        if all(d["settings"] == "delivered" for d in listed["detects"]):
            break
        await asyncio.sleep(0.1)
        listed = await client.call("detects/list")
    examples.take("detects", "Detects", listed)
    window = next(d for d in listed["detects"] if d["id"] == new)
    change = {"id": new, "revision": window["revision"], "values": {"chime": "double"}}
    changed = await client.call("detects/set", change)
    assert next(d for d in changed["detects"] if d["id"] == new)["values"]["chime"] == "double"
    assert (await client.call("detects/set", change))["code"] == "conflict"
    await client.call("arm", {"mode": "home", "pin": OWNER_PIN})
    examples.take("error_armed", "Error", await client.call("detects/remove", {"id": new}))
    await client.call("disarm", {"pin": OWNER_PIN})
    assert [d["id"] for d in (await client.call("detects/remove", {"id": new}))["detects"]] != [new]
    assert (await client.call("detects/remove", {"id": new}))["code"] == "not_found"
    examples.check()
    no_secrets(client, caplog, app_sim, ENTRY_KEY, "BADKEY", OWNER_PIN)


async def test_tags(hass_admin_user, client, app_sim, caplog):
    examples = Examples()
    hass_admin_user.is_owner = True
    await client.call("subscribe")
    await client.until(lambda s: s["guard"] and s.get("settings") and s["settings"]["state"] == "delivered")
    await until_people(client, lambda p: any(x["pin"] for x in p["people"]))
    [owner] = (await client.call("tags/list"))["people"]
    first, second = ({**tag, "person": owner["id"], "name": name} for tag, name in zip(TAGS, ("Keys", "Spare")))
    assert (await client.call("tags/add", {**first, "signature": second["signature"]}))["code"] == "invalid"
    await client.call("tags/add", first)
    assert (await client.call("tags/add", first))["code"] == "already_done"
    # as a PIN, it goes to the Guard also while the alarm is on
    await client.call("arm", {"mode": "home", "pin": OWNER_PIN})
    listed = await client.call("tags/add", second)
    await client.until(lambda s: all(g["state"] == "delivered" for g in s["settings"]["groups"] if g["name"] == "nest_tags"))
    await client.call("disarm", {"pin": OWNER_PIN})
    spare = next(t for t in listed["tags"] if t["name"] == "Spare")
    change = {"id": spare["id"], "revision": spare["revision"], "values": {"enabled": False}}
    listed = await client.call("tags/set", change)
    for person in (*listed["people"], *listed["tags"]):
        key = "person" if "person" in person else "id"
        assert person[key] == owner["id"]
    shown = {**listed, "tags": [{**t, "person": "user:1", "revision": f"r{i}"} for i, t in enumerate(listed["tags"], 1)],
             "people": [{**owner, "id": "user:1"}]}  # they differ in every run
    examples.take("tags", "Tags", shown)
    assert (await client.call("tags/set", change))["code"] == "conflict"
    assert [t["name"] for t in (await client.call("tags/remove", {"id": spare["id"]}))["tags"]] == ["Keys"]
    assert (await client.call("tags/remove", {"id": spare["id"]}))["code"] == "not_found"
    examples.check()
    no_secrets(client, caplog, app_sim, OWNER_PIN)


async def until_people(client, predicate):
    for _ in range(100):
        listed = await client.call("people/list")
        if predicate(listed):
            return listed
        await asyncio.sleep(0.1)
    raise AssertionError(listed)


def with_fixed_ids(listed):
    """Home Assistant's ids and the test's own user names differ from run to run."""
    people = [{**p, "id": f"user:{i:032x}", "revision": "0123456789abcdef"} for i, p in enumerate(listed["people"], 1)]
    return {**listed, "people": people}


async def test_misplaced_secrets_are_not_repeated(client, app_sim, caplog):
    for message in ({"pin": WRONG_PIN}, {"params": WRONG_PIN}, {"params": {WRONG_PIN: 1}},
                    {"params": {"pin": int(WRONG_PIN)}}, {"params": {"pin": [WRONG_PIN]}}):
        for name in ("disarm", "setup/finish", "arm"):
            assert (await client.call(name, **message))["code"] == "invalid"
    long = await client.call("setup/finish", {"owner_name": "x" * 5000, "pin": WRONG_PIN})
    assert long["code"] == "invalid"
    no_secrets(client, caplog, app_sim, WRONG_PIN)


async def test_sign_in(hass, client, hass_client_no_auth):
    web = await hass_client_no_auth()
    url = "/api/secure_alarm_companion/sign_in"
    plain = await web.get(url)
    body = await plain.json()
    assert plain.status == 200
    validate("SignIn", body)
    answer = await web.get(url, params={"code": "a b&c", "state": "s", "next": "https://example.com"},
                           allow_redirects=False)
    assert answer.status == 302
    assert answer.headers["Location"] == "secure-alarm-companion://sign-in?code=a+b%26c&state=s"
    for response in (plain, answer):
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Referrer-Policy"] == "no-referrer"
    denied = await web.get(url, params={"error": "access_denied"}, allow_redirects=False)
    assert denied.headers["Location"] == "secure-alarm-companion://sign-in?error=access_denied"
