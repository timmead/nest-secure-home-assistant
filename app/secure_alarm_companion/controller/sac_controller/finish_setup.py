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
from .settings_push import SettingsPush, load_result

log = logging.getLogger("sac.finish_setup")
STEPS = ("settings", "fabric_secret", "owner", "send")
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


_SECRET = re.compile(r"[0-9a-f]{72}")
_ACK_OK = "0x00000000:0x0000"


def _has_owner(users: Any) -> bool:
    return isinstance(users, list) and any(
        isinstance(u, dict) and (str(u.get("role", "")).lower() == "owner" or u.get("dict_key") == 1)
        for u in users)


def _complete(result: dict) -> bool:
    """Every stage accepted (0.3.3 results recorded this as accepted == "all")."""
    return result.get("complete") is True or result.get("accepted") == "all"


def checklist(layout: Layout) -> dict:
    settings = _read_json(layout.settings_file)
    result = load_result(layout)
    secret = settings.get("fabric_secret_hex")
    fabric_secret = isinstance(secret, str) and _SECRET.fullmatch(secret) is not None
    owner = _has_owner(settings.get("users"))
    if result:
        accepted = result.get("accepted")
        stages = [s for s in result.get("stages", []) if isinstance(s, dict)]
        first_open = next((s for s in stages if s.get("state") != "accepted"), None)
        all_ok = _complete(result)
        config_done = accepted is not None or all_ok
        pincodes = accepted in ("passcodes", "all") or all_ok
        ack = _ACK_OK if first_open is None else (first_open.get("detail") or first_open.get("state") or None)
    else:
        config_done = pincodes = all_ok = ack = None
    return {
        "settings_saved": layout.settings_file.exists(),
        "fabric_secret": fabric_secret,
        "owner": owner,
        "settings_accepted": all_ok,
        "config_done": config_done,
        "pincodes_configured": pincodes,
        "settings_ack": ack,
    }


def _validate(owner_name: str, pin: str, owner_exists: bool = False) -> tuple[str, str]:
    name = owner_name.strip()
    if owner_exists and not pin.strip():
        return name, ""
    if not 1 <= len(name) <= 32:
        raise InvalidRequest("Enter the owner's name (up to 32 characters)")
    if not _PIN.fullmatch(pin.strip()):
        raise InvalidRequest("The Master Passcode is 4 to 8 digits")
    return name, pin.strip()


def _redact(detail: str, pin: str) -> str:
    return re.sub(re.escape(pin), "****", detail) if pin else detail


class FinishSetup:
    def __init__(self, layout: Layout, api, *, timezone: Callable[[], Optional[str]],
                 push_factory: Callable[[], SettingsPush], spawn: Callable = thread_spawn):
        self._layout = layout
        self._api = api
        self._timezone = timezone
        self._push_factory = push_factory
        self._spawn = spawn
        self._lock = threading.Lock()
        self._job: dict = {"state": "idle", "steps": [], "push": []}

    def status(self) -> dict:
        with self._lock:
            job = {"state": self._job["state"], "steps": [dict(s) for s in self._job["steps"]],
                   "push": [dict(s) for s in self._job["push"]]}
        job["checklist"] = checklist(self._layout)
        return job

    def start(self, owner_name: str, pin: str) -> dict:
        with self._lock:
            if self._job["state"] == "running":
                raise SetupBusy("Setup is already running")
            name, pin = _validate(owner_name, pin, checklist(self._layout)["owner"])
            if provisioning.load(self._layout) is None or not self._layout.enrolled_file.exists():
                raise NotReady("Enrol the Guard first")
            self._job = {"state": "running",
                         "steps": [{"name": n, "state": "pending", "detail": ""} for n in STEPS],
                         "push": []}
        log.info("finish setup started")
        self._spawn(self._run, name, pin)
        return self.status()

    def push_running(self) -> bool:
        with self._lock:
            return any(st["name"] == "send" and st["state"] == "running" for st in self._job["steps"])

    def _send(self, index: int, pin: str) -> None:
        def progress(stages: list) -> None:
            clean = [{**st, "detail": _redact(str(st.get("detail", "")), pin)} for st in stages]
            with self._lock:
                self._job["push"] = clean

        self._set(index, "running")
        result = self._push_factory().run(on_progress=progress)
        stages = [s for s in result.get("stages", []) if isinstance(s, dict)]
        accepted = result.get("accepted")
        open_ = [s for s in stages if s.get("state") not in ("accepted", "skipped")]
        why = "; ".join(f"{s.get('stage')}: {s.get('detail') or s.get('state')}" for s in open_)
        if _complete(result):
            self._set(index, "done", "All settings accepted")
        elif accepted is None:
            self._set(index, "failed", _redact(why or "Nothing was sent", pin))
        else:
            self._set(index, "partial", _redact(f"{accepted} accepted; {why or 'some settings were not sent'}", pin))

    def _set(self, index: int, state: str, detail: str = "") -> None:
        with self._lock:
            self._job["steps"][index] = {"name": STEPS[index], "state": state, "detail": detail}

    def _step(self, index: int, name: str, pin: str) -> None:
        if STEPS[index] == "settings":
            tz = self._timezone() or None
            self._api.put_settings(tz)
            self._set(index, "done", f"Time zone {tz}" if tz else "Time zone unchanged")
        elif STEPS[index] == "fabric_secret":
            if checklist(self._layout)["fabric_secret"]:
                self._set(index, "skipped", "Already synced")
            else:
                self._api.sync_fabric_secret()
                self._set(index, "done", "Synced from the Guard")
        elif STEPS[index] == "send":
            self._send(index, pin)
        else:
            if _has_owner(self._api.list_users()):
                self._set(index, "skipped", "An owner already exists")
            else:
                self._api.create_user(name, pin, OWNER_ROLE)
                self._set(index, "done", _redact(f"Created {name}", pin))

    def _run(self, name: str, pin: str) -> None:
        state = "succeeded"
        for index in range(len(STEPS)):
            try:
                self._step(index, name, pin)
            except GuardApiError as err:
                self._set(index, "failed", _redact(err.message, pin))
                state = "failed"
            except Exception as err:  # never leave the job "running"
                # the send step handles the settings file, so its errors never echo a message
                detail = type(err).__name__ if STEPS[index] == "send" else f"{type(err).__name__}: {err}"
                self._set(index, "failed", _redact(detail, pin))
                state = "failed"
            if state != "failed" and self._job["steps"][index]["state"] == "failed":
                state = "failed"
            if state == "failed":
                log.info("finish setup failed at %s", STEPS[index])
                break
        with self._lock:
            if state == "succeeded" and any(st["state"] == "partial" for st in self._job["steps"]):
                state = "partial"
            self._job["state"] = state
        if state == "succeeded":
            log.info("finish setup succeeded")
