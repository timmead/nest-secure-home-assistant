import asyncio
import builtins
import getpass
import importlib.util
import subprocess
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


# The simulated Guard, checked with the tool that has set up a real one.

class MemoryClient:
    """bleak's client, as far as the tool uses it."""
    guard = None

    def __init__(self, address, timeout, disconnected_callback):
        self.disconnected = disconnected_callback

    async def __aenter__(self):
        self.guard.connect(lambda packet: asyncio.get_running_loop().call_soon(self.notify, None, bytearray(packet)),
                           lambda: self.disconnected(self))

    async def __aexit__(self, *_):
        self.guard.disconnect()

    disconnect = __aexit__

    async def write_gatt_char(self, char, data, response=None):
        assert response and char == g.WOBLE_C1_UUID
        await asyncio.sleep(0.005)
        self.guard.write(bytes(data))

    async def start_notify(self, char, notify):
        assert char == g.WOBLE_C2_UUID
        self.notify = notify
        self.guard.subscribe()


@pytest.fixture
def guard(monkeypatch):
    from tests.hw.simulated_guard import SimulatedGuard

    guard = SimulatedGuard()
    monkeypatch.setattr(MemoryClient, "guard", guard)
    monkeypatch.setitem(sys.modules, "bleak", type(sys)("bleak"))
    sys.modules["bleak"].BleakClient = MemoryClient
    return guard


def run_tool(monkeypatch, key="ABC123", password="right password"):
    monkeypatch.setattr(g, "getpass", type("P", (), {"getpass": staticmethod(
        lambda prompt="": password if "Wi-Fi" in prompt else key)}))
    return asyncio.run(g.run_flow(g.parse_args(["--address", "A", "--node-id", "18b430000000000b", "--ssid", "Home"])))


def test_the_tool_sets_up_the_simulated_guard(guard, monkeypatch):
    guard.join_takes = 2 * guard.ack_limit  # the tool must go on acknowledging meanwhile
    assert run_tool(monkeypatch) == 0
    assert guard.joined and guard.fabric == guard.new_fabric and guard.dropped is None
    assert (3, 14) in guard.requests and (3, 3) in guard.requests


def test_the_simulated_guard_notices_a_wrong_key(guard, monkeypatch):
    with pytest.raises(g.ProvisionError):
        run_tool(monkeypatch, key="ABC124")
    assert not guard.fabric


def test_the_simulated_guard_drops_what_the_real_one_dropped(guard, monkeypatch):
    # Without the acknowledgements of the wrapper.
    monkeypatch.setattr(bp, "BTP_FIX", False)
    monkeypatch.setattr(bp, "ATTEMPTS", 1)

    async def never(self, seq):
        pass

    monkeypatch.setattr(g.BleakWoBleTransport, "_delayed_ack", never)
    guard.supports_v2 = True
    guard.join_takes = 2 * guard.ack_limit
    wait_for = asyncio.wait_for
    monkeypatch.setattr(g.asyncio, "wait_for", lambda call, timeout: wait_for(call, min(timeout, 3)))
    with pytest.raises(g.ProvisionError):
        run_tool(monkeypatch)
    assert guard.dropped == "packets not acknowledged"


def test_the_vector_for_the_ios_app_is_current():
    # In a process of its own, because this one has changed upstream's tool.
    now = subprocess.run([sys.executable, "-m", "tests.hw.record_vector", "-"], cwd=ROOT, capture_output=True, text=True, check=True)
    assert (ROOT / "contract/ble/vector.json").read_text() == now.stdout
