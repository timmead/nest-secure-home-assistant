"""Pure mappings from the API's status to Home Assistant values (spec §6.2)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.alarm_control_panel import AlarmControlPanelState

from .const import ARM_AWAY, ARM_HOME


def panel_state(status: dict[str, Any]) -> AlarmControlPanelState | None:
    combined = status.get("combined_alarm_state")
    if combined == "ALARMING":       # intrusion or panic
        return AlarmControlPanelState.TRIGGERED
    if combined == "PREALARMING":    # entry delay
        return AlarmControlPanelState.PENDING
    # The arm mode decides armed or not. A real Guard (firmware 1.0.1) kept the
    # "arm state" field at its DISARMED value while armed, so that field only
    # adds the exit delay when it says ARMING.
    mode, arm = status.get("arm_mode"), status.get("arm_state")
    if mode == "DISARMED":
        return AlarmControlPanelState.DISARMED
    if mode not in (ARM_HOME, ARM_AWAY):
        return None
    if arm == "ARMING":              # exit delay
        return AlarmControlPanelState.ARMING
    return AlarmControlPanelState.ARMED_HOME if mode == ARM_HOME else AlarmControlPanelState.ARMED_AWAY
