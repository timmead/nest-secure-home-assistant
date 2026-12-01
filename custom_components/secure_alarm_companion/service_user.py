"""The integration's own Guard user for actions without a code (spec §6.3).

The passcode is never logged, never put in exception text and never shown.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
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


class EntryLock(asyncio.Lock):
    """The per-entry lock, carrying the marker that the entry has been removed.

    The marker lives on the lock, not beside it in hass.data: removal drops the lock from
    hass.data straight after releasing it, before any call queued on it wakes up, and those
    calls must still see that the entry is gone.
    """

    def __init__(self) -> None:
        super().__init__()
        self.removed = False


def entry_lock(hass: HomeAssistant, entry_id: str) -> EntryLock:
    """One lock per config entry that outlives reloads, so calls still running on the
    instance from before a reload are serialised against the new one."""
    return hass.data.setdefault(DOMAIN, {}).setdefault(entry_id, EntryLock())


def drop_entry_lock(hass: HomeAssistant, entry_id: str) -> None:
    hass.data.get(DOMAIN, {}).pop(entry_id, None)


def has_owner(users: list[dict]) -> bool:
    """Upstream treats dict_key 1 as the owner and gives a new user the smallest free
    dict_key, so without a dict_key 1 user the user we create would become the owner."""
    return any(u.get("dict_key") == 1 for u in users)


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
        self._warned_no_owner = False

    @property
    def enabled(self) -> bool:
        return (not self._disabled and not self._lock.removed and not self._gone()
                and bool(self._entry.options.get(CONF_CODELESS, True)))

    def _gone(self) -> bool:
        """The entry has been removed (HA drops it before calling async_remove_entry)."""
        return self._hass.config_entries.async_get_entry(self._entry.entry_id) is None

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
            stored = self._stored()
            if self._ours(users):
                return stored["pin"]
            return await self._create(users, recreated=stored is not None)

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
            users = await self._client.get_users()
            ours = self._ours(users)
            others = [u for u in users if not (ours and u.get("id") == stored["id"])]
            if not self._owner_present(others):
                return None  # change nothing when no replacement can be made
            if ours:
                await self._client.delete_user(stored["id"])
            return await self._create(others, recreated=True)

    def _owner_present(self, users: list[dict]) -> bool:
        if has_owner(users):
            self._warned_no_owner = False
            return True
        if users and not self._warned_no_owner:  # an empty Guard is simply not enrolled yet
            LOGGER.warning("the Guard has no owner user; arming and disarming without a code "
                           "is unavailable until it has one")
            self._warned_no_owner = True
        return False

    async def _create(self, users: list[dict], *, recreated: bool) -> str | None:
        # Callers hold the lock. Checked again right before writing: removal may have run.
        if not self.enabled or not self._owner_present(users):
            return None
        pin = new_pin()
        user = await self._client.create_user(NAME, pin, ROLE)
        if not self.enabled:
            # Removed or turned off while the user was being created: nothing would keep its
            # passcode, so delete it rather than leave a working keypad code behind.
            try:
                await self._client.delete_user(user["id"])
            except SacError:
                LOGGER.warning("could not delete the Home Assistant Guard user; remove it in the app")
            return None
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


async def async_delete_on_removal(hass: HomeAssistant, entry: ConfigEntry,
                                  make_client: Callable[[], SacClient]) -> None:
    """The entry is being removed: delete our Guard user if it is still ours.

    Always under the lock, so a call that is creating or replacing the user finishes first
    and its user is the one read here; the marker set first stops calls queued behind this.
    """
    lock = entry_lock(hass, entry.entry_id)
    async with lock:
        lock.removed = True
        stored = entry.data.get(CONF_SERVICE_USER)
        if not stored:
            return
        client = make_client()
        if is_ours(stored, await client.get_users()):
            await client.delete_user(stored["id"])
