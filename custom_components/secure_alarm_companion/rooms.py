"""The rooms of the Guard and the Detects are the areas of their devices.

The device registry is the only place they are kept. The app is told of every change, whoever
made it. A room chosen in the app or on a phone arrives as a request in the app's state, is
carried out here in the registry, and so comes back to the app as any other change does.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import hashlib
import json
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, device_registry as dr
from homeassistant.helpers.start import async_at_started

from .api import SacClient, SacError
from .companion import async_get_hub
from .const import DOMAIN, LOGGER
from .coordinator import AppStateCoordinator, SacCoordinator
from .entity import guard_node_id

RETRY_S = 30.0


@callback
def async_rooms(hass: HomeAssistant, entry: ConfigEntry, status: dict[str, Any] | None) -> dict[str, Any] | None:
    """The areas, and the one each device is in. None before there is a Guard."""
    guard = guard_node_id(status)
    if status is None or guard is None:
        return None
    registry = ar.async_get(hass)
    areas = sorted(registry.async_list_areas(), key=lambda a: (a.name.casefold(), a.id))
    known = {a.id for a in areas}
    detects = {d["node_id"] for d in status.get("detects") or [] if d.get("node_id") not in (None, guard)}
    devices = []
    for node, kind in ((guard, "guard"), *((n, "detect") for n in sorted(detects))):
        if device := async_device(hass, entry, node):
            devices.append({"id": node, "name": device.name_by_user or device.name or kind.capitalize(), "kind": kind,
                            "area": device.area_id if device.area_id in known else None})
    out = {"areas": [{"id": a.id, "name": a.name, "aliases": sorted(a.aliases)} for a in areas],
           "devices": devices}
    return {**out, "digest": hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:16]}


@callback
def async_device(hass: HomeAssistant, entry: ConfigEntry, node: str) -> dr.DeviceEntry | None:
    return next((d for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
                 if (DOMAIN, node) in d.identifiers), None)


class RoomSync:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SacClient,
                 coordinator: SacCoordinator, app_state: AppStateCoordinator) -> None:
        self._hass, self._entry, self._client = hass, entry, client
        self._guard, self._app = coordinator, app_state
        self._wake = asyncio.Event()
        # The app's state can be a moment old, so what has been done is remembered here too.
        self._done: list[str] = []  # requests carried out
        self._taken_over = False

    @callback
    def async_start(self) -> None:
        self._entry.async_on_unload(async_at_started(self._hass, self._started))

    @callback
    def _started(self, hass: HomeAssistant) -> None:
        unload = self._entry.async_on_unload
        for event in (ar.EVENT_AREA_REGISTRY_UPDATED, dr.EVENT_DEVICE_REGISTRY_UPDATED):
            unload(hass.bus.async_listen(event, self._registry_changed))
        for coordinator in (self._guard, self._app):
            unload(coordinator.async_add_listener(self._wake.set))
        self._entry.async_create_background_task(hass, self._run(), f"{DOMAIN} rooms")
        self._wake.set()

    @callback
    def _registry_changed(self, _: Any) -> None:
        async_get_hub(self._hass).notify()  # clients see the rooms too
        self._wake.set()

    async def _run(self) -> None:
        wait: Callable[[], Any] = self._wake.wait
        while True:
            await wait()
            self._wake.clear()
            wait = self._wake.wait
            try:
                await self._send_if_needed()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - never the message: it could hold names
                known = isinstance(err, SacError)
                LOGGER.log(10 if known else 40, "cannot tell the app the rooms: %s", type(err).__name__)
                wait = self._retry

    async def _retry(self) -> None:
        await asyncio.sleep(RETRY_S)

    async def _send_if_needed(self) -> None:
        state = (self._app.document or {}).get("rooms")
        if not self._app.last_update_success or not isinstance(state, dict):
            return  # not connected, or an app from before it followed Home Assistant's areas
        status = self._guard.data
        now = async_rooms(self._hass, self._entry, status)
        if now is None or not any(d["kind"] == "guard" for d in now["devices"]):
            return  # Home Assistant does not have the Guard yet
        if state.get("digest") is None and state.get("was") and not self._taken_over:
            self._taken_over = True
            self._take_over(guard_node_id(status), state["was"])
        wanted = state.get("wanted") or {}
        waiting = set()
        for node, request in wanted.items():
            if request["id"] not in self._done:
                if request.get("new") and async_device(self._hass, self._entry, node) is None:
                    waiting.add(request["id"])  # just paired: its device is about to be added
                    continue
                self._move(node, request["area"])
                self._done.append(request["id"])
        done = [r["id"] for r in wanted.values() if r["id"] not in waiting]
        self._done = self._done[-50:]
        now = async_rooms(self._hass, self._entry, status)
        if now is not None and (done or now["digest"] != state.get("digest")):
            await self._client.command("rooms/sync", {**now, "done": done})

    @callback
    def _take_over(self, node: str | None, room: str) -> None:
        """Once: the room that was chosen for the Guard in the app, if there is an area of that name."""
        device = async_device(self._hass, self._entry, node) if node else None
        area = ar.async_get(self._hass).async_get_area_by_name(room)
        if device is not None and device.area_id is None and area is not None:
            dr.async_get(self._hass).async_update_device(device.id, area_id=area.id)

    @callback
    def _move(self, node: str, area_id: str | None) -> None:
        device = async_device(self._hass, self._entry, node)
        if device is None or (area_id is not None and ar.async_get(self._hass).async_get_area(area_id) is None):
            return  # gone in the meantime; the app hears what there is
        dr.async_get(self._hass).async_update_device(device.id, area_id=area_id)
