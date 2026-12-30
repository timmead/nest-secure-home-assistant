import json
import logging
from dataclasses import replace

import pytest

from sac_controller import arm_history
from sac_controller.arm_decision import ArmState
from sac_controller.arm_history import ArmHistory


def seen(counter, heard_at=None, mode=3):
    return ArmState(True, mode, counter, heard_at=heard_at)


def two_entries(path):
    h = ArmHistory(path)
    h.observe(seen(7, 99, mode=1), now=100)
    h.observe(seen(8, 199), now=200)
    return h


def answers(h):
    return ([h.baseline(t) for t in (50, 100, 150, 200, 999)],
            [h.heard_at(c) for c in (7, 8, 9)])


def test_baseline_is_the_newest_entry_before_the_unlock(tmp_path):
    h = two_entries(tmp_path / "h.json")
    assert h.baseline(150) == 7 and h.baseline(200) == 8 and h.baseline(50) is None


def test_history_survives_restart(tmp_path):
    path = tmp_path / "sac" / "h.json"
    h = two_entries(path)
    assert answers(ArmHistory(path)) == answers(h) == ([None, 7, 7, 8, 8], [99, 199, None])
    assert path.stat().st_mode & 0o777 == 0o600


def test_not_ready_is_ignored(tmp_path):
    path = tmp_path / "h.json"
    h = two_entries(path)
    before = answers(h), path.read_bytes()
    for state in (ArmState(False), ArmState(False, 3, 9, heard_at=300),
                  ArmState(True, 3, None, heard_at=300)):
        h.observe(state, now=300)
    assert (answers(h), path.read_bytes()) == before


def test_unchanged_counter_is_not_rewritten(tmp_path):
    path = tmp_path / "h.json"
    h = ArmHistory(path)
    h.observe(seen(7, 99), now=100)
    mtime = path.stat().st_mtime_ns
    h.observe(seen(7, 150), now=160)
    assert path.stat().st_mtime_ns == mtime
    assert h.heard_at(7) == 150
    assert h.baseline(100) == 7  # still stamped with the first observation
    assert ArmHistory(path).heard_at(7) == 99
    h.observe(seen(8, 199), now=200)  # the next write carries the newer heard_at
    assert ArmHistory(path).heard_at(7) == 150


@pytest.mark.parametrize("later", [None, 90])
def test_heard_at_never_moves_back(tmp_path, later):
    h = ArmHistory(tmp_path / "h.json")
    h.observe(seen(7, 99), now=100)
    h.observe(seen(7, later), now=101)
    assert h.heard_at(7) == 99


def test_first_heard_at_may_arrive_late(tmp_path):
    h = ArmHistory(tmp_path / "h.json")
    h.observe(seen(7), now=100)
    assert h.heard_at(7) is None
    h.observe(seen(7, 101), now=101)
    assert h.heard_at(7) == 101


def test_returning_counter_is_a_new_entry(tmp_path):
    h = two_entries(tmp_path / "h.json")
    h.observe(seen(7), now=300)
    assert [h.baseline(t) for t in (100, 200, 300)] == [7, 8, 7]
    assert h.heard_at(7) is None  # the newest entry with that counter


def test_keeps_the_newest_20_entries(tmp_path):
    path = tmp_path / "h.json"
    h = ArmHistory(path)
    for i in range(21):
        h.observe(seen(i, i), now=i)
    for history in (h, ArmHistory(path)):
        assert history.baseline(0) is None and history.heard_at(0) is None
        assert history.baseline(1) == 1
        assert history.baseline(20) == 20
    assert len(json.loads(path.read_text())) == 20


def test_long_file_is_trimmed_on_load(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(json.dumps([{"at": i, "counter": i, "heard_at": None} for i in range(25)]))
    h = ArmHistory(path)
    assert h.baseline(4) is None and h.baseline(5) == 5


def test_failed_save_keeps_the_entry(tmp_path, monkeypatch, caplog):
    def fail(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(arm_history, "_write_atomic", fail)
    h = ArmHistory(tmp_path / "h.json")
    h.observe(seen(7, 99), now=100)
    h.observe(seen(8, 199), now=200)  # the lock was released
    assert h.baseline(150) == 7 and h.baseline(200) == 8
    assert [r.levelno for r in caplog.records] == [logging.WARNING] * 2


def test_missing_file_is_silent(tmp_path, caplog):
    assert ArmHistory(tmp_path / "h.json").baseline(100) is None
    assert not caplog.records


GOOD = {"at": 1, "counter": 7, "heard_at": None}


@pytest.mark.parametrize("content", [
    b"", b"{not json", pytest.param(b"[" * 1_000_000, id="deep-nesting"), b"\xff\xfe", b"{}", b"null", b"[1]", b'[{"at": 1}]',
    *[json.dumps([GOOD, {**GOOD, key: value}]).encode() for key, value in (
        ("counter", "7"), ("counter", True), ("counter", 7.0), ("counter", None),
        ("at", "1"), ("at", None), ("at", True), ("heard_at", "1"), ("heard_at", False))],
])
def test_corrupt_file_is_empty(tmp_path, caplog, content):
    path = tmp_path / "h.json"
    path.write_bytes(content)
    h = ArmHistory(path)
    assert h.baseline(100) is None and h.heard_at(7) is None
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


def test_unreadable_file_is_empty(tmp_path, caplog):
    path = tmp_path / "h.json"
    path.mkdir()  # reading a directory raises OSError
    assert ArmHistory(path).baseline(100) is None
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


HOME = ArmState(True, 2, 7, heard_at=990.0, alarm=False)


def test_guard_at(tmp_path):
    history = ArmHistory(tmp_path / "h.json")
    history.observe(HOME, 1000.0)
    history.observe(HOME, 1001.0)
    history.observe(replace(HOME, alarm=True), 1002.0)
    assert history.guard_at(999.0) is None
    assert history.guard_at(1001.9) == (2, False)
    assert history.guard_at(1002.0) == (2, True)
    assert history.guard_at(1007.0) == (2, True)    # 5 s after the last reading
    assert history.guard_at(1007.1) is None


@pytest.mark.parametrize("state", [
    replace(HOME, ready=False), replace(HOME, alarm=None),
    replace(HOME, heard_at=None), replace(HOME, heard_at=819.9)])  # over 180 s before
def test_a_reading_that_says_too_little_is_a_gap(tmp_path, state):
    history = ArmHistory(tmp_path / "h.json")
    history.observe(HOME, 1000.0)
    history.observe(state, 1001.0)
    assert history.guard_at(1000.0) == (2, False)
    assert history.guard_at(1001.0) is None
    history.observe(HOME, 1002.0)
    assert history.guard_at(1002.0) == (2, False)
    assert history.guard_at(1001.5) is None


@pytest.mark.parametrize("heard_at, known", [
    (820.0, True), (1001.0, True), (1001.1, False)])
def test_how_old_or_early_a_heard_from_time_may_be(tmp_path, heard_at, known):
    history = ArmHistory(tmp_path / "h.json")
    history.observe(replace(HOME, heard_at=heard_at), 1000.0)
    assert history.guard_at(1000.0) == ((2, False) if known else None)


def test_readings_are_not_saved(tmp_path):
    path = tmp_path / "h.json"
    ArmHistory(path).observe(HOME, 1000.0)
    again = ArmHistory(path)
    assert again.guard_at(1000.0) is None
    assert again.baseline(1000.0) == 7


@pytest.mark.parametrize("heard_at, known", [(895.0, (2, False)), (990.0, None)])
def test_a_clock_set_back_forgets_the_readings(tmp_path, heard_at, known):
    history = ArmHistory(tmp_path / "h.json")
    history.observe(HOME, 1000.0)
    # With the old heard-from time, now far ahead, the new reading does not count itself.
    history.observe(replace(HOME, heard_at=heard_at), 900.0)
    assert history.guard_at(1000.0) is None
    assert history.guard_at(900.0) == known


def test_a_clock_set_back_to_after_the_last_clear_reading_forgets_too(tmp_path):
    history = ArmHistory(tmp_path / "h.json")
    history.observe(HOME, 1000.0)
    history.observe(replace(HOME, alarm=None), 1100.0)
    history.observe(HOME, 1050.0)
    assert history.guard_at(1000.0) is None
    assert history.guard_at(1050.0) == (2, False)


def test_a_gap_is_remembered(tmp_path):
    history = ArmHistory(tmp_path / "h.json")
    history.observe(HOME, 1000.0)
    history.observe(HOME, 1020.0)
    assert history.guard_at(1003.0) == (2, False)
    assert history.guard_at(1010.0) is None
    assert history.guard_at(1020.0) == (2, False)


def test_keeps_the_newest_100_spans(tmp_path):
    history = ArmHistory(tmp_path / "h.json")
    for i in range(101):
        history.observe(replace(HOME, alarm=bool(i % 2)), 1000.0 + i)
    assert history.guard_at(1000.0) is None
    assert history.guard_at(1001.0) == (2, True)
    assert history.guard_at(1100.0) == (2, False)
