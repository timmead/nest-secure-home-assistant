"""Keep upstream's history from naming the wrong person.

Upstream writes "Owner" for an event by a user it does not know, such as one who has been removed.
The history is where people look up who switched the alarm off, so it must not name someone else.
Entries written before this keep their name: the user's id is not stored with them.
"""
from __future__ import annotations

from typing import Any, Callable

ARM_PROFILE = "0x235a0303"
UNKNOWN = "Unknown user"
_UPSTREAMS_GUESS = "Owner"


def wrap(format_event: Callable[..., Any], user_id: Callable[[Any], Any]) -> Callable[..., Any]:
    def corrected(ev: dict[str, Any], user_by_uid: dict[str, str]) -> dict[str, Any] | None:
        row = format_event(ev, user_by_uid)
        if row is None or row["profile_id"] != ARM_PROFILE:
            return row
        actor = ev["data"].get("3")
        uid = user_id(actor.get("2")) if isinstance(actor, dict) else None
        if uid is None or uid in user_by_uid:
            return row
        return {**row, "actor": UNKNOWN, "subtitle": row["subtitle"].replace(_UPSTREAMS_GUESS, UNKNOWN, 1)}

    corrected.__wrapped__ = format_event  # type: ignore[attr-defined]
    return corrected


def install(api: Any) -> None:
    """Wrap the loaded upstream API module once (idempotent)."""
    if not hasattr(api._format_event_record, "__wrapped__"):
        api._format_event_record = wrap(api._format_event_record, api._decode_user_id_from_blob)
