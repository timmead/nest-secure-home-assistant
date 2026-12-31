"""The days and times at which an unlock from inside may disarm, as a PIN's schedule means them."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .controller import InvalidRequest


@dataclass(frozen=True)
class Window:
    days: tuple[int, ...]  # 1 is Monday
    start_min: int  # minutes after midnight; counts
    end_min: int  # does not count; before start_min means past midnight


def parse_window(value: Any) -> Window:
    """The window in a request or a saved file. Refuses what upstream would quietly change."""
    if isinstance(value, dict) and value.keys() == {"days", "start_min", "end_min"}:
        days, start, end = value["days"], value["start_min"], value["end_min"]
        # type, not isinstance: True is not a day or a time.
        if (type(days) is list and days
                and all(type(day) is int and 1 <= day <= 7 for day in days)
                and len(set(days)) == len(days)
                and type(start) is int and 0 <= start < 1440
                and type(end) is int and 0 <= end <= 1440
                and start != end):
            return Window(tuple(sorted(days)), start, end)
    raise InvalidRequest("Choose at least one day, and two different times", field="inside")


def in_window(window: Window, at: float, zone: str) -> bool:
    """Whether the local time at `at` is in the window. A window past midnight looks at
    the day of `at`, not the day on which it began."""
    try:
        local_zone = ZoneInfo(zone)
    except (KeyError, OSError, TypeError, ValueError):  # KeyError: no such zone
        raise ValueError(f"unknown time zone: {zone!r}") from None
    local = datetime.fromtimestamp(at, local_zone)
    if local.isoweekday() not in window.days:
        return False
    minute = local.hour * 60 + local.minute
    if window.start_min < window.end_min:
        return window.start_min <= minute < window.end_min
    return minute >= window.start_min or minute < window.end_min
