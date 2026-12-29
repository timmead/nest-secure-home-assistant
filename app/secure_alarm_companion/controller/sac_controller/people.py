"""PINs for the people of Home Assistant, kept in step with the Guard's users.

Home Assistant decides who exists and what they are called: the integration sends the whole
list (`sync`). Each PIN stays where the gateway reads it, in upstream's settings file. This
module saves only which Guard user belongs to whom, so the two can never disagree about a PIN.

A person is `user:<id>`, or `person:<id>` for somebody without a login. Guard users that belong
to nobody keep working and are listed as `others`; nothing removes them but an administrator.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from datetime import date, datetime, timezone
from typing import Any, Callable, Optional

from .controller import Conflict, InvalidRequest, NotReady, ProvisionError
from .guard_api import GuardApi, GuardApiError
from .guard_options import Unreachable
from .paths import Layout
from .provisioning import write_private_json

log = logging.getLogger("sac.people")
ROLE = "Family"
SERVICE_USER = ("Home Assistant", "Service")  # the integration's own (its service_user.py)
NO_PIN = "none"        # the revision of a person without a PIN
RIGHTS = ("no", "pin", "yes")  # to disarm from Home Assistant: never, with a PIN, without one
NAME_MAX = 32          # upstream cuts names here
VIEWS_MAX = 200
SUGGESTED_DIGITS = 6
_PIN = re.compile(r"[0-9]{4,8}")
_ID = re.compile(r"(user|person):[^\s:]{1,64}")
_SCHEDULE = {"days", "start_min", "end_min", "start_date", "end_date"}


class PinNotUnique(ProvisionError):
    status, code = 409, "pin_not_unique"


class OwnerRequired(ProvisionError):
    status, code = 409, "owner_required"


class PersonNotFound(ProvisionError):
    status, code = 404, "not_found"


def guard_name(name: str) -> str:
    """The name as upstream saves it, so that comparing the two settles."""
    return name.strip()[:NAME_MAX].strip() or "User"


def _directory(people: list) -> dict[str, dict]:
    """The list from Home Assistant. Anything odd refuses all of it: a gap would remove a PIN."""
    out: dict[str, dict] = {}
    for p in people:
        ok = (isinstance(p, dict) and isinstance(p.get("id"), str) and _ID.fullmatch(p["id"])
              and p["id"] not in out and isinstance(p.get("name"), str)
              and all(type(p.get(k)) is bool for k in ("active", "owner", "admin"))
              and (p.get("person") is None or isinstance(p["person"], str)))
        if not ok:
            raise InvalidRequest("The list of people is not valid", field="people")
        out[p["id"]] = {k: p.get(k) for k in ("name", "active", "owner", "admin", "person")}
    if not out:
        raise InvalidRequest("The list of people is empty", field="people")
    return out


def _day(value: Any) -> Optional[date]:
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError
    return date.fromisoformat(value)


def _schedule(value: Any) -> dict:
    """Upstream's form of a schedule. It would quietly correct a wrong one; this refuses it."""
    if value is None:
        return {"mode": "always"}
    try:
        if not isinstance(value, dict) or not {"days", "start_min", "end_min"} <= set(value) <= _SCHEDULE:
            raise ValueError
        days, start, end = value["days"], value["start_min"], value["end_min"]
        if not (isinstance(days, list) and days and all(type(d) is int and 1 <= d <= 7 for d in days)
                and len(set(days)) == len(days)):
            raise ValueError
        if not (type(start) is int and type(end) is int and 0 <= start <= 1439 and 0 <= end <= 1440
                and start != end):
            raise ValueError
        first, last = _day(value.get("start_date")), _day(value.get("end_date"))
        if first and last and first > last:
            raise ValueError
    except ValueError:
        raise InvalidRequest("This schedule is not valid", field="schedule") from None
    return {"mode": "scheduled", "days": sorted(days), "start_min": start, "end_min": end,
            "start_date": value.get("start_date"), "end_date": value.get("end_date")}


def _shown_schedule(user: dict) -> Optional[dict]:
    schedule = user.get("schedule")
    if not isinstance(schedule, dict) or schedule.get("mode") != "scheduled":
        return None
    return {k: schedule.get(k) for k in ("days", "start_min", "end_min", "start_date", "end_date")}


def _is_service(user: dict) -> bool:
    return (user["name"], user.get("role")) == SERVICE_USER


def _match(link: Optional[dict], users: list[dict]) -> Optional[dict]:
    """The Guard user of a link. By name too: upstream gives a deleted user's ID to the next one."""
    return next((u for u in users if link and u["id"] == link["id"] and u["name"] in link["names"]), None)


def _now_called(rec: dict, key: str) -> Optional[str]:
    """Who a link belongs to now. None: they no longer exist in Home Assistant."""
    directory = rec["directory"]
    if key in directory:
        return key
    if key.startswith("person:"):
        if not rec["persons_known"]:
            return key
        # Given a login: the same person under another ID.
        login = next((k for k, p in directory.items() if p["person"] == key), None)
        if login not in rec["links"]:
            return login
    return None


def _fresh() -> dict:
    return {"digest": None, "directory": None, "persons_known": False, "links": {}, "relink": False,
            "views": [], "rights": {}}


class People:
    def __init__(self, layout: Layout, api: GuardApi, outbox, *, ready: Callable[[], bool],
                 read_settings: Callable[[], dict], clock: Callable[[], float] = time.time):
        self._file, self._api, self._outbox = layout.people_file, api, outbox
        self._ready, self._read_settings, self._clock = ready, read_settings, clock
        self._lock = threading.RLock()  # one change at a time; readers need no lock
        self._rec = self._load()        # replaced as a whole, never changed in place
        self._behind = True             # also finishes what a stopped process began
        self._failing = False

    # -- the saved record --

    def _load(self) -> dict:
        fresh = _fresh()
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return fresh
        except (OSError, ValueError):
            data = None
        try:
            rec = {k: data[k] for k in fresh}
            if not all(r in RIGHTS for r in rec["rights"].values()):
                raise ValueError
            for link in rec["links"].values():
                if not (isinstance(link["id"], str) and isinstance(link["names"], list)
                        and type(link["enabled"]) is bool and isinstance(link["revision"], str)):
                    raise ValueError
            if rec["directory"] is not None:
                _directory([{**p, "id": k} for k, p in rec["directory"].items()])
            if not isinstance(rec["views"], list):
                raise ValueError
            return rec
        except (KeyError, TypeError, ValueError, AttributeError, ProvisionError):
            log.error("the record of who has which PIN is damaged; everyone must be connected again")
            try:
                self._file.replace(self._file.with_name(self._file.name + ".damaged"))
            except OSError:
                pass
            return {**fresh, "relink": True}

    def _commit(self, **changes: Any) -> None:
        rec = {**self._rec, **changes}
        write_private_json(self._file, rec)
        self._rec = rec

    def _link(self, key: str, link: Optional[dict]) -> None:
        links = {k: v for k, v in self._rec["links"].items() if k != key}
        if link is not None:
            links[key] = link
        self._commit(links=links)

    # -- the Guard's users --

    def _users(self) -> list[dict]:
        """With their PINs: never return or log one of these."""
        users = self._read_settings().get("users")
        return [{**u, "id": str(u.get("id") or f"user_{u.get('dict_key')}"), "name": str(u.get("name") or "")}
                for u in users if isinstance(u, dict)] if isinstance(users, list) else []

    def _others(self, users: list[dict]) -> list[dict]:
        taken = {u["id"] for u in (_match(link, users) for link in self._rec["links"].values()) if u}
        return [u for u in users if u["id"] not in taken and not _is_service(u)]

    # -- following Home Assistant --

    def sync(self, people: list, persons_known: bool, digest: str) -> dict:
        """Take over the whole list. What the Guard cannot be told now is done by `tick`."""
        directory = _directory(people)
        with self._lock:
            changes: dict[str, Any] = {}
            before = {k for k in self._rec["directory"] or {} if k.startswith("user:")}
            if before and before.isdisjoint(directory):
                # Not one user is left, and Home Assistant never deletes its owner: this is another
                # Home Assistant, or a new one. Removing everybody's PIN would be wrong.
                log.warning("Home Assistant has none of its former users; no PIN was removed")
                changes = {"links": {k: v for k, v in self._rec["links"].items() if k in directory},
                           "relink": True}
            changes["rights"] = {k: v for k, v in self._rec["rights"].items() if k in directory}
            self._commit(directory=directory, persons_known=persons_known, digest=digest, **changes)
            self._behind = True
            self._try_catch_up()
        return {"digest": digest}

    def tick(self) -> None:
        """Called every few seconds."""
        if self._behind:
            with self._lock:
                self._try_catch_up()

    def _try_catch_up(self) -> None:
        try:
            self._behind = not self._catch_up()
            self._failing = False
        except (GuardApiError, OSError) as err:
            if not self._failing:
                log.warning("cannot update the Guard's users yet: %s", type(err).__name__)
            self._failing = True
        finally:
            self._outbox.refresh()

    def _catch_up(self) -> bool:
        """True when the Guard's users match Home Assistant's."""
        users = self._users()
        if self._rec["directory"] is None or not self._ready() or not any(
                u.get("dict_key") == 1 for u in users):
            return False
        for key, link in list(self._rec["links"].items()):
            self._follow(key, link, _match(link, users))
        self._link_owner(self._users())
        if self._rec["relink"] and not self._others(self._users()):
            self._commit(relink=False)
        return True

    def _follow(self, key: str, link: dict, user: Optional[dict]) -> None:
        now = _now_called(self._rec, key) if user else None
        if now is None:
            if user and user.get("dict_key") != 1:  # nothing is sent to a Guard without its owner
                self._delete(user)
            self._link(key, None)
            return
        if now != key:
            self._link(now, link)  # before the old one goes: a crash must not lose the person
            self._link(key, None)
        person = self._rec["directory"].get(now)
        if person is None:
            return
        name = guard_name(person["name"])
        enabled = (link["enabled"] and person["active"]) or user.get("dict_key") == 1
        changes: dict[str, Any] = {}
        if name != user["name"]:
            changes["name"] = name
            self._link(now, {**link, "names": [user["name"], name]})
        if enabled != bool(user.get("user_enabled", user.get("enabled", True))):
            changes["enabled"] = enabled
        if changes:
            self._api.update_user(user["id"], **changes)
        if link["names"] != [name]:
            self._link(now, {**link, "names": [name]})

    def _link_owner(self, users: list[dict]) -> None:
        """The Guard's user number 1 is Home Assistant's owner account."""
        owner = next((k for k, p in self._rec["directory"].items() if p["owner"]), None)
        user = next((u for u in self._others(users) if u.get("dict_key") == 1), None)
        if owner is None or user is None or owner in self._rec["links"]:
            return
        self._connect(owner, user)

    def _connect(self, key: str, user: dict) -> None:
        link = {"id": user["id"], "names": [user["name"]], "revision": secrets.token_hex(8),
                "enabled": bool(user.get("user_enabled", True))}
        self._link(key, link)
        self._follow(key, link, user)

    def _delete(self, user: dict) -> None:
        try:
            self._api.delete_user(user["id"])
        except GuardApiError as err:
            if err.status != 404:
                raise

    # -- who can have a Tag, for tags.py --

    def holders(self) -> list[dict]:
        """Everyone with a PIN on the Guard. `person` is None for those who belong to nobody."""
        rec, users, out = self._rec, self._users(), []
        directory = rec["directory"] or {}
        links = {_now_called(rec, key): link for key, link in rec["links"].items()} if directory else {}
        for key, person in directory.items():
            user = _match(links.get(key), users)
            if user:
                out.append({"person": key, "name": person["name"], "user_id": str(user.get("user_id")).lower()})
        return out + [{"person": None, "name": u["name"], "user_id": str(u.get("user_id")).lower()}
                      for u in self._others(users)]

    # -- who may do what, for alarm.py --

    def guard_ready(self) -> bool:
        return self._ready()

    def right(self, user_id: str, admin: bool) -> str:
        """What an administrator chose; otherwise only administrators may disarm."""
        return self._rec["rights"].get(f"user:{user_id}") or ("yes" if admin else "no")

    def pins_to_act(self, user_id: str) -> tuple[Optional[str], Optional[str]]:
        """The PINs whose owners the Guard can record: the person's own, and Home Assistant's.
        Never return them to a client."""
        rec, users = self._rec, self._users()
        links = {_now_called(rec, key): link for key, link in rec["links"].items()} if rec["directory"] else {}
        user = _match(links.get(f"user:{user_id}"), users)
        own = user["pin"] if user else None
        if user and self._delivery().get((user["id"], user["name"])) in (None, "not_yet_active"):
            # The Guard may not know this person yet. A PIN with limits stays the one to use:
            # upstream checks them, and Home Assistant's PIN would get around them.
            if user.get("user_enabled", True) and not _shown_schedule(user):
                own = None
        return own, next((u["pin"] for u in users if _is_service(u)), None)

    def _delivery(self) -> dict[tuple, str]:
        return {(d["id"], d["name"]): d["state"] for d in self._outbox.status()["users"]}

    # -- for administrators --

    def state(self) -> dict:
        """For the integration. No names."""
        return {"digest": self._rec["digest"],
                "relink": bool(self._rec["relink"] and self._others(self._users())),
                "rights": {k.removeprefix("user:"): v for k, v in self._rec["rights"].items()}}

    def list(self) -> dict:
        rec, users = self._rec, self._users()
        delivery = self._outbox.status()["users"]
        states = self._delivery()

        def state(user: dict) -> str:
            return states.get((user["id"], user["name"]), "not_yet_active")

        people, directory = [], rec["directory"] or {}
        # This does not wait for a change in progress, so somebody who has just been given a login
        # may still be linked under the old ID.
        links = {_now_called(rec, key): link for key, link in rec["links"].items()} if directory else {}
        for key, person in directory.items():
            link = links.get(key)
            user = _match(link, users)
            people.append({
                "id": key, "name": person["name"], "owner": person["owner"], "admin": person["admin"],
                "active": person["active"], "can_sign_in": key.startswith("user:"),
                "revision": self._revision(key, link if user else None),
                "disarm": self.right(key[5:], person["admin"]) if key.startswith("user:") else None,
                "pin": None if user is None else {
                    "state": state(user), "enabled": link["enabled"], "guard_owner": user.get("dict_key") == 1,
                    "schedule": _shown_schedule(user), "in_schedule": bool(user.get("schedule_active", True)),
                    "viewed": self._viewed(key)}})
        return {
            "known": rec["directory"] is not None,
            "people": people,
            "others": [{"id": u["id"], "name": u["name"], "guard_owner": u.get("dict_key") == 1,
                        "state": state(u)} for u in self._others(users)],
            "removing": [{"name": d["name"]} for d in delivery if d["state"] == "removing"],
        }

    def _viewed(self, key: str) -> Optional[dict]:
        view = next((v for v in reversed(self._rec["views"]) if v.get("person") == key), None)
        if view is None:
            return None
        by = (self._rec["directory"] or {}).get(f"user:{view.get('by')}")
        return {"at": view.get("at"), "by": by["name"] if by else None}

    def _find(self, key: str) -> tuple[dict, Optional[dict], Optional[dict]]:
        if not self._ready():
            raise NotReady("Finish setup first")
        person = (self._rec["directory"] or {}).get(key)
        if person is None:
            raise PersonNotFound("This person is not in Home Assistant")
        link = self._rec["links"].get(key)
        return person, link, _match(link, self._users())

    def _revision(self, key: str, link: Optional[dict]) -> str:
        return f'{link["revision"] if link else NO_PIN}.{self._rec["rights"].get(key, "default")}'

    def _done(self) -> dict:
        """After a change: everything else that follows from it, then the new list."""
        self._behind = True
        self._try_catch_up()
        return self.list()

    def set(self, id: str, revision: str, values: dict) -> dict:
        if not set(values) <= {"pin", "enabled", "schedule", "disarm"}:
            raise InvalidRequest("There is a value this app does not have", field="values")
        body: dict[str, Any] = {}
        if "pin" in values:
            if not isinstance(values["pin"], str) or not _PIN.fullmatch(values["pin"]):
                raise InvalidRequest("A PIN is 4 to 8 digits", field="pin")
            body["pin"] = values["pin"]
        if "schedule" in values:
            body["schedule"] = _schedule(values["schedule"])
        if type(values.get("enabled", True)) is not bool:
            raise InvalidRequest("enabled must be true or false", field="enabled")
        if "disarm" in values and values["disarm"] not in RIGHTS:
            raise InvalidRequest("disarm must be no, pin or yes", field="disarm")
        if "disarm" in values and not id.startswith("user:"):
            raise InvalidRequest("Somebody without a login cannot disarm from Home Assistant", field="disarm")
        about_pin = bool(set(values) - {"disarm"})
        with self._lock:
            person, link, user = self._find(id)
            if revision != self._revision(id, link if user else None):
                raise Conflict("This was changed in the meantime. Check it and save again.")
            if user is None and "pin" not in body and values.keys() != {"disarm"}:
                raise InvalidRequest("Enter a PIN", field="pin")
            if user and user.get("dict_key") == 1 and (
                    values.get("enabled") is False or body.get("schedule", {}).get("mode") == "scheduled"):
                raise OwnerRequired("The owner's PIN always works")
            if "pin" in body and any(u.get("pin") == body["pin"] for u in self._users()
                                     if not user or u["id"] != user["id"]):
                raise PinNotUnique("This PIN cannot be used. Choose another one.", field="pin")
            if user is None and about_pin:
                self._create(id, person, body, values.get("enabled", True))
            elif about_pin:
                self._change(id, person, link, user, body, values)
            if "disarm" in values:
                self._set_right(id, values["disarm"], person["admin"])
            return self._done()

    def _set_right(self, key: str, right: str, admin: bool) -> None:
        rights = {k: v for k, v in self._rec["rights"].items() if k != key}
        # The usual choice is not saved, so that an administrator who stops being one loses it.
        if right != ("yes" if admin else "no"):
            rights[key] = right
        self._commit(rights=rights)

    def _create(self, key: str, person: dict, body: dict, enabled: bool) -> None:
        name = guard_name(person["name"])
        try:
            user = self._api.create_user(name, body["pin"], ROLE, enabled=enabled and person["active"],
                                         schedule=body.get("schedule", {"mode": "always"}))["user"]
        except GuardApiError as err:
            # The answer may have been lost after it was saved. A PIN is unique, so it tells.
            user = next((u for u in self._users() if u.get("pin") == body["pin"]), None)
            if user is None:
                raise Unreachable(err.message) from None
        self._link(key, {"id": user["id"], "names": [user["name"]], "enabled": enabled,
                         "revision": secrets.token_hex(8)})

    def _change(self, key: str, person: dict, link: dict, user: dict, body: dict, values: dict) -> None:
        enabled = values.get("enabled", link["enabled"])
        # Saved first: after a crash in between, `tick` would otherwise turn the PIN on again.
        self._link(key, {**link, "enabled": enabled, "revision": secrets.token_hex(8)})
        if "enabled" in values:
            body["enabled"] = enabled and person["active"]
        try:
            self._api.update_user(user["id"], **body)
        except GuardApiError as err:
            self._link(key, link)
            raise Unreachable(err.message) from None

    def clear(self, id: str) -> dict:
        with self._lock:
            _, link, user = self._find(id)
            if user:
                self._remove(user)
            if link:
                self._link(id, None)
            return self._done()

    def _remove(self, user: dict) -> None:
        if user.get("dict_key") == 1:
            raise OwnerRequired("The Guard needs its owner. Change the PIN instead.")
        try:
            self._delete(user)
        except GuardApiError as err:
            raise Unreachable(err.message) from None

    def _other(self, guard_user: str) -> dict:
        user = next((u for u in self._others(self._users()) if u["id"] == guard_user), None)
        if user is None:
            raise PersonNotFound("There is no such user on the Guard")
        return user

    def connect(self, id: str, guard_user: str) -> dict:
        """A Guard user from before belongs to this person. The PIN stays the same."""
        with self._lock:
            person, _, has = self._find(id)
            user = self._other(guard_user)
            if has:
                raise Conflict("This person already has a PIN. Remove it first.")
            if user.get("dict_key") == 1 and not person["owner"]:
                raise OwnerRequired("The Guard's owner belongs to Home Assistant's owner account")
            try:
                self._connect(id, user)
            except GuardApiError:
                pass  # connected; the new name follows with the next tick
            return self._done()

    def remove_other(self, guard_user: str) -> dict:
        with self._lock:
            if not self._ready():
                raise NotReady("Finish setup first")
            self._remove(self._other(guard_user))
            return self._done()

    def view_pin(self, id: str, caller: Optional[str] = None) -> dict:
        with self._lock:
            _, _, user = self._find(id)
            if user is None:
                raise PersonNotFound("This person has no PIN")
            at = datetime.fromtimestamp(self._clock(), timezone.utc).isoformat(timespec="seconds")
            # Written down before it is shown: without the record nobody sees it.
            self._commit(views=[*self._rec["views"], {"at": at, "person": id, "by": caller}][-VIEWS_MAX:])
            return {"pin": str(user.get("pin") or "")}

    def suggest_pin(self) -> dict:
        used = {u.get("pin") for u in self._users()}
        while True:
            pin = "".join(secrets.choice("0123456789") for _ in range(SUGGESTED_DIGITS))
            if pin not in used:
                return {"pin": pin}
