"""Binary sensors for the Guard and each Detect (spec §6.2)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass, BinarySensorEntity, BinarySensorEntityDescription)
from homeassistant.const import EntityCategory
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from . import SacConfigEntry
from .const import MOTION_WINDOW_S
from .entity import DetectEntity, GuardEntity, async_add_devices


@dataclass(frozen=True, kw_only=True)
class SacBinaryDescription(BinarySensorEntityDescription):
    is_on: Callable[[dict[str, Any]], bool]


MAINS_LOST = {"code": None, "label": "Mains power disconnected"}


def _mains(status: dict[str, Any]) -> bool:
    return bool((status.get("power") or {}).get("ac_present"))


def _problems(status: dict[str, Any]) -> list[dict[str, Any]]:
    """The Guard's own issues, and mains loss, which it does not list among them."""
    issues = list(status.get("blocking_issues") or [])
    return issues if _mains(status) else [*issues, MAINS_LOST]


GUARD_SENSORS = (
    SacBinaryDescription(key="tamper", translation_key="tamper",
                         device_class=BinarySensorDeviceClass.TAMPER,
                         is_on=lambda s: s.get("tamper_state") == "TAMPERED"),
    SacBinaryDescription(key="power", translation_key="mains_power",
                         device_class=BinarySensorDeviceClass.POWER,
                         is_on=_mains),
    SacBinaryDescription(key="problem", translation_key="problem",
                         device_class=BinarySensorDeviceClass.PROBLEM,
                         is_on=lambda s: bool(_problems(s))),
    SacBinaryDescription(key="battery_low", translation_key="backup_battery_low",
                         device_class=BinarySensorDeviceClass.BATTERY,
                         is_on=lambda s: (s.get("power") or {}).get("battery_health") in ("LOW", "VERY_LOW")),
)

DETECT_SENSORS = (
    SacBinaryDescription(key="tamper", translation_key="tamper",
                         device_class=BinarySensorDeviceClass.TAMPER,
                         is_on=lambda d: d.get("tamper_state") == "TAMPERED"),
    SacBinaryDescription(key="battery_low", device_class=BinarySensorDeviceClass.BATTERY,
                         is_on=lambda d: d.get("battery_status") in ("LOW", "CRITICAL")),
)

OPENING_CLASS = {"DOOR": BinarySensorDeviceClass.DOOR, "WINDOW": BinarySensorDeviceClass.WINDOW}


async def async_setup_entry(hass: HomeAssistant, entry: SacConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data.coordinator

    def guard(status):
        return ([GuardBinary(coordinator, d) for d in GUARD_SENSORS]
                + [GuardConnectivity(coordinator, "connectivity")])

    def detect(status, d):
        entities = [DetectBinary(coordinator, d, desc) for desc in DETECT_SENSORS]
        entities += [DetectMotion(coordinator, d, "motion"),
                     DetectConnectivity(coordinator, d, "connectivity")]
        if d.get("placement") != "WALL":  # a wall-mounted Detect is a motion sensor only
            entities.append(DetectOpening(coordinator, d, "opening"))
        return entities

    async_add_devices(entry, coordinator, async_add_entities, guard=guard, detect=detect)


class GuardBinary(GuardEntity, BinarySensorEntity):
    entity_description: SacBinaryDescription

    def __init__(self, coordinator, description: SacBinaryDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool:
        return self.entity_description.is_on(self.status)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key == "problem":
            return {"issues": _problems(self.status)}
        return None


class GuardConnectivity(GuardEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:  # must stay available to report that the Guard is offline
        return self.coordinator.last_update_success and self.coordinator.data is not None

    @property
    def is_on(self) -> bool:
        return bool(self.status.get("online"))


class DetectBinary(DetectEntity, BinarySensorEntity):
    entity_description: SacBinaryDescription

    def __init__(self, coordinator, detect, description: SacBinaryDescription) -> None:
        super().__init__(coordinator, detect, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool:
        return self.entity_description.is_on(self.detect or {})


class DetectOpening(DetectEntity, BinarySensorEntity):
    def __init__(self, coordinator, detect, key) -> None:
        super().__init__(coordinator, detect, key)
        self._attr_device_class = OPENING_CLASS.get(detect.get("placement"),
                                                    BinarySensorDeviceClass.OPENING)

    @property
    def is_on(self) -> bool:
        return (self.detect or {}).get("open_close_state") == "OPEN"


class DetectConnectivity(DetectEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        return (self.coordinator.last_update_success
                and bool((self.coordinator.data or {}).get("online")) and self.detect is not None)

    @property
    def is_on(self) -> bool:
        return bool((self.detect or {}).get("online"))


class DetectMotion(DetectEntity, BinarySensorEntity):
    """Motion expires locally: upstream computes it from the clock and never pushes the end."""

    _attr_device_class = BinarySensorDeviceClass.MOTION
    _unsub: CALLBACK_TYPE | None = None

    def _remaining(self) -> float:
        ts = (self.detect or {}).get("last_motion_utc")
        last = dt_util.parse_datetime(ts) if ts else None
        if last is None:
            return 0.0
        return MOTION_WINDOW_S - (dt_util.utcnow() - last).total_seconds()

    @property
    def is_on(self) -> bool:
        return self._remaining() > 0

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._schedule_clear()
        self.async_on_remove(self._cancel)

    @callback
    def _handle_coordinator_update(self) -> None:
        self._schedule_clear()
        super()._handle_coordinator_update()

    @callback
    def _schedule_clear(self) -> None:
        self._cancel()
        remaining = self._remaining()
        if remaining > 0:
            self._unsub = async_call_later(self.hass, remaining + 0.5, self._clear)

    @callback
    def _clear(self, _now: datetime) -> None:
        self._unsub = None
        self.async_write_ha_state()

    @callback
    def _cancel(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
