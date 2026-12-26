"""How the app's history becomes the activity of the contract."""
import pytest

from custom_components.secure_alarm_companion.activity import entries

NOW = 1_800_000_000_000
MINUTE = 60_000


def rows(*events):
    """(minutes, kind, actor, subtitle), oldest first; newest first is how the app answers."""
    return [{"id": i, "ts_ms": NOW + int(at * MINUTE), "kind": kind, "actor": actor, "subtitle": text,
             "device_name": "Hall"} for i, (at, kind, actor, text) in enumerate(events, 1)][::-1]


def short(found):
    return [(e["kind"], (e["at"] - NOW) / MINUTE, e["who"], e["how"]) for e in found]


def test_arming_and_armed_are_one_entry_at_its_start():
    found = entries(rows((0, "ARMED_AWAY", "Ann", "Ann via App"), (5, "ARMED_AWAY", "Nest Guard", "Nest Guard via Nest Guard"),
                         (30, "DISARMED", "Jo", "Disarmed by Jo via Passcode"),
                         (31, "ARMED_AWAY", "Jo", "Jo via Nest Tag")), 50)
    assert short(found) == [("armed_away", 31, "Jo", "tag"), ("disarmed", 30, "Jo", "keypad"), ("armed_away", 0, "Ann", "app")]


def test_the_second_step_can_tell_who_it_was():
    found = entries(rows((0, "ARMED_HOME", "Nest Guard", "Nest Guard via Nest Guard"), (1, "ARMED_HOME", "Ann", "Ann via App")), 50)
    assert short(found) == [("armed_home", 0, "Ann", "app")]


def test_the_same_mode_much_later_is_a_new_entry():
    found = entries(rows((0, "ARMED_HOME", "Ann", "Ann via App"), (600, "ARMED_HOME", "Ann", "Ann via App")), 50)
    assert len(found) == 2


@pytest.mark.parametrize("nobody", ["Nest Guard", "Unknown user", ""])
def test_nobody_is_named_when_nobody_is_known(nobody):
    found = entries(rows((0, "DISARMED", nobody, f"Disarmed by {nobody} via Guard keypad")), 50)
    assert short(found) == [("disarmed", 0, None, "keypad")]


def test_a_name_that_looks_like_the_sentence():
    found = entries(rows((0, "DISARMED", "Al via App", "Disarmed by Al via App via Passcode")), 50)
    assert short(found) == [("disarmed", 0, "Al via App", "keypad")]


def test_an_alarm_says_what_set_it_off_and_a_panic_alarm_is_listed_once():
    found = entries(rows((0, "PREALARM", "Nest Guard", "Door or window opened"), (1, "ALARM", "Nest Guard", "Door or window opened"),
                         (9, "ALARM", "Nest Guard", "Panic alarm triggered"),
                         (9.01, "PANIC", "Nest Guard", "Emergency alarm sounded at Nest Guard"),
                         (20, "TAMPER", "Hall", "Upstairs")), 50)
    assert [(e["kind"], e["cause"], e["device"]) for e in found] == [
        ("tampered", None, "Hall"), ("panic", None, None), ("alarm", "Door or window opened", None),
        ("entry_delay", "Door or window opened", None)]


def test_what_is_not_known_is_left_out_and_seconds_are_understood():
    found = entries([*rows((0, "MOTION", "Hall", "")), {"id": 9, "ts_ms": NOW // 1000, "kind": "DISARMED"}], 50)
    assert short(found) == [("disarmed", 0, None, None)]


def test_no_more_than_asked_for():
    assert len(entries(rows(*((i * 60, "DISARMED", "Ann", "") for i in range(5))), 2)) == 2
