"""Push coordinator: the Guard snapshot from the app's event stream."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import SacAuthError, SacClient, SacConnectionError, SacError, SacTooOldError
from .const import CONSISTENCY_REFRESH, DOMAIN, LOGGER

STATUS_EVENTS = ("state", "arm_change")  # both carry the full normalised status
MAX_BACKOFF_S = 30.0


PINS_ISSUE = "guard_pins_not_updated"


class SacCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Holds the latest status. None means the app has no Guard yet (spec §5.6)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SacClient) -> None:
        super().__init__(hass, LOGGER, config_entry=entry, name=DOMAIN,
                         update_interval=CONSISTENCY_REFRESH)
        self.client = client

    async def _async_update_data(self) -> dict[str, Any] | None:
        try:
            return await self.client.get_status()
        except SacAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except SacError as err:
            raise UpdateFailed(str(err)) from err

    @callback
    def async_start_stream(self) -> None:
        self.config_entry.async_create_background_task(
            self.hass, self._run_stream(), f"{DOMAIN} event stream")

    async def _run_stream(self) -> None:
        backoff = 1.0
        failing = False
        while True:
            try:
                async for name, payload in self.client.events():
                    backoff = 1.0
                    if failing:
                        failing = False
                        LOGGER.info("event stream recovered")
                    if name in STATUS_EVENTS and isinstance(payload, dict):
                        self.async_set_updated_data(payload)
                raise SacConnectionError("event stream closed by the app")
            except SacAuthError:
                self.config_entry.async_start_reauth(self.hass)
                return
            except SacError as err:
                self._log_stream_failure(failing, "event stream: %s; reconnecting in %.0f s", err, backoff)
                failing = True
                self.async_set_update_error(UpdateFailed(str(err)))
            except Exception as err:  # noqa: BLE001 - the loop must survive anything but cancellation
                if failing:
                    LOGGER.debug("event stream failed unexpectedly again: %s", type(err).__name__)
                else:
                    LOGGER.warning("event stream failed unexpectedly; reconnecting", exc_info=True)
                failing = True
                self.async_set_update_error(UpdateFailed(type(err).__name__))
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_S)
            await self.async_refresh()  # catch up; the stream's first frame follows anyway

    @staticmethod
    def _log_stream_failure(repeat: bool, msg: str, *args: object) -> None:
        LOGGER.log(logging.DEBUG if repeat else logging.WARNING, msg, *args)


APP_STATE_REFRESH = timedelta(seconds=30)
STREAM_RECHECK_S = 60.0  # how often an app without the stream is asked again; it may be updated


class AppStateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """The controller's state, from its event stream. Apps older than 0.7.0 are polled."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SacClient) -> None:
        super().__init__(hass, LOGGER, config_entry=entry, name=f"{DOMAIN} app state",
                         update_interval=APP_STATE_REFRESH)
        self.client = client
        self.document: dict[str, Any] | None = None  # the last {setup, settings, job}
        self.too_old = False

    @callback
    def async_start_stream(self) -> None:
        self.config_entry.async_create_background_task(self.hass, self._run_stream(), f"{DOMAIN} app stream")

    async def _run_stream(self) -> None:
        backoff = 1.0
        while True:
            wait = backoff
            try:
                async for name, payload in self.client.controller_events():
                    if name == "state" and isinstance(payload, dict) and isinstance(payload.get("setup"), dict):
                        backoff = 1.0
                        self._take(payload)
                raise SacConnectionError("event stream closed by the app")
            except SacTooOldError:
                self.document, self.too_old, wait = None, True, STREAM_RECHECK_S
            except SacAuthError:
                self.config_entry.async_start_reauth(self.hass)
                return
            except Exception as err:  # noqa: BLE001 - the loop must survive anything but cancellation
                LOGGER.debug("app stream: %s", type(err).__name__ if not isinstance(err, SacError) else err)
                backoff = min(backoff * 2, MAX_BACKOFF_S)
            self.update_interval = APP_STATE_REFRESH  # poll until the stream is back
            await self.async_refresh()
            await asyncio.sleep(wait)

    @callback
    def _take(self, document: dict[str, Any]) -> None:
        self.document, self.too_old = document, False
        self.update_interval = None
        self._report_pins(document.get("settings"))
        self.async_set_updated_data({**document["setup"], "settings": document.get("settings")})

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            state = await self.client.get_controller_state()
        except SacAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except SacError as err:
            raise UpdateFailed(str(err)) from err
        self._report_pins(state.get("settings"))
        return state

    def _report_pins(self, settings: Any) -> None:
        """Raise or clear the PIN repair issue. App versions before 0.6.0 send no `settings`."""
        pins = settings.get("pins") if isinstance(settings, dict) else None
        pins = pins if isinstance(pins, dict) else {}
        if pins.get("refused") or pins.get("overdue"):
            ir.async_create_issue(self.hass, DOMAIN, PINS_ISSUE, is_fixable=False,
                                  severity=ir.IssueSeverity.WARNING, translation_key=PINS_ISSUE)
        else:
            ir.async_delete_issue(self.hass, DOMAIN, PINS_ISSUE)
