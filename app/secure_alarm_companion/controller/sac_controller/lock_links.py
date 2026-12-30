"""Which locks disarm the Guard, and which of Home Assistant's reports count as an unlock."""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping, Optional
from zoneinfo import ZoneInfo

from .controller import InvalidRequest, ProvisionError
from .disarm_job import EXPIRE_S, DisarmJobs, Unlock, _is_number
from .ha_client import EVENT_TYPE, HaError
from .settings_push import _write_atomic
from .time_window import Window, in_window, parse_window

log = logging.getLogger("sac.lock_links")

# A Z-Wave "Access Control" notification, and its events that count. Matched by number.
ACCESS_CONTROL = {"command_class": 113, "type": 6}
KEYPAD_UNLOCK = 6
MANUAL_UNLOCK = 2  # the inside knob; a key is reported the same way
# The logbook has only the text.
LOGBOOK_UNLOCK = "'Keypad unlock operation'"
LOGBOOK_MANUAL = "'Manual unlock operation'"

REGISTRIES = ("config/entity_registry/list", "config/device_registry/list",
              "config/area_registry/list")
CACHE_S = 30  # how long Home Assistant's answers are used
# Home Assistant saves events every 5 s: the logbook is asked again shortly after connecting.
SECOND_CATCH_UP_S = 10
CATCH_UP_RETRY_S = 30  # then, while incomplete
ZONE_S = 3600  # how old the time zone may get while an inside setting is on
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


NO_INSIDES: Mapping[str, Inside] = MappingProxyType({})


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


def match_unlock(event: dict, links: dict[str, Link],
                 insides: Mapping[str, Inside] = NO_INSIDES) -> Optional[Unlock]:
    """The unlock that this event reports, if that lock's setting for its kind is on.

    The window of an inside unlock is not looked at here.
    """
    if not isinstance(event, dict) or event.get("event_type") != EVENT_TYPE:
        return None
    data = event.get("data")
    if not isinstance(data, dict):
        return None
    for key, wanted in ACCESS_CONTROL.items():
        if type(data.get(key)) is not int or data[key] != wanted:
            return None
    device_id, kind = data.get("device_id"), data.get("event")
    if type(device_id) is not str or type(kind) is not int:
        return None
    if kind not in (KEYPAD_UNLOCK, MANUAL_UNLOCK):
        return None
    inside = kind == MANUAL_UNLOCK
    setting = insides.get(device_id) if inside else links.get(device_id)
    if setting is None:
        return None
    at = _parse_time(event.get("time_fired"))
    if at is None:
        log.warning("an unlock of %s has no usable time: ignored", setting.name)
        return None
    if inside:
        return Unlock(device_id, setting.name, at, None, inside=True)
    parameters = data.get("parameters")
    slot = parameters.get("userId") if isinstance(parameters, dict) else None
    return Unlock(device_id, setting.name, at, slot if type(slot) is int else None)


def _why_not(inside: Inside, at: float, zone: Optional[str]) -> Optional[str]:
    """Why an inside unlock at this time does not count; None if it does."""
    if at <= inside.since:
        return "it was before the setting was turned on or changed"
    if zone is None:
        return "Home Assistant's time zone is not known"
    return None if in_window(inside.window, at, zone) else "it is outside the chosen times"


def _rows(call: Callable[..., Any], command: str) -> list[dict]:
    result = call(command)
    if not isinstance(result, list):
        raise HaError("unexpected_answer")
    return [row for row in result if isinstance(row, dict)]


def _text(*values: Any) -> Optional[str]:
    return next((value for value in values if type(value) is str and value), None)


def _settings(device_id: Optional[str], links: Mapping[str, Link],
              insides: Mapping[str, Inside]) -> dict:
    """The part of a lock's row that the user chooses."""
    inside = insides.get(device_id)
    window = None if inside is None else {**asdict(inside.window), "days": list(inside.window.days)}
    return {"linked": device_id in links, "inside": window}


def _rows_without_a_lock(links: Mapping[str, Link], insides: Mapping[str, Inside],
                         listed: Any = (), *, found: Optional[bool]) -> list[dict]:
    """A row per device that has a setting and is not listed."""
    return [{"device_id": device_id, "name": setting.name, "area": None, "supported": False,
             **_settings(device_id, links, insides), "found": found}
            for device_id, setting in {**insides, **links}.items() if device_id not in listed]


def list_locks(call: Callable[..., Any], links: dict[str, Link],
               insides: Mapping[str, Inside] = NO_INSIDES) -> list[dict]:
    """A row per lock for the page, and one per device with a setting that has none."""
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
            **_settings(device_id, links, insides), "found": True})
    rows += _rows_without_a_lock(links, insides, locks, found=False)
    return sorted(rows, key=lambda row: row["name"])


def list_phones(call: Callable[..., Any]) -> list[str]:
    services = call("get_services")
    if not isinstance(services, dict):
        raise HaError("unexpected_answer")
    notify = services.get("notify")
    if not isinstance(notify, dict):
        return []
    return sorted(name for name in notify if name.startswith("mobile_app_"))


def catch_up(call: Callable[..., Any], links: dict[str, Link], now: float,
             insides: Mapping[str, Inside] = NO_INSIDES,
             zone: Optional[str] = None) -> tuple[list[Unlock], bool]:
    """Unlocks in the logbook that count, oldest first, and whether that is all of them.

    It is not if a lock could not be asked, or if a window cannot be judged for want of
    the time zone.
    """
    since = datetime.fromtimestamp(now - EXPIRE_S, timezone.utc).isoformat()
    found, complete = [], not insides or zone is not None
    for device_id, setting in {**links, **insides}.items():
        link, inside = links.get(device_id), insides.get(device_id)
        try:
            entries = call("logbook/get_events", start_time=since, device_ids=[device_id])
            if not isinstance(entries, list):
                raise HaError("unexpected_answer")
        except Exception as err:
            log.warning("cannot read the logbook for %s: %s", setting.name, _reason(err))
            complete = False
            continue
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("domain") != "zwave_js":
                continue
            message, at = entry.get("message"), entry.get("when")
            # A time after `now` means the clock was set back: its order is unknown.
            if type(message) is not str or not _is_number(at) or at > now:
                continue
            if message.endswith(LOGBOOK_UNLOCK):
                if link is not None and link.linked_at < at:
                    found.append(Unlock(device_id, link.name, float(at), None))
            elif message.endswith(LOGBOOK_MANUAL):
                if inside is not None and _why_not(inside, at, zone) is None:
                    found.append(Unlock(device_id, inside.name, float(at), None, inside=True))
    return sorted(found, key=lambda unlock: unlock.at), complete


def _reason(err: Exception) -> str:
    return err.code if isinstance(err, HaError) else type(err).__name__


class LockLink:
    """Joins the ticked locks to Home Assistant and the disarm job.

    One lock covers matching an unlock, looking at its window, submitting it and changing
    the settings, so one that was turned off cannot leave a job behind. Home Assistant is
    never called while it is held: on_event runs in the websocket reader.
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
        self._zone: Optional[str] = None  # Home Assistant's time zone, as last read
        self._zone_tried_at: Optional[float] = None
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
        if job is not None:
            ticked = store.insides() if job["inside"] else store.links()
            if job["device_id"] not in ticked:  # unticked just before a restart
                jobs.drop(job["device_id"], inside=job["inside"])

    # --- the connection -------------------------------------------------------

    def on_event(self, event: dict) -> None:
        with self._lock:
            insides = self._store.insides()
            unlock = match_unlock(event, self._store.links(), insides)
            if unlock is None:
                return
            if unlock.inside:
                reason = _why_not(insides[unlock.device_id], unlock.at, self._zone)
                if reason is not None:  # not marked as handled: the catch-up may know the zone
                    log.info("%s was unlocked from inside: not disarming: %s",
                             unlock.lock_name, reason)
                    return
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
                delay = self.thread_step()
            except Exception as err:
                log.error("the catch-up failed: %s", type(err).__name__)
                delay = ERROR_WAIT_S
            self._wake.wait(delay)

    def thread_step(self) -> Optional[float]:
        """What is due of the catch-up and the time zone; the seconds until the next step."""
        delays = (self.catch_up_step(), self._zone_step())  # a catch-up reads the zone too
        return min((delay for delay in delays if delay is not None), default=None)

    def _zone_step(self) -> Optional[float]:
        """Read the time zone again if it is time; None while no lock or connection needs it."""
        if not self._store.insides() or not self._status()[0]:
            return None  # turning a setting on, or a new connection, wakes the thread
        if self._zone_tried_at is not None:
            left = self._zone_tried_at + ZONE_S - self._monotonic()
            if left > 0:
                return left
        self._read_zone()
        return ZONE_S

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
        asked, asked_insides = self._store.links(), self._store.insides()
        if asked_insides:
            self._read_zone()
        found, complete = catch_up(self._call, asked, self._clock(), asked_insides, self._zone)
        with self._lock:
            links, insides = self._store.links(), self._store.insides()
            for unlock in found:
                # Unticked meanwhile, or ticked again: that unlock no longer counts.
                if unlock.inside:
                    inside = insides.get(unlock.device_id)
                    counts = (inside is not None
                              and inside.since == asked_insides[unlock.device_id].since)
                else:
                    link = links.get(unlock.device_id)
                    counts = (link is not None
                              and link.linked_at == asked[unlock.device_id].linked_at)
                if counts:
                    self._jobs.submit(unlock)
        return complete

    def _read_zone(self) -> None:
        """Without a good answer the last one stays."""
        try:
            zone = self._call("get_config")["time_zone"]
            if type(zone) is not str:
                raise HaError("unexpected_answer")
            ZoneInfo(zone)  # raises if there is no such zone
        except Exception as err:
            log.warning("cannot read Home Assistant's time zone: %s", _reason(err))
        else:
            self._zone = zone
        self._zone_tried_at = self._monotonic()

    # --- the page --------------------------------------------------------------

    def status(self) -> dict:
        self._refresh()
        return self._current()

    def update(self, body: dict) -> dict:
        """Tick or untick a lock, set or remove its inside window, or choose the phone."""
        keys = body.keys()
        if (keys == {"device_id", "linked"} and type(body["device_id"]) is str
                and type(body["linked"]) is bool):
            if body["linked"]:
                self._tick(body["device_id"])
            else:
                self._untick(body["device_id"])
        elif keys == {"device_id", "inside"} and type(body["device_id"]) is str:
            if body["inside"] is not None:
                self._set_inside(body["device_id"], parse_window(body["inside"]))
            else:
                self._remove_inside(body["device_id"])
        elif keys == {"phone"} and (body["phone"] is None or type(body["phone"]) is str):
            self._choose_phone(body["phone"])
        else:
            raise InvalidRequest("Expected device_id and linked or inside, or phone")
        return self._current()  # no refresh: a save must not wait for Home Assistant

    def _tick(self, device_id: str) -> None:
        if self._answers is None:
            self._refresh()
        with self._lock:
            self._save(self._store.set_linked, device_id, self._name_of(device_id), True,
                       self._clock())

    def _untick(self, device_id: str) -> None:
        with self._lock:
            if device_id in self._store.links():
                self._save(self._store.set_linked, device_id, "", False, self._clock())
            self._jobs.drop(device_id)

    def _set_inside(self, device_id: str, window: Window) -> None:
        """A disarm already under way goes on: its unlock was judged by the old window."""
        if self._answers is None:
            self._refresh()
        elif self._zone is None:
            self._read_zone()
        with self._lock:
            self._save(self._store.set_inside, device_id, self._name_of(device_id), window,
                       self._clock())
        self._wake.set()  # the thread may be idle: the time zone is now read every hour

    def _remove_inside(self, device_id: str) -> None:
        with self._lock:
            if device_id in self._store.insides():
                self._save(self._store.set_inside, device_id, "", None, self._clock())
            self._jobs.drop(device_id, inside=True)

    def _name_of(self, device_id: str) -> str:
        """The name of a lock that a setting may be turned on for."""
        row = next((row for row in self._lock_rows() if row["device_id"] == device_id), None)
        if row is None or not row["supported"]:
            raise InvalidRequest("This lock can't be linked")
        return row["name"]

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
        saved = self._jobs.snapshot()
        job = saved["job"]
        return {"listening": listening, "reason": reason, "locks": self._lock_rows(),
                "phones": list(self._phones), "phone": self._store.phone(),
                "job": None if job is None else {key: job[key]
                                                 for key in ("lock_name", "slot", "at",
                                                             "inside")},
                "last": saved["last"], "time_zone": self._zone}

    def _lock_rows(self) -> list[dict]:
        """Computed each time from the cached answers, so that the ticks are current."""
        answers, links, insides = self._answers, self._store.links(), self._store.insides()
        if answers is not None:
            return list_locks(lambda command: answers[command], links, insides)
        rows = _rows_without_a_lock(links, insides, found=None)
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
            self._read_zone()
            try:
                self._phones = list_phones(self._call)
            except Exception as err:
                log.warning("cannot list the phones: %s", _reason(err))
            self._read_at = self._monotonic()  # slow answers are as fresh as quick ones
        finally:
            self._refreshing.release()

    def _rename(self) -> None:
        with self._lock:
            links, insides = self._store.links(), self._store.insides()
            for row in self._lock_rows():
                device_id = row["device_id"]
                saved = {settings[device_id].name for settings in (links, insides)
                         if device_id in settings}
                if row["found"] and saved - {row["name"]}:  # not written for the same name
                    try:
                        self._store.rename(device_id, row["name"])
                    except OSError as err:
                        log.warning("cannot save a lock's new name: %s", type(err).__name__)
