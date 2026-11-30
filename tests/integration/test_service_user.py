import asyncio
from unittest.mock import patch

import aiohttp
import pytest

from homeassistant.components.alarm_control_panel import AlarmControlPanelState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir

from custom_components.secure_alarm_companion.api import SacClient, SacConnectionError
from custom_components.secure_alarm_companion.service_user import entry_lock

from .conftest import make_entry, wait_for

ENTITY = "alarm_control_panel.nest_guard"


async def users(sim):
    async with aiohttp.ClientSession() as session:
        return await SacClient(session, sim.host, sim.port, sim.token).get_users()


async def history(sim):
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{sim.url}/api/v1/history?limit=5",
                               headers={"Authorization": f"Bearer {sim.token}"}) as r:
            return (await r.json())["events"]


async def setup(hass, s, options=None):
    entry = make_entry(s, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def call(hass, service, **data):
    await hass.services.async_call("alarm_control_panel", service, {"entity_id": ENTITY, **data},
                                   blocking=True)


async def test_created_and_used_without_a_code(hass, sim):
    entry = await setup(hass, sim)
    stored = await wait_for(hass, lambda: entry.data.get("service_user"))
    assert len(stored["pin"]) == 8 and stored["pin"].isdigit()
    names = {u["name"]: u for u in await users(sim)}
    assert names["Home Assistant"]["role"] == "Service" and names["Home Assistant"]["id"] == stored["id"]
    await call(hass, "alarm_arm_away")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_AWAY)
    await call(hass, "alarm_disarm")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED)
    assert (await history(sim))[0]["actor"] == "Home Assistant"


async def test_not_created_before_the_guard_has_users(hass, empty_sim):
    entry = await setup(hass, empty_sim)
    await hass.async_block_till_done()
    assert "service_user" not in entry.data
    assert await users(empty_sim) == []


async def test_recreated_when_deleted(hass, sim):
    entry = await setup(hass, sim)
    stored = await wait_for(hass, lambda: entry.data.get("service_user"))
    async with aiohttp.ClientSession() as session:
        await SacClient(session, sim.host, sim.port, sim.token).delete_user(stored["id"])
    await call(hass, "alarm_arm_home")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    await call(hass, "alarm_disarm")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED)
    # Upstream reuses a deleted user's id, so the new user is told apart by its passcode.
    assert entry.data["service_user"]["pin"] != stored["pin"]
    assert [u["name"] for u in await users(sim)].count("Home Assistant") == 1
    assert ir.async_get(hass).async_get_issue("secure_alarm_companion", "service_user_recreated")


async def test_replaced_when_passcode_changed_elsewhere(hass, sim):
    entry = await setup(hass, sim)
    stored = await wait_for(hass, lambda: entry.data.get("service_user"))
    await call(hass, "alarm_arm_home")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    async with aiohttp.ClientSession() as session:
        await SacClient(session, sim.host, sim.port, sim.token).update_user(stored["id"], pin="13572468")
    await call(hass, "alarm_disarm")  # rejected once, then retried with a new user
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED)
    after = entry.data["service_user"]
    assert after["pin"] not in (stored["pin"], "13572468")
    ids = [u["id"] for u in await users(sim) if u["name"] == "Home Assistant"]
    assert ids == [after["id"]]  # the stale user is gone
    assert ir.async_get(hass).async_get_issue("secure_alarm_companion", "service_user_recreated")


async def test_reused_id_never_touches_another_user(hass, sim):
    entry = await setup(hass, sim)
    stored = await wait_for(hass, lambda: entry.data.get("service_user"))
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, sim.host, sim.port, sim.token)
        await client.delete_user(stored["id"])
        guest = await client.create_user("Guest", "24681357", "Guest")
    assert guest["id"] == stored["id"]  # upstream hands the freed id to the next user
    await call(hass, "alarm_arm_home")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    await call(hass, "alarm_disarm")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED)
    by_name = {u["name"]: u for u in await users(sim)}
    assert by_name["Guest"]["id"] == guest["id"]
    assert by_name["Home Assistant"]["id"] == entry.data["service_user"]["id"] != guest["id"]
    # Turning the option off must delete only our user, never the Guest holding the old id.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"codeless_disarm": False, "rotate_service_passcode": False})
    await hass.async_block_till_done()
    assert {u["name"] for u in await users(sim)} == {"Owner", "Guest"}


async def test_concurrent_ensure_creates_one_user(hass, sim):
    entry = await setup(hass, sim)
    stored = await wait_for(hass, lambda: entry.data.get("service_user"))
    service = entry.runtime_data.service_user
    pins = await asyncio.gather(*(service.async_ensure() for _ in range(5)))
    assert set(pins) == {stored["pin"]}
    assert [u["name"] for u in await users(sim)].count("Home Assistant") == 1


async def test_option_off_removes_user_and_requires_a_code(hass, sim):
    entry = await setup(hass, sim)
    await wait_for(hass, lambda: entry.data.get("service_user"))
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"codeless_disarm": False, "rotate_service_passcode": False})
    await hass.async_block_till_done()
    assert "Home Assistant" not in {u["name"] for u in await users(sim)}
    assert "service_user" not in entry.data
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "alarm_disarm")
    assert err.value.translation_key == "code_required"


async def test_rotate(hass, sim):
    entry = await setup(hass, sim)
    before = await wait_for(hass, lambda: entry.data.get("service_user"))
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"codeless_disarm": True, "rotate_service_passcode": True})
    await hass.async_block_till_done()
    after = entry.data["service_user"]
    assert after["id"] == before["id"] and after["pin"] != before["pin"]
    await call(hass, "alarm_arm_home")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    await call(hass, "alarm_disarm")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED)


async def test_option_off_wins_over_a_queued_codeless_action(hass, sim):
    entry = await setup(hass, sim)
    await wait_for(hass, lambda: entry.data.get("service_user"))
    await call(hass, "alarm_arm_home", code="5566")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    lock = entry_lock(hass, entry.entry_id)
    await lock.acquire()
    # Queue the removal first, then a code-less disarm behind it (asyncio.Lock is FIFO).
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    off = asyncio.create_task(hass.config_entries.options.async_configure(
        flow["flow_id"], {"codeless_disarm": False, "rotate_service_passcode": False}))
    await asyncio.sleep(0.1)
    disarm = asyncio.create_task(call(hass, "alarm_disarm"))
    await asyncio.sleep(0.1)
    assert not off.done() and not disarm.done()
    lock.release()
    await off
    with pytest.raises(ServiceValidationError) as err:
        await disarm
    assert err.value.translation_key == "code_required"
    await hass.async_block_till_done()
    assert "Home Assistant" not in {u["name"] for u in await users(sim)}
    assert "service_user" not in entry.data


async def test_replace_creates_nothing_when_the_old_user_cannot_be_deleted(hass, sim):
    entry = await setup(hass, sim)
    stored = await wait_for(hass, lambda: entry.data.get("service_user"))
    await call(hass, "alarm_arm_home")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    async with aiohttp.ClientSession() as session:
        await SacClient(session, sim.host, sim.port, sim.token).update_user(stored["id"], pin="13572468")
    with patch.object(SacClient, "delete_user", side_effect=SacConnectionError("down")):
        with pytest.raises(HomeAssistantError) as err:
            await call(hass, "alarm_disarm")
    assert err.value.translation_key == "cannot_connect"
    assert [u["name"] for u in await users(sim)].count("Home Assistant") == 1
    assert entry.data["service_user"] == stored
    assert hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME


async def test_removed_with_the_integration(hass, sim):
    entry = await setup(hass, sim)
    await wait_for(hass, lambda: entry.data.get("service_user"))
    lock = entry_lock(hass, entry.entry_id)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.data["secure_alarm_companion"][entry.entry_id] is lock  # survives reloads
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert "Home Assistant" not in {u["name"] for u in await users(sim)}
    assert entry.entry_id not in hass.data.get("secure_alarm_companion", {})


async def test_ensure_queued_behind_remove_does_not_recreate(hass, sim):
    # entry.options still says on until the options step returns: only the instance's own
    # flag, set by async_remove under the lock, stops the queued call from recreating the user.
    entry = await setup(hass, sim)
    await wait_for(hass, lambda: entry.data.get("service_user"))
    service = entry.runtime_data.service_user
    lock = entry_lock(hass, entry.entry_id)
    await lock.acquire()
    remove = asyncio.create_task(service.async_remove())
    await asyncio.sleep(0)
    ensure = asyncio.create_task(service.async_ensure())
    replace = asyncio.create_task(service.async_replace())
    await asyncio.sleep(0.05)
    lock.release()
    await remove
    assert await ensure is None and await replace is None
    assert entry.options.get("codeless_disarm", True) is True
    assert "Home Assistant" not in {u["name"] for u in await users(sim)}
    assert "service_user" not in entry.data


async def test_removal_cleans_up_a_user_created_while_it_waited(hass, sim):
    # A call already inside create_user when the entry is removed: removal finds nothing
    # stored, so the call itself must delete the user it made once it sees the entry gone.
    entry = await setup(hass, sim)
    stored = await wait_for(hass, lambda: entry.data.get("service_user"))
    service = entry.runtime_data.service_user
    async with aiohttp.ClientSession() as session:
        await SacClient(session, sim.host, sim.port, sim.token).delete_user(stored["id"])
    hass.config_entries.async_update_entry(
        entry, data={k: v for k, v in entry.data.items() if k != "service_user"})
    gate, inside = asyncio.Event(), asyncio.Event()
    real_create = SacClient.create_user

    async def gated_create(self, *args, **kwargs):
        inside.set()
        await gate.wait()
        return await real_create(self, *args, **kwargs)

    with patch.object(SacClient, "create_user", gated_create):
        ensure = asyncio.create_task(service.async_ensure())
        await asyncio.wait_for(inside.wait(), 5)
        remove = asyncio.create_task(hass.config_entries.async_remove(entry.entry_id))
        await wait_for(hass, lambda: hass.config_entries.async_get_entry(entry.entry_id) is None)
        gate.set()
        assert await ensure is None
        await remove
    await hass.async_block_till_done()
    assert "Home Assistant" not in {u["name"] for u in await users(sim)}


async def test_calls_queued_behind_entry_removal_create_nothing(hass, sim):
    entry = await setup(hass, sim)
    await wait_for(hass, lambda: entry.data.get("service_user"))
    service = entry.runtime_data.service_user
    lock = entry_lock(hass, entry.entry_id)
    await lock.acquire()
    remove = asyncio.create_task(hass.config_entries.async_remove(entry.entry_id))
    await wait_for(hass, lambda: hass.config_entries.async_get_entry(entry.entry_id) is None)
    ensure = asyncio.create_task(service.async_ensure())
    replace = asyncio.create_task(service.async_replace())
    await asyncio.sleep(0.05)
    lock.release()
    await remove
    assert await ensure is None and await replace is None
    await hass.async_block_till_done()
    assert "Home Assistant" not in {u["name"] for u in await users(sim)}


async def test_removal_never_raises_on_a_broken_entry(hass, sim, caplog):
    entry = await setup(hass, sim)
    await wait_for(hass, lambda: entry.data.get("service_user"))
    hass.config_entries.async_update_entry(
        entry, data={k: v for k, v in entry.data.items() if k != "host"})
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert "Error calling entry remove callback" not in caplog.text
    assert "remove it in the app" in caplog.text
    assert sim.token not in caplog.text and entry.data["service_user"]["pin"] not in caplog.text


async def test_not_created_when_the_guard_has_no_owner(hass, sim):
    # Upstream treats dict_key 1 as the owner and hands the smallest free dict_key to the
    # next user, so with the owner gone a new Home Assistant user would become the owner.
    entry = await setup(hass, sim)
    stored = await wait_for(hass, lambda: entry.data.get("service_user"))
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, sim.host, sim.port, sim.token)
        await client.create_user("Guest", "24681357", "Guest")
        owner = next(u for u in await client.get_users() if u["dict_key"] == 1)
        await client.delete_user(owner["id"])
        await client.delete_user(stored["id"])
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "alarm_disarm")
    assert err.value.translation_key == "code_required"
    await hass.async_block_till_done()
    assert not [u for u in await users(sim) if u["dict_key"] == 1 and u["name"] == "Home Assistant"]
    assert "Home Assistant" not in {u["name"] for u in await users(sim)}


async def test_option_can_be_turned_off_before_enrolment(hass, empty_sim):
    entry = await setup(hass, empty_sim)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"codeless_disarm": False, "rotate_service_passcode": False})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["codeless_disarm"] is False
    assert await users(empty_sim) == []
