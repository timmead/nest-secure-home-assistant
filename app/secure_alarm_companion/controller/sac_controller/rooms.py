"""The rooms of the Guard and the Detects: the areas of their devices in Home Assistant.

Home Assistant is the only place a room is kept. The integration sends the areas, and which one
each device is in (`sync`). A room chosen in this app or on a phone is only a request (`set`):
the integration carries it out in Home Assistant, and the next `sync` says so.

What the Guard and the Detects are told is worked out from that whenever the saved settings are
read (`applied`). Upstream's settings file is not changed, so the two cannot disagree.
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
from typing import Any, Callable, Optional

from .controller import InvalidRequest, NotReady, ProvisionError
from .paths import Layout
from .provisioning import write_private_json
from .room_names import ROOMS, nest_room

log = logging.getLogger("sac.rooms")
NAME_MAX = 32  # upstream cuts a Detect's room here
KINDS = ("guard", "detect")


class RoomNotFound(ProvisionError):
    status, code = 404, "not_found"


def _areas(rows: list) -> list[dict]:
    out = []
    for a in rows:
        if not (isinstance(a, dict) and isinstance(a.get("id"), str) and a["id"]
                and isinstance(a.get("name"), str) and isinstance(a.get("aliases"), list)
                and all(isinstance(x, str) for x in a["aliases"])):
            raise InvalidRequest("The list of areas is not valid", field="areas")
        out.append({k: a[k] for k in ("id", "name", "aliases")})
    return out


def _devices(rows: list, areas: set[str]) -> list[dict]:
    out = []
    for d in rows:
        if not (isinstance(d, dict) and isinstance(d.get("id"), str) and d["id"]
                and isinstance(d.get("name"), str) and d.get("kind") in KINDS
                and (d.get("area") is None or d["area"] in areas)):
            raise InvalidRequest("The list of devices is not valid", field="devices")
        out.append({"id": d["id"].lower(), "name": d["name"], "kind": d["kind"], "area": d.get("area")})
    return out


def _fresh() -> dict:
    return {"digest": None, "areas": [], "devices": [], "wanted": {}}


class Rooms:
    def __init__(self, layout: Layout, *, read_settings: Callable[[], dict]):
        self._file, self._read_settings = layout.rooms_file, read_settings
        self._lock = threading.Lock()  # one change at a time; readers need no lock
        self._rec = self._load()       # replaced as a whole, never changed in place

    def _load(self) -> dict:
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            areas = _areas(data["areas"])
            ids = {a["id"] for a in areas}
            wanted = {str(k): {"area": w["area"], "id": str(w["id"]), **({"new": True} if w.get("new") else {})}
                      for k, w in data["wanted"].items()
                      if w["area"] is None or w["area"] in ids}
            return {"digest": data["digest"], "areas": areas, "devices": _devices(data["devices"], ids),
                    "wanted": wanted}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ProvisionError):
            log.warning("the record of the rooms is damaged; Home Assistant sends them again")
        return _fresh()

    def _commit(self, rec: dict) -> None:
        write_private_json(self._file, rec)
        self._rec = rec

    # -- for the integration --

    def sync(self, areas: list, devices: list, done: list, digest: str) -> dict:
        """Take over what Home Assistant has. `done`: the requests it has carried out."""
        new_areas = _areas(areas)
        ids = {a["id"] for a in new_areas}
        new_devices = _devices(devices, ids)
        known = {d["id"] for d in new_devices}
        with self._lock:
            wanted = {k: w for k, w in self._rec["wanted"].items()
                      if w["id"] not in done and (k in known or w.get("new")) and (w["area"] is None or w["area"] in ids)}
            self._commit({"digest": digest, "areas": new_areas, "devices": new_devices, "wanted": wanted})
        return {"digest": digest}

    def state(self) -> dict:
        """For the integration. `was`: the room chosen for the Guard before Home Assistant had it."""
        rec = self._rec
        was = ROOMS.get(self._read_settings().get("where_id")) if rec["digest"] is None else None
        return {"digest": rec["digest"], "wanted": rec["wanted"], "was": was}

    # -- for people --

    def list(self) -> dict:
        rec = self._rec
        spoken = {a["id"]: ROOMS.get(nest_room(a["name"], a["aliases"])) for a in rec["areas"]}
        rows = [{**d, "area": rec["wanted"][d["id"]]["area"] if d["id"] in rec["wanted"] else d["area"],
                 "pending": d["id"] in rec["wanted"]} for d in rec["devices"]]
        return {"known": rec["digest"] is not None,
                "areas": [{"id": a["id"], "name": a["name"], "spoken": spoken[a["id"]]} for a in rec["areas"]],
                "devices": sorted(rows, key=lambda d: (KINDS.index(d["kind"]), d["name"].casefold(), d["id"]))}

    def set(self, device: str, area: str) -> dict:
        """Ask Home Assistant to put this device in an area. An empty one takes it out of any."""
        with self._lock:
            rec = self._rec
            if rec["digest"] is None:
                raise NotReady("Home Assistant has not sent its areas yet")
            row = next((d for d in rec["devices"] if d["id"] == device), None)
            if row is None:
                raise RoomNotFound("There is no such device", field="device")
            if area and area not in {a["id"] for a in rec["areas"]}:
                raise RoomNotFound("There is no such area", field="area")
            wanted = {k: w for k, w in rec["wanted"].items() if k != device}
            # Kept also when nothing changes: an earlier request may be on its way.
            wanted[device] = {"area": area or None, "id": secrets.token_hex(8)}
            self._commit({**rec, "wanted": wanted})
        return self.list()

    # -- for pairing and removing a Detect --

    def check_area(self, area: str) -> None:
        if area not in {a["id"] for a in self._rec["areas"]}:
            raise RoomNotFound("There is no such area", field="area")

    def expect(self, device: str, area: str) -> None:
        """The same as `set`, for a new Detect: Home Assistant is asked once it has the device."""
        with self._lock:
            rec = self._rec
            if area in {a["id"] for a in rec["areas"]}:
                request = {"area": area, "id": secrets.token_hex(8), "new": True}
                self._commit({**rec, "wanted": {**rec["wanted"], device: request}})

    def forget(self, device: str) -> None:
        with self._lock:
            rec = self._rec
            if device in rec["wanted"]:
                self._commit({**rec, "wanted": {k: w for k, w in rec["wanted"].items() if k != device}})

    # -- for the Guard and the Detects --

    def applied(self, settings: dict) -> dict:
        """The settings with the rooms as Home Assistant has them."""
        rec = self._rec
        if rec["digest"] is None or not settings:
            return settings
        areas = {a["id"]: a for a in rec["areas"]}
        rooms = {d["id"]: _told(areas.get(d["area"])) for d in rec["devices"]}
        # A Detect that Home Assistant does not have yet. Upstream would call its room Entryway.
        for row in _rows(settings):
            node = str(row.get("node_id")).lower()
            rooms.setdefault(node, _told(areas.get((rec["wanted"].get(node) or {}).get("area"))))
        guard = next((rooms[d["id"]] for d in rec["devices"] if d["kind"] == "guard"), None)
        out = dict(settings)
        if isinstance(out.get("detects"), list):
            out["detects"] = [_with_room(row, rooms) for row in out["detects"]]
        if guard is None:
            return out
        number, name = guard
        # First: the gateway takes the first where_id in the text, and each Detect has one too.
        own = {"where_id": number, "guard_room": name}
        return {**own, **{k: v for k, v in out.items() if k not in own}}


def _rows(settings: dict) -> list[dict]:
    rows = settings.get("detects")
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _told(area: Optional[dict]) -> tuple[Optional[int], str]:
    """Nest's ID and name, or only the area's own name, which is shown but not spoken."""
    if area is None:
        return None, ""
    number = nest_room(area["name"], area["aliases"])
    return number, area["name"].strip()[:NAME_MAX].strip() if number is None else ROOMS[number]


def _with_room(row: Any, rooms: dict) -> Any:
    room = rooms.get(str(row.get("node_id")).lower()) if isinstance(row, dict) else None
    if room is None:
        return row
    # -1 is the gateway's "none". Without it, the gateway and upstream both say Entryway.
    return {**row, "where_id": -1 if room[0] is None else room[0], "where_label": room[1]}
