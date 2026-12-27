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
CONF_RIGHT_TOLD = "disarm_right_told"  # nobody needs to hear that the right to disarm is new
CONF_CODELESS = "codeless_disarm"    # option, default True
CONF_ROTATE = "rotate_service_passcode"

DEFAULT_PORT = 8420
MOTION_WINDOW_S = 60.0               # upstream: motion_detected = now - last_motion <= 60 s
CONSISTENCY_REFRESH = timedelta(seconds=60)  # online staleness is never pushed

# What the iOS app speaks (contract/companion). Raise the version only for a change that an
# older client cannot ignore, and keep serving the version before it.
CONTRACT_VERSION = 1
CONTRACT_OLDEST = 1

ARM_HOME = "HOME_AND_GUARDING"
ARM_AWAY = "AWAY_AND_GUARDING"
