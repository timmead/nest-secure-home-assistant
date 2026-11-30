"""Config flow placeholder: the real flow arrives in Task 5.

Home Assistant imports this module whenever an entry is set up, so it must exist.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigFlow

from .const import DOMAIN


class SacConfigFlow(ConfigFlow, domain=DOMAIN):
    """No steps yet."""

    VERSION = 1
