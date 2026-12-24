"""The Guard as a native alarm panel (spec §6.2, §6.3)."""
from __future__ import annotations

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity, AlarmControlPanelEntityFeature, AlarmControlPanelState, CodeFormat)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SacConfigEntry
from .api import SacCommandError, SacError
from .const import ARM_AWAY, ARM_HOME, DOMAIN
from .entity import GuardEntity, async_add_devices
from .mapping import panel_state

PIN_OUTCOMES = {"INVALID_PIN": "invalid_pin", "PASSCODE_DISABLED": "passcode_disabled",
                "OUTSIDE_SCHEDULE": "outside_schedule", "PIN_LOCKED_OUT": "pin_locked_out"}


async def async_setup_entry(hass: HomeAssistant, entry: SacConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_devices(entry, coordinator, async_add_entities,
                      guard=lambda status: [GuardAlarmPanel(coordinator, entry)],
                      detect=lambda status, d: [])


class GuardAlarmPanel(GuardEntity, AlarmControlPanelEntity):
    _attr_name = None
    _attr_code_format = CodeFormat.NUMBER
    _attr_supported_features = (AlarmControlPanelEntityFeature.ARM_HOME
                                | AlarmControlPanelEntityFeature.ARM_AWAY
                                | AlarmControlPanelEntityFeature.TRIGGER)

    def __init__(self, coordinator, entry: SacConfigEntry) -> None:
        super().__init__(coordinator, "alarm")
        self._entry = entry

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        return panel_state(self.status)

    @property
    def code_arm_required(self) -> bool:
        # Home Assistant defaults this to True; mirror the Guard's option instead.
        return bool((self.status.get("guard_options") or {}).get("arming_requires_auth"))

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._arm(ARM_HOME, code)

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._arm(ARM_AWAY, code)

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        if code:
            await _run(self.coordinator.client.disarm(code))
            return
        await self._without_code(self.coordinator.client.disarm, required=True)

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        await _run(self.coordinator.client.panic())

    async def _arm(self, mode: str, code: str | None) -> None:
        if code:
            await _run(self.coordinator.client.arm(mode, code))
            return
        # Send the service PIN so history says "Home Assistant", not the first user (ruling 3).
        await self._without_code(lambda pin: self.coordinator.client.arm(mode, pin), required=False)

    async def _without_code(self, send, *, required: bool) -> None:
        """Send with the service user's PIN; replace the user once if upstream rejects it."""
        service = self._entry.runtime_data.service_user
        try:
            pin = await service.async_ensure() if service else None
        except SacError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="cannot_connect") from err
        if pin is None:
            if required:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="code_required")
            await _run(send(None))
            return
        try:
            await send(pin)
            return
        except SacCommandError as err:
            if err.outcome != "INVALID_PIN":
                raise _translate(err) from err
        except SacError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="cannot_connect") from err
        # Someone edited or removed the user outside Home Assistant (spec §6.3).
        try:
            pin = await service.async_replace(rejected=pin)
        except SacError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="cannot_connect") from err
        if pin is None:  # turned off meanwhile
            if required:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="code_required")
            await _run(send(None))
            return
        await _run(send(pin))


def _translate(err: SacCommandError) -> HomeAssistantError:
    if err.outcome in PIN_OUTCOMES:
        return ServiceValidationError(translation_domain=DOMAIN, translation_key=PIN_OUTCOMES[err.outcome])
    return HomeAssistantError(translation_domain=DOMAIN, translation_key="command_failed",
                              translation_placeholders={"message": str(err)})


async def _run(awaitable) -> dict:
    """Await a client call and translate its errors for the user."""
    try:
        return await awaitable
    except SacCommandError as err:
        raise _translate(err) from err
    except SacError as err:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="cannot_connect") from err
