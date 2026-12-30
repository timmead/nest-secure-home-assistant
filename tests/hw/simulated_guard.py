"""A Guard's side of the Bluetooth setup, in memory, for testing whoever sets it up.

It is as strict as the real one was seen to be, and where that is not known, as OpenWeave's own
BLEEndPoint.cpp and WoBle.cpp: it drops the link on a wrong packet number, on a number acknowledged
twice, on a full window, and when its packets stay unacknowledged. `dropped` then says why.

The cryptography is upstream's Python (enrollment/pase_crypto.py), whose other half has set up a real
Guard. test_ble_provision.py runs that tool against this Guard, to show that the two agree.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".upstream/server/enrollment"))

import pase_crypto as pc  # noqa: E402
from weave_tlv import TLVReader  # noqa: E402

PHONE, KEY_ID, CONFIG = 0x99, 0x2001, 0x235A0001
COMMON, ECHO, NETWORK, SECURITY, FABRIC, DEVICE, SERVICE = 0, 1, 3, 4, 5, 0x0E, 0x0F
SUCCESS, UNSUPPORTED = (COMMON, 0), (COMMON, 0x11)
IDENTIFY_ANY = bytes.fromhex("ffffffffffffffff00000000ffffffff")
WINDOW = 3


class Dropped(Exception):
    pass


class SimulatedGuard:
    """Set the attributes before it is used; they survive a new connection, as on a real Guard."""

    def __init__(self, node: int = 0x18B430000000000B, key: str = "ABC123") -> None:
        self.node, self.key = node, key
        self.fabric, self.new_fabric = 0, 0x0D00000000000042
        self.networks: dict[int, dict] = {}
        self.wifi = ("Home", b"right password")
        self.joined = False
        self.registration: dict | None = None
        self.supports_v2 = False
        self.packet_size = 128
        #: The real ones are 2.5 and 15 seconds.
        self.ack_after, self.ack_limit = 0.4, 1.0
        self.join_takes = 0.05
        #: Drop the link instead of answering this (profile, type), once.
        self.drop_at: tuple[int, int] | None = None
        #: Answer this (profile, type) with a status.
        self.refuse: dict[tuple[int, int], tuple[int, int]] = {}
        #: Refuse this many connections first.
        self.refuse_connections = 0
        self.requests: list[tuple[int, int]] = []
        self.dropped: str | None = None
        self.connected = False

    # Bluetooth -----------------------------------------------------------------------------------

    def connect(self, emit, closed) -> None:
        """`emit` gets each packet for the phone, `closed` is called when the Guard ends the link."""
        self.emit, self.closed = emit, closed
        self.connected, self.dropped = True, None
        self.handshake = self.subscribed = False
        self.rx_next, self.rx_unacked, self.rx_buffer, self.rx_length = 0, 0, None, 0
        self.tx_next, self.tx_oldest, self.out = 0, 0, []
        self.timers: dict[str, asyncio.TimerHandle] = {}
        self.keys: tuple[bytes, bytes] | None = None
        self.pase: dict = {}
        self.message_number = 7000
        if self.refuse_connections:
            self.refuse_connections -= 1
            self.drop("refused")

    def drop(self, why: str) -> None:
        if self.connected:
            self.connected, self.dropped = False, why
            for timer in self.timers.values():
                timer.cancel()
            self.closed()

    def disconnect(self) -> None:
        """The phone ends the link."""
        self.connected = False
        for timer in self.timers.values():
            timer.cancel()

    def _later(self, name: str, seconds: float, call) -> None:
        self._stop(name)
        self.timers[name] = asyncio.get_running_loop().call_later(seconds, call)

    def _stop(self, name: str) -> None:
        if timer := self.timers.pop(name, None):
            timer.cancel()

    def subscribe(self) -> None:
        if not self.handshake:
            return self.drop("subscribed before the handshake")
        self.subscribed = True
        self._emit(bytes([0x6E, 0x6C, 3]) + struct.pack("<H", 128) + bytes([WINDOW]))

    def write(self, packet: bytes) -> None:
        if not self.connected:
            return
        try:
            if not self.handshake:
                if packet[:2] != b"nl" or len(packet) != 9:
                    raise Dropped("no handshake")
                self.handshake = True
            elif not self.subscribed:
                raise Dropped("data before the subscription")
            else:
                self._receive(packet)
        except Dropped as why:
            self.drop(str(why))

    @property
    def _outstanding(self) -> int:
        return (self.tx_next - self.tx_oldest) & 0xFF

    def _emit(self, packet: bytes) -> None:
        self.tx_next = (self.tx_next + 1) & 0xFF
        if "limit" not in self.timers:
            self._later("limit", self.ack_limit, lambda: self.drop("packets not acknowledged"))
        self.emit(packet)

    def _receive(self, packet: bytes) -> None:
        if len(packet) > 128:
            raise Dropped("packet too long")
        flags, at = packet[0], 1
        acked = None
        if flags & 0x08:
            acked, at = packet[at], at + 1
            if not self._outstanding or ((acked - self.tx_oldest) & 0xFF) >= self._outstanding:
                raise Dropped(f"acknowledged {acked}, which was not open")
            self.tx_oldest = (acked + 1) & 0xFF
            self._stop("limit")
            if self._outstanding:
                self._later("limit", self.ack_limit, lambda: self.drop("packets not acknowledged"))
        if packet[at] != self.rx_next:
            raise Dropped(f"packet {packet[at]} instead of {self.rx_next}")
        self.rx_next, at = (self.rx_next + 1) & 0xFF, at + 1
        self.rx_unacked += 1
        if self.rx_unacked > WINDOW:
            raise Dropped("window exceeded")
        message = None
        if flags & 0x07:
            if flags & 0x01:
                if self.rx_buffer is not None:
                    raise Dropped("a message within a message")
                self.rx_buffer, self.rx_length = b"", struct.unpack_from("<H", packet, at)[0]
                at += 2
            elif self.rx_buffer is None:
                raise Dropped("no start")
            self.rx_buffer += packet[at:]
            if flags & 0x04:
                if len(self.rx_buffer) != self.rx_length:
                    raise Dropped("wrong length")
                message, self.rx_buffer = self.rx_buffer, None
        self._pump()
        if self.rx_unacked >= WINDOW - 1:
            self._acknowledge()
        elif self.rx_unacked and "ack" not in self.timers:
            self._later("ack", self.ack_after, self._acknowledge)
        if message is not None:
            if struct.unpack_from("<H", message)[0] != len(message) - 2:
                raise Dropped("wrong message length")
            asyncio.get_running_loop().call_soon(self._message, message[2:])

    def _head(self, flags: int) -> bytes:
        head = bytes([flags | (0x08 if self.rx_unacked else 0)])
        if self.rx_unacked:
            head += bytes([(self.rx_next - 1) & 0xFF])
            self.rx_unacked = 0
            self._stop("ack")
        return head + bytes([self.tx_next])

    def _acknowledge(self) -> None:
        self._stop("ack")
        if self.connected and self.rx_unacked and self._outstanding < WINDOW:
            self._emit(self._head(0))

    def _pump(self) -> None:
        while self.connected and self.out:
            free = WINDOW - self._outstanding
            if free == 0 or (free == 1 and not self.rx_unacked):
                return
            message, offset = self.out[0]
            packet = self._head(0x01 if offset == 0 else 0x02)
            if offset == 0:
                packet += struct.pack("<H", len(message))
            end = min(len(message), offset + self.packet_size - len(packet))
            if end == len(message):
                packet = bytes([packet[0] | 0x04]) + packet[1:]
                self.out.pop(0)
            else:
                self.out[0] = (message, end)
            self._emit(packet + message[offset:end])

    # Messages ------------------------------------------------------------------------------------

    def _send(self, profile: int, kind: int, exchange: int, body: bytes) -> None:
        if not self.connected:
            return
        self.message_number += 1
        ends = struct.pack("<QQ", self.node, PHONE)
        inner = struct.pack("<BBHI", 0x10, kind, exchange, profile) + body
        head = struct.pack("<HI", 0x1310 if self.keys else 0x1300, self.message_number) + ends
        if self.keys:
            head += struct.pack("<H", KEY_ID)
            mac = hmac.new(self.keys[1], ends + inner, hashlib.sha1).digest()
            inner = pc.weave_aes128_ctr(self.keys[0], self.node, self.message_number, inner + mac)
        raw = head + inner
        self.out.append((struct.pack("<H", len(raw)) + raw, 0))
        self._pump()

    def _status(self, exchange: int, status: tuple[int, int]) -> None:
        self._send(COMMON, 1, exchange, struct.pack("<IH", *status))

    def _message(self, raw: bytes) -> None:
        if not self.connected:
            return
        flags, number, source, target = struct.unpack_from("<HIQQ", raw)
        assert (source, target) == (PHONE, self.node)
        inner = raw[22:]
        if flags & 0x10:
            assert self.keys and struct.unpack_from("<H", inner)[0] == KEY_ID
            plain = pc.weave_aes128_ctr(self.keys[0], PHONE, number, inner[2:])
            inner, mac = plain[:-20], plain[-20:]
            assert mac == hmac.new(self.keys[1], struct.pack("<QQ", source, target) + inner, hashlib.sha1).digest()
        _, kind, exchange, profile = struct.unpack_from("<BBHI", inner)
        body, what = inner[8:], (profile, kind)
        self.requests.append(what)
        if self.drop_at == what:
            self.drop_at = None
            self._handle(what, exchange, body, silent=True)
            return self.drop("asked to")
        if profile == SECURITY:
            return self._authenticate(kind, exchange, body)
        assert flags & 0x10, "a request that is not encrypted"
        if what in self.refuse:
            return self._status(exchange, self.refuse[what])
        self._handle(what, exchange, body)

    def _handle(self, what: tuple[int, int], exchange: int, body: bytes, silent: bool = False) -> None:
        send = (lambda *a: None) if silent else self._send
        status = (lambda *a: None) if silent else self._status
        if what == (ECHO, 1):
            send(ECHO, 2, exchange, body)
        elif what == (DEVICE, 1):
            if body == IDENTIFY_ANY:  # the real one does not answer anything shorter
                send(DEVICE, 2, exchange, self._identity())
        elif what == (FABRIC, 1):
            if self.fabric:
                return status(exchange, (FABRIC, 1))
            self.fabric = self.new_fabric
            status(exchange, SUCCESS)
        elif what == (NETWORK, 11):
            send(NETWORK, 12, exchange, self._networks())
        elif what in ((NETWORK, 14), (NETWORK, 3)):
            if what[1] == 14 and not self.supports_v2:
                return status(exchange, UNSUPPORTED)
            info = next(iter(TLVReader(body).get().values()))
            tags = {tag[1]: value for tag, value in info.items()}
            number = max(self.networks, default=0) + 1
            self.networks[number] = {"type": tags[34], "name": tags[64], "password": bytes(tags[68]), "all": tags}
            send(NETWORK, 4, exchange, struct.pack("<I", number))
        elif what == (NETWORK, 6):
            found = self.networks.pop(struct.unpack("<I", body)[0], None)
            status(exchange, SUCCESS if found else (NETWORK, 1))
        elif what == (NETWORK, 7):
            status(exchange, SUCCESS if struct.unpack("<I", body)[0] in self.networks else (NETWORK, 1))
        elif what == (NETWORK, 9):
            network = self.networks[struct.unpack("<I", body)[0]]
            self.joined = (network["name"], network["password"]) == self.wifi
            answer = SUCCESS if self.joined else (NETWORK, 10)
            asyncio.get_running_loop().call_later(self.join_takes, status, exchange, answer)
        elif what == (SERVICE, 1):
            *sizes, service = struct.unpack_from("<HHHHQ", body)
            fields, at = [], 16
            for size in sizes:
                fields.append(body[at:at + size])
                at += size
            assert at == len(body)
            self.registration = dict(zip(("account", "configuration", "token", "init"), fields), service=service)
            status(exchange, SUCCESS)
        else:
            status(exchange, UNSUPPORTED)

    def _identity(self) -> bytes:
        # Vendor, product, device, fabric (left out if there is none), a text and a flag.
        fields = b"\x25\x00\x5a\x23" + b"\x25\x01\x0c\x00" + b"\x27\x02" + struct.pack("<Q", self.node)
        if self.fabric:
            fields += b"\x27\x0b" + struct.pack("<Q", self.fabric)
        return bytes.fromhex("d500000e000100") + fields + b"\x2c\x05\x031.0" + b"\x29\x06" + b"\x18"

    def _networks(self) -> bytes:
        def tag(control: int, number: int) -> bytes:
            return bytes([control]) + struct.pack("<HHH", 0, 3, number)
        items = b"".join(b"\x15" + tag(0xC6, 33) + struct.pack("<I", number) + tag(0xC4, 34) + bytes([n["type"]]) + b"\x18"
                         for number, n in self.networks.items())
        return bytes([len(self.networks)]) + b"\x16" + items + b"\x18"

    # The Entry Key -------------------------------------------------------------------------------

    def _authenticate(self, kind: int, exchange: int, body: bytes) -> None:
        def numbers(data: bytes, *sizes: int) -> list[int]:
            found = []
            for size in sizes:
                found.append(pc.bn_from_le(data[:size]))
                data = data[size:]
            return found

        def packed(*proofs) -> bytes:
            return b"".join(pc.bn_to_le_fixed(value, 20 if at == 2 else 128) for proof in proofs for at, value in enumerate(proof))

        us = f"R,{self.node:016X},{PHONE:016X},{KEY_ID:04X},1,1,T,{CONFIG:08X},00"
        them = f"I,{PHONE:016X},{self.node:016X},{KEY_ID:04X},1,1,T,{CONFIG:08X},00"
        secret = int.from_bytes(self.key.encode(), "big")
        p, q, g = pc.P, pc.Q, pc.G
        sizes = 32 | 32 << 8 | 5 << 16
        if kind == 1:
            assert struct.unpack_from("<III", body) == (KEY_ID | 1 << 16 | 1 << 20 | 1 << 31, sizes, CONFIG)
            gx1, gx2, gr1, b1, gr2, b2 = numbers(body[12:], 128, 128, 128, 20, 128, 20)
            assert pc.jpake_verify_zkp(gx1, gr1, b1, g, them) and pc.jpake_verify_zkp(gx2, gr2, b2, g, them)
            x3, x4 = pc.secrets.randbelow(q), 1 + pc.secrets.randbelow(q - 1)
            third, fourth = pc.jpake_gen_zkp(x3, g, us), pc.jpake_gen_zkp(x4, g, us)
            proof = pc.jpake_gen_zkp(x4 * secret % q, third[0] * gx1 * gx2 % p, us)
            self.pase = {"gx1": gx1, "gx2": gx2, "gx3": third[0], "gx4": fourth[0], "x4": x4, "gr": proof[1]}
            self._send(SECURITY, 2, exchange, struct.pack("<I", sizes) + packed((third[0],), (fourth[0],), )
                       + b"".join(pc.bn_to_le_fixed(v, n) for v, n in ((third[1], 128), (third[2], 20), (fourth[1], 128), (fourth[2], 20))))
            self._send(SECURITY, 3, exchange, struct.pack("<I", sizes) + packed(proof))
        elif kind == 4:
            s = self.pase
            assert struct.unpack_from("<I", body)[0] == sizes | 5 << 24
            power, commitment, answer = numbers(body[4:], 128, 128, 20)
            assert pc.jpake_verify_zkp(power, commitment, answer, s["gx1"] * s["gx3"] * s["gx4"] % p, them)
            shared = pow(power * pow(pow(s["gx2"], s["x4"], p), q - secret, p) % p, s["x4"], p)
            salt = pc.bignum_sha1(commitment) + pc.bignum_sha1(s["gr"])
            material = pc.hkdf_sha1(salt, pc.weave_bn_hash_bytes(shared), 56)
            ours = hashlib.sha1(material[36:]).digest()
            if body[-20:] != hashlib.sha1(ours).digest():
                return self._status(exchange, (SECURITY, 6))
            self._send(SECURITY, 5, exchange, ours)
            self.keys = material[:16], material[16:36]
