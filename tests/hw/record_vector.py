"""Writes contract/ble/vector.json: one exchange between upstream's Python tool and the simulated Guard,
with fixed "random" numbers. The iOS app must produce the same bytes. Run it from the repository's root:

    python -m tests.hw.record_vector

With `-` it only prints. Every ID, key and password in it is made up.
"""
from __future__ import annotations

import asyncio
import json
import random
import sys

from tests.hw import simulated_guard as sim

import guard_ble_provision as g  # simulated_guard has added its folder

FILE = sim.ROOT / "contract/ble/vector.json"
SERVICE = {"service": 0x18B4300100000001, "account": b"home", "configuration": b"\xd5configuration", "token": b"token"}


class Pipe:
    """Whole messages between the two, without Bluetooth's packets."""

    def __init__(self, guard: sim.SimulatedGuard) -> None:
        self.guard, self.said, self.answers = guard, [], asyncio.Queue()
        guard.connect(lambda _: None, lambda: None)
        guard._pump = self.take

    def take(self) -> None:
        while self.guard.out:
            message = self.guard.out.pop(0)[0][2:]
            self.said.append({"from": "guard", "message": message.hex()})
            self.answers.put_nowait(message)

    async def send_frame(self, raw: bytes) -> None:
        self.said.append({"from": "phone", "message": raw.hex()})
        self.guard._message(raw)

    async def wait_rx(self, timeout: float = 15.0) -> bytes:
        return await asyncio.wait_for(self.answers.get(), timeout)


async def record() -> dict:
    numbers, drawn = random.Random(1), []

    def randbelow(bound: int) -> int:
        drawn.append(numbers.randrange(bound))
        return drawn[-1]

    secrets = sim.pc.secrets, g.secrets
    sim.pc.secrets = g.secrets = type("Fixed", (), {"randbelow": staticmethod(randbelow)})
    try:
        guard = sim.SimulatedGuard()
        pipe = Pipe(guard)
        session = await g.establish_pase(pipe, guard.node, guard.key)
        ask = lambda name, profile, kind, body=b"": g.execute_request(pipe, session, g.Request(name, profile, kind, body))
        await ask("Echo", 1, 1, b"hello")
        await ask("Identify", 0x0E, 1, g.IDENTIFY_REQUEST_PAYLOAD)
        await ask("CreateFabric", 5, 1)
        await ask("Identify", 0x0E, 1, g.IDENTIFY_REQUEST_PAYLOAD)
        network = g.build_wifi_network_info("Home", "right password")
        try:
            await ask("AddNetworkV2", 3, 14, network)
        except g.StatusReportError:
            g._EXPECTED_RESPONSES.setdefault("AddNetwork", (3, (4,)))
        await ask("AddNetwork", 3, 3, network)
        one = b"\x01\0\0\0"
        await ask("EnableNetwork", 3, 7, one)
        await ask("TestConnectivity", 3, 9, one)
        await ask("RegisterServicePairAccount", 0x0F, 1, g.build_register_service_pair_account(
            SERVICE["service"], SERVICE["account"], SERVICE["configuration"], SERVICE["token"]))
    finally:
        sim.pc.secrets, g.secrets = secrets
    # Drawn in this order: x1, x2 - 1, two commitments; five by the Guard; the last commitment.
    return {"node": f"{guard.node:016x}", "entry_key": guard.key, "fabric": f"{guard.fabric:016x}",
            "random": [f"{n:040x}" for n in drawn[:4] + drawn[-1:]], "exchange": pipe.said}


def text() -> str:
    return json.dumps(asyncio.run(record()), indent=1) + "\n"


if __name__ == "__main__":
    if sys.argv[1:] == ["-"]:
        print(text(), end="")
    else:
        FILE.write_text(text())
