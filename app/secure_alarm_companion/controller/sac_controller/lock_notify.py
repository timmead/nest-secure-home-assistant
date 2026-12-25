"""Sends the disarm job's message to Home Assistant's notification list and the phone.

The job keeps its newest message until it is marked as sent here. Messages and
request bodies are never logged; failures are logged by code or type only.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

from .disarm_job import DisarmJobs
from .ha_client import HaError
from .lock_links import LinkStore

log = logging.getLogger("sac.lock_notify")

WAIT_S = 1.0
TAG = "sac_lock_link"  # so that each message replaces the earlier one

TEXTS = {
    "still_trying": "{lock} was unlocked, but the Guard isn't disarmed yet. Still trying. "
                    "Use the Guard's keypad if you're there.",
    "expired": "The Guard could not be disarmed after {lock} was unlocked.",
    "order_unknown": "{lock} was unlocked, but the Guard may have been armed since, "
                     "so it was left armed.",
    "armed_again": "The Guard was armed again, so it was left armed.",
    "disarmed": "The Guard is now disarmed.",
    "dropped": "{lock} no longer disarms the Guard, so the app stopped trying.",
}


def _reason(err: Exception) -> str:
    return err.code if isinstance(err, HaError) else type(err).__name__


class Notifier:
    """For one thread. `send` calls a Home Assistant action: (domain, service, data)."""

    def __init__(self, jobs: DisarmJobs, links: LinkStore,
                 send: Callable[[str, str, dict], Any]):
        self._jobs = jobs
        self._links = links
        self._send = send
        self._failing = False  # it is tried again every second: say so once

    def run_forever(self, *, sleep: Callable[[float], Any] = time.sleep) -> None:
        while True:
            try:
                self.tick()
            except Exception as err:
                log.error("the lock messages failed: %s", type(err).__name__)
            sleep(WAIT_S)

    def tick(self) -> None:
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
