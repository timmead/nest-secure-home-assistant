"""Run upstream's guard_ble_provision.py with a fixed Bluetooth connection order.

Upstream subscribes to the Guard's reply characteristic (C2) before writing
the WoBLE handshake to C1. Nest's Weave BLE stack expects the central to write
the capabilities request first and subscribe only after the write is
confirmed; on macOS the Guard drops the link otherwise ("BleakError:
disconnected" inside start_notify). This wrapper swaps the order, retries the
connection a few times, and otherwise runs upstream's tool unchanged, with the
same options (--scan, --address, --node-id, --scan-seconds, ...).

    python3 -m venv ~/sac-ble && ~/sac-ble/bin/pip install bleak
    ~/sac-ble/bin/python scripts/hw/ble_provision.py [upstream options]

Set SAC_BLE_ORDER=upstream to try upstream's original order through the same
retry loop.
"""
from __future__ import annotations

import asyncio
import getpass
import os
import struct
import sys
from pathlib import Path

ENROLLMENT = Path(__file__).resolve().parents[2] / ".upstream/server/enrollment"
sys.path.insert(0, str(ENROLLMENT))

import guard_ble_provision as g  # noqa: E402

ATTEMPTS = 3
WRITE_FIRST = os.environ.get("SAC_BLE_ORDER", "write-first") != "upstream"
# BTP rules (set SAC_BLE_BTP=upstream to disable). Upstream's framer now does
# the first and takes the Guard's fragment size as is; ours keeps the cap:
#  - the Guard's capabilities response is its packet seq 0 and must be acked
#    by the central's first packet;
#  - the response carries the negotiated fragment size, which caps every write,
#    never above the framer's default of 120.
BTP_FIX = os.environ.get("SAC_BLE_BTP", "fixed") != "upstream"
TRACE = os.environ.get("SAC_BLE_TRACE", "1") != "0"


def _describe(pkt: bytes) -> str:
    """Header fields of a BTP packet only; payload bytes are never printed."""
    if len(pkt) >= 2 and pkt[0] == 0x6E and pkt[1] == 0x6C:
        return f"handshake {pkt.hex()}"
    flags = pkt[0]
    idx = 1
    parts = [f"flags=0x{flags:02x}"]
    if flags & 0x08 and idx < len(pkt):
        parts.append(f"ack={pkt[idx]}")
        idx += 1
    if idx < len(pkt):
        parts.append(f"seq={pkt[idx]}")
    parts.append(f"len={len(pkt)}")
    return " ".join(parts)


class FixedFramer(g.WoBleFramer):
    def handle_rx_packet(self, val: bytes):
        cap = self.max_frag
        result = super().handle_rx_packet(val)
        if result[0] == "ready" and BTP_FIX:
            frag = struct.unpack_from("<H", val, 3)[0]
            if frag >= 20:
                self.max_frag = min(cap, frag)
            self.rx_last_seq = 0
            self.has_unacked_rx = True
            if TRACE:
                print(f"  BTP: fragment size {frag}, window {self.remote_win}; writes capped at {self.max_frag}")
        return result


async def _open_once(self: g.BleakWoBleTransport) -> None:
    from bleak import BleakClient

    self.client = BleakClient(
        self.address,
        timeout=20.0,
        disconnected_callback=lambda _c: print("  (Guard closed the Bluetooth link)"),
    )
    await self.client.__aenter__()
    write = self.client.write_gatt_char
    notify = type(self)._on_c2_notify.__get__(self)  # unwrapped, so retries don't nest

    async def traced_write(char, data, response=None):
        if TRACE:
            print(f"  tx {_describe(bytes(data))}")
        return await write(char, data, response=response)

    def wrapped_notify(sender, data):
        if TRACE:
            print(f"  rx {_describe(bytes(data))}")
        notify(sender, data)
        # Every BTP packet with a sequence number, a standalone ack included,
        # must itself be acked. Upstream only piggybacks acks on outgoing data,
        # so while the Guard computes a reply its last packet sits unacked and
        # the Guard closes the link. Send a standalone ack shortly instead.
        if BTP_FIX and self.framer.has_unacked_rx:
            asyncio.create_task(self._delayed_ack(self.framer.rx_last_seq))

    self.client.write_gatt_char = traced_write
    self._on_c2_notify = wrapped_notify
    if WRITE_FIRST:
        await self.client.write_gatt_char(g.WOBLE_C1_UUID, g.WOBLE_HANDSHAKE_REQ, response=True)
        await self.client.start_notify(g.WOBLE_C2_UUID, self._on_c2_notify)
    else:
        await self.client.start_notify(g.WOBLE_C2_UUID, self._on_c2_notify)
        await self.client.write_gatt_char(g.WOBLE_C1_UUID, g.WOBLE_HANDSHAKE_REQ, response=True)
    await asyncio.wait_for(self._ready_ev.wait(), timeout=15.0)


async def _aenter(self: g.BleakWoBleTransport) -> g.BleakWoBleTransport:
    for attempt in range(1, ATTEMPTS + 1):
        self.framer = FixedFramer()
        self._ready_ev.clear()
        try:
            await _open_once(self)
            return self
        except Exception as exc:  # bleak raises several types; report and retry
            print(f"  Connection attempt {attempt}/{ATTEMPTS} failed: {type(exc).__name__}: {exc}")
            if self.client is not None:
                try:
                    await self.client.disconnect()
                except Exception:
                    pass
            if attempt == ATTEMPTS:
                raise g.ProvisionError("Could not open the WoBLE link to the Guard") from exc
            await asyncio.sleep(3)
    raise AssertionError("unreachable")


g.BleakWoBleTransport.__aenter__ = _aenter

# Upstream sends IdentifyRequest with an empty body; the Guard acks the
# packets but never answers. Weave's IdentifyRequest is 16 bytes:
# TargetFabricId u64 (Any = all ones, matches devices with no fabric too),
# TargetModes u32 (Any = 0), TargetVendorId u16 and TargetProductId u16
# (Any = 0xFFFF), all little-endian.
IDENTIFY_ANY = struct.pack("<QIHH", 0xFFFF_FFFF_FFFF_FFFF, 0, 0xFFFF, 0xFFFF)
_execute_request = g.execute_request


# This Guard's firmware answers AddNetworkV2 (msg 14) with Common profile
# status 0x0011 (UnsupportedMessage). The original AddNetwork (msg 3) takes the
# same NetworkInfo TLV and answers with AddNetworkComplete (msg 4).
UNSUPPORTED_MESSAGE = (0x00000000, 0x0011)
g._EXPECTED_RESPONSES.setdefault("AddNetwork", (0x00000003, (4,)))


async def _execute_request_fixed(transport, session, req):
    if BTP_FIX and req.name == "Identify" and not req.payload:
        req = g.Request(req.name, req.profile, req.message_type, IDENTIFY_ANY)
    try:
        return await _execute_request(transport, session, req)
    except g.StatusReportError as exc:
        if not (BTP_FIX and req.name == "AddNetworkV2" and (exc.profile, exc.code) == UNSUPPORTED_MESSAGE):
            raise
        print("  AddNetworkV2 not supported by this Guard; retrying with AddNetwork")
        return await _execute_request(transport, session, g.Request("AddNetwork", req.profile, 3, req.payload))


g.execute_request = _execute_request_fixed

_NO_WIFI_FLAGS = ("--status", "--scan", "--skip-wifi", "--register-service", "-h", "--help")


def _prompt_wifi_up_front() -> None:
    """Ask for the Wi-Fi SSID and password before the BLE session opens.

    Upstream prompts mid-session, and the Guard times out the open session
    (audible error) while the user is still typing. The password stays in
    memory only and is handed to upstream's own getpass call.
    """
    argv = sys.argv[1:]
    if any(a in _NO_WIFI_FLAGS for a in argv):
        return
    if not any(a == "--ssid" or a.startswith("--ssid=") for a in argv):
        ssid = input("Home Wi-Fi SSID (2.4 GHz or 5 GHz WPA2): ").strip()
        sys.argv += ["--ssid", ssid]
    wifi_pass = getpass.getpass("Home Wi-Fi password: ")
    real_getpass = g.getpass.getpass

    class _Prefilled:
        @staticmethod
        def getpass(prompt: str = "") -> str:
            return wifi_pass if prompt.startswith("Home Wi-Fi password") else real_getpass(prompt)

    g.getpass = _Prefilled

if __name__ == "__main__":
    print(f"Connection order: {'handshake, then subscribe' if WRITE_FIRST else 'upstream (subscribe first)'}; "
          f"BTP: {'acks handshake, honours fragment size' if BTP_FIX else 'upstream'}")
    _prompt_wifi_up_front()
    raise SystemExit(g.main())
