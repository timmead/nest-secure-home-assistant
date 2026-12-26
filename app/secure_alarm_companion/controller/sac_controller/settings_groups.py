"""Which saved settings feed which push to the Guard, and their fingerprints.

One entry per push: the core traits together, and each other trait on its own. The
inputs are those the gateway reads when it writes the trait (wyse_owner_service_v2.cpp,
BuildServiceSettingsNotification). A key that belongs nowhere would never reach the
Guard, so tests/app/test_settings_groups.py checks every key the gateway reads and every
key upstream saves against these lists.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any

CORE = "passcodes"
CORE_STEPS: tuple[tuple[str, str], ...] = (  # the first time only, in this order
    ("setup_complete", "00001401"),
    ("app_keys", "00001401,0000001d"),
)
CORE_TRAITS = "00001401,0000001d,00000e01,00000d02"

USER_KEYS = ("dict_key", "user_id", "pin", "enabled")
TAG_KEYS = ("dict_key", "token_id", "user_id", "public_key_hex", "enabled")


@dataclass(frozen=True)
class Group:
    name: str
    traits: str
    top: tuple[str, ...] = ()
    detect: tuple[str, ...] = ()  # keys of each Detect; node_id is always included
    detects: bool = False         # the list of Detects itself is an input
    credentials: bool = False     # sent while armed, and without the settling delay
    encoding: int = 1             # raise when a patch changes how the trait is written


def _optional(name: str, trait: str, **kw: Any) -> Group:
    return Group(name, f"{CORE_TRAITS},{trait}", **kw)


GROUPS: tuple[Group, ...] = (
    Group(CORE, CORE_TRAITS, credentials=True, top=(
        "app_configuration_complete", "device_ready", "fabric_secret_hex", "epoch_key_hex",
        "master_key_physical_hex", "master_key_structure_hex", "master_key_control_hex")),
    _optional("nest_tags", "00000e0f", credentials=True),
    _optional("time_zone", "00001103", top=("timezone_name", "utc_offset_minutes")),
    _optional("arm_settings", "235a0304", top=("exit_allowance_sec", "arming_requires_auth")),
    _optional("alarm_settings", "235a0302", top=("prealarm_home_sec", "prealarm_away_sec")),
    _optional("motion", "235a020b", top=("motion_detection_enabled",)),
    _optional("intrusion", "235a0212", detects=True, top=(
        "motion_detection_enabled", "home_motion_enabled", "away_motion_enabled", "microphone_enabled",
        "home_glass_break_enabled", "away_glass_break_enabled"),
        detect=("major_fixture_type", "motion_enabled", "home_enabled", "away_enabled")),
    _optional("detects", "00001301", detects=True),
    _optional("security_030c", "235a030c", top=("bypass_feature_enabled",)),
    _optional("location", "235a2103", detects=True, top=("where_id", "guard_room"), detect=(
        "major_fixture_type", "minor_fixture_type", "where_id", "where_label", "fixture_label")),
    _optional("chimes", "235a0250", detects=True, detect=("chime_sound",)),
)
BY_NAME = {g.name: g for g in GROUPS}

# Read by the gateway, but only for a Detect's own settings (step D of the design).
DETECT_ONLY_TOP = frozenset({"pet_rejection_enabled"})
DETECT_ONLY = frozenset({"quiet_open_enabled", "pathlight_brightness"})
# Not settings of the Guard: bookkeeping, labels for people, and values derived from others.
# `pin` and `user_id` repeat the first user, and the gateway uses them only without users.
IGNORED_TOP = frozenset({"version", "updated_at_utc", "guard_label", "pin", "user_id"})
IGNORED_DETECT = frozenset({"placement", "pathlight_mode", "chime_mode"})
IGNORED_USER = frozenset({"id", "name", "role", "user_enabled", "schedule", "schedule_active",
                          "schedule_label"})
IGNORED_TAG = frozenset({"serial", "label", "tag_on", "added_utc"})


def _rows(value: Any) -> list[dict]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _pick(row: dict, keys: tuple[str, ...]) -> list:
    return [row.get(k) for k in keys]


def _inputs(group: Group, settings: dict) -> list:
    """Everything the trait is made from. Lists are sorted: their order does not reach the Guard."""
    parts: list = [_pick(settings, group.top)]
    if group.name == CORE:
        parts.append(sorted(json.dumps(_pick(u, USER_KEYS)) for u in _rows(settings.get("users"))))
    if group.name == "nest_tags":
        parts.append(sorted(json.dumps(_pick(t, TAG_KEYS)) for t in _rows(settings.get("nfc_tokens"))))
    if group.detects:
        parts.append(sorted(json.dumps(_pick(d, ("node_id", *group.detect)))
                            for d in _rows(settings.get("detects"))))
    return parts


def _mac(key: bytes, label: str, value: Any) -> str:
    # Keyed: a PIN has at most 8 digits, so a plain hash of it could be reversed by trying them all.
    return hmac.new(key, f"{label}\0{json.dumps(value)}".encode(), hashlib.sha256).hexdigest()


def fingerprints(settings: dict, key: bytes) -> dict[str, str]:
    return {g.name: _mac(key, f"{g.name}/{g.encoding}", _inputs(g, settings)) for g in GROUPS}


def user_marks(settings: dict, key: bytes) -> list[dict]:
    """One entry per user on the Guard's list: id, name, enabled and a fingerprint."""
    return [{"id": str(u.get("id") or u.get("user_id") or ""), "name": str(u.get("name") or ""),
             "enabled": bool(u.get("enabled", True)), "fp": _mac(key, "user/1", _pick(u, USER_KEYS))}
            for u in _rows(settings.get("users"))]
