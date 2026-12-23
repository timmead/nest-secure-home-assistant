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
import threading
from typing import Any, Callable, Optional

from . import provisioning
from .controller import InvalidRequest, NotReady, ProvisionError
from .enrolment import thread_spawn
from .guard_api import GuardApiError
from .paths import Layout

log = logging.getLogger("sac.finish_setup")
STEPS = ("settings", "fabric_secret", "owner")
OWNER_ROLE = "Owner"
_PIN = re.compile(r"[0-9]{4,8}")


class SetupBusy(ProvisionError):
    status = 409


def _read_json(path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _has_owner(users: Any) -> bool:
    return isinstance(users, list) and any(
        isinstance(u, dict) and str(u.get("role", "")).lower() == "owner" for u in users)


def checklist(layout: Layout) -> dict:
    settings = _read_json(layout.settings_file)
    push = _read_json(layout.state_file).get("settings_push")
    push = push if isinstance(push, dict) else {}
    secret = settings.get("fabric_secret_hex")
    ack = (f"{push['ack_profile']}:{push['ack_code']}"
           if "ack_profile" in push and "ack_code" in push else None)
    return {
        "settings_saved": layout.settings_file.exists(),
        "fabric_secret": isinstance(secret, str) and len(secret) == 72,
        "owner": _has_owner(settings.get("users")),
        "config_done": push.get("config_done") if "config_done" in push else None,
        "pincodes_configured": push.get("pincodes_configured") if "pincodes_configured" in push else None,
        "settings_ack": ack,
    }


def _validate(owner_name: str, pin: str) -> tuple[str, str]:
    name = owner_name.strip()
    if not 1 <= len(name) <= 32:
        raise InvalidRequest("Enter the owner's name (up to 32 characters)")
    if not _PIN.fullmatch(pin.strip()):
        raise InvalidRequest("The Master Passcode is 4 to 8 digits")
    return name, pin.strip()


class FinishSetup:
    def __init__(self, layout: Layout, api, *, timezone: Callable[[], Optional[str]],
                 spawn: Callable = thread_spawn):
        self._layout = layout
        self._api = api
        self._timezone = timezone
        self._spawn = spawn
        self._lock = threading.Lock()
        self._job: dict = {"state": "idle", "steps": []}

    def status(self) -> dict:
        with self._lock:
            job = {"state": self._job["state"], "steps": [dict(s) for s in self._job["steps"]]}
        job["checklist"] = checklist(self._layout)
        return job

    def start(self, owner_name: str, pin: str) -> dict:
        name, pin = _validate(owner_name, pin)
        if provisioning.load(self._layout) is None or not self._layout.enrolled_file.exists():
            raise NotReady("Enrol the Guard first")
        with self._lock:
            if self._job["state"] == "running":
                raise SetupBusy("Setup is already running")
            self._job = {"state": "running",
                         "steps": [{"name": n, "state": "pending", "detail": ""} for n in STEPS]}
        log.info("finish setup started")
        self._spawn(self._run, name, pin)
        return self.status()

    def _set(self, index: int, state: str, detail: str = "") -> None:
        with self._lock:
            self._job["steps"][index] = {"name": STEPS[index], "state": state, "detail": detail}

    def _step(self, index: int, name: str, pin: str) -> None:
        if STEPS[index] == "settings":
            tz = self._timezone() or "UTC"
            self._api.put_settings(tz)
            self._set(index, "done", f"Time zone {tz}")
        elif STEPS[index] == "fabric_secret":
            if checklist(self._layout)["fabric_secret"]:
                self._set(index, "skipped", "Already synced")
            else:
                self._api.sync_fabric_secret()
                self._set(index, "done", "Synced from the Guard")
        else:
            if _has_owner(self._api.list_users()):
                self._set(index, "skipped", "An owner already exists")
            else:
                self._api.create_user(name, pin, OWNER_ROLE)
                self._set(index, "done", f"Created {name}")

    def _run(self, name: str, pin: str) -> None:
        state = "succeeded"
        for index in range(len(STEPS)):
            try:
                self._step(index, name, pin)
            except GuardApiError as err:
                self._set(index, "failed", err.message)
                state = "failed"
            except Exception as err:  # never leave the job "running"
                self._set(index, "failed", f"{type(err).__name__}: {err}")
                state = "failed"
            if state == "failed":
                log.info("finish setup failed at %s", STEPS[index])
                break
        with self._lock:
            self._job["state"] = state
        if state == "succeeded":
            log.info("finish setup succeeded")
