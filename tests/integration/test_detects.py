"""Pairing, renaming and removing a Detect, seen from Home Assistant."""
import asyncio

import pytest
from homeassistant.helpers import entity_registry as er

from contract.simulator.fixtures import DETECT_NODE_ID, GUARD_NODE_ID
from custom_components.secure_alarm_companion.companion import async_get_hub

from .test_companion import set_up
from .test_rooms import Home

ENTITY = "opening"


@pytest.fixture
async def home(hass, app_sim):
    entry = await set_up(hass, app_sim)
    yield Home(hass, entry)
    if entry.state.recoverable:
        await hass.config_entries.async_unload(entry.entry_id)


async def until(home, predicate):
    for _ in range(200):
        await home.hass.async_block_till_done()
        if answer := predicate():
            return answer
        await asyncio.sleep(0.05)
    raise AssertionError("it did not happen")


async def pair(home, **more):
    job = await home.command("detects/pair", **{"entry_key": "AB12CD", "placement": "window", "name": "Pantry", **more})
    for _ in range(200):
        await home.hass.async_block_till_done()
        job = await home.command("jobs/get", id=job["id"])
        if job["state"] != "running":
            assert job["state"] == "succeeded", job
            return job["result"]["detect"]
        await asyncio.sleep(0.05)
    raise AssertionError(job)


def entity(home, node):
    return er.async_get(home.hass).async_get_entity_id("binary_sensor", "secure_alarm_companion", f"{node}_{ENTITY}")


async def test_a_new_detect_gets_its_device_and_room(home):
    pantry = home.areas.async_create("Pantry")
    await home.until(guard=None)
    node = await pair(home, area=pantry.id)
    device = await until(home, lambda: (d := home.device(node)) and d.area_id and d)
    assert (device.name, device.area_id) == ("Pantry", pantry.id)
    assert home.areas.async_get_area_by_name("Entryway") is None  # upstream's default is not taken over
    state = await until(home, lambda: (s := home.hass.states.get(entity(home, node))) and s.state != "unavailable" and s)
    assert state.attributes["device_class"] == "window"
    listed = await home.command("rooms/list")
    row = next(d for d in listed["devices"] if d["id"] == node)
    assert (row["area"], row["pending"]) == (pantry.id, False)


async def test_without_a_room_it_has_none(home):
    node = await pair(home)
    await until(home, lambda: home.device(node))
    await asyncio.sleep(1)
    await home.hass.async_block_till_done()
    assert home.device(node).area_id is None
    detects = async_get_hub(home.hass).sections(admin=False)["guard"]["detects"]
    assert next(d for d in detects if d["id"] == node)["room"] is None


async def test_a_name_follows(home):
    [door] = (await home.command("detects/list"))["detects"]
    await home.command("detects/set", id=door["id"], revision=door["revision"], values={"name": "Garden door"})
    await until(home, lambda: home.device(DETECT_NODE_ID).name == "Garden door")


async def test_removed_and_paired_again(home):
    node = await pair(home)
    await until(home, lambda: entity(home, node))
    await home.command("detects/remove", id=node)
    await until(home, lambda: home.device(node) is None and entity(home, node) is None)
    assert home.device(DETECT_NODE_ID) and home.device(GUARD_NODE_ID)
    assert await pair(home) == node
    await until(home, lambda: entity(home, node) and home.device(node))


async def test_a_detect_missing_from_only_one_list_stays(home):
    runtime = home.entry.runtime_data
    status = runtime.coordinator.data
    await until(home, lambda: runtime.app_state.document)
    runtime.coordinator.async_set_updated_data({**status, "detects": []})
    await home.hass.async_block_till_done()
    assert home.device(DETECT_NODE_ID)
    runtime.coordinator.async_set_updated_data(status)
    document = {**runtime.app_state.document, "detects": {"paired": []}}
    runtime.app_state._take(document)
    await home.hass.async_block_till_done()
    assert home.device(DETECT_NODE_ID)
    for unknown in ({"paired": None}, None):  # no list, or an older app
        runtime.app_state._take({**document, "detects": unknown})
        runtime.coordinator.async_set_updated_data({**status, "detects": []})
        await home.hass.async_block_till_done()
        assert home.device(DETECT_NODE_ID)
