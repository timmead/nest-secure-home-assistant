"""Secure Alarm Companion integration."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import SacClient, SacError
from .companion import async_get_hub
from .const import CONF_CONTROLLER_PORT, CONF_SERVICE_USER, CONF_TOKEN, DOMAIN, LOGGER
from .coordinator import AppStateCoordinator, SacCoordinator
from .detects import async_follow_detects
from .people import PeopleSync
from .rooms import RoomSync
from .service_user import ServiceUser, async_delete_on_removal, drop_entry_lock
from .sign_in import SignInView
from .websocket import async_register_commands

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS: list[Platform] = [Platform.ALARM_CONTROL_PANEL, Platform.BINARY_SENSOR, Platform.SENSOR]


@dataclass
class SacRuntime:
    client: SacClient
    coordinator: SacCoordinator
    app_state: AppStateCoordinator | None = None
    service_user: ServiceUser | None = None

    async def async_prepare(self) -> None:
        """Before an action without a PIN: the app may need Home Assistant's own Guard user."""
        try:
            if self.service_user is not None:
                await self.service_user.async_ensure()
        except SacError:
            pass  # the action itself will tell


type SacConfigEntry = ConfigEntry[SacRuntime]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Once per start: the commands and the sign-in page stay when an entry is reloaded."""
    async_register_commands(hass)
    hass.http.register_view(SignInView())
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SacConfigEntry) -> bool:
    client = SacClient(async_get_clientsession(hass), entry.data[CONF_HOST], entry.data[CONF_PORT],
                       entry.data[CONF_TOKEN], controller_port=entry.data.get(CONF_CONTROLLER_PORT))
    coordinator = SacCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    app_state = None
    if entry.data.get(CONF_CONTROLLER_PORT):
        app_state = AppStateCoordinator(hass, entry, client)
        await app_state.async_refresh()  # failure is not fatal: the sensor shows unavailable
    service_user = ServiceUser(hass, entry, client)
    entry.runtime_data = SacRuntime(client=client, coordinator=coordinator, app_state=app_state,
                                    service_user=service_user)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start_stream()
    if app_state is not None:
        app_state.async_start_stream()
        PeopleSync(hass, entry, client, app_state).async_start()
        async_follow_detects(hass, entry, coordinator, app_state)
        RoomSync(hass, entry, client, coordinator, app_state).async_start()
    async_get_hub(hass).attach(entry)

    async def _ensure_quietly() -> None:
        try:
            await service_user.async_ensure()
        except SacError as err:
            LOGGER.warning("could not set up the Home Assistant Guard user: %s", err)

    @callback
    def _on_update() -> None:
        # This can fire many times before the user exists; async_ensure's lock and its
        # GET /users check make the extra runs find the stored user instead of creating another.
        if coordinator.data is not None and service_user.enabled and not entry.data.get(CONF_SERVICE_USER):
            entry.async_create_background_task(hass, _ensure_quietly(), f"{DOMAIN} service user")

    _on_update()
    entry.async_on_unload(coordinator.async_add_listener(_on_update))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SacConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: SacConfigEntry) -> None:
    """Delete the Home Assistant Guard user: its passcode works on the keypad. Best effort."""
    def make_client() -> SacClient:
        return SacClient(async_get_clientsession(hass), entry.data[CONF_HOST], entry.data[CONF_PORT],
                         entry.data[CONF_TOKEN], controller_port=entry.data.get(CONF_CONTROLLER_PORT))

    try:
        await async_delete_on_removal(hass, entry, make_client)
    except SacError as err:
        LOGGER.warning("could not delete the Home Assistant Guard user; remove it in the app: %s", err)
    except (KeyError, TypeError, ValueError):  # a damaged entry: no message, it could hold data
        LOGGER.warning("could not delete the Home Assistant Guard user; remove it in the app")
    finally:
        drop_entry_lock(hass, entry.entry_id)
