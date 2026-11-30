"""Secure Alarm Companion integration."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SacClient
from .const import CONF_CONTROLLER_PORT, CONF_TOKEN
from .coordinator import AppStateCoordinator, SacCoordinator

PLATFORMS: list[Platform] = [Platform.ALARM_CONTROL_PANEL, Platform.BINARY_SENSOR, Platform.SENSOR]


@dataclass
class SacRuntime:
    client: SacClient
    coordinator: SacCoordinator
    app_state: AppStateCoordinator | None = None
    service_user: object | None = None   # ServiceUser (Task 8)


type SacConfigEntry = ConfigEntry[SacRuntime]


async def async_setup_entry(hass: HomeAssistant, entry: SacConfigEntry) -> bool:
    client = SacClient(async_get_clientsession(hass), entry.data[CONF_HOST], entry.data[CONF_PORT],
                       entry.data[CONF_TOKEN], controller_port=entry.data.get(CONF_CONTROLLER_PORT))
    coordinator = SacCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    app_state = None
    if entry.data.get(CONF_CONTROLLER_PORT):
        app_state = AppStateCoordinator(hass, entry, client)
        await app_state.async_refresh()  # failure is not fatal: the sensor shows unavailable
    entry.runtime_data = SacRuntime(client=client, coordinator=coordinator, app_state=app_state)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start_stream()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SacConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
