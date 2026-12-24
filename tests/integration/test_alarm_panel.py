import pytest

from homeassistant.components.alarm_control_panel import AlarmControlPanelState
from homeassistant.exceptions import ServiceValidationError

from custom_components.secure_alarm_companion.mapping import panel_state

from .conftest import OWNER_PIN, make_entry, wait_for

ENTITY = "alarm_control_panel.nest_guard"


@pytest.mark.parametrize(("status", "expected"), [
    ({"arm_mode": "DISARMED", "arm_state": "DISARMED", "combined_alarm_state": "NOT_ALARMING"},
     AlarmControlPanelState.DISARMED),
    ({"arm_mode": "AWAY_AND_GUARDING", "arm_state": "ARMING", "combined_alarm_state": "NOT_ALARMING"},
     AlarmControlPanelState.ARMING),
    ({"arm_mode": "HOME_AND_GUARDING", "arm_state": "ARMED", "combined_alarm_state": "NOT_ALARMING"},
     AlarmControlPanelState.ARMED_HOME),
    ({"arm_mode": "AWAY_AND_GUARDING", "arm_state": "ARMED", "combined_alarm_state": "NOT_ALARMING"},
     AlarmControlPanelState.ARMED_AWAY),
    ({"arm_mode": "AWAY_AND_GUARDING", "arm_state": "ARMED", "combined_alarm_state": "PREALARMING"},
     AlarmControlPanelState.PENDING),
    ({"arm_mode": "DISARMED", "arm_state": "DISARMED", "combined_alarm_state": "ALARMING"},
     AlarmControlPanelState.TRIGGERED),  # panic while disarmed
    # Real Guard, firmware 1.0.1: armed at the keypad, the arm state field stayed DISARMED.
    ({"arm_mode": "HOME_AND_GUARDING", "arm_state": "DISARMED", "combined_alarm_state": "NOT_ALARMING"},
     AlarmControlPanelState.ARMED_HOME),
    ({"arm_mode": "AWAY_AND_GUARDING", "arm_state": "DISARMED", "combined_alarm_state": "NOT_ALARMING"},
     AlarmControlPanelState.ARMED_AWAY),
    ({"arm_mode": "SOMETHING_NEW", "arm_state": "ARMED"}, None),
    ({}, None),
])
def test_panel_state(status, expected):
    assert panel_state(status) == expected


async def setup(hass, s, options=None):
    entry = make_entry(s, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def call(hass, service, **data):
    await hass.services.async_call("alarm_control_panel", service, {"entity_id": ENTITY, **data},
                                   blocking=True)


async def test_arm_and_disarm(hass, sim):
    await setup(hass, sim, options={"codeless_disarm": False})
    assert hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED
    attrs = hass.states.get(ENTITY).attributes
    assert attrs["code_format"] == "number" and attrs["code_arm_required"] is False
    await call(hass, "alarm_arm_home")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "alarm_disarm", code="0000")
    assert err.value.translation_key == "invalid_pin"
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "alarm_disarm")  # actions without a code are turned off
    assert err.value.translation_key == "code_required"
    await call(hass, "alarm_disarm", code=OWNER_PIN)
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.DISARMED)


async def test_wrong_passcodes_lock_out_with_a_clear_message(hass, sim):
    await setup(hass, sim, options={"codeless_disarm": False})
    await call(hass, "alarm_arm_home")
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.ARMED_HOME)
    for _ in range(4):
        with pytest.raises(ServiceValidationError) as err:
            await call(hass, "alarm_disarm", code="0000")
        assert err.value.translation_key == "invalid_pin"
    # Upstream answers the 5th wrong passcode with the lockout itself, and stays locked after.
    for _ in range(2):
        with pytest.raises(ServiceValidationError) as err:
            await call(hass, "alarm_disarm", code="0000")
        assert err.value.translation_key == "pin_locked_out"


async def test_alarm_states_and_offline(hass, sim):
    await setup(hass, sim)
    await sim.control(hass, "/sim/guard", alarm=2)
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.PENDING)
    await sim.control(hass, "/sim/guard", alarm=3)
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == AlarmControlPanelState.TRIGGERED)
    await sim.control(hass, "/sim/guard", alarm=1, online=False)
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == "unavailable")


async def test_panel_appears_when_guard_appears(hass, empty_sim):
    await setup(hass, empty_sim)
    assert hass.states.get(ENTITY) is None
    await empty_sim.control(hass, "/sim/provision")
    await wait_for(hass, lambda: hass.states.get(ENTITY) is not None, timeout=15)


async def test_trigger_sends_panic(hass, sim):
    await setup(hass, sim)
    await call(hass, "alarm_trigger")  # the simulator accepts any command; this checks the wiring
