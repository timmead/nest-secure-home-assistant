"""Who may disarm from a dashboard or the phone."""
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.auth.const import GROUP_ID_READ_ONLY, GROUP_ID_USER
from homeassistant.components.alarm_control_panel import AlarmControlPanelState
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.secure_alarm_companion.api import SacClient, SacTooOldError
from custom_components.secure_alarm_companion.const import CONF_RIGHT_TOLD, DOMAIN
from custom_components.secure_alarm_companion.people import RIGHT_ISSUE

from .conftest import OWNER_PIN, wait_for
from .test_alarm_panel import ENTITY
from .test_companion import set_up, user_client  # noqa: F401
from .test_people import PIN, Home, home  # noqa: F401


@pytest.fixture
async def house(hass, home):  # noqa: F811
    """`home` with Jo, a normal user with a PIN, and the Guard armed."""
    home.jo = await hass.auth.async_create_user("Jo", group_ids=[GROUP_ID_USER])
    await home.give_pin(await home.until_named("Jo"))
    await act(hass, "alarm_arm_home")
    await is_now(hass, AlarmControlPanelState.ARMED_HOME)
    return home


async def act(hass, service, user=None, **data):
    await hass.services.async_call("alarm_control_panel", service, {"entity_id": ENTITY, **data},
                                   blocking=True, context=Context(user_id=user.id if user else None))


async def is_now(hass, state):
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == state)


async def refused(hass, user, **data):
    with pytest.raises(ServiceValidationError) as err:
        await act(hass, "alarm_disarm", user, **data)
    assert hass.states.get(ENTITY).state != AlarmControlPanelState.DISARMED
    return err.value.translation_key


async def give_right(home, right, name="Jo"):  # noqa: F811
    person = await home.until_named(name)
    await home.entry.runtime_data.client.command(
        "people/set", {"id": person["id"], "revision": person["revision"], "values": {"disarm": right}})


async def test_the_panel_asks_the_app(hass, house):
    assert await refused(hass, house.jo) == "disarm_not_allowed"
    assert await refused(hass, house.jo, code=PIN) == "disarm_not_allowed"
    await give_right(house, "pin")
    assert await refused(hass, house.jo) == "code_required_for_you"
    assert await refused(hass, house.jo, code="0000") == "invalid_pin"
    await act(hass, "alarm_disarm", house.jo, code=PIN)
    await is_now(hass, AlarmControlPanelState.DISARMED)
    await act(hass, "alarm_arm_away", house.jo)
    await is_now(hass, AlarmControlPanelState.ARMED_AWAY)
    await give_right(house, "yes")
    await act(hass, "alarm_disarm", house.jo)
    await is_now(hass, AlarmControlPanelState.DISARMED)


async def test_a_script_runs_as_the_user_and_an_automation_as_nobody(hass, house):
    disarm = {"action": "alarm_control_panel.alarm_disarm", "target": {"entity_id": ENTITY}}
    assert await async_setup_component(hass, "script", {"script": {"off": {"sequence": [disarm]}}})
    assert await async_setup_component(hass, "automation", {"automation": {
        "id": "a", "alias": "a", "triggers": {"trigger": "event", "event_type": "go"}, "actions": [disarm]}})
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("script", "off", {}, blocking=True, context=Context(user_id=house.jo.id))
    hass.bus.async_fire("go")
    await is_now(hass, AlarmControlPanelState.DISARMED)


async def test_a_default_code_is_not_somebody_typing(hass, house):
    await give_right(house, "pin")
    entity = hass.data["alarm_control_panel"].get_entity(ENTITY)
    entity._alarm_control_panel_option_default_code = OWNER_PIN
    assert await refused(hass, house.jo) == "code_required_for_you"


async def test_users_who_are_nobody(hass, house):
    gone = Context(user_id="0" * 32)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("alarm_control_panel", "alarm_disarm", {"entity_id": ENTITY},
                                       blocking=True, context=gone)
    await give_right(house, "yes")
    await hass.auth.async_update_user(house.jo, is_active=False)
    assert await refused(hass, house.jo, code=OWNER_PIN) == "disarm_not_allowed"
    addon = await hass.auth.async_create_system_user("Add-on", group_ids=["system-admin"])
    await act(hass, "alarm_disarm", addon)
    await is_now(hass, AlarmControlPanelState.DISARMED)


async def test_the_app_cannot_be_asked(hass, house, app_sim):
    await hass.async_add_executor_job(app_sim.stop)
    with patch.object(SacClient, "disarm") as plain, pytest.raises(HomeAssistantError):
        entity = hass.data["alarm_control_panel"].get_entity(ENTITY)
        entity.async_set_context(Context(user_id=house.jo.id))
        await entity.async_alarm_disarm(PIN)
    plain.assert_not_called()  # not a way around the check


async def test_an_app_from_before(hass, house):
    with patch.object(SacClient, "command", AsyncMock(side_effect=SacTooOldError("old"))):
        await act(hass, "alarm_disarm", house.jo)
    await is_now(hass, AlarmControlPanelState.DISARMED)


async def test_the_phone(hass, house, user_client, hass_admin_user):  # noqa: F811
    hass_admin_user.is_owner = False
    client = await user_client(GROUP_ID_USER)
    assert (await client.call("info"))["disarm"] == "no"
    assert (await client.call("disarm", {"pin": OWNER_PIN}))["code"] == "not_allowed"
    await give_right(house, "pin", hass_admin_user.name)
    await wait_for(hass, lambda: house.entry.runtime_data.app_state.document["people"]["rights"])
    assert (await client.call("info"))["disarm"] == "pin"
    answer = await client.call("disarm")
    assert (answer["code"], answer["field"]) == ("pin_required", "pin")
    await give_right(house, "yes", hass_admin_user.name)
    assert (await client.call("disarm"))["result"] == "confirmed"
    with patch.object(SacClient, "command", AsyncMock(side_effect=SacTooOldError("old"))):
        answer = await client.call("disarm")
    assert (answer["code"], answer["field"]) == ("invalid", "pin")
    await user_client(GROUP_ID_READ_ONLY)
    assert (await client.call("info"))["disarm"] == "no"


async def test_it_is_said_once(hass, app_sim, hass_client, hass_admin_user):
    assert await async_setup_component(hass, "repairs", {})
    for name, group in (("Jo", GROUP_ID_USER), ("Tablet", GROUP_ID_READ_ONLY), ("Ann", "system-admin")):
        await hass.auth.async_create_user(name, group_ids=[group])
    entry = await set_up(hass, app_sim)
    issues = ir.async_get(hass)
    issue = await wait_for(hass, lambda: issues.async_get_issue(DOMAIN, RIGHT_ISSUE))
    assert issue.translation_placeholders == {"names": "Jo"} and entry.data[CONF_RIGHT_TOLD] is True
    web = await hass_client()
    flow = await (await web.post("/api/repairs/issues/fix",
                                 json={"handler": DOMAIN, "issue_id": RIGHT_ISSUE})).json()
    assert flow["description_placeholders"] == {"names": "Jo"}
    done = await (await web.post(f"/api/repairs/issues/fix/{flow['flow_id']}", json={})).json()
    assert done["type"] == "create_entry"
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, RIGHT_ISSUE) is None
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_new_installation_is_not_told(hass, app_sim):
    await hass.auth.async_create_user("Jo", group_ids=[GROUP_ID_USER])
    entry = await set_up(hass, app_sim, **{CONF_RIGHT_TOLD: True})
    people = Home(hass, entry)
    await people.until_named("Jo")
    assert ir.async_get(hass).async_get_issue(DOMAIN, RIGHT_ISSUE) is None
    await hass.config_entries.async_unload(entry.entry_id)
