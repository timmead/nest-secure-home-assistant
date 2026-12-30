from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from sac_controller.controller import InvalidRequest
from sac_controller.time_window import Window, in_window, parse_window
from tests.app.conftest import load_upstream

LA = "America/Los_Angeles"
MORNING = Window((1, 2, 3, 4, 5, 6, 7), 420, 660)


def at(text, zone=LA):
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone)).timestamp()


@pytest.mark.parametrize("time,expected", [
    ("06:59:59", False), ("07:00:00", True), ("10:59:59", True), ("11:00:00", False)])
def test_the_start_counts_and_the_end_does_not(time, expected):
    assert in_window(MORNING, at(f"2026-12-30T{time}"), LA) is expected


def test_overnight_looks_at_the_day_of_the_unlock():
    friday = Window((5,), 22 * 60, 6 * 60)
    assert in_window(friday, at("2027-01-01T23:00:00"), LA)       # a Friday
    assert in_window(friday, at("2027-01-01T05:00:00"), LA)
    assert not in_window(friday, at("2027-01-02T05:00:00"), LA)   # Saturday


@pytest.mark.parametrize("day", ["2027-03-13", "2027-03-14", "2027-11-07"])  # around both clock changes
def test_local_time_across_a_clock_change(day):
    assert in_window(MORNING, at(f"{day}T07:00:00"), LA)
    assert not in_window(MORNING, at(f"{day}T06:59:00"), LA)


@pytest.mark.parametrize("zone", ["Nowhere/None", "America", "../x", "", None])
def test_an_unknown_zone_is_an_error(zone):
    with pytest.raises(ValueError):
        in_window(MORNING, 0.0, zone)


@pytest.mark.parametrize("window", [MORNING, Window((1, 3), 0, 1440), Window((5,), 1320, 360)])
def test_same_as_upstreams_schedule(window):
    upstream = load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api")
    schedule = {"mode": "scheduled", "days": list(window.days),
                "start_min": window.start_min, "end_min": window.end_min}
    start = datetime(2026, 12, 28, tzinfo=timezone.utc)
    for step in range(8 * 48):
        now = start + timedelta(minutes=30 * step)
        offset = int(now.astimezone(ZoneInfo(LA)).utcoffset().total_seconds() // 60)
        assert in_window(window, now.timestamp(), LA) == upstream.is_schedule_active(
            schedule, offset, now), now


def test_parse_window():
    assert parse_window({"days": [7, 1, 3], "start_min": 1439, "end_min": 0}) == Window(
        (1, 3, 7), 1439, 0)
    assert parse_window({"days": [1], "start_min": 0, "end_min": 1440}) == Window((1,), 0, 1440)


GOOD = {"days": [1], "start_min": 420, "end_min": 660}


@pytest.mark.parametrize("value", [
    None, [], {},
    {**GOOD, "days": []}, {**GOOD, "days": [0]}, {**GOOD, "days": [8]},
    {**GOOD, "days": [2, 2]}, {**GOOD, "days": [True]}, {**GOOD, "days": [[1]]},
    {**GOOD, "days": [1.0]}, {**GOOD, "days": "1"},
    {**GOOD, "start_min": 1440}, {**GOOD, "start_min": -1}, {**GOOD, "start_min": True},
    {**GOOD, "end_min": 1441}, {**GOOD, "end_min": "660"}, {**GOOD, "end_min": 420},
    {"days": [1], "start_min": 420}, {**GOOD, "mode": "scheduled"},
])
def test_parse_window_refuses(value):
    with pytest.raises(InvalidRequest) as refused:
        parse_window(value)
    assert str(refused.value) == "Choose at least one day, and two different times"
    assert refused.value.body()["error"]["field"] == "inside"
