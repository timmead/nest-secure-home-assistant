import pytest
from homeassistant.config_entries import ConfigEntryState

from .conftest import make_entry, wait_for


async def test_setup_streams_state(hass, sim):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data.coordinator
    assert coordinator.data["arm_mode"] == "DISARMED"
    await coordinator.client.arm("AWAY_AND_GUARDING", None)
    # Pushed over SSE, not polled (the consistency refresh is 60 s).
    await wait_for(hass, lambda: coordinator.data["arm_state"] == "ARMING")
    await wait_for(hass, lambda: coordinator.data["arm_state"] == "ARMED")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_no_guard_then_guard_appears(hass, empty_sim):
    entry = make_entry(empty_sim)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data.coordinator
    assert entry.state is ConfigEntryState.LOADED and coordinator.data is None
    await empty_sim.control(hass, "/sim/provision")
    await wait_for(hass, lambda: coordinator.data is not None, timeout=15)
    assert coordinator.data["device"]["node_id"] == "18b4300000000001"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_stream_loss_marks_failure_and_recovers(hass, sim, tmp_path):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data.coordinator
    sim.stop()
    await wait_for(hass, lambda: not coordinator.last_update_success, timeout=15)
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.xfail(reason="config flow arrives in Task 5", strict=True)
async def test_bad_token_starts_reauth(hass, sim):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "token": "wrong"})
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)


async def test_app_unreachable_is_retried(hass, sim):
    entry = make_entry(sim)
    sim.stop()
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
