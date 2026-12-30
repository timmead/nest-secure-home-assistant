"""The iOS app's own code sets up the simulated Guard. Only the Bluetooth in between is replaced."""
from __future__ import annotations

import asyncio
import json
import os

import pytest

from tests.hw.simulated_guard import DEVICE, FABRIC, NETWORK, SERVICE, SimulatedGuard

PROBE = os.environ["SAC_PROBE"]
RIGHT, WRONG = "join right password", "join wrong password"
CREATE = (FABRIC, 1)


class Phone:
    """Runs the client once, and is its Bluetooth."""

    def __init__(self, guard: SimulatedGuard) -> None:
        self.guard, self.steps, self.saved, self.log, self.calls = guard, [], [], [], []

    async def run(self, *steps: str, key: str = "ABC123", earlier: str | None = None) -> dict[str, str]:
        process = await asyncio.create_subprocess_exec(PROBE, "guard", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        tell = lambda line: process.stdin.write(line.encode() + b"\n")
        tell(json.dumps({"node": f"{self.guard.node:016x}", "key": key, "steps": steps, "earlier": earlier}))
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(40):
                while line := await process.stdout.readline():
                    said = json.loads(line)
                    if said["what"] == "radio":
                        self.calls.append(said["call"])
                        if said["call"] == "open":
                            self.guard.connect(lambda packet: loop.call_soon(tell, f"packet {packet.hex()}"), lambda: tell("closed"))
                        elif said["call"] == "close":
                            self.guard.disconnect()
                            continue
                        elif said["call"] == "write":
                            await asyncio.sleep(0.005)  # about what a confirmed write takes
                            self.guard.write(bytes.fromhex(said["packet"]))
                        else:
                            self.guard.subscribe()
                        tell("ok" if self.guard.connected else "failed")
                    elif said["what"] == "step":
                        self.steps.append((said["step"], said.get("error") or said["result"]))
                    elif said["what"] == "saved":
                        self.saved.append(said["fabric"])
                    elif said["what"] == "log":
                        self.log.append(said["line"])
                    elif said["what"] == "end":
                        break
        except TimeoutError:
            raise AssertionError(f"stuck after {self.steps}, {self.log[-5:]}; the Guard: {self.guard.dropped}") from None
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()
        return dict(self.steps)


@pytest.fixture
def guard() -> SimulatedGuard:
    return SimulatedGuard()


def changes(guard: SimulatedGuard) -> set[tuple[int, int]]:
    """What it was asked, other than to talk, to identify itself and to list its networks."""
    return {r for r in guard.requests if r[0] in (FABRIC, NETWORK, SERVICE)} - {(NETWORK, 11)}


async def test_a_new_guard_is_set_up(guard):
    guard.join_takes = 2.5 * guard.ack_limit  # it must be told meanwhile that its packets have arrived
    phone = Phone(guard)
    assert await phone.run("look", "prepare", RIGHT, "register") == {
        "open": "ok", "look": "(isSetUp: false, wifiNetworks: 0)", "prepare": "0d00000000000042", "join": "ok", "register": "ok"}
    assert guard.dropped is None and guard.joined
    assert phone.saved == ["", "0d00000000000042"]  # before it was asked for one, and after
    assert guard.registration == {"account": b"home", "configuration": b"\xd5" + bytes(900), "token": b"token", "init": b"",
                                  "service": 0x18B4300100000001}
    assert guard.networks[1]["all"] == {34: 1, 64: "Home", 65: 2, 66: 1, 67: 4, 68: bytearray(b"right password")}


async def test_newer_firmware_gets_the_newer_message(guard):
    guard.supports_v2 = True
    await Phone(guard).run("prepare", RIGHT)
    assert guard.joined and (NETWORK, 3) not in guard.requests


@pytest.mark.parametrize("size", [20, 128])
async def test_any_packet_size_of_the_guard_works(guard, size):
    guard.packet_size = size
    assert (await Phone(guard).run("look"))["look"] == "(isSetUp: false, wifiNetworks: 0)"
    assert guard.dropped is None


async def test_a_wrong_key_is_noticed(guard):
    assert await Phone(guard).run("prepare", key="ABC124") == {"open": "wrongKey"}
    assert not changes(guard)


async def test_a_guard_that_is_set_up_is_left_alone(guard):
    guard.fabric = 0x99
    steps = await Phone(guard).run("look", "prepare", RIGHT, "register")
    assert steps["look"] == "(isSetUp: true, wifiNetworks: 0)" and steps["prepare"] == "alreadySetUp"
    assert "not prepared" in steps["join"] and "not prepared" in steps["register"]
    assert not changes(guard)


async def test_another_fabric_than_the_saved_one_is_refused(guard):
    guard.fabric = 0x99
    assert (await Phone(guard).run("prepare", earlier="0000000000000098"))["prepare"] == "alreadySetUp"
    assert not changes(guard)


async def test_a_wrong_password_can_be_corrected(guard):
    phone = Phone(guard)
    await phone.run("prepare", WRONG, RIGHT)
    assert phone.steps[2:] == [("join", "wifi(GuardBLE.GuardSetupError.WiFi.notJoined)"), ("join", "ok")]
    assert [n["password"] for n in guard.networks.values()] == [b"right password"]


async def test_setup_goes_on_after_the_link_broke_while_joining(guard):
    guard.drop_at = (NETWORK, 9)
    phone = Phone(guard)
    assert (await phone.run("prepare", WRONG))["join"] == "disconnected"
    again = Phone(guard)
    assert await again.run("prepare", RIGHT, earlier=phone.saved[-1]) == {"open": "ok", "prepare": "0d00000000000042", "join": "ok"}
    assert again.saved == []
    # The one from before is gone.
    assert [n["password"] for n in guard.networks.values()] == [b"right password"]


async def test_setup_goes_on_after_the_answer_about_the_fabric_was_lost(guard):
    guard.drop_at = CREATE
    phone = Phone(guard)
    assert (await phone.run("prepare"))["prepare"] == "disconnected"
    assert guard.fabric and phone.saved == [""]
    again = Phone(guard)
    assert (await again.run("prepare", earlier=""))["prepare"] == "0d00000000000042"
    assert again.saved == ["0d00000000000042"]


async def test_connecting_is_tried_three_times(guard):
    guard.refuse_connections = 2
    phone = Phone(guard)
    assert (await phone.run())["open"] == "ok" and phone.calls.count("open") == 3
    guard.refuse_connections = 3
    phone = Phone(guard)
    assert (await phone.run())["open"] == "disconnected" and phone.calls.count("open") == 3


async def test_what_the_guard_refuses_is_reported(guard):
    guard.refuse = {(SERVICE, 1): (SERVICE, 5), (NETWORK, 7): (NETWORK, 11)}
    steps = await Phone(guard).run("prepare", RIGHT, "register")
    assert steps["join"] == "wifi(GuardBLE.GuardSetupError.WiFi.noRouter)" and not guard.networks
    assert steps["register"] == 'refused(step: "RegisterServicePairAccount", profile: 15, code: 5)'


async def test_a_guard_that_does_not_answer_is_given_up(guard):
    guard._identity = lambda: b""
    guard._handle = lambda what, *rest, **more: SimulatedGuard._handle(guard, what, *rest, silent=what == (DEVICE, 1))
    assert (await Phone(guard).run("look"))["look"] == 'timedOut(step: "Identify")'


async def test_the_log_holds_no_secrets(guard):
    phone = Phone(guard)
    await phone.run("look", "prepare", WRONG, RIGHT, "register")
    log = "\n".join(phone.log)
    assert "TestConnectivity: status 3 10" in log and "seq=" in log
    for secret in ("ABC123", "Home", "password", f"{guard.node:x}", str(guard.node), f"{guard.fabric:x}", str(guard.fabric), "token"):
        assert secret.lower() not in log.lower()
