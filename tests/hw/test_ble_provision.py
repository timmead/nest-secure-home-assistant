import asyncio
import builtins
import getpass
import importlib.util
import sys

import pytest

from tests.app.conftest import ROOT, UPSTREAM_SERVER

if not (UPSTREAM_SERVER / "enrollment/guard_ble_provision.py").is_file():
    pytest.skip("upstream not fetched", allow_module_level=True)

spec = importlib.util.spec_from_file_location("ble_provision", ROOT / "scripts/hw/ble_provision.py")
bp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bp)
g = bp.g


def test_handshake_is_acked_and_fragment_size_honoured():
    f = bp.FixedFramer()
    assert f.handle_rx_packet(bytes([0x6E, 0x6C, 0x03, 0x64, 0x00, 0x06]))[0] == "ready"
    assert f.max_frag == 100 and f.has_unacked_rx and f.rx_last_seq == 0
    first, *_ = f.encode_weave_frame(bytes(250))
    assert first[1][:3] == bytes([0x09, 0x00, 0x00])  # begin+ack, ack=0, seq=0
    assert all(len(p) <= 100 for _, p in f.encode_weave_frame(bytes(250)))


def test_larger_guard_fragment_size_keeps_upstream_cap():
    f = bp.FixedFramer()
    f.handle_rx_packet(bytes([0x6E, 0x6C, 0x03, 0x80, 0x00, 0x03]))  # Guard's real reply: 128
    assert f.max_frag == 120


def test_standalone_ack_from_guard_needs_an_ack():
    f = bp.FixedFramer()
    f.handle_rx_packet(bytes([0x6E, 0x6C, 0x03, 0x80, 0x00, 0x03]))
    f.has_unacked_rx = False
    assert f.handle_rx_packet(bytes([0x08, 0x01, 0x01]))[0] == "ack"
    assert f.has_unacked_rx and f.rx_last_seq == 1


def test_describe_never_shows_payload():
    text = bp._describe(bytes([0x05, 0x07, 0x02, 0x00]) + b"SECRET")
    assert "SECRET" not in text and "534543524554" not in text
    assert text == "flags=0x05 seq=7 len=10"


def test_identify_any_body():
    assert bp.IDENTIFY_ANY == bytes.fromhex("ffffffffffffffff00000000ffffffff")


def test_add_network_falls_back(monkeypatch):
    calls = []

    async def fake(transport, session, req):
        calls.append(req.message_type)
        if req.message_type == 14:
            raise g.StatusReportError(0, 0x11)
        return {"body": b"\x01\x00\x00\x00"}

    monkeypatch.setattr(bp, "_execute_request", fake)
    asyncio.run(bp._execute_request_fixed(None, None, g.Request("AddNetworkV2", 3, 14, b"x")))
    assert calls == [14, 3]


def test_other_status_errors_propagate(monkeypatch):
    async def fake(transport, session, req):
        raise g.StatusReportError(0, 0x14)

    monkeypatch.setattr(bp, "_execute_request", fake)
    with pytest.raises(g.StatusReportError):
        asyncio.run(bp._execute_request_fixed(None, None, g.Request("AddNetworkV2", 3, 14, b"x")))


def test_wifi_prompted_before_connecting(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["ble_provision.py", "--address", "A", "--node-id", "1"])
    monkeypatch.setattr(builtins, "input", lambda prompt: "Home")
    monkeypatch.setattr(getpass, "getpass",
                        lambda prompt="": "wifi-pass" if "Wi-Fi" in prompt else "ENTRY1")
    monkeypatch.setattr(g, "getpass", getpass)
    bp._prompt_wifi_up_front()
    assert sys.argv[-2:] == ["--ssid", "Home"]
    assert g.getpass.getpass("Home Wi-Fi password: ") == "wifi-pass"
    assert g.getpass.getpass("Enter Nest Guard 6-character Entry Key: ") == "ENTRY1"


def test_status_run_skips_wifi_prompts(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["ble_provision.py", "--status"])
    monkeypatch.setattr(builtins, "input", lambda prompt: pytest.fail("prompted"))
    bp._prompt_wifi_up_front()
