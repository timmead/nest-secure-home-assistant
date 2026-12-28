"""The devices of the Detects follow the app: their names, and which there still are.

Entities are added as Detects appear (entity.py). A device is only removed when both the app's
list of paired Detects and the Guard's status are without it. The one can be a moment behind the
other, and removing a device takes it out of the user's automations.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .coordinator import AppStateCoordinator, SacCoordinator
from .entity import guard_node_id
from .mapping import plain


@callback
def async_follow_detects(hass: HomeAssistant, entry: ConfigEntry, coordinator: SacCoordinator,
                         app_state: AppStateCoordinator) -> None:
    @callback
    def follow() -> None:
        status = coordinator.data
        guard = guard_node_id(status)
        if status is None or guard is None or not coordinator.last_update_success:
            return
        listed = {d["node_id"]: d for d in status.get("detects") or [] if d.get("node_id")}
        paired = ((app_state.document or {}).get("detects") or {}).get("paired")
        registry = dr.async_get(hass)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            node = next((i[1] for i in device.identifiers if i[0] == DOMAIN), None)
            if node is None or node == guard or device.model != "Detect":
                continue
            if node in listed:
                name = plain(listed[node].get("fixture_label"))
                if name and name != device.name:  # a name given in Home Assistant itself still wins there
                    registry.async_update_device(device.id, name=name)
            elif app_state.last_update_success and isinstance(paired, list) and node not in paired:
                registry.async_remove_device(device.id)

    for source in (coordinator, app_state):
        entry.async_on_unload(source.async_add_listener(follow))
    follow()
