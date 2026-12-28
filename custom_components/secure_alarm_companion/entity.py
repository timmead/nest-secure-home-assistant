"""Base entities and dynamic device discovery from the coordinator."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SacCoordinator
from .mapping import plain


def guard_node_id(status: dict[str, Any] | None) -> str | None:
    return ((status or {}).get("device") or {}).get("node_id") or None


# Detect entities whose keys the Guard does not share; under the Guard's node id
# they can only have come from the Guard being listed as its own Detect.
_DETECT_ONLY = (("binary_sensor", "opening"), ("binary_sensor", "motion"),
                ("sensor", "battery_health"), ("sensor", "temperature"))


@callback
def remove_guard_detect_ghosts(hass: HomeAssistant, guard_id: str) -> None:
    """Repair what 0.2.x registered when the Guard was listed among the Detects.

    A real Guard reports facts about itself (trait 0x235a0306), so upstream lists
    its node among the Detects whenever the settings file has no detects list. The
    integration then added Detect entities with the Guard's id: Home Assistant
    merged them into the Guard's device, and renamed it "Door Sensor" (model "Nest
    Detect"). Idempotent.
    """
    entities = er.async_get(hass)
    for platform, key in _DETECT_ONLY:
        if entity_id := entities.async_get_entity_id(platform, DOMAIN, f"{guard_id}_{key}"):
            entities.async_remove(entity_id)


class SacEntity(CoordinatorEntity[SacCoordinator]):
    _attr_has_entity_name = True


class GuardEntity(SacEntity):
    def __init__(self, coordinator: SacCoordinator, key: str) -> None:
        super().__init__(coordinator)
        dev = coordinator.data["device"]
        self._node_id = dev["node_id"]
        self._attr_unique_id = f"{self._node_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._node_id)},
            manufacturer=None,
            model=plain(dev.get("model_label")) or "Guard",
            name=plain(dev.get("guard_label")) or "Guard",
            serial_number=dev.get("serial_number"),
            sw_version=dev.get("sw_version"),
        )

    @property
    def status(self) -> dict[str, Any]:
        return self.coordinator.data or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self.status.get("online"))


class DetectEntity(SacEntity):
    def __init__(self, coordinator: SacCoordinator, detect: dict[str, Any], key: str) -> None:
        super().__init__(coordinator)
        self._node_id = detect["node_id"]
        self._attr_unique_id = f"{self._node_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._node_id)},
            via_device=(DOMAIN, coordinator.data["device"]["node_id"]),
            manufacturer=None,
            model="Detect",
            name=plain(detect.get("fixture_label")) or detect.get("where_label") or "Detect",
            serial_number=detect.get("serial_number"),
            sw_version=detect.get("sw_version"),
            # Not an area: upstream says Entryway for a Detect without a room. RoomSync brings the
            # one that was chosen when it was paired.
        )

    @property
    def detect(self) -> dict[str, Any] | None:
        for d in (self.coordinator.data or {}).get("detects") or []:
            if d.get("node_id") == self._node_id:
                return d
        return None

    @property
    def available(self) -> bool:
        d = self.detect
        return (super().available and bool((self.coordinator.data or {}).get("online"))
                and d is not None and bool(d.get("online", True)))


@callback
def async_add_devices(entry: ConfigEntry, coordinator: SacCoordinator,
                      add_entities: Callable[[list[Entity]], None], *,
                      guard: Callable[[dict[str, Any]], list[Entity]],
                      detect: Callable[[dict[str, Any], dict[str, Any]], list[Entity]]) -> None:
    """Add Guard entities once a Guard exists and Detect entities as each Detect appears."""
    seen_guard = False
    seen_detects: set[str] = set()

    @callback
    def _check() -> None:
        nonlocal seen_guard
        status = coordinator.data
        if not guard_node_id(status):
            return
        new: list[Entity] = []
        # A Detect that was removed can be paired again. One that is only missing still has its device.
        listed = {d.get("node_id") for d in status.get("detects") or []}
        registry = dr.async_get(coordinator.hass)
        for nid in seen_detects - listed:
            if registry.async_get_device_by_identifier((DOMAIN, nid), entry.entry_id) is None:
                seen_detects.discard(nid)
        gid = guard_node_id(status)
        if not seen_guard:
            seen_guard = True
            remove_guard_detect_ghosts(coordinator.hass, gid)
            new += guard(status)
        for d in status.get("detects") or []:
            nid = d.get("node_id")
            if nid and nid != gid and nid not in seen_detects:
                seen_detects.add(nid)
                new += detect(status, d)
        if new:
            add_entities(new)

    _check()
    entry.async_on_unload(coordinator.async_add_listener(_check))
