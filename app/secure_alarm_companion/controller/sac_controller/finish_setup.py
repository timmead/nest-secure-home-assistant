"""Finish setup after enrolment: settings, fabric secret, owner.

The Guard leaves setup mode once the gateway pushes settings, which include
app_configuration_complete. It accepts keypad codes once the settings also hold
the fabric secret, and it needs at least one user. Every step goes through the
Guard API so upstream's settings lock serialises the writes. The owner's
passcode reaches only the Guard API request body: it is never logged, stored by
this module, or returned in a status.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Callable, Optional

from . import provisioning
from .controller import InvalidRequest, NotReady
from .guard_api import GuardApiError
from .jobs import Hardware, Job, JobFailed, Jobs
from .paths import Layout
from .provisioning import Provisioning
from .outbox import AFTER_PASSCODES, ARMED, RETRYING, Outbox
from .settings_groups import CORE

log = logging.getLogger("sac.finish_setup")
STEPS = ("settings", "fabric_secret", "owner", "send")
OWNER_ROLE = "Owner"
SEND_IDLE_S = 300.0  # give up waiting, not sending, after this long without progress
SEND_POLL_S = 1.0
_PIN = re.compile(r"[0-9]{4,8}")


def _read_json(path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


_SECRET = re.compile(r"[0-9a-f]{72}")


def _has_owner(users: Any) -> bool:
    return isinstance(users, list) and any(
        isinstance(u, dict) and (str(u.get("role", "")).lower() == "owner" or u.get("dict_key") == 1)
        for u in users)


def ready_target(layout: Layout) -> Optional[Provisioning]:
    """The Guard to keep up to date, or None while setup is unfinished.

    Without an owner the gateway sends no passcodes at all, so nothing goes out before then.
    """
    settings = _read_json(layout.settings_file)
    secret = settings.get("fabric_secret_hex")
    if not (isinstance(secret, str) and _SECRET.fullmatch(secret) and _has_owner(settings.get("users"))):
        return None
    if not layout.enrolled_file.exists():
        return None
    try:
        return provisioning.load(layout)
    except provisioning.CorruptRecord:
        return None


def checklist(layout: Layout, view: dict) -> dict:
    """The setup steps. The last three are None until there is something to send."""
    settings = _read_json(layout.settings_file)
    secret = settings.get("fabric_secret_hex")
    sent = view["state"] != "inactive"
    return {
        "settings_saved": layout.settings_file.exists(),
        "fabric_secret": isinstance(secret, str) and _SECRET.fullmatch(secret) is not None,
        "owner": _has_owner(settings.get("users")),
        "config_done": view["core"] >= 1 if sent else None,
        "pincodes_configured": view["pins"]["delivered"] if sent else None,
        "settings_accepted": view["state"] == "delivered" if sent else None,
    }


def _validate(owner_name: str, pin: str, owner_exists: bool = False) -> tuple[str, str]:
    name = owner_name.strip()
    if owner_exists and not pin.strip():
        return name, ""
    if not 1 <= len(name) <= 32:
        raise InvalidRequest("Enter the owner's name (up to 32 characters)", field="owner_name")
    if not _PIN.fullmatch(pin.strip()):
        raise InvalidRequest("The Master Passcode is 4 to 8 digits", field="pin")
    return name, pin.strip()


def _stuck(left: list[dict]) -> bool:
    """Nothing more will happen soon: each group left was refused, or waits for a retry or a disarm."""
    return bool(left) and all(g["state"] == "refused" or g["reason"] in (ARMED, RETRYING, AFTER_PASSCODES)
                              for g in left)


class FinishSetup:
    KIND = "finish_setup"

    def __init__(self, layout: Layout, api, jobs: Jobs, hardware: Hardware, *,
                 timezone: Callable[[], Optional[str]], outbox: Outbox,
                 mono: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self._layout, self._api, self._jobs, self._hardware = layout, api, jobs, hardware
        self._timezone = timezone
        self._outbox = outbox
        self._mono, self._sleep = mono, sleep

    def checklist(self) -> dict:
        return checklist(self._layout, self._outbox.status())

    def start(self, owner_name: str, pin: str) -> dict:
        running = self._jobs.attach(self.KIND)
        if running is not None:
            return running
        name, pin = _validate(owner_name, pin, _has_owner(_read_json(self._layout.settings_file).get("users")))
        if provisioning.load(self._layout) is None or not self._layout.enrolled_file.exists():
            raise NotReady("Enrol the Guard first")
        return self._jobs.start(self.KIND, STEPS, lambda job: self._run(job, name, pin), secrets=(pin,))

    def _run(self, job: Job, name: str, pin: str) -> str:
        state = "succeeded"
        for step, work in (("settings", self._settings), ("fabric_secret", self._fabric_secret),
                           ("owner", lambda: self._owner(name, pin)), ("send", self._send)):
            job.step(step, "running")
            try:
                result, detail = work()
            except GuardApiError as err:
                result, detail = "failed", err.message
            except Exception as err:
                # the send step handles the settings file, so its errors never echo a message
                result = "failed"
                detail = type(err).__name__ if step == "send" else f"{type(err).__name__}: {err}"
            job.step(step, result, detail)
            if result == "failed":
                raise JobFailed("not_delivered" if step == "send" else "setup_failed", detail)
            if result == "partial":
                state = "partial"
        return state

    def _settings(self) -> tuple[str, str]:
        tz = self._timezone() or None
        self._api.put_settings(tz)
        return "done", f"Time zone {tz}" if tz else "Time zone unchanged"

    def _fabric_secret(self) -> tuple[str, str]:
        if _SECRET.fullmatch(str(_read_json(self._layout.settings_file).get("fabric_secret_hex"))):
            return "skipped", "Already synced"
        with self._hardware.job():
            self._api.sync_fabric_secret()
        return "done", "Synced from the Guard"

    def _owner(self, name: str, pin: str) -> tuple[str, str]:
        if _has_owner(self._api.list_users()):
            return "skipped", "An owner already exists"
        self._api.create_user(name, pin, OWNER_ROLE)
        return "done", f"Created {name}"

    def _send(self) -> tuple[str, str]:
        """Wait for the outbox, which does the sending, and keeps trying after this gives up."""
        self._outbox.retry_now()
        last, since = None, self._mono()
        while True:
            groups = self._outbox.status()["groups"]
            left = [g for g in groups if g["state"] != "delivered"]
            if groups != last:
                last, since = groups, self._mono()
            if (groups and not left) or _stuck(left) or self._mono() - since >= SEND_IDLE_S:
                break
            self._sleep(SEND_POLL_S)
        if groups and not left:
            return "done", "All settings accepted"
        why = "; ".join(f"{g['name']}: {g['detail'] or g['reason'] or g['state']}" for g in left
                        if g["reason"] != AFTER_PASSCODES) or "Nothing was sent"
        core_left = not groups or any(g["name"] == CORE for g in left)
        return ("failed" if core_left else "partial",
                f"{why}. The app keeps trying; see Settings on the Guard")
