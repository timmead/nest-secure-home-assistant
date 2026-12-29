"""The Tags: adding one to a person, and renaming, handing over, pausing or removing it.

The iPhone reads a Tag over NFC: its ID, its public key, and its signature of a challenge. That is
all the Guard needs, so nothing is paired. The Tags are kept in upstream's settings file, through
its API, which also checks the signature. The outbox takes them to the Guard.

A Tag names a user of the Guard, so its person needs a PIN. Upstream removes a Tag together with
that user, and pauses it while the user is paused.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from typing import Any, Callable, Optional

from .controller import Conflict, InvalidRequest, NotReady, ProvisionError
from .guard_api import GuardApi, GuardApiError
from .guard_options import Unreachable
from .people import People

NAME_MAX = 32  # upstream cuts it here
TAGS_MAX = 10  # as upstream's
_ID = re.compile(r"[0-9a-f]{16}")
_SERIAL = re.compile(r"[A-Za-z0-9_-]{1,32}")
# Upstream leaves these out: the gateway does not parse all of JSON.
_UNSAVED = re.compile(r'[{}\[\]"\\]')


class TagNotFound(ProvisionError):
    status, code = 404, "not_found"


class AlreadyAdded(ProvisionError):
    status, code = 409, "already_done"


class TooMany(ProvisionError):
    status, code = 409, "refused"


def within_limits(settings: dict) -> dict:
    """The settings with each Tag off while its person's PIN is.

    Upstream only looks at whether the PIN is paused. Somebody whose PIN is limited to certain
    times could otherwise disarm with a Tag at any time.
    """
    tags, users = settings.get("nfc_tokens"), settings.get("users")
    if not isinstance(tags, list) or not isinstance(users, list):
        return settings
    on = {str(u.get("user_id")).lower() for u in users if isinstance(u, dict) and u.get("enabled", True)}
    return {**settings, "nfc_tokens": [
        {**t, "enabled": bool(t.get("enabled", True)) and str(t.get("user_id")).lower() in on}
        for t in tags if isinstance(t, dict)]}


def _name(value: Any) -> str:
    name = _UNSAVED.sub("", value).strip() if isinstance(value, str) and value.isprintable() else ""
    if not 0 < len(name) <= NAME_MAX:
        raise InvalidRequest(f"Give it a name of up to {NAME_MAX} characters", field="name")
    return name


def _hex(value: str, field: str, shortest: int, longest: int) -> str:
    if not re.fullmatch(r"([0-9a-fA-F]{2})+", value) or not shortest <= len(value) // 2 <= longest:
        raise InvalidRequest(f"{field} is not valid", field=field)
    return value.lower()


def _revision(tag: dict) -> str:
    saved = [tag["label"], tag["user_id"], tag["enabled"]]
    return hashlib.sha256(json.dumps(saved).encode()).hexdigest()[:16]


class Tags:
    def __init__(self, api: GuardApi, people: People, outbox: Any, *, ready: Callable[[], Any],
                 read_settings: Callable[[], dict]):
        self._api, self._people, self._outbox = api, people, outbox
        self._ready, self._read_settings = ready, read_settings
        self._lock = threading.Lock()  # compare and write as one: two clients may save at once

    # -- what there is --

    def _saved(self) -> list[dict]:
        if not self._ready():
            raise NotReady("Finish setup first")
        try:
            return self._api.tags()
        except GuardApiError as err:
            raise Unreachable(err.message) from None

    def _find(self, id: str) -> dict:
        tag = next((t for t in self._saved() if t["token_id"] == id), None)
        if tag is None:
            raise TagNotFound("There is no such Tag", field="id")
        return tag

    def _user(self, person: Any) -> str:
        """The Guard user of a person."""
        user = next((h["user_id"] for h in self._people.holders() if h["person"] == person), None)
        if not isinstance(person, str) or user is None:
            raise InvalidRequest("Choose a person who has a PIN", field="person")
        return user

    def list(self) -> dict:
        saved, holders = self._saved(), self._people.holders()
        by_user = {h["user_id"]: h for h in holders}
        live = {t["token_id"] for t in within_limits(self._read_settings()).get("nfc_tokens") or [] if t["enabled"]}
        tags = []
        for tag in saved:
            holder = by_user.get(tag["user_id"]) or {"person": None, "name": tag.get("person_name") or ""}
            tags.append({"id": tag["token_id"], "name": tag["label"], "serial": tag.get("serial") or None,
                         "person": holder["person"], "person_name": holder["name"], "enabled": tag["enabled"],
                         "active": tag["token_id"] in live, "revision": _revision(tag)})
        return {"tags": sorted(tags, key=lambda t: (t["name"].casefold(), t["id"])), "max": TAGS_MAX,
                "people": [{"id": h["person"], "name": h["name"]} for h in holders if h["person"]]}

    def state(self) -> dict:
        """For the integration."""
        rows = self._read_settings().get("nfc_tokens")
        return {"count": len(rows) if isinstance(rows, list) else 0}

    # -- changes --

    def _call(self, change: Callable, *args: Any, field: Optional[str] = None) -> None:
        try:
            change(*args)
        except GuardApiError as err:
            if err.status == 404:
                raise TagNotFound("There is no such Tag", field="id") from None
            if err.status == 400:
                raise InvalidRequest("This Tag could not be verified" if field else "This was not accepted",
                                     field=field) from None
            raise Unreachable(err.message) from None

    def _done(self) -> dict:
        self._outbox.refresh()
        return self.list()

    def add(self, id: str, public_key: str, challenge: str, signature: str, serial: str, person: str,
            name: str) -> dict:
        id = id.lower()
        if not _ID.fullmatch(id) or not int(id, 16):
            raise InvalidRequest("id is not valid", field="id")
        if not _SERIAL.fullmatch(serial):
            raise InvalidRequest("serial is not valid", field="serial")
        body = {"token_id": id, "public_key_hex": _hex(public_key, "public_key", 65, 65),
                # Both required: upstream checks them only if they are there.
                "challenge_hex": _hex(challenge, "challenge", 16, 32),
                "signature_hex": _hex(signature, "signature", 8, 72),
                "serial": serial, "label": _name(name), "enabled": True}
        with self._lock:
            tags = self._saved()
            if any(t["token_id"] == id for t in tags):  # upstream would hand it to the new person
                raise AlreadyAdded("This Tag has already been added")
            if len(tags) >= TAGS_MAX:
                raise TooMany(f"There can be up to {TAGS_MAX} Tags. Remove one first.")
            self._call(self._api.add_tag, {**body, "user_id": self._user(person)}, field="signature")
        return self._done()

    def set(self, id: str, revision: str, values: dict) -> dict:
        if not set(values) <= {"name", "person", "enabled"}:
            raise InvalidRequest("There is a value this app does not have", field="values")
        if type(values.get("enabled", True)) is not bool:
            raise InvalidRequest("enabled must be true or false", field="enabled")
        body: dict[str, Any] = {"label": _name(values["name"])} if "name" in values else {}
        if "enabled" in values:
            body["enabled"] = values["enabled"]
        with self._lock:
            if revision != _revision(self._find(id)):
                raise Conflict("The Tag was changed in the meantime. Check it and save again.")
            if "person" in values:
                body["user_id"] = self._user(values["person"])
            if body:
                self._call(self._api.put_tag, id, body)
        return self._done()

    def remove(self, id: str) -> dict:
        with self._lock:
            self._find(id)
            self._call(self._api.delete_tag, id)
        return self._done()
