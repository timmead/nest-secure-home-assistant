"""Constants for Secure Alarm Companion."""
from __future__ import annotations

from datetime import timedelta
import logging

DOMAIN = "secure_alarm_companion"
TITLE = "Secure Alarm Companion"
MANUFACTURER = "Nest"  # descriptive only: identifies the supported hardware (spec naming rule)
LOGGER = logging.getLogger(__package__)

CONF_TOKEN = "token"
CONF_CONTROLLER_PORT = "controller_port"
CONF_SERVICE_USER = "service_user"   # {"id": str, "pin": str} in entry.data
CONF_CODELESS = "codeless_disarm"    # option, default True
CONF_ROTATE = "rotate_service_passcode"

DEFAULT_PORT = 8420
MOTION_WINDOW_S = 60.0               # upstream: motion_detected = now - last_motion <= 60 s
CONSISTENCY_REFRESH = timedelta(seconds=60)  # online staleness is never pushed

ARM_HOME = "HOME_AND_GUARDING"
ARM_AWAY = "AWAY_AND_GUARDING"
