"""Which locks disarm the Guard, and which of Home Assistant's reports count as a code unlock."""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .disarm_job import EXPIRE_S, Unlock, _is_number
from .ha_client import EVENT_TYPE, HaError
from .settings_push import _write_atomic

log = logging.getLogger("sac.lock_links")

# A Z-Wave "Access Control" notification for a keypad unlock. Matched by number.
KEYPAD_UNLOCK = {"command_class": 113, "type": 6, "event": 6}
# The logbook has only the text.
LOGBOOK_UNLOCK = "'Keypad unlock operation'"


@dataclass(frozen=True)
class Link:
    name: str  # the last known one
    linked_at: float  # the logbook catch-up counts only later unlocks


def _load(path: Path) -> tuple[dict[str, Link], Optional[str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        phone, links = data["phone"], {}
        for device_id, saved in data["locks"].items():
            link = Link(**saved)
            if type(link.name) is not str or not _is_number(link.linked_at):
                raise ValueError("unexpected shape")
            links[device_id] = link
        if phone is not None and type(phone) is not str:
            raise ValueError("unexpected shape")
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError) as err:
        log.warning("cannot read the linked locks: %s", type(err).__name__)
        return {}, None
    return links, phone


class LinkStore:
    """Thread-safe. A change that cannot be saved raises OSError and is not made."""

    def __init__(self, path: Path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._links, self._phone = _load(self._path)

    def links(self) -> dict[str, Link]:
        with self._lock:
            return dict(self._links)

    def set_linked(self, device_id: str, name: str, linked: bool, now: float) -> None:
        with self._lock:
            links = dict(self._links)
            if linked:
                old = links.get(device_id)
                links[device_id] = Link(name, old.linked_at if old else now)
            else:
                links.pop(device_id, None)
            self._save(links, self._phone)

    def phone(self) -> Optional[str]:
        with self._lock:
            return self._phone

    def set_phone(self, service: Optional[str]) -> None:
        with self._lock:
            self._save(self._links, service)

    def _save(self, links: dict[str, Link], phone: Optional[str]) -> None:
        data = {"locks": {key: asdict(link) for key, link in links.items()}, "phone": phone}
        _write_atomic(self._path, json.dumps(data))
        self._links, self._phone = links, phone


def _parse_time(value: Any) -> Optional[float]:
    """Unix seconds from an ISO time with a zone, else None."""
    if type(value) is not str:
        return None
    if value.endswith("Z"):  # Python 3.10 does not take it
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if parsed.tzinfo is None else parsed.timestamp()


def match_unlock(event: dict, links: dict[str, Link]) -> Optional[Unlock]:
    """The code unlock of a linked lock that this event reports, if it reports one."""
    if not isinstance(event, dict) or event.get("event_type") != EVENT_TYPE:
        return None
    data = event.get("data")
    if not isinstance(data, dict):
        return None
    device_id = data.get("device_id")
    link = links.get(device_id) if type(device_id) is str else None
    if link is None:
        return None
    for key, wanted in KEYPAD_UNLOCK.items():
        if type(data.get(key)) is not int or data[key] != wanted:
            return None
    at = _parse_time(event.get("time_fired"))
    if at is None:
        log.warning("a keypad unlock of %s has no usable time: ignored", link.name)
        return None
    parameters = data.get("parameters")
    slot = parameters.get("userId") if isinstance(parameters, dict) else None
    return Unlock(device_id, link.name, at, slot if type(slot) is int else None)


def _rows(call: Callable[..., Any], command: str) -> list[dict]:
    result = call(command)
    if not isinstance(result, list):
        raise HaError("unexpected_answer")
    return [row for row in result if isinstance(row, dict)]


def _text(*values: Any) -> Optional[str]:
    return next((value for value in values if type(value) is str and value), None)


def list_locks(call: Callable[..., Any], links: dict[str, Link]) -> list[dict]:
    """A row per lock for the page, and one per linked device that has none."""
    entities = _rows(call, "config/entity_registry/list")
    devices = {_text(d.get("id")): d for d in _rows(call, "config/device_registry/list")}
    areas = {area_id: _text(a.get("name"))
             for a in _rows(call, "config/area_registry/list")
             if (area_id := _text(a.get("area_id")))}
    locks: dict[Any, dict] = {}  # by device, or by entity for a lock without one
    for entity in entities:
        entity_id = _text(entity.get("entity_id"))
        if (entity_id is None or not entity_id.startswith("lock.")
                or entity.get("disabled_by") is not None):
            continue
        key = _text(entity.get("device_id")) or (entity_id,)
        if key not in locks or (entity.get("platform") == "zwave_js"
                                and locks[key].get("platform") != "zwave_js"):
            locks[key] = entity
    rows = []
    for key, entity in locks.items():
        device_id = key if type(key) is str else None
        device = devices.get(device_id, {}) if device_id else {}
        rows.append({
            "device_id": device_id,
            "name": _text(entity.get("name"), device.get("name_by_user"), device.get("name"),
                          entity.get("original_name"), entity["entity_id"]),
            "area": areas.get(_text(entity.get("area_id"), device.get("area_id"))),
            "supported": device_id is not None and entity.get("platform") == "zwave_js",
            "linked": device_id in links, "found": True})
    rows += [{"device_id": device_id, "name": link.name, "area": None, "supported": False,
              "linked": True, "found": False}
             for device_id, link in links.items() if device_id not in locks]
    return sorted(rows, key=lambda row: row["name"])


def list_phones(call: Callable[..., Any]) -> list[str]:
    services = call("get_services")
    if not isinstance(services, dict):
        raise HaError("unexpected_answer")
    notify = services.get("notify")
    if not isinstance(notify, dict):
        return []
    return sorted(name for name in notify if name.startswith("mobile_app_"))


def catch_up(call: Callable[..., Any], links: dict[str, Link],
             now: float) -> tuple[list[Unlock], bool]:
    """Code unlocks in the logbook, oldest first, and whether every lock could be asked."""
    since = datetime.fromtimestamp(now - EXPIRE_S, timezone.utc).isoformat()
    found, complete = [], True
    for device_id, link in links.items():
        try:
            entries = call("logbook/get_events", start_time=since, device_ids=[device_id])
            if not isinstance(entries, list):
                raise HaError("unexpected_answer")
        except Exception as err:
            reason = err.code if isinstance(err, HaError) else type(err).__name__
            log.warning("cannot read the logbook for %s: %s", link.name, reason)
            complete = False
            continue
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("domain") != "zwave_js":
                continue
            message, at = entry.get("message"), entry.get("when")
            if (type(message) is str and message.endswith(LOGBOOK_UNLOCK)
                    and _is_number(at) and link.linked_at < at <= now):
                # A time after `now` means the clock was set back: its order is unknown.
                found.append(Unlock(device_id, link.name, float(at), None))
    return sorted(found, key=lambda unlock: unlock.at), complete
