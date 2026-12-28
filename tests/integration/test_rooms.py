"""The areas of Home Assistant are the rooms of the Guard and the Detects."""
import asyncio
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.helpers import area_registry as ar, device_registry as dr

from contract.simulator.fixtures import DETECT_NODE_ID, GUARD_NODE_ID
from custom_components.secure_alarm_companion.api import SacClient, SacConnectionError
from custom_components.secure_alarm_companion.companion import async_get_hub
from custom_components.secure_alarm_companion.const import DOMAIN
from custom_components.secure_alarm_companion.coordinator import AppStateCoordinator

from .test_companion import set_up


class Home:
    def __init__(self, hass, entry):
        self.hass, self.entry = hass, entry
        self.areas, self.devices = ar.async_get(hass), dr.async_get(hass)

    def device(self, node):
        return self.devices.async_get_device_by_identifier((DOMAIN, node), self.entry.entry_id)

    def move(self, node, area):
        self.devices.async_update_device(self.device(node).id, area_id=area)

    async def command(self, name, /, **params):
        return await self.entry.runtime_data.client.command(name, params)

    async def until(self, **expected):
        """Until the app has these areas by device, with no request left."""
        want = {{"guard": GUARD_NODE_ID, "detect": DETECT_NODE_ID}[k]: v for k, v in expected.items()}
        for _ in range(100):
            await self.hass.async_block_till_done()
            listed = await self.command("rooms/list")
            now = {d["id"]: d["area"] for d in listed["devices"] if not d["pending"]}
            if listed["known"] and {k: now.get(k, "?") for k in want} == want:
                return listed
            await asyncio.sleep(0.05)
        raise AssertionError(listed)


@pytest.fixture
async def home(hass, app_sim):
    entry = await set_up(hass, app_sim)
    yield Home(hass, entry)
    if entry.state.recoverable:
        await hass.config_entries.async_unload(entry.entry_id)


async def test_a_change_in_home_assistant_reaches_the_app(home):
    den = home.areas.async_create("Snug", aliases={"Family Room"})
    home.move(GUARD_NODE_ID, den.id)
    home.move(DETECT_NODE_ID, den.id)
    listed = await home.until(guard=den.id, detect=den.id)
    assert {"id": den.id, "name": "Snug", "spoken": "Family Room"} in listed["areas"]
    home.areas.async_update(den.id, name="Kitchen", aliases=set())
    for _ in range(100):
        listed = await home.until(guard=den.id)
        if {"id": den.id, "name": "Kitchen", "spoken": "Kitchen"} in listed["areas"]:
            break
    else:
        raise AssertionError(listed)
    guard = async_get_hub(home.hass).sections(admin=False)["guard"]
    assert guard["room"] == "Kitchen" and guard["detects"][0]["room"] == "Kitchen"
    home.areas.async_delete(den.id)
    await home.until(guard=None, detect=None)
    assert async_get_hub(home.hass).sections(admin=False)["guard"]["detects"][0]["room"] is None


async def test_a_change_in_the_app_reaches_home_assistant(home):
    hall = home.areas.async_create("Hall")
    await home.until(guard=None)
    await home.command("rooms/set", device=GUARD_NODE_ID, area=hall.id)
    await home.until(guard=hall.id)
    assert home.device(GUARD_NODE_ID).area_id == hall.id
    # Carried out once: a later change in Home Assistant stays.
    home.move(GUARD_NODE_ID, None)
    await home.until(guard=None)
    await asyncio.sleep(1)
    assert home.device(GUARD_NODE_ID).area_id is None


async def test_a_request_made_while_the_answer_gets_lost(home, monkeypatch):
    hall = home.areas.async_create("Hall")
    await home.until(guard=None)
    monkeypatch.setattr("custom_components.secure_alarm_companion.rooms.RETRY_S", 0.2)
    real, lost = SacClient.command, []

    async def command(self, name, params, **kw):
        if name == "rooms/sync" and not lost:
            lost.append(params)
            raise SacConnectionError("lost")
        return await real(self, name, params, **kw)
    monkeypatch.setattr(SacClient, "command", command)
    await home.command("rooms/set", device=DETECT_NODE_ID, area=hall.id)
    await home.until(detect=hall.id)
    assert lost


@pytest.mark.parametrize("area,own,expected", [
    ("hallway", None, "hallway"), ("Lounge", None, None), ("Hallway", "Office", "office")])
async def test_the_room_chosen_before_is_taken_over_once(hass, app_sim, area, own, expected):
    """Only into an empty area, and only if there is one of that name."""
    async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {app_sim.token}"}) as web:
        async with web.put(f"{app_sim.url}/api/v1/guard-options", json={"where_id": 2}) as answer:
            assert answer.status == 200
    ar.async_get(hass).async_create(area)
    with patch("custom_components.secure_alarm_companion.rooms.RoomSync.async_start"):
        entry = await set_up(hass, app_sim)
    home = Home(hass, entry)
    if own:
        home.move(GUARD_NODE_ID, home.areas.async_create(own).id)
    await hass.config_entries.async_reload(entry.entry_id)
    await home.until(guard=expected)
    home.move(GUARD_NODE_ID, None)
    await home.until(guard=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await home.until(guard=None)
    assert home.device(GUARD_NODE_ID).area_id is None
    await hass.config_entries.async_unload(entry.entry_id)


async def test_an_app_from_before_it_knew_rooms(hass, app_sim, monkeypatch):
    real, sent = AppStateCoordinator._take, []
    monkeypatch.setattr(AppStateCoordinator, "_take",
                        lambda self, doc: real(self, {k: v for k, v in doc.items() if k != "rooms"}))
    command = SacClient.command

    async def spy(self, name, params, **kw):
        sent.append(name)
        return await command(self, name, params, **kw)
    monkeypatch.setattr(SacClient, "command", spy)
    entry = await set_up(hass, app_sim)
    ar.async_get(hass).async_create("Hall")
    await asyncio.sleep(1)
    assert "rooms/sync" not in sent
    await hass.config_entries.async_unload(entry.entry_id)
