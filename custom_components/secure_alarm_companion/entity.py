"""Base entities and dynamic device discovery from the coordinator."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import SacCoordinator


def guard_node_id(status: dict[str, Any] | None) -> str | None:
    return ((status or {}).get("device") or {}).get("node_id") or None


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
            manufacturer=MANUFACTURER,
            model=dev.get("model_label") or "Nest Guard",
            name=dev.get("guard_label") or "Nest Guard",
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
            manufacturer=MANUFACTURER,
            model="Nest Detect",
            name=detect.get("fixture_label") or detect.get("where_label") or "Nest Detect",
            serial_number=detect.get("serial_number"),
            sw_version=detect.get("sw_version"),
            suggested_area=detect.get("where_label") or None,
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
        if not seen_guard:
            seen_guard = True
            new += guard(status)
        for d in status.get("detects") or []:
            nid = d.get("node_id")
            if nid and nid not in seen_detects:
                seen_detects.add(nid)
                new += detect(status, d)
        if new:
            add_entities(new)

    _check()
    entry.async_on_unload(coordinator.async_add_listener(_check))
