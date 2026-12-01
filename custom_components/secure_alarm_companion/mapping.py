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
    mode, arm = status.get("arm_mode"), status.get("arm_state")
    if mode == "DISARMED" or arm == "DISARMED":
        return AlarmControlPanelState.DISARMED
    if arm == "ARMING":              # exit delay
        return AlarmControlPanelState.ARMING
    if mode == ARM_HOME:
        return AlarmControlPanelState.ARMED_HOME
    if mode == ARM_AWAY:
        return AlarmControlPanelState.ARMED_AWAY
    return None
