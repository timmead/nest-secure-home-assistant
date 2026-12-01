"""Sensors: Guard backup battery, Detect battery health and temperature, app state."""
from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass, SensorEntity, SensorStateClass)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import SacConfigEntry
from .const import DOMAIN, TITLE
from .entity import DetectEntity, GuardEntity, async_add_devices

BATTERY_HEALTH = ["ok", "degraded", "low", "critical"]
APP_STATES = ["unprovisioned", "provisioned", "enrolled", "fault"]


async def async_setup_entry(hass: HomeAssistant, entry: SacConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    runtime = entry.runtime_data
    coordinator = runtime.coordinator
    if runtime.app_state is not None:
        async_add_entities([AppStateSensor(runtime.app_state, entry)])
    async_add_devices(
        entry, coordinator, async_add_entities,
        guard=lambda status: [GuardBattery(coordinator, "battery")],
        detect=lambda status, d: [DetectBatteryHealth(coordinator, d, "battery_health"),
                                  DetectTemperature(coordinator, d, "temperature")])


class GuardBattery(GuardEntity, SensorEntity):
    _attr_translation_key = "backup_battery"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> int | None:
        return (self.status.get("power") or {}).get("battery_pct")


class DetectBatteryHealth(DetectEntity, SensorEntity):
    _attr_translation_key = "battery_health"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = BATTERY_HEALTH

    @property
    def native_value(self) -> str | None:
        value = str((self.detect or {}).get("battery_health") or "").lower()
        return value if value in BATTERY_HEALTH else None


class DetectTemperature(DetectEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> float | None:
        return (self.detect or {}).get("battery_temperature_c")


class AppStateSensor(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "app_state"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = APP_STATES
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry: SacConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_app_state"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name=TITLE,
                                            entry_type=DeviceEntryType.SERVICE)

    @property
    def native_value(self) -> str | None:
        value = str((self.coordinator.data or {}).get("state") or "").lower()
        return value if value in APP_STATES else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"problems": list((self.coordinator.data or {}).get("problems") or [])}
