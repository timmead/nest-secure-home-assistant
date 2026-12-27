"""Home Assistant's users decide who has a PIN on the Guard."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.core import CoreState
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.secure_alarm_companion import people
from custom_components.secure_alarm_companion.api import SacClient, SacConnectionError
from custom_components.secure_alarm_companion.const import DOMAIN

from .conftest import make_entry, wait_for
from .test_companion import set_up

PIN = "739104"


@pytest.fixture
async def home(hass, app_sim, hass_admin_user):
    hass_admin_user.is_owner = True
    assert await async_setup_component(hass, "person", {})
    entry = await set_up(hass, app_sim)
    yield Home(hass, entry)
    if entry.state.recoverable:
        await hass.config_entries.async_unload(entry.entry_id)


class Home:
    def __init__(self, hass, entry):
        self.hass, self.entry = hass, entry

    @property
    def persons(self):
        return self.hass.data["person"][1]

    async def listed(self):
        return await self.entry.runtime_data.client.command("people/list", {})

    async def until(self, predicate):
        for _ in range(100):
            await self.hass.async_block_till_done()
            listed = await self.listed()
            if predicate(listed):
                return listed
            await asyncio.sleep(0.05)
        raise AssertionError(listed)

    async def until_named(self, name):
        listed = await self.until(lambda p: any(x["name"] == name for x in p["people"]))
        return next(x for x in listed["people"] if x["name"] == name)

    async def give_pin(self, person, pin=PIN):
        await self.entry.runtime_data.client.command(
            "people/set", {"id": person["id"], "revision": person["revision"], "values": {"pin": pin}})

    async def on_guard(self, predicate):
        """Until it holds: the list from the app is there a moment before the Guard's users follow."""
        for _ in range(100):
            users = await self.guard_users()
            if predicate(users):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(sorted(users))

    async def guard_users(self):
        return {u["name"]: u for u in await self.entry.runtime_data.client.get_users()}


async def test_a_user_from_start_to_end(hass, home):
    jo = await hass.auth.async_create_user("Jo", group_ids=["system-users"])
    await home.give_pin(await home.until_named("Jo"))
    await home.on_guard(lambda u: "Jo" in u)
    await hass.auth.async_update_user(jo, name="Joanna")
    await home.until_named("Joanna")
    await home.on_guard(lambda u: "Joanna" in u)
    await hass.auth.async_update_user(jo, is_active=False)
    await home.until(lambda p: any(not x["active"] for x in p["people"]))
    await home.on_guard(lambda u: u["Joanna"]["enabled"] is False)
    await hass.auth.async_remove_user(jo)
    await home.until(lambda p: all(x["name"] != "Joanna" for x in p["people"]))
    await home.on_guard(lambda u: "Joanna" not in u)


async def test_a_person_without_a_login(hass, home):
    item = await home.persons.async_create_item({"name": "Cleaner"})
    row = await home.until_named("Cleaner")
    assert row["can_sign_in"] is False
    await home.give_pin(row)
    await home.persons.async_delete_item(item["id"])
    await home.until(lambda p: all(x["name"] != "Cleaner" for x in p["people"]))
    await home.on_guard(lambda u: "Cleaner" not in u)


async def test_a_person_who_gets_a_login_keeps_the_pin(hass, home):
    item = await home.persons.async_create_item({"name": "Cleaner"})
    await home.give_pin(await home.until_named("Cleaner"))
    user = await hass.auth.async_create_user("Cleaner", group_ids=["system-users"])
    await home.persons.async_update_item(item["id"], {"user_id": user.id})
    listed = await home.until(lambda p: [x["id"] for x in p["people"] if x["name"] == "Cleaner"]
                              == [f"user:{user.id}"])
    row = next(x for x in listed["people"] if x["name"] == "Cleaner")
    assert row["pin"]


async def test_changes_made_while_the_app_was_away(hass, home):
    jo = await hass.auth.async_create_user("Jo", group_ids=["system-users"])
    await home.give_pin(await home.until_named("Jo"))
    real = SacClient.command

    async def away(self, name, params, **kw):
        if name == "people/sync":
            raise SacConnectionError("away")
        return await real(self, name, params, **kw)
    with patch.object(SacClient, "command", away), patch.object(people, "RETRY_S", 0.05):
        await hass.auth.async_remove_user(jo)
        await hass.async_block_till_done()
        await home.on_guard(lambda u: "Jo" in u)
    await home.until(lambda p: all(x["name"] != "Jo" for x in p["people"]))
    await home.on_guard(lambda u: "Jo" not in u)


async def test_nothing_is_sent_before_home_assistant_has_started(hass, app_sim, hass_admin_user):
    hass.set_state(CoreState.starting)
    entry = await set_up(hass, app_sim)
    home = Home(hass, entry)
    await wait_for(hass, lambda: entry.runtime_data.app_state.document)
    assert (await home.listed())["known"] is False
    hass.set_state(CoreState.running)
    hass.bus.async_fire("homeassistant_started")
    await home.until(lambda p: p["known"])
    await hass.config_entries.async_unload(entry.entry_id)


async def test_the_list(hass, hass_admin_user):
    await hass.auth.async_create_system_user("Supervisor")
    out = await people.async_people(hass)
    assert out["persons_known"] is False
    assert [p["name"] for p in out["people"]] == [hass_admin_user.name]
    assert out == json.loads(json.dumps(out)) and out["digest"] == (await people.async_people(hass))["digest"]


@pytest.mark.parametrize("relink", [True, False])
async def test_the_repair_issue(hass, relink, hass_admin_user):
    sent = []

    async def command(name, params):
        sent.append(params["digest"])
    digest = (await people.async_people(hass))["digest"]
    app = SimpleNamespace(last_update_success=True, document={"people": {"digest": digest, "relink": relink}})
    sync = people.PeopleSync(hass, make_entry(SimpleNamespace(host="x", port=1, token="t", controller_port=2),
                                              disarm_right_told=True), SimpleNamespace(command=command), app)
    await sync._send_if_needed()
    assert bool(ir.async_get(hass).async_get_issue(DOMAIN, people.RELINK_ISSUE)) is relink and sent == []
    app.document = {}  # an app from before
    await sync._send_if_needed()
    assert sent == []
    app.document = {"people": {"digest": "old", "relink": False}}
    await sync._send_if_needed()
    assert sent == [digest]
    assert ir.async_get(hass).async_get_issue(DOMAIN, people.RELINK_ISSUE) is None
