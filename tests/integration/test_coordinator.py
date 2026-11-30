import asyncio
from unittest.mock import Mock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState

from custom_components.secure_alarm_companion.api import SacAuthError, SacConnectionError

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


async def test_stream_loss_marks_failure(hass, sim):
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


async def _setup_with_first_failure(hass, sim, exc):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    # setup starts the stream; patch the client class method so the first call fails
    from custom_components.secure_alarm_companion.api import SacClient
    real = SacClient.events
    calls = []

    def events(self):
        calls.append(1)
        if len(calls) == 1:
            raise exc
        return real(self)

    with patch.object(SacClient, "events", events):
        assert await hass.config_entries.async_setup(entry.entry_id)
        coordinator = entry.runtime_data.coordinator
        await wait_for(hass, lambda: not coordinator.last_update_success, timeout=5)
        await wait_for(hass, lambda: coordinator.last_update_success and coordinator.data, timeout=15)
        assert len(calls) >= 2
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_stream_recovers_after_connection_error(hass, sim):
    await _setup_with_first_failure(hass, sim, SacConnectionError("boom"))


async def test_stream_survives_unexpected_exception(hass, sim, caplog):
    await _setup_with_first_failure(hass, sim, ValueError("bad frame"))
    assert "event stream failed unexpectedly" in caplog.text


async def test_stream_auth_error_starts_reauth_and_ends_loop(hass, sim):
    from custom_components.secure_alarm_companion.api import SacClient
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    calls = []

    def events(self):
        calls.append(1)
        raise SacAuthError("nope")

    with patch.object(SacClient, "events", events), \
            patch.object(type(entry), "async_start_reauth", Mock()) as reauth:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await wait_for(hass, lambda: reauth.called)
        await asyncio.sleep(1.5)
        assert len(calls) == 1
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unexpected_failure_logs_once_per_outage(hass, sim, caplog):
    import logging

    from custom_components.secure_alarm_companion.api import SacClient
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    real = SacClient.events
    calls = []

    def events(self):
        calls.append(1)
        if len(calls) <= 2:
            raise ValueError("bad frame")
        return real(self)

    caplog.set_level(logging.DEBUG)
    with patch.object(SacClient, "events", events):
        assert await hass.config_entries.async_setup(entry.entry_id)
        coordinator = entry.runtime_data.coordinator
        await wait_for(hass, lambda: len(calls) >= 3 and coordinator.last_update_success, timeout=20)
        await wait_for(hass, lambda: any("recovered" in r.getMessage() for r in caplog.records))
        assert await hass.config_entries.async_unload(entry.entry_id)
    loud = [r for r in caplog.records
            if "failed unexpectedly; reconnecting" in r.getMessage() and r.levelno >= logging.WARNING]
    assert len(loud) == 1 and loud[0].exc_info
    assert any("recovered" in r.getMessage() and r.levelno == logging.INFO for r in caplog.records)
