"""Config flow: Supervisor discovery, manual setup and reauth (spec §6.1)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .api import SacAuthError, SacClient, SacError
from .const import (CONF_CODELESS, CONF_CONTROLLER_PORT, CONF_RIGHT_TOLD, CONF_ROTATE, CONF_TOKEN, DEFAULT_PORT,
                    DOMAIN, TITLE)

# A password field, so a form shown again after an error does not display the token.
TOKEN_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
USER_SCHEMA = vol.Schema({
    vol.Required(CONF_HOST): str,
    vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(vol.Coerce(int), vol.Range(1, 65535)),
    vol.Required(CONF_TOKEN): TOKEN_FIELD,
})
TOKEN_SCHEMA = vol.Schema({vol.Required(CONF_TOKEN): TOKEN_FIELD})


class SacConfigFlow(ConfigFlow, domain=DOMAIN):
    """One entry per Home Assistant; unique_id is the domain (plan 3 ruling 5)."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: dict[str, Any] | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> SacOptionsFlow:
        return SacOptionsFlow()

    async def _validate(self, host: str, port: int, token: str) -> dict[str, str]:
        client = SacClient(async_get_clientsession(self.hass), host, port, token)
        try:
            await client.get_users()  # needs the token, works before a Guard exists
        except SacAuthError:
            return {"base": "invalid_auth"}
        except SacError:
            return {"base": "cannot_connect"}
        return {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._validate(user_input[CONF_HOST], user_input[CONF_PORT],
                                          user_input[CONF_TOKEN])
            if not errors:
                await self.async_set_unique_id(DOMAIN)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=TITLE, data={**user_input, CONF_RIGHT_TOLD: True})
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors)

    async def async_step_hassio(self, discovery_info: HassioServiceInfo) -> ConfigFlowResult:
        cfg = discovery_info.config
        data = {CONF_HOST: cfg["host"], CONF_PORT: int(cfg["port"]), CONF_TOKEN: cfg["token"],
                CONF_CONTROLLER_PORT: int(cfg.get("controller_port", 8099))}
        await self.async_set_unique_id(DOMAIN)
        # The app re-announces on every start; a reinstall brings a new token.
        self._abort_if_unique_id_configured(updates=data)
        self._discovered = data
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._discovered is not None
        if user_input is not None:
            d = self._discovered
            errors = await self._validate(d[CONF_HOST], d[CONF_PORT], d[CONF_TOKEN])
            if errors:
                return self.async_abort(reason=errors["base"])
            return self.async_create_entry(title=TITLE, data={**d, CONF_RIGHT_TOLD: True})
        return self.async_show_form(step_id="hassio_confirm")

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._validate(entry.data[CONF_HOST], entry.data[CONF_PORT],
                                          user_input[CONF_TOKEN])
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_TOKEN: user_input[CONF_TOKEN]})
        return self.async_show_form(step_id="reauth_confirm", data_schema=TOKEN_SCHEMA, errors=errors)


class SacOptionsFlow(OptionsFlowWithReload):
    """Actions without a code: turn the service user off, or change its passcode."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            runtime = getattr(self.config_entry, "runtime_data", None)  # unset while not loaded
            service = runtime.service_user if runtime else None
            try:
                if service is None:
                    raise SacError("not loaded")  # the Guard user can't be changed right now
                if not user_input[CONF_CODELESS]:
                    await service.async_remove()
                elif user_input.get(CONF_ROTATE):
                    await service.async_rotate()
            except SacError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(data={CONF_CODELESS: user_input[CONF_CODELESS]})
        schema = vol.Schema({
            vol.Required(CONF_CODELESS, default=self.config_entry.options.get(CONF_CODELESS, True)): bool,
            vol.Optional(CONF_ROTATE, default=False): bool,
        })
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
