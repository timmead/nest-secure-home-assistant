"""Sends the disarm job's message to Home Assistant's notification list and the phone,
and notes in its activity log which lock disarmed the Guard.

The job keeps its newest message until it is marked as sent here. Messages and
request bodies are never logged; failures are logged by code or type only.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

from .disarm_job import DisarmJobs
from .ha_client import HaError
from .lock_links import LinkStore, _rows, _text

log = logging.getLogger("sac.lock_notify")

WAIT_S = 1.0
TAG = "sac_lock_link"  # so that each message replaces the earlier one

PANEL_DOMAIN = "alarm_control_panel"
INTEGRATION = "secure_alarm_companion"

TEXTS = {
    "still_trying": "{lock} was unlocked, but the Guard isn't disarmed yet. Still trying. "
                    "Use the Guard's keypad if you're there.",
    "expired": "The Guard could not be disarmed after {lock} was unlocked.",
    "order_unknown": "{lock} was unlocked, but the Guard may have been armed since, "
                     "so it was left armed.",
    "armed_again": "The Guard was armed again, so it was left armed.",
    "disarmed": "The Guard is now disarmed.",
    "dropped": "The setting for {lock} was turned off, so the app stopped trying.",
}


def _reason(err: Exception) -> str:
    return err.code if isinstance(err, HaError) else type(err).__name__


def find_panel(call: Callable[..., Any]) -> tuple[str, str] | None:
    """The entity ID and name of the Guard's alarm panel, if the integration has made one."""
    for entity in _rows(call, "config/entity_registry/list"):
        entity_id = _text(entity.get("entity_id"))
        if (entity_id is None or not entity_id.startswith(PANEL_DOMAIN + ".")
                or entity.get("platform") != INTEGRATION or entity.get("disabled_by") is not None):
            continue
        device_id = _text(entity.get("device_id"))
        device = next((d for d in _rows(call, "config/device_registry/list")
                       if d.get("id") == device_id), {}) if device_id else {}
        return entity_id, _text(entity.get("name"), device.get("name_by_user"),
                                device.get("name"), "Guard")
    return None


class Notifier:
    """For one thread. `send` calls a Home Assistant action: (domain, service, data);
    `call` sends a websocket command.
    """

    def __init__(self, jobs: DisarmJobs, links: LinkStore,
                 send: Callable[[str, str, dict], Any], call: Callable[..., Any]):
        self._jobs = jobs
        self._links = links
        self._send = send
        self._call = call
        self._failing = False  # it is tried again every second: say so once

    def run_forever(self, *, sleep: Callable[[float], Any] = time.sleep) -> None:
        while True:
            try:
                self.tick()
            except Exception as err:
                log.error("the lock messages failed: %s", type(err).__name__)
            sleep(WAIT_S)

    def tick(self) -> None:
        self._send_message()
        activity = self._jobs.take_activity()
        if activity is not None:
            self._write_activity(activity)

    def _write_activity(self, activity: dict) -> None:
        """Tried once: Home Assistant gives the entry the time it arrives."""
        slot = activity["slot"]
        text = f"disarmed by {activity['lock_name']}"
        if activity["inside"]:
            text += " (from inside)"
        elif slot is not None:  # an unlock found in the logbook has none
            text += f" (code slot {slot})"
        try:
            panel = find_panel(self._call)
            if panel is None:
                return
            entity_id, name = panel
            self._send("logbook", "log", {"name": name, "message": text,
                                          "domain": PANEL_DOMAIN, "entity_id": entity_id})
        except Exception as err:
            log.warning("cannot write to the activity log: %s", _reason(err))

    def _send_message(self) -> None:
        """At most one message. It stays until Home Assistant's list has it."""
        message = self._jobs.snapshot()["message"]
        if message is None:
            return
        template = TEXTS.get(message["kind"])
        if template is None:  # it would block the later ones
            log.error("a lock message of an unknown kind is skipped")
            self._jobs.message_sent(message["id"])
            return
        text = template.format(lock=message["lock_name"])
        try:
            self._send("persistent_notification", "create",
                       {"message": text, "notification_id": TAG})
        except Exception as err:
            if not self._failing:
                log.warning("cannot notify Home Assistant: %s", _reason(err))
            self._failing = True
            return
        self._failing = False
        phone = self._links.phone()
        if phone is not None:
            try:
                self._send("notify", phone, {"message": text, "data": {"tag": TAG}})
            except Exception as err:  # not sent again: the list would repeat
                log.warning("cannot notify the phone: %s", _reason(err))
        self._jobs.message_sent(message["id"])
