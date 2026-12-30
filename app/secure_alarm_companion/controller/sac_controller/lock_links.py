"""Which locks disarm the Guard, and which of Home Assistant's reports count as a code unlock."""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .controller import InvalidRequest, ProvisionError
from .disarm_job import EXPIRE_S, DisarmJobs, Unlock, _is_number
from .ha_client import EVENT_TYPE, HaError
from .settings_push import _write_atomic
from .time_window import Window, parse_window

log = logging.getLogger("sac.lock_links")

# A Z-Wave "Access Control" notification for a keypad unlock. Matched by number.
KEYPAD_UNLOCK = {"command_class": 113, "type": 6, "event": 6}
# The logbook has only the text.
LOGBOOK_UNLOCK = "'Keypad unlock operation'"

REGISTRIES = ("config/entity_registry/list", "config/device_registry/list",
              "config/area_registry/list")
CACHE_S = 30  # how long Home Assistant's answers are used
# Home Assistant saves events every 5 s: the logbook is asked again shortly after connecting.
SECOND_CATCH_UP_S = 10
CATCH_UP_RETRY_S = 30  # then, while incomplete
ERROR_WAIT_S = 1.0


class SaveFailed(ProvisionError):
    status = 500


@dataclass(frozen=True)
class Link:
    name: str  # the last known one
    linked_at: float  # the logbook catch-up counts only later unlocks


@dataclass(frozen=True)
class Inside:
    """A lock that disarms when unlocked from inside, at the times in its window."""

    name: str  # the last known one
    since: float  # only later unlocks count; a changed window starts again
    window: Window


def _load_insides(saved: Any) -> dict[str, Inside]:
    insides = {}
    for device_id, entry in saved.items():
        window = dict(entry)
        name, since = window.pop("name"), window.pop("since")
        if type(name) is not str or not _is_number(since):
            raise ValueError("unexpected shape")
        insides[device_id] = Inside(name, since, parse_window(window))
    return insides


def _load(path: Path) -> tuple[dict[str, Link], Optional[str], dict[str, Inside]]:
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
        return {}, None, {}
    except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError) as err:
        log.warning("cannot read the linked locks: %s", type(err).__name__)
        return {}, None, {}
    # Read apart, so that damage here never costs the code links. Absent before 0.14.0.
    try:
        insides = _load_insides(data.get("inside", {}))
    except (ValueError, KeyError, TypeError, AttributeError, InvalidRequest) as err:
        log.warning("cannot read the locks that disarm from inside: %s", type(err).__name__)
        insides = {}
    return links, phone, insides


class LinkStore:
    """Thread-safe. A change that cannot be saved raises OSError and is not made."""

    def __init__(self, path: Path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._links, self._phone, self._insides = _load(self._path)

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
            self._save(links, self._phone, self._insides)

    def insides(self) -> dict[str, Inside]:
        with self._lock:
            return dict(self._insides)

    def set_inside(self, device_id: str, name: str, window: Optional[Window],
                   now: float) -> None:
        """No window turns the setting off."""
        with self._lock:
            insides = dict(self._insides)
            if window is None:
                insides.pop(device_id, None)
            else:
                old = insides.get(device_id)
                since = old.since if old and old.window == window else now
                insides[device_id] = Inside(name, since, window)
            self._save(self._links, self._phone, insides)

    def any(self) -> bool:
        """Whether any lock has either setting on."""
        with self._lock:
            return bool(self._links or self._insides)

    def rename(self, device_id: str, name: str) -> None:
        """A new name is not a new setting: the times it counts from stay."""
        with self._lock:
            links, insides = dict(self._links), dict(self._insides)
            if device_id not in links and device_id not in insides:
                return
            if device_id in links:
                links[device_id] = replace(links[device_id], name=name)
            if device_id in insides:
                insides[device_id] = replace(insides[device_id], name=name)
            self._save(links, self._phone, insides)

    def phone(self) -> Optional[str]:
        with self._lock:
            return self._phone

    def set_phone(self, service: Optional[str]) -> None:
        with self._lock:
            self._save(self._links, service, self._insides)

    def _save(self, links: dict[str, Link], phone: Optional[str],
              insides: dict[str, Inside]) -> None:
        data = {"locks": {key: asdict(link) for key, link in links.items()}, "phone": phone,
                "inside": {key: {"name": inside.name, "since": inside.since,
                                 **asdict(inside.window)}
                           for key, inside in insides.items()}}
        _write_atomic(self._path, json.dumps(data))
        self._links, self._phone, self._insides = links, phone, insides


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
            log.warning("cannot read the logbook for %s: %s", link.name, _reason(err))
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


def _reason(err: Exception) -> str:
    return err.code if isinstance(err, HaError) else type(err).__name__


class LockLink:
    """Joins the ticked locks to Home Assistant and the disarm job.

    One lock covers matching an unlock, submitting it and changing the links, so an
    unticked lock cannot leave a job behind. Home Assistant is never called while
    it is held: on_event runs in the websocket reader.
    """

    def __init__(self, store: LinkStore, jobs: DisarmJobs, *, call: Callable[..., Any],
                 status: Callable[[], tuple], clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic):
        self._store = store
        self._jobs = jobs
        self._call = call
        self._status = status
        self._clock = clock
        self._monotonic = monotonic  # for the cache and the catch-up schedule
        self._lock = threading.Lock()
        self._refreshing = threading.Lock()
        self._answers: Optional[dict] = None  # the registries, as last read
        self._phones: list[str] = []
        self._read_at: Optional[float] = None
        self._connections = 0
        self._connected_at = 0.0
        self._wake = threading.Event()
        # The catch-up thread's own.
        self._scheduled = 0  # the connection the schedule belongs to
        self._due: Optional[float] = None
        self._started_at = 0.0
        self._runs = 0
        job = jobs.snapshot()["job"]
        if job is not None and job["device_id"] not in store.links():
            jobs.drop(job["device_id"])  # unticked just before a restart

    # --- the connection -------------------------------------------------------

    def on_event(self, event: dict) -> None:
        with self._lock:
            unlock = match_unlock(event, self._store.links())
            if unlock is not None:
                self._jobs.submit(unlock)

    def on_connected(self) -> None:
        with self._lock:
            self._connections += 1
            self._connected_at = self._monotonic()
        self._wake.set()

    # --- the catch-up thread --------------------------------------------------

    def catch_up_forever(self) -> None:
        while True:
            # Cleared before the step, so a new connection during it is not lost.
            self._wake.clear()
            try:
                delay = self.catch_up_step()
            except Exception as err:
                log.error("the catch-up failed: %s", type(err).__name__)
                delay = ERROR_WAIT_S
            self._wake.wait(delay)

    def catch_up_step(self) -> Optional[float]:
        """Ask the logbook if it is time; the seconds until the next step, None when idle."""
        with self._lock:
            if self._scheduled != self._connections:  # a new connection starts over
                self._scheduled, self._runs = self._connections, 0
                self._due = self._started_at = self._connected_at
        if self._due is None:
            return None
        now = self._monotonic()
        if now < self._due:
            return self._due - now
        try:
            complete = self._catch_up()
        except Exception as err:
            log.error("the catch-up failed: %s", type(err).__name__)
            complete = False
        now = self._monotonic()
        self._runs += 1
        if self._runs == 1:
            due = self._started_at + SECOND_CATCH_UP_S
        else:
            due = None if complete else now + CATCH_UP_RETRY_S
        if due is not None and due > self._started_at + EXPIRE_S:
            due = None
        self._due = due
        return None if due is None else max(0.0, due - now)

    def _catch_up(self) -> bool:
        asked = self._store.links()
        found, complete = catch_up(self._call, asked, self._clock())
        with self._lock:
            links = self._store.links()
            for unlock in found:
                link = links.get(unlock.device_id)
                # Unticked meanwhile, or ticked again: that unlock no longer counts.
                if link is not None and link.linked_at == asked[unlock.device_id].linked_at:
                    self._jobs.submit(unlock)
        return complete

    # --- the page --------------------------------------------------------------

    def status(self) -> dict:
        self._refresh()
        return self._current()

    def update(self, body: dict) -> dict:
        """Tick or untick a lock, or choose the phone."""
        keys = body.keys()
        if (keys == {"device_id", "linked"} and type(body["device_id"]) is str
                and type(body["linked"]) is bool):
            if body["linked"]:
                self._tick(body["device_id"])
            else:
                self._untick(body["device_id"])
        elif keys == {"phone"} and (body["phone"] is None or type(body["phone"]) is str):
            self._choose_phone(body["phone"])
        else:
            raise InvalidRequest("Expected device_id and linked, or phone")
        return self._current()  # no refresh: a save must not wait for Home Assistant

    def _tick(self, device_id: str) -> None:
        if self._answers is None:
            self._refresh()
        with self._lock:
            row = next((row for row in self._lock_rows(self._store.links())
                        if row["device_id"] == device_id), None)
            if row is None or not row["supported"]:
                raise InvalidRequest("This lock can't be linked")
            self._save(self._store.set_linked, device_id, row["name"], True, self._clock())

    def _untick(self, device_id: str) -> None:
        with self._lock:
            if device_id in self._store.links():
                self._save(self._store.set_linked, device_id, "", False, self._clock())
            self._jobs.drop(device_id)

    def _choose_phone(self, service: Optional[str]) -> None:
        if service is not None:
            if self._answers is None:
                self._refresh()
            if service not in self._phones:
                raise InvalidRequest("This phone is not in the list")
        with self._lock:
            self._save(self._store.set_phone, service)

    def _save(self, change: Callable[..., None], *args: Any) -> None:
        try:
            change(*args)
        except OSError as err:
            log.warning("cannot save the linked locks: %s", type(err).__name__)
            raise SaveFailed("The change was not saved: the app could not write its data") from None

    def _current(self) -> dict:
        listening, reason = self._status()
        links = self._store.links()
        saved = self._jobs.snapshot()
        job = saved["job"]
        return {"listening": listening, "reason": reason, "locks": self._lock_rows(links),
                "phones": list(self._phones), "phone": self._store.phone(),
                "job": None if job is None else {key: job[key]
                                                 for key in ("lock_name", "slot", "at")},
                "last": saved["last"]}

    def _lock_rows(self, links: dict[str, Link]) -> list[dict]:
        """Computed each time from the cached answers, so that the ticks are current."""
        answers = self._answers
        if answers is not None:
            return list_locks(lambda command: answers[command], links)
        rows = [{"device_id": device_id, "name": link.name, "area": None, "supported": False,
                 "linked": True, "found": None} for device_id, link in links.items()]
        return sorted(rows, key=lambda row: row["name"])

    def _refresh(self) -> None:
        """Read Home Assistant's answers again. Only one at a time; the others do not wait."""
        if not self._status()[0] or not self._refreshing.acquire(blocking=False):
            return
        try:
            now = self._monotonic()
            if self._read_at is not None and now - self._read_at < CACHE_S:
                return
            try:
                answers = {command: self._call(command) for command in REGISTRIES}
                list_locks(lambda command: answers[command], {})  # a bad answer is not kept
            except Exception as err:
                log.warning("cannot list the locks: %s", _reason(err))
            else:
                self._answers = answers
                self._rename()
            try:
                self._phones = list_phones(self._call)
            except Exception as err:
                log.warning("cannot list the phones: %s", _reason(err))
            self._read_at = self._monotonic()  # slow answers are as fresh as quick ones
        finally:
            self._refreshing.release()

    def _rename(self) -> None:
        with self._lock:
            links = self._store.links()  # only a lock that is still linked
            for row in self._lock_rows(links):
                link = links.get(row["device_id"])
                if link is not None and row["found"] and row["name"] != link.name:
                    try:
                        self._store.set_linked(row["device_id"], row["name"], True, self._clock())
                    except OSError as err:
                        log.warning("cannot save a lock's new name: %s", type(err).__name__)
