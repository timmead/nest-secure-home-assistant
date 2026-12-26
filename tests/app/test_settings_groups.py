import copy
import re

import pytest

from sac_controller import settings_groups as sg
from tests.app.conftest import UPSTREAM_SERVER, load_upstream

KEY = b"k" * 32
USER = {"id": "1", "dict_key": 1, "user_id": "18b4300000000001", "name": "Ann", "pin": "424242",
        "role": "Owner", "enabled": True}
DETECT = {"node_id": "18b4300000000aaa", "major_fixture_type": 1, "minor_fixture_type": 2, "where_id": 0,
          "where_label": "Entryway", "fixture_label": "Door", "motion_enabled": True, "home_enabled": True,
          "away_enabled": True, "chime_sound": 1, "quiet_open_enabled": True, "pathlight_brightness": 2}
TAG = {"dict_key": 1, "token_id": "18b4300000000bbb", "user_id": "18b4300000000001",
       "public_key_hex": "04" + "11" * 64, "enabled": True}
SETTINGS = {"users": [USER], "detects": [DETECT], "nfc_tokens": [TAG]}


def changed(before, after):
    a, b = sg.fingerprints(before, KEY), sg.fingerprints(after, KEY)
    return {name for name in a if a[name] != b[name]}


@pytest.mark.parametrize("key,groups", [
    ("timezone_name", {"time_zone"}), ("utc_offset_minutes", {"time_zone"}),
    ("exit_allowance_sec", {"arm_settings"}), ("arming_requires_auth", {"arm_settings"}),
    ("prealarm_home_sec", {"alarm_settings"}), ("prealarm_away_sec", {"alarm_settings"}),
    ("motion_detection_enabled", {"motion", "intrusion"}), ("microphone_enabled", {"intrusion"}),
    ("home_motion_enabled", {"intrusion"}), ("away_glass_break_enabled", {"intrusion"}),
    ("bypass_feature_enabled", {"security_030c"}), ("where_id", {"location"}), ("guard_room", {"location"}),
    ("fabric_secret_hex", {"passcodes"}), ("epoch_key_hex", {"passcodes"}),
    ("version", set()), ("updated_at_utc", set()), ("guard_label", set()), ("pet_rejection_enabled", set()),
])
def test_top_level_keys(key, groups):
    assert changed(SETTINGS, {**SETTINGS, key: "new"}) == groups


@pytest.mark.parametrize("key,groups", [
    ("major_fixture_type", {"intrusion", "location"}), ("motion_enabled", {"intrusion"}),
    ("home_enabled", {"intrusion"}), ("fixture_label", {"location"}), ("where_id", {"location"}),
    ("chime_sound", {"chimes"}), ("node_id", {"intrusion", "detects", "location", "chimes"}),
    ("quiet_open_enabled", set()), ("placement", set()),
])
def test_detect_keys(key, groups):
    assert changed(SETTINGS, {**SETTINGS, "detects": [{**DETECT, key: "new"}]}) == groups


def test_users_tags_and_order():
    for key in sg.USER_KEYS:
        assert changed(SETTINGS, {**SETTINGS, "users": [{**USER, key: "new"}]}) == {"passcodes"}
    for key in sg.TAG_KEYS:
        assert changed(SETTINGS, {**SETTINGS, "nfc_tokens": [{**TAG, key: "new"}]}) == {"nest_tags"}
    assert changed(SETTINGS, {**SETTINGS, "users": [{**USER, "name": "x", "schedule_label": "y"}]}) == set()
    two = {**SETTINGS, "detects": [DETECT, {**DETECT, "node_id": "18b4300000000ccc"}]}
    assert changed(two, {**two, "detects": two["detects"][::-1]}) == set()


def test_fingerprints_depend_on_the_key_and_the_encoding(monkeypatch):
    assert not set(sg.fingerprints(SETTINGS, KEY).values()) & set(sg.fingerprints(SETTINGS, b"x" * 32).values())
    before = sg.fingerprints(SETTINGS, KEY)
    bumped = tuple(sg.Group(**{**g.__dict__, "encoding": 2}) if g.name == "motion" else g for g in sg.GROUPS)
    monkeypatch.setattr(sg, "GROUPS", bumped)
    after = sg.fingerprints(SETTINGS, KEY)
    assert {n for n in before if before[n] != after[n]} == {"motion"}


@pytest.mark.parametrize("damaged", [{}, {"users": None, "detects": 5, "nfc_tokens": ["x"]}])
def test_damaged_settings_do_not_raise(damaged):
    assert set(sg.fingerprints(damaged, KEY)) == set(sg.BY_NAME) and sg.user_marks(damaged, KEY) == []


# -- the lists cover everything --

TOP = {k for g in sg.GROUPS for k in g.top}
IN_DETECT = {"node_id"} | {k for g in sg.GROUPS for k in g.detect}
LISTS = {"users", "detects", "nfc_tokens"}


def gateway_keys(function):
    source = UPSTREAM_SERVER / "owner-service/wyse_owner_service_v2.cpp"
    if not source.is_file():
        pytest.skip("upstream not fetched; run scripts/fetch-upstream.sh")
    text = source.read_text(encoding="utf-8")
    start = re.search(rf"^static \w+ {function}\(.*\)\n{{", text, re.M).start()
    body = text[start:text.index("\n}\n", start)]
    keys = set(re.findall(r'ExtractJson\w+\(\w+, "(\w+)"', body))
    assert keys, function
    return keys


def test_every_key_the_gateway_reads_is_placed():
    assert gateway_keys("LoadGuardSettings") == TOP | sg.DETECT_ONLY_TOP | {"version", "pin", "user_id"}
    assert gateway_keys("ParseDetectsArray") == IN_DETECT | sg.DETECT_ONLY
    assert gateway_keys("ParseGuardUsersArray") == set(sg.USER_KEYS)
    assert gateway_keys("ParseNfcTokensArray") == set(sg.TAG_KEYS)


def test_every_key_upstream_saves_is_placed(tmp_path):
    api = load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api")
    path = tmp_path / "s.json"
    saved = api.save_settings_with_users(path, [copy.deepcopy(USER)], detects=[{"node_id": DETECT["node_id"]}])
    assert set(saved) - LISTS <= TOP | sg.DETECT_ONLY_TOP | sg.IGNORED_TOP
    assert set(saved["detects"][0]) <= IN_DETECT | sg.DETECT_ONLY | sg.IGNORED_DETECT
    assert set(saved["users"][0]) <= set(sg.USER_KEYS) | sg.IGNORED_USER
