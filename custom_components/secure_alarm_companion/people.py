"""Tells the app who exists in Home Assistant, because its users decide who has a PIN.

The app repeats the digest of the last list it took over. Whenever that differs from the
current one, the whole list is sent, so an event missed by either side does no harm.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import hashlib
import json
from typing import Any

from homeassistant.auth import EVENT_USER_ADDED, EVENT_USER_REMOVED, EVENT_USER_UPDATED
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.start import async_at_started

from .api import SacClient, SacError
from .companion import async_get_hub
from .const import CONF_RIGHT_TOLD, DOMAIN, LOGGER
from .coordinator import AppStateCoordinator

PERSON_DOMAIN = "person"
RELINK_ISSUE = "people_unknown"
RIGHT_ISSUE = "disarm_right_new"
RETRY_S = 30.0


def _collections(hass: HomeAssistant) -> list[Any] | None:
    """The collections behind the People page. None when they are not there: then nobody is
    known to be gone. The states are no substitute: a disabled entity has none."""
    try:
        yaml, storage, _ = hass.data[PERSON_DOMAIN]
        yaml.async_items(), storage.async_items()  # noqa: B018 - only whether they answer
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    return [yaml, storage]


async def async_people(hass: HomeAssistant) -> dict[str, Any]:
    """Everyone who can have a PIN: users who can sign in, and people without a login."""
    collections = _collections(hass)
    persons = [p for c in collections or () for p in c.async_items()]
    users = [u for u in await hass.auth.async_get_users() if not u.system_generated]
    person_of = {p.get("user_id"): p["id"] for p in persons}
    people = [{"id": f"user:{u.id}", "name": u.name or "", "active": u.is_active, "owner": u.is_owner,
               "admin": u.is_admin, "person": f"person:{person_of[u.id]}" if u.id in person_of else None}
              for u in users]
    logins = {u.id for u in users}
    people += [{"id": f"person:{p['id']}", "name": p.get("name") or "", "active": True, "owner": False,
                "admin": False, "person": None} for p in persons if p.get("user_id") not in logins]
    people.sort(key=lambda p: (not p["owner"], p["name"].casefold(), p["id"]))
    out: dict[str, Any] = {"people": people, "persons_known": collections is not None}
    return {**out, "digest": hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:16]}


class PeopleSync:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SacClient,
                 app_state: AppStateCoordinator) -> None:
        self._hass, self._entry, self._client, self._app = hass, entry, client, app_state
        self._wake = asyncio.Event()

    @callback
    def async_start(self) -> None:
        # Not before Home Assistant has started: until then the list may be incomplete.
        self._entry.async_on_unload(async_at_started(self._hass, self._started))

    @callback
    def _started(self, hass: HomeAssistant) -> None:
        unload = self._entry.async_on_unload
        for event in (EVENT_USER_ADDED, EVENT_USER_UPDATED, EVENT_USER_REMOVED):
            unload(hass.bus.async_listen(event, self._changed))
        for collection in _collections(hass) or ():
            unload(collection.async_add_listener(self._person_changed))
        unload(self._app.async_add_listener(self._changed))
        self._entry.async_create_background_task(hass, self._run(), f"{DOMAIN} people")
        self._wake.set()

    @callback
    def _changed(self, *_: Any) -> None:
        self._wake.set()

    async def _person_changed(self, *_: Any) -> None:
        self._wake.set()

    async def _run(self) -> None:
        wait: Callable[[], Any] = self._wake.wait
        while True:
            await wait()
            self._wake.clear()
            wait = self._wake.wait
            try:
                await self._send_if_needed()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - never the message: it could hold names
                known = isinstance(err, SacError)
                LOGGER.log(10 if known else 40, "cannot tell the app who exists: %s", type(err).__name__)
                wait = self._retry

    async def _retry(self) -> None:
        await asyncio.sleep(RETRY_S)

    async def _send_if_needed(self) -> None:
        state = (self._app.document or {}).get("people")
        if not self._app.last_update_success or not isinstance(state, dict):
            return  # not connected, or an app from before it followed Home Assistant's users
        if state.get("relink"):
            ir.async_create_issue(self._hass, DOMAIN, RELINK_ISSUE, is_fixable=False,
                                  severity=ir.IssueSeverity.WARNING, translation_key=RELINK_ISSUE)
        else:
            ir.async_delete_issue(self._hass, DOMAIN, RELINK_ISSUE)
        if not self._entry.data.get(CONF_RIGHT_TOLD):
            await self._tell_about_the_right(state.get("rights") or {})
        now = await async_people(self._hass)
        if now["people"] and now["digest"] != state.get("digest"):
            await self._client.command("people/sync", now)

    async def _tell_about_the_right(self, rights: dict[str, str]) -> None:
        """Once, after the update that brought it: who could disarm until now and no longer can."""
        panel = async_get_hub(self._hass).panel_entity_id()
        names = [u.name or "?" for u in await self._hass.auth.async_get_users()
                 if u.is_active and not u.system_generated and not u.is_admin and u.id not in rights
                 and panel is not None and u.permissions.check_entity(panel, POLICY_CONTROL)]
        if names:
            ir.async_create_issue(self._hass, DOMAIN, RIGHT_ISSUE, is_fixable=True, is_persistent=True,
                                  severity=ir.IssueSeverity.WARNING, translation_key=RIGHT_ISSUE,
                                  translation_placeholders={"names": ", ".join(sorted(names))})
        self._hass.config_entries.async_update_entry(
            self._entry, data={**self._entry.data, CONF_RIGHT_TOLD: True})
