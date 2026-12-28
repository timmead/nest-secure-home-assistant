# Licensed under the Apache License 2.0.
# The hex payloads below are copied from the test suite of Nest Secure
# Resurrection (server/tests/test_wyse_guard_api.py, Apache-2.0); see NOTICE.
"""Seed data for the simulator."""
from __future__ import annotations

from datetime import datetime, timezone

ARM_EVENT_PROFILE = 0x235A0303

GUARD_NODE_ID = "18b4300000000001"
DETECT_NODE_ID = "18b4300000000002"
OWNER_PIN = "5566"

# Arm mode and arm state as they appear in GUARD_NOTIFY_HEX.
_ARM_DISARMED = "200101200301"
# Value markers inside GUARD_NOTIFY_HEX / DETECT_NOTIFY_HEX (each must occur exactly once).
_ALARM_FIELD = "350a20010120041e1818"          # SecurityAlarming: field 1 = 1 (NOT_ALARMING)
_AC_ACTIVE = "350a2005012006011818"            # mains: 5 condition nominal, 6 status active
_AC_INACTIVE = "350a2005012006031818"          # unplugged: condition still nominal, status inactive
_BATTERY_STANDBY = "20050120060229071818"      # battery: condition nominal, status standby, present
_BATTERY_ACTIVE = "20050120060129071818"       # the Guard runs from it
_DETECT_OPEN = "27020400000000000000350a2001021818"    # OpenClose: field 1 = 2 (OPEN)
_DETECT_TAMPER_CLEAR = "27020300000000000000350a2001011818"  # Tamper: field 1 = 1 (CLEAR)
OLD_UTC = "2020-01-01T00:00:00Z"               # a motion time far outside the 60 s window

GUARD_NOTIFY_HEX = (
    "1525010110360a"
    # 0x0017 DeviceIdentity
    "15370135012402172701010000000030b4181818270267eb5fcae238c160350a"
    "25015a232c02044e65737424030c2c041b4e6573742047756172642028317374204765"
    "6e65726174696f6e292405132c0610303041413030414130303030303030312c0705312e34"
    "2d372c0807323031372d3131270a77665544332211001818"
    # 0x0019 ACPowerSource
    "15370135012402192701010000000030b418181827024385a75be6990be2350a2005012006011818"
    # 0x001c BatteryPowerSource (4178 mV)
    "153701350124021c2701010000000030b418181827027bcb892abe2a108f350a"
    "2502521020050120060229071818"
    # 0x235a0303 SecurityArm (1=mode, 3=state, 5=exit allowance 60 s)
    "1537013501260203035a232701010000000030b418181827021000000000000000350a"
    "20010120030120053c1818"
    # 0x235a0301 SecurityAlarming (1=1 not alarming, 4=30 s pre-alarm)
    "1537013501260201035a232701010000000030b418181827021100000000000000350a"
    "20010120041e1818"
    "1818"
)

DETECT_NOTIFY_HEX = (
    "1525010110360a"
    # 0x0017 DeviceIdentity
    "1537013501240217181827020100000000000000350a"
    "25015a232403082405102c0610303041413030414130303030303030322c0705312e332d321818"
    # 0x001c Battery
    "153701350124021c181827020200000000000000350a20050129071818"
    # 0x0e07 Tamper (clear)
    "15370135012502070e181827020300000000000000350a2001011818"
    # 0x235a020a OpenClose (open)
    "153701350126020a025a23181827020400000000000000350a2001021818"
    # 0x235a0214 Button (up, 3 presses)
    "1537013501260214025a23181827020500000000000000350a2001022003031818"
    "18"
    "361715240201240301260f01025a23241101353224010118181818"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_counter(counter: int | None) -> None:
    """The arming counter is a signed 8-bit TLV int; the simulator uses 0..127."""
    if counter is not None and (type(counter) is not int or not 0 <= counter <= 127):
        raise ValueError(f"counter must be 0..127, got {counter!r}")


def guard_snapshot(mode: int = 1, state: int = 1, recent_deltas: list | None = None, *,
                   alarm: int = 1, online: bool = True, ac_present: bool = True,
                   counter: int | None = None) -> dict:
    """Guard WDM state file content with the given arm, alarm, power and online state.

    counter is the arming counter (field 2 of 0x235a0303); None leaves it out.
    """
    check_counter(counter)
    now = utc_now()
    for marker in (_ARM_DISARMED, _ALARM_FIELD, _AC_ACTIVE, _BATTERY_STANDBY):
        assert GUARD_NOTIFY_HEX.count(marker) == 1, marker
    counter_hex = "" if counter is None else f"2002{counter:02x}"
    notify = (GUARD_NOTIFY_HEX
              .replace(_ARM_DISARMED, f"2001{mode:02x}{counter_hex}2003{state:02x}")
              .replace(_ALARM_FIELD, f"350a2001{alarm:02x}20041e1818")
              .replace(_AC_ACTIVE, _AC_ACTIVE if ac_present else _AC_INACTIVE)
              .replace(_BATTERY_STANDBY, _BATTERY_STANDBY if ac_present else _BATTERY_ACTIVE))
    return {
        "guard_node_id": GUARD_NODE_ID,
        "service_endpoint_id": "18b4300200000003",
        "subscription_id": "0000000000001001",
        "key_id": "0x2e2f",
        "timeout_sec": 120,
        # upstream: online = controller_recognized and fresh and counter_sub_confirmed. An
        # unconfirmed counter subscription makes /status answer 503, so "offline" is modelled
        # as a stale subscription (no notify for > 300 s) with the counter still confirmed.
        "subscribed_at_utc": now if online else OLD_UTC,
        "last_notify_utc": now if online else OLD_UTC,
        "counter_sub_confirmed": True,
        "initial_notifys": [{"seq": 1, "ts_utc": now, "hex": notify}],
        "recent_deltas": list(recent_deltas or []),
        "settings_push": {
            "pushed_at_utc": now,
            "ack_profile": "0x00000000",
            "ack_code": "0x0000",
            "data_version": 4,
            "pincodes_configured": True,
            "config_done": True,
            "timezone_name": "UTC",
        },
    }


def detects_snapshot(*, open: bool = True, motion: bool = True, tamper: bool = False,
                     settings: dict | None = None, new: dict[str, dict] | None = None) -> dict:
    """`settings`: the first Detect's answers to its settings. `new`: those of Detects paired later."""
    now = utc_now()
    for marker in (_DETECT_OPEN, _DETECT_TAMPER_CLEAR):
        assert DETECT_NOTIFY_HEX.count(marker) == 1, marker
    notify = (DETECT_NOTIFY_HEX
              .replace(_DETECT_OPEN, _DETECT_OPEN[:-6] + ("02" if open else "01") + "1818")
              .replace(_DETECT_TAMPER_CLEAR,
                       _DETECT_TAMPER_CLEAR[:-6] + ("02" if tamper else "01") + "1818"))

    def detect(node: str, answers: dict, hex_: str) -> dict:
        return {"node_id": node,
                "subscription_id": "0000000000001005",
                "timeout_sec": 1200,
                "subscribed_at_utc": now,
                "last_notify_utc": now,
                "counter_sub_confirmed": True,
                "settings_ack_code": "0x0000",
                **answers,
                "initial_notifys": [{"seq": 1, "ts_utc": now if motion else OLD_UTC, "hex": hex_}],
                "recent_deltas": []}

    closed = DETECT_NOTIFY_HEX.replace(_DETECT_OPEN, _DETECT_OPEN[:-6] + "011818")
    return {"detects": {DETECT_NODE_ID: detect(DETECT_NODE_ID, settings or {}, notify),
                        **{node: detect(node, answers, closed) for node, answers in (new or {}).items()}}}


def settings() -> dict:
    """Initial guard-settings.json: one owner with OWNER_PIN. All keys are fake."""
    return {
        "pin": OWNER_PIN,
        "user_id": GUARD_NODE_ID,
        "fabric_secret_hex": "aa" * 36,
        "epoch_key_hex": "bb" * 32,
        "master_key_physical_hex": "cc" * 32,
        "master_key_structure_hex": "dd" * 32,
        "master_key_control_hex": "ee" * 32,
        "timezone_name": "UTC",
        "utc_offset_minutes": 0,
        # Upstream's pairing writes each Detect here. Without the list, the first settings save
        # (any user change) writes "detects": [] and the Detect drops out of /status.
        "detects": [{"node_id": DETECT_NODE_ID}],
        "version": 1,
    }


# Weave TLV encoding for one WDM event, the inverse of upstream's
# guard_alarm.decode_tlv_bytes for the subset used here: anonymous structs,
# one-byte context tags, unsigned ints and byte strings.
def _uint(tag: int, value: int, width: int) -> bytes:
    elem = {1: 0x04, 2: 0x05, 4: 0x06, 8: 0x07}[width]
    return bytes([0x20 | elem, tag]) + value.to_bytes(width, "little")


def _bytes(tag: int, value: bytes) -> bytes:
    return bytes([0x30, tag, len(value)]) + value


def _struct(tag: int | None, *children: bytes) -> bytes:
    head = b"\x15" if tag is None else bytes([0x35, tag])
    return head + b"".join(children) + b"\x18"


def _array(tag: int, *items: bytes) -> bytes:
    return bytes([0x36, tag]) + b"".join(items) + b"\x18"


def security_event_notify(
    mode: int, state: int, ts_ms: int, actor: tuple[int, bytes] | None = None
) -> str:
    """WDM NotificationRequest hex carrying one 0x235a0303 arm-transition event.

    PROVENANCE: these event bytes are SYNTHETIC. They mirror what upstream's
    decoder (parse_wdm_notification / _format_event_record in wyse_guard_api.py)
    reads; they are not a capture from a real Guard. Reconcile them with a real
    Guard's events in plan 4 / spike S1.

    Layout: tag 23 holds the event list; each event has profile (15), event_type
    (17), timestamp_ms (12) and data (50). Data tag 1 is the arm mode, tag 5 the
    arm state, and tag 3 the actor: (method code, 10-byte blob), the blob being a
    2-byte header plus the little-endian user id. The actor is whatever the arm
    command carried (upstream sends method 4, which it labels "Nest Tag").
    """
    actor_tlv = b""
    if actor is not None:
        method, blob = actor
        actor_tlv = _struct(3, _uint(1, method, 1), _bytes(2, blob))
    event = _struct(
        None,
        _uint(15, ARM_EVENT_PROFILE, 4),
        _uint(17, 1, 1),
        _uint(12, ts_ms, 8),
        _struct(50, _uint(1, mode, 1), _uint(5, state, 1), actor_tlv),
    )
    return _struct(None, _array(23, event)).hex()


# Two made-up Tags: what each answers over NFC for this challenge, as the parameters of tags/add.
TAG_CHALLENGE = "000102030405060708090a0b0c0d0e0f"
TAGS = (
    {"id": "18b43000000000b1", "serial": "SIMTAG0000000001", "challenge": TAG_CHALLENGE,
     "public_key": "045be8182e01d887afdf70199d00f310252cd152fb6533a2b5a22635846a74456d"
                   "60750bb23bf429f0305c4ebf436cadc3c4fcbed26afaad3bc8d64a54e4f0690f",
     "signature": "3045022020150d643e3802bd8a03f4076b2ff050b22736deddeee41bbc62a3c5eb327030"
                  "022100fba3e746681df1ddd05206ae63d5f316c91b7d3d4f9ea3f9b9411f2424d4a8b7"},
    {"id": "18b43000000000b2", "serial": "SIMTAG0000000002", "challenge": TAG_CHALLENGE,
     "public_key": "04149c40f307a02bda1d04b3e5731e5f6a7ec316073bc80f014be5896498a99859"
                   "e732aa9eb8ab4e8a13c7c98e8042339a7133f4505aad6717ecb8f9e90e0ae9aa",
     "signature": "3045022100c4f9a1b824e7b2fe9b9bd41fa53c87c7a83e2641c7c57340d0e8ca45f84588"
                  "76022054b2c6b9fcf13e9fc18aed02f194ed572649e6371cf373ee5679279eb6e88ebf"},
)
