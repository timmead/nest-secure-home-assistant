"""Rights, reloads, lost connections and mixed versions of the iOS app's commands."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.auth.const import GROUP_ID_READ_ONLY, GROUP_ID_USER
from homeassistant.helpers import entity_registry as er, instance_id

from custom_components.secure_alarm_companion import companion, websocket
from custom_components.secure_alarm_companion.api import (SacClient, SacCommandError, SacConnectionError,
                                                          SacNotSentError, SacTooOldError)
from custom_components.secure_alarm_companion.companion import async_get_hub
from custom_components.secure_alarm_companion.const import DOMAIN

from .conftest import OWNER_PIN, make_entry, wait_for
from .test_companion_contract import Client

CONTROL = {"arm": {"mode": "home"}, "disarm": {"pin": "1"}, "panic": {}}


async def set_up(hass, sim, **extra):
    entry = make_entry(sim, **extra)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def entry(hass, app_sim):
    entry = await set_up(hass, app_sim)
    await wait_for(hass, lambda: entry.runtime_data.app_state.document)
    yield entry
    if entry.state.recoverable:
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
def user_client(hass, hass_ws_client, hass_admin_user, hass_access_token):
    """A client whose user is in this group. The token is the same user's throughout."""
    async def make(group=None):
        if group is not None:
            await hass.auth.async_update_user(hass_admin_user, group_ids=[group] if group else [])
        return Client(await hass_ws_client(hass, hass_access_token))
    return make


async def test_a_user_who_may_only_look(entry, user_client):
    client = await user_client(GROUP_ID_READ_ONLY)
    assert (await client.call("info"))["may"] == {"view": True, "control": False, "manage": False}
    assert (await client.call("activity"))["entries"] == []
    await client.call("subscribe")
    assert set(await client.until(lambda s: s["guard"])) == {"guard", "app", "me"}
    for name, params in {**CONTROL, **{name: {} for name in websocket.FORWARDED}}.items():
        assert (await client.call(name, params))["code"] == "unauthorized", name


async def test_a_normal_user_controls_but_does_not_manage(entry, user_client):
    client = await user_client(GROUP_ID_USER)
    assert (await client.call("info"))["may"] == {"view": True, "control": True, "manage": False}
    assert (await client.call("arm", {"mode": "home"}))["result"] == "confirmed"
    assert (await client.call("options/get"))["code"] == "unauthorized"


async def test_a_user_without_the_panel_sees_nothing(entry, user_client):
    client = await user_client("")
    for name in websocket.COMMANDS:
        assert (await client.call(name))["code"] == "unauthorized", name


@pytest.mark.parametrize("app_sim", ["empty"], indirect=True)
async def test_before_a_guard_exists_only_administrators(entry, user_client):
    client = await user_client(GROUP_ID_USER)
    for name in ("info", "subscribe", "arm"):
        assert (await client.call(name))["code"] == "unauthorized"


async def test_rights_taken_away_end_the_updates(hass, entry, user_client, hass_admin_user):
    client = await user_client()
    await client.call("subscribe")
    seen = await client.until(lambda s: s["guard"] and s.get("setup"))
    assert set(seen) == {"guard", "app", "me", "setup", "settings", "job"}
    await hass.auth.async_update_user(hass_admin_user, group_ids=[GROUP_ID_USER])
    async_get_hub(hass).notify()
    seen = await client.until(lambda s: s["setup"] is None)
    assert seen["settings"] is None and seen["guard"]
    with patch.object(hass_admin_user.permissions.__class__, "check_entity", return_value=False):
        async_get_hub(hass).notify()
        await client.until(lambda s: not any(s.values()))


async def test_a_subscription_survives_a_reload(hass, entry, user_client):
    client = await user_client()
    await client.call("subscribe")
    await client.until(lambda s: s["guard"] and s["app"]["reachable"])
    assert await hass.config_entries.async_unload(entry.entry_id)
    seen = await client.until(lambda s: not s["app"]["reachable"])
    assert seen["guard"]["stale"] is True and seen["guard"]["mode"] == "disarmed"
    assert (await client.call("options/get"))["code"] == "app_unreachable"
    assert await hass.config_entries.async_setup(entry.entry_id)
    await client.until(lambda s: s["app"]["reachable"] and not s["guard"]["stale"])


async def test_the_app_stops(hass, entry, user_client, app_sim):
    client = await user_client()
    await client.call("subscribe")
    await client.until(lambda s: s["guard"])
    await hass.async_add_executor_job(app_sim.stop)
    seen = await client.until(lambda s: not s["app"]["reachable"] and s["guard"]["stale"])
    assert seen["guard"]["mode"] == "disarmed"
    assert (await client.call("options/get"))["code"] == "app_unreachable"
    assert (await client.call("disarm", {"pin": OWNER_PIN}))["code"] == "app_unreachable"


async def test_unsubscribe_forgets_the_client(hass, entry, user_client):
    client = await user_client()
    await client.call("subscribe")
    hub = async_get_hub(hass)
    assert len(hub._subscriptions) == 1
    await client.ws.close()
    await wait_for(hass, lambda: not hub._subscriptions)


async def test_not_configured(hass, sim, hass_ws_client):
    entry = await set_up(hass, sim)
    client = Client(await hass_ws_client(hass))
    await hass.config_entries.async_remove(entry.entry_id)
    assert (await client.call("info"))["code"] == "not_configured"


async def test_an_app_without_commands(hass, app_sim, user_client):
    """App 0.6 has the state route only."""
    def none(self):
        raise SacTooOldError("old")
    with (patch.object(SacClient, "controller_events", none),
          patch.object(SacClient, "command", AsyncMock(side_effect=SacTooOldError("old")))):
        entry = await set_up(hass, app_sim)
        client = await user_client()
        info = await client.call("info")
        assert info["instance_id"] == await instance_id.async_get(hass)
        assert info["capabilities"] == ["alarm", "activity"] and info["app"]["too_old"] and info["app"]["reachable"]
        assert info["app"]["state"] == "enrolled"
        assert (await client.call("options/get"))["code"] == "app_too_old"
        assert (await client.call("arm", {"mode": "home"}))["result"] == "confirmed"
        assert entry.runtime_data.app_state.update_interval is not None  # still polled
        await hass.config_entries.async_unload(entry.entry_id)


async def test_the_stream_replaces_the_poll(hass, entry):
    app = entry.runtime_data.app_state
    assert app.update_interval is None and app.data["state"] == "ENROLLED"
    assert hass.states.get("sensor.secure_alarm_companion_app_state").state == "enrolled"


@pytest.mark.parametrize("error,want", [
    (SacCommandError("FAILED", "x", "timeout"), "not_confirmed"),
    (SacCommandError("BLOCKED_BY_ISSUES", "x", "gateway_command_timeout"), "refused"),
    (SacCommandError("FAILED", "x", "command_rejected"), "refused"),
    (SacCommandError("FAILED", "x", "guard_not_connected"), "guard_offline"),
    (SacCommandError("PIN_LOCKED_OUT", "x"), "pin_locked_out"),
    (SacCommandError("OUTSIDE_SCHEDULE", "x"), "outside_schedule"),
    (SacCommandError("PASSCODE_DISABLED", "x"), "pin_disabled"),
    (SacCommandError("FAILED", "x"), "refused"),
    (SacConnectionError("lost"), "not_confirmed"),
    (SacNotSentError("no"), "app_unreachable"),
])
async def test_disarm_answers(hass, entry, user_client, error, want):
    client = await user_client()
    with patch.object(SacClient, "disarm_as", AsyncMock(side_effect=error)):
        answer = await client.call("disarm", {"pin": "1"})
    assert answer.get("result", answer.get("code")) == want


async def test_accepted_but_never_reported(hass, entry, user_client):
    client = await user_client()
    with (patch.object(SacClient, "arm_as", AsyncMock(return_value={"ok": True})),
          patch.object(websocket, "CONFIRM_S", 0.2)):
        assert (await client.call("arm", {"mode": "away"}))["result"] == "not_confirmed"


async def test_arming_without_a_pin_and_an_older_app(hass, entry, user_client, app_sim):
    client = await user_client()
    pins = []
    real = SacClient.arm

    async def arm(self, mode, pin):
        pins.append(pin)
        return await real(self, mode, pin)
    monkey = patch.object(SacClient, "arm_as", AsyncMock(side_effect=SacTooOldError("old")))
    with monkey, patch.object(SacClient, "arm", arm):
        assert (await client.call("arm", {"mode": "home"}))["result"] == "confirmed"
    assert pins == [entry.data["service_user"]["pin"]]  # Home Assistant's own, not the first user
    await client.call("disarm", {"pin": OWNER_PIN})
    options = await client.call("options/get")
    await client.call("options/set", {"revision": options["revision"], "values": {"arming_requires_auth": True}})
    await entry.runtime_data.coordinator.async_refresh()
    with monkey:
        answer = await client.call("arm", {"mode": "home"})
    assert (answer["code"], answer["field"]) == ("invalid", "pin")
    assert (await client.call("arm", {"mode": "home"}))["result"] == "confirmed"  # an administrator


async def test_panic(entry, user_client, app_sim, hass):
    client = await user_client()
    call = asyncio.create_task(client.call("panic"))
    await asyncio.sleep(0.3)
    await app_sim.control(hass, "/sim/guard", alarm=3)
    assert (await call)["result"] == "confirmed"


def test_countdowns_in_seconds_or_milliseconds():
    status = {"device": {"node_id": "1"}, "arm_mode": "AWAY_AND_GUARDING", "arm_state": "ARMING"}
    for value, want in ((1_800_000_000, 1_800_000_000_000), (1_800_000_000_123, 1_800_000_000_123),
                        (None, None), (0, None), (True, None)):
        section = companion.guard_section({**status, "expected_arm_time_ms": value}, stale=False)
        assert section["phase"] == "arming" and section["countdown_ends"] == want


def test_the_guard_is_not_its_own_detect():
    status = {"device": {"node_id": "1"}, "detects": [{"node_id": "1"}, {"node_id": "2", "placement": "WALL",
                                                                          "open_close_state": "OPEN"}]}
    detects = companion.guard_section(status, stale=False)["detects"]
    assert [(d["id"], d["open"]) for d in detects] == [("2", None)]


async def test_an_old_guards_panel_does_not_count(hass, entry, user_client):
    registry = er.async_get(hass)
    hub = async_get_hub(hass)
    current = hub.panel_entity_id()
    registry.async_get_or_create("alarm_control_panel", DOMAIN, "0000000000000001_alarm", config_entry=entry)
    assert hub.panel_entity_id() == current
    registry.async_remove(current)
    assert hub.panel_entity_id() is None
