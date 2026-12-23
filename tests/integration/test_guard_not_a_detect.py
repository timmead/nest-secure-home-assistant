"""A real Guard reports facts about itself, and upstream then lists it among the
Detects (with the default label "Door Sensor"). The integration must never treat
the Guard's own node as a Detect, and must repair what 0.2.x registered."""
from types import SimpleNamespace

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.secure_alarm_companion.const import DOMAIN
from custom_components.secure_alarm_companion.entity import (
    async_add_devices,
    remove_guard_detect_ghosts,
)

GUARD = "18b43000004052c7"
DETECT = "18b4300000000002"


class StubCoordinator:
    def __init__(self, hass, data):
        self.hass, self.data, self.listeners = hass, data, []

    def async_add_listener(self, cb):
        self.listeners.append(cb)
        return lambda: None


async def test_guard_node_is_never_a_detect(hass):
    status = {"device": {"node_id": GUARD},
              "detects": [{"node_id": GUARD, "placement": "DOOR", "fixture_label": "Door Sensor"},
                          {"node_id": DETECT, "placement": "DOOR"}]}
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    detected, added = [], []
    async_add_devices(entry, StubCoordinator(hass, status), added.extend,
                      guard=lambda s: ["guard-entity"],
                      detect=lambda s, d: detected.append(d["node_id"]) or [f"detect-{d['node_id']}"])
    assert detected == [DETECT]
    assert added == ["guard-entity", f"detect-{DETECT}"]


async def test_ghosts_from_earlier_versions_are_removed(hass):
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    devices, entities = dr.async_get(hass), er.async_get(hass)
    guard_dev = devices.async_get_or_create(config_entry_id=entry.entry_id,
                                            identifiers={(DOMAIN, GUARD)},
                                            name="Door Sensor", model="Nest Detect")
    ghosts = [("binary_sensor", "opening"), ("binary_sensor", "motion"),
              ("sensor", "battery_health"), ("sensor", "temperature")]
    for platform, key in ghosts:
        entities.async_get_or_create(platform, DOMAIN, f"{GUARD}_{key}",
                                     config_entry=entry, device_id=guard_dev.id)
    kept = entities.async_get_or_create("binary_sensor", DOMAIN, f"{GUARD}_tamper",
                                        config_entry=entry, device_id=guard_dev.id)
    real = entities.async_get_or_create("binary_sensor", DOMAIN, f"{DETECT}_motion",
                                        config_entry=entry)

    remove_guard_detect_ghosts(hass, GUARD)
    remove_guard_detect_ghosts(hass, GUARD)  # idempotent: both platforms call it

    for platform, key in ghosts:
        assert entities.async_get_entity_id(platform, DOMAIN, f"{GUARD}_{key}") is None
    assert entities.async_get(kept.entity_id) is not None
    assert entities.async_get(real.entity_id) is not None


async def test_guard_device_info_is_restored(hass):
    """Re-registering the Guard's DeviceInfo replaces the Detect's name and model."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    devices = dr.async_get(hass)
    devices.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, GUARD)},
                                name="Door Sensor", model="Nest Detect")
    devices.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, GUARD)},
                                name="Nest Guard", model="Nest Guard")
    (dev,) = dr.async_entries_for_config_entry(devices, entry.entry_id)
    assert (dev.name, dev.model) == ("Nest Guard", "Nest Guard")
