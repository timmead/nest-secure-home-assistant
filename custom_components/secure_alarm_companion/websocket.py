"""The websocket commands of contract/companion, for the iOS app.

This module decides who may call what. The app checks the content of what it is sent, so a new
parameter needs only an app update, and a new command needs both.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
from typing import Any

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import instance_id
from homeassistant.loader import async_get_integration

from . import activity
from .api import (SacCommandError, SacConnectionError, SacError, SacManageError, SacNotSentError,
                  SacTooOldError)
from .companion import CompanionHub, async_get_hub, guard_section
from .const import ARM_AWAY, ARM_HOME, CONTRACT_OLDEST, CONTRACT_VERSION, DOMAIN, LOGGER

ADMIN = "admin"
MAX_PARAMS = 3500      # bytes of JSON; the app takes 4096
CONFIRM_S = 10.0       # after the Guard has accepted, how long until it must report the new state
_MODES = {"home": ARM_HOME, "away": ARM_AWAY}
_OUTCOMES = {"INVALID_PIN": "pin_invalid", "PIN_REQUIRED": "pin_invalid", "PIN_LOCKED_OUT": "pin_locked_out",
             "PASSCODE_DISABLED": "pin_disabled", "OUTSIDE_SCHEDULE": "outside_schedule",
             "BLOCKED_BY_ISSUES": "refused"}
# The gateway's words for a command that certainly had no effect. Any other failure, such as a
# missing answer, may still take effect.
_DETAILS = {"command_rejected": "refused", "guard_not_connected": "guard_offline",
            "command_in_flight": "busy", "send_failed": "guard_offline", "build_failed": "failed",
            "invalid_command_json": "failed"}


class CommandFailed(Exception):
    """An answer with an error. The code is for programs."""

    def __init__(self, code: str, message: str, field: str | None = None, job: str | None = None) -> None:
        super().__init__(message)
        self.code, self.field, self.job = code, field, job


def _runtime(hass: HomeAssistant, hub: CompanionHub) -> Any:
    if hub.entry is not None:
        return hub.entry.runtime_data
    if hass.config_entries.async_entries(DOMAIN):
        raise CommandFailed("app_unreachable", "Home Assistant is not connected to the app")
    raise CommandFailed("not_configured", "Secure Alarm Companion is not set up in Home Assistant")


def _known(params: dict, *names: str) -> None:
    if not set(params) <= set(names):  # the name is not repeated: it could be a misplaced value
        raise CommandFailed("invalid", "There is a parameter this command does not have")


async def _info(hass: HomeAssistant, hub: CompanionHub, user: Any, params: dict) -> dict:
    _known(params)
    runtime = _runtime(hass, hub)
    app = hub.sections(admin=False)["app"]
    state = runtime.app_state.data if runtime.app_state else None
    integration = await async_get_integration(hass, DOMAIN)
    document = runtime.app_state.document if runtime.app_state else None
    return {
        "instance_id": await instance_id.async_get(hass),
        "contract": {"version": CONTRACT_VERSION, "oldest": CONTRACT_OLDEST},
        "capabilities": ["alarm", "activity", *(("setup", "options", "settings") if document else ()),
                         *(name for name in ("people", "rooms", "detects", "tags") if document and name in document)],
        "versions": {"integration": str(integration.version), "app": (state or {}).get("version")},
        "app": app,
        "may": hub.rights(user),
        "disarm": hub.right_to_disarm(user),
    }


def _pin(params: dict, *, required: bool) -> str | None:
    pin = params.get("pin")
    if pin is None and not required:
        return None
    if not isinstance(pin, str) or not (pin.isascii() and pin.isdigit()):
        raise CommandFailed("invalid", "Enter a PIN", field="pin")
    return pin


async def _act(runtime: Any, send: Callable[[], Awaitable[dict]], reached: Callable[[dict], bool]) -> dict:
    """Send, then wait until the Guard itself reports the result."""
    not_confirmed = {"result": "not_confirmed"}
    try:
        await send()
    except SacCommandError as err:
        code = _DETAILS.get(err.detail) or _OUTCOMES.get(err.outcome)
        if code is None and err.detail is not None:
            return not_confirmed
        raise CommandFailed(code or "refused", str(err)) from None
    except SacNotSentError as err:
        raise CommandFailed("app_unreachable", str(err)) from None
    except SacConnectionError:
        return not_confirmed  # it was sent, and the answer got lost
    coordinator = runtime.coordinator
    changed = asyncio.Event()
    stop = coordinator.async_add_listener(changed.set)
    try:
        async with asyncio.timeout(CONFIRM_S):
            while not (coordinator.last_update_success and reached(guard_section(coordinator.data, stale=False)
                                                                   or {})):
                changed.clear()
                await changed.wait()
    except TimeoutError:
        return not_confirmed
    finally:
        stop()
    return {"result": "confirmed"}


def _guard(runtime: Any) -> dict:
    guard = guard_section(runtime.coordinator.data, stale=False)
    if guard is None:
        raise CommandFailed("not_ready", "There is no Guard yet")
    return guard


async def _arm(hass: HomeAssistant, hub: CompanionHub, user: Any, params: dict) -> dict:
    # Who may do it is decided by the app, except by one from before it knew the users.
    _known(params, "mode", "pin")
    mode = params.get("mode")
    if not isinstance(mode, str) or mode not in _MODES:
        raise CommandFailed("invalid", "The mode must be home or away", field="mode")
    runtime = _runtime(hass, hub)
    pin, needed = _pin(params, required=False), _guard(runtime)["pin_to_arm"]
    client, service = runtime.client, runtime.service_user

    async def send() -> dict:
        if pin is None:
            await runtime.async_prepare()
        try:
            return await client.arm_as(user.id, user.is_admin, _MODES[mode], pin)
        except SacTooOldError:
            _pin(params, required=needed)
        if pin is not None:
            return await client.arm(_MODES[mode], pin)
        # With Home Assistant's own PIN the Guard's history says "Home Assistant". Without any,
        # it would name the first user, who may have nothing to do with it.
        own = await service.async_ensure()
        try:
            return await client.arm(_MODES[mode], own)
        except SacCommandError as err:
            if own is None or err.outcome != "INVALID_PIN":
                raise
        return await client.arm(_MODES[mode], await service.async_replace(rejected=own))

    return await _act(runtime, send, lambda g: g.get("mode") == mode)


async def _disarm(hass: HomeAssistant, hub: CompanionHub, user: Any, params: dict) -> dict:
    _known(params, "pin")
    pin = _pin(params, required=False)
    runtime = _runtime(hass, hub)
    _guard(runtime)

    async def send() -> dict:
        if pin is None:
            await runtime.async_prepare()
        try:
            return await runtime.client.disarm_as(user.id, user.is_admin, pin)
        except SacTooOldError:
            # Without Home Assistant's own PIN: the app does not check who may use it.
            return await runtime.client.disarm(_pin(params, required=True))

    return await _act(runtime, send, lambda g: g.get("phase") == "disarmed")


async def _panic(hass: HomeAssistant, hub: CompanionHub, user: Any, params: dict) -> dict:
    _known(params)
    runtime = _runtime(hass, hub)
    _guard(runtime)
    return await _act(runtime, runtime.client.panic, lambda g: g.get("phase") == "alarm")


async def _activity(hass: HomeAssistant, hub: CompanionHub, user: Any, params: dict) -> dict:
    _known(params, "limit")
    limit = params.get("limit", activity.DEFAULT)
    if type(limit) is not int or not 1 <= limit <= activity.MOST:
        raise CommandFailed("invalid", f"The limit must be from 1 to {activity.MOST}", field="limit")
    return {"entries": await activity.async_activity(_runtime(hass, hub).client, limit)}


def _forward(name: str) -> Callable[..., Awaitable[dict]]:
    async def forward(hass: HomeAssistant, hub: CompanionHub, user: Any, params: dict) -> dict:
        return await _runtime(hass, hub).client.command(name, params, user_id=user.id)
    return forward


FORWARDED = ("setup/get", "setup/provision", "setup/enrol", "setup/finish", "options/get", "options/set",
             "settings/get", "settings/retry", "settings/resend", "jobs/get", "people/list", "people/set",
             "people/clear", "people/view_pin", "people/suggest_pin", "people/connect", "people/remove_other",
             "rooms/list", "rooms/set", "detects/list", "detects/set", "detects/pair", "detects/remove",
             "tags/list", "tags/add", "tags/set", "tags/remove")
# Every command and who may call it. Compared with contract/companion/commands.yaml by a test.
COMMANDS: dict[str, tuple[str, Callable[..., Awaitable[dict]] | None]] = {
    "info": (POLICY_READ, _info),
    "subscribe": (POLICY_READ, None),
    "arm": (POLICY_CONTROL, _arm),
    "disarm": (POLICY_CONTROL, _disarm),
    "panic": (POLICY_CONTROL, _panic),
    "activity": (POLICY_READ, _activity),
    **{name: (ADMIN, _forward(name)) for name in FORWARDED},
}


@websocket_api.async_response
async def _handle(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    permission, run = COMMANDS[msg["type"].removeprefix(f"{DOMAIN}/")]
    hub = async_get_hub(hass)
    if not (connection.user.is_admin if permission == ADMIN else hub.may(connection.user, permission)):
        raise Unauthorized
    try:
        params = msg.get("params", {})
        if not isinstance(params, dict) or not set(msg) <= {"id", "type", "params"}:
            raise CommandFailed("invalid", "Parameters belong in an object named params")
        if len(json.dumps(params)) > MAX_PARAMS:
            raise CommandFailed("invalid", "The parameters are too long")
        if run is None:
            _known(params)
            hub.subscribe(connection, msg["id"])
            return
        result = await run(hass, hub, connection.user, params)
    except CommandFailed as err:
        failed = err
    except SacManageError as err:
        failed = CommandFailed(err.code, str(err), err.field, err.job)
    except SacTooOldError as err:
        failed = CommandFailed("app_too_old", str(err))
    except SacError:
        failed = CommandFailed("app_unreachable", "Home Assistant cannot reach the app")
    except Exception as err:  # noqa: BLE001 - never the message: it could quote a PIN
        LOGGER.error("%s failed: %s", msg["type"], type(err).__name__)
        failed = CommandFailed("failed", "The integration had an internal error")
    else:
        connection.send_result(msg["id"], result)
        return
    answer = websocket_api.error_message(msg["id"], failed.code, str(failed))
    answer["error"].update({k: v for k, v in (("field", failed.field), ("job", failed.job)) if v is not None})
    connection.send_message(answer)


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    for name in COMMANDS:
        # Only a dict is asked for here: Home Assistant repeats what a stricter schema refuses,
        # in its answer and in its log, and that could be a PIN.
        websocket_api.async_register_command(hass, f"{DOMAIN}/{name}", _handle, vol.Schema(dict))
