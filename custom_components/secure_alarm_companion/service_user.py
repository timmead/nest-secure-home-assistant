"""The integration's own Guard user for actions without a code (spec §6.3).

The passcode is never logged, never put in exception text and never shown.
"""
from __future__ import annotations

import asyncio
import secrets

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .api import SacClient, SacError
from .const import CONF_CODELESS, CONF_SERVICE_USER, DOMAIN, LOGGER

NAME = "Home Assistant"
ROLE = "Service"
ISSUE = "service_user_recreated"


def new_pin() -> str:
    """8 random digits: upstream accepts 4-8 ASCII digits only."""
    return "".join(secrets.choice("0123456789") for _ in range(8))


def entry_lock(hass: HomeAssistant, entry_id: str) -> asyncio.Lock:
    """One lock per config entry that outlives reloads, so calls still running on the
    instance from before a reload are serialised against the new one."""
    return hass.data.setdefault(DOMAIN, {}).setdefault(entry_id, asyncio.Lock())


def drop_entry_lock(hass: HomeAssistant, entry_id: str) -> None:
    hass.data.get(DOMAIN, {}).pop(entry_id, None)


def is_ours(stored: dict | None, users: list[dict]) -> bool:
    """Whether the stored user is still ours. Upstream reuses the ids of deleted users, so
    the id alone could now name someone else: never use, change or delete that person."""
    return bool(stored) and any(
        u.get("id") == stored["id"] and u.get("name") == NAME and u.get("role") == ROLE
        for u in users)


class ServiceUser:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SacClient) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._lock = entry_lock(hass, entry.entry_id)
        # Set by async_remove under the lock: entry.options only changes after the options
        # step returns, so callers queued behind the removal must not create the user again.
        self._disabled = False

    @property
    def enabled(self) -> bool:
        return not self._disabled and bool(self._entry.options.get(CONF_CODELESS, True))

    def _stored(self) -> dict | None:
        return self._entry.data.get(CONF_SERVICE_USER)

    def _ours(self, users: list[dict]) -> bool:
        return is_ours(self._stored(), users)

    def _store(self, value: dict | None) -> None:
        data = {k: v for k, v in self._entry.data.items() if k != CONF_SERVICE_USER}
        if value is not None:
            data[CONF_SERVICE_USER] = value
        self._hass.config_entries.async_update_entry(self._entry, data=data)

    async def async_ensure(self) -> str | None:
        """The service PIN, creating the user if needed; None if off or no Guard owner yet."""
        if not self.enabled:
            return None
        # The lock plus the GET /users check below stop concurrent callers creating two users:
        # a caller waiting on the lock finds the user the first one stored.
        async with self._lock:
            if not self.enabled:  # turned off while this call waited
                return None
            users = await self._client.get_users()
            if not users:
                return None  # the first user created would become the Guard's owner (dict_key 1)
            stored = self._stored()
            if self._ours(users):
                return stored["pin"]
            return await self._create(recreated=stored is not None)

    async def async_replace(self, rejected: str | None = None) -> str | None:
        """The stored PIN was rejected: drop the user and create a new one.

        With ``rejected``, a caller that lost a race to another replacement gets the new PIN
        instead of replacing the fresh user again. If the old user can't be checked or
        deleted, SacError propagates and nothing is created: a second user with a working
        passcode would otherwise be left on the Guard, forgotten.
        """
        if not self.enabled:
            return None
        async with self._lock:
            if not self.enabled:
                return None
            stored = self._stored()
            if stored and rejected is not None and stored["pin"] != rejected:
                return stored["pin"]
            if stored and self._ours(await self._client.get_users()):
                await self._client.delete_user(stored["id"])
            return await self._create(recreated=True)

    async def _create(self, *, recreated: bool) -> str | None:
        if not self.enabled:  # callers hold the lock; checked again right before writing
            return None
        pin = new_pin()
        user = await self._client.create_user(NAME, pin, ROLE)
        self._store({"id": user["id"], "pin": pin})
        if recreated:
            ir.async_create_issue(self._hass, DOMAIN, ISSUE, is_fixable=False,
                                  severity=ir.IssueSeverity.WARNING, translation_key=ISSUE)
        LOGGER.info("created the Guard user %r for actions without a code", NAME)
        return pin

    async def async_rotate(self) -> None:
        async with self._lock:
            stored = self._stored()
            if not stored or not self._ours(await self._client.get_users()):
                return  # nothing of ours to change; the next action without a code recreates it
            pin = new_pin()
            await self._client.update_user(stored["id"], pin=pin)
            self._store({"id": stored["id"], "pin": pin})

    async def async_remove(self) -> None:
        async with self._lock:
            if self._stored() and self._ours(await self._client.get_users()):
                await self._client.delete_user(self._stored()["id"])
            self._store(None)
            self._disabled = True


async def async_delete_on_removal(hass: HomeAssistant, entry: ConfigEntry, client: SacClient) -> None:
    """The entry is being removed: delete our Guard user if it is still ours."""
    stored = entry.data.get(CONF_SERVICE_USER)
    if not stored:
        return
    async with entry_lock(hass, entry.entry_id):
        if is_ours(stored, await client.get_users()):
            await client.delete_user(stored["id"])
