"""Sign in, follow and command the alarm, as the app does it.

The only thing replaced is the person at the sign-in page: `log_in` sends what that page sends.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from urllib.parse import parse_qs, urlsplit

import pytest
from pytest_homeassistant_custom_component.common import ensure_auth_manager_loaded

from homeassistant import auth
from homeassistant.helpers import area_registry as ar, device_registry as dr
from homeassistant.setup import async_setup_component

from contract.simulator.fixtures import TAGS
from tests.integration.conftest import make_entry

PROBE = os.environ["SAC_PROBE"]
PIN = "8642"
PROVIDER = {"type": "insecure_example",
            "users": [{"username": "tester", "password": "secret", "name": "Tester"}]}


class Probe:
    def __init__(self, process) -> None:
        self.process, self.state, self.seen = process, {}, []

    async def next(self) -> dict:
        try:
            line = await asyncio.wait_for(self.process.stdout.readline(), 45)
        except TimeoutError:
            raise AssertionError(f"nothing more after {self.seen}") from None
        assert line, f"the client ended; it said {self.seen}"
        said = json.loads(line)
        self.seen.append(said)
        if said["what"] == "state":
            self.state = said
        return said

    async def until(self, **wanted) -> dict:
        """Wait for a state with these values; None means absent."""
        while not (self.state and all(self.state.get(k) == v for k, v in wanted.items())):
            await self.next()
        return self.state

    async def saying(self, what: str) -> dict:
        while (said := await self.next())["what"] != what:
            pass
        return said

    async def write(self, line: str) -> None:
        self.process.stdin.write(line.encode() + b"\n")
        await self.process.stdin.drain()


@pytest.fixture
async def accounts(hass, socket_enabled):
    """Home Assistant with sign-in by password."""
    hass.auth = await auth.auth_manager_from_config(hass, [PROVIDER], [])
    ensure_auth_manager_loaded(hass.auth)
    assert await async_setup_component(hass, "auth", {})
    assert await async_setup_component(hass, "websocket_api", {})
    assert await async_setup_component(hass, "person", {})


@pytest.fixture
async def entry(hass, accounts, app_sim):  # noqa: F811
    entry = make_entry(app_sim)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    yield entry
    if entry.state.recoverable:
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
async def web(hass, accounts, aiohttp_client):
    """The web server. Name it after `entry`: once it runs, the integration cannot add its page."""
    return await aiohttp_client(hass.http.app)


async def user(hass, *, admin: bool):
    provider = hass.auth.auth_providers[0]
    credential = await provider.async_get_or_create_credentials({"username": "tester"})
    # The first user is the owner, who is always an administrator.
    await hass.auth.async_create_user("Owner", group_ids=["system-admin"])
    user = await hass.auth.async_create_user("Tester", group_ids=["system-admin" if admin else "system-users"])
    await hass.auth.async_link_user(user, credential)
    return user


async def log_in(web, page: str) -> str:
    """What Home Assistant's page does, and the redirect the phone then follows."""
    query = {k: v[0] for k, v in parse_qs(urlsplit(page).query).items()}
    start = await web.post("/auth/login_flow", json={
        "client_id": query["client_id"], "handler": ["insecure_example", None],
        "redirect_uri": query["redirect_uri"], "code_challenge": query["code_challenge"],
        "code_challenge_method": query["code_challenge_method"]})
    flow = await start.json()
    done = await (await web.post(f"/auth/login_flow/{flow['flow_id']}", json={
        "client_id": query["client_id"], "username": "tester", "password": "secret"})).json()
    assert done["type"] == "create_entry", done
    back = await web.get(urlsplit(query["redirect_uri"]).path, allow_redirects=False,
                         params={"code": done["result"], "state": query["state"]})
    return back.headers["Location"]


@asynccontextmanager
async def probe(web):
    process = await asyncio.create_subprocess_exec(
        PROBE, str(web.make_url("")), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    try:
        yield Probe(process)
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()


@asynccontextmanager
async def signed_in(web):
    async with probe(web) as client:
        page = (await client.saying("page"))["url"]
        await client.write(await log_in(web, page))
        await client.saying("signed_in")
        yield client


async def test_an_administrator_arms_and_disarms(hass, entry, web):
    await user(hass, admin=True)
    async with signed_in(web) as client:
        await client.until(connection="live", current="true", phase="disarmed", disarm="yes")
        await client.write("away")
        await client.until(mode="away", phase="arming")
        await client.until(mode="away", phase="armed", pending=None)
        await client.write("disarm")
        await client.until(mode="disarmed", phase="disarmed", pending=None)
        # The Guard's history has its own names for those who have no PIN of their own.
        await client.write("activity")
        done = (await client.saying("activity"))["entries"].split(", ")
        assert [entry.split()[0] for entry in done] == ["disarmed", "armed_away"]
        assert all(entry.endswith(" app") for entry in done)
        assert not [s for s in client.seen if s.get("notice")]


async def test_the_right_to_disarm(hass, entry, web):
    await user(hass, admin=False)
    api = entry.runtime_data.client

    async def change(**values):
        async with asyncio.timeout(10):
            while True:
                people = (await api.command("people/list", {}))["people"]
                if row := next((p for p in people if p["name"] == "Tester"), None):
                    break
                await asyncio.sleep(0.05)
        await api.command("people/set", {"id": row["id"], "revision": row["revision"], "values": values})

    await change(pin=PIN, disarm="pin")
    async with asyncio.timeout(10):
        while "Tester" not in [u["name"] for u in await api.get_users()]:
            await asyncio.sleep(0.05)

    async with signed_in(web) as client:
        await client.until(connection="live", phase="disarmed", disarm="pin")
        await client.write("home")
        await client.until(mode="home", phase="armed", pending=None)
        await client.write("disarm")
        await client.until(pin="asked")
        await client.write("pin 0000")
        await client.until(pin="pin_invalid", pending=None)
        await client.write(f"pin {PIN}")
        await client.until(phase="disarmed", pin=None, pending=None)

        # Changed while the app is open: it follows without connecting again.
        await client.write("home")
        await client.until(mode="home", phase="armed", pending=None)
        await change(disarm="no")
        await client.until(disarm="no")
        await client.write("disarm")
        await client.saying("done")
        assert client.state["phase"] == "armed" and client.state.get("pin") is None
        await change(disarm="yes")
        await client.until(disarm="yes")
        await client.write("disarm")
        await client.until(phase="disarmed", pending=None)


async def test_managing_people_and_options(hass, entry, web):
    await user(hass, admin=True)
    async with signed_in(web) as client:
        await client.until(connection="live")

        async def ask(line: str, answer: str) -> dict:
            await client.write(line)
            return await client.saying(answer)

        async with asyncio.timeout(20):  # until the integration has sent the list
            while "Tester" not in (people := await ask("people", "people")):
                await asyncio.sleep(0.05)
            assert people["Tester"] == "none yes []"
            assert (await ask(f"edit Tester {PIN} pin 15", "edited"))["problem"] == "none"
            assert (await ask("people", "people"))["Tester"].endswith(" pin [1, 5]")
            assert (await ask("view Tester", "pin"))["pin"] == PIN
            # Without times again, and the PIN and the right as they were.
            assert (await ask("edit Tester - pin", "edited"))["problem"] == "none"
            while (await ask("people", "people"))["Tester"] != "active pin []":
                await asyncio.sleep(0.05)
            assert "pin_not_unique" in (await ask(f"edit Owner {PIN} yes", "edited"))["problem"]
            assert (await ask("clear Tester", "cleared"))["problem"] == "none"
            assert (await ask("people", "people"))["Tester"] == "none pin []"

        assert await ask("option exit_allowance_sec 30", "option") == {
            "what": "option", "problem": "none", "value": "number(30)"}


async def test_a_room(hass, entry, web):
    await user(hass, admin=True)
    areas, devices = ar.async_get(hass), dr.async_get(hass)
    areas.async_create("Ensuite")
    areas.async_create("Laundry")
    async with signed_in(web) as client:
        await client.until(connection="live")

        async def ask(line: str) -> dict:
            await client.write(line)
            return await client.saying("room")

        async with asyncio.timeout(20):  # until the integration has sent the areas
            while (answer := await ask("room 0 ensuite"))["problem"] != "none":
                await asyncio.sleep(0.05)
        assert answer["spoken"] == "Bathroom"
        await client.until(rooms='Ensuite, ["-"]')
        guard = next(d for d in dr.async_entries_for_config_entry(devices, entry.entry_id) if d.name == "Guard")
        assert guard.area_id == "ensuite"
        assert (await ask("room 1 laundry"))["spoken"] == "none"
        await client.until(rooms='Ensuite, ["Laundry"]')
        devices.async_update_device(guard.id, area_id=None)  # as on its page in Home Assistant
        await client.until(rooms='-, ["Laundry"]')


async def test_pairing_a_detect(hass, entry, web):
    await user(hass, admin=True)
    async with signed_in(web) as client:
        await client.until(connection="live", phase="disarmed")

        async def ask(line: str, answer: str) -> dict:
            await client.write(line)
            return await client.saying(answer)

        failed = await ask("pair BADKEY Pantry", "paired")
        assert (failed["problem"], failed["state"], failed["error"]) == ("none", "failed", "detect_not_found")
        paired = await ask("pair AB12CD Pantry", "paired")
        assert (paired["state"], paired["detects"]) == ("succeeded", "Door Sensor, Pantry")
        await client.until(rooms='-, ["-", "-"]')
        assert await ask("detect Pantry chime double", "detect") == {
            "what": "detect", "problem": "none", "values": 'text("double")'}
        await client.write("home")
        await client.until(phase="armed", pending=None)
        assert "armed" in (await ask("detect Pantry remove", "detect"))["problem"]
        await client.write("disarm")
        await client.until(phase="disarmed", pending=None)
        assert (await ask("detect Pantry remove", "detect"))["values"] == "gone"
        await client.until(rooms='-, ["-"]')


async def test_tags(hass, entry, web):
    await user(hass, admin=True)
    async with signed_in(web) as client:
        await client.until(connection="live", phase="disarmed")

        async def ask(line: str) -> tuple:
            await client.write(line)
            answer = await client.saying("tag")
            return answer["problem"], answer["tags"]

        async with asyncio.timeout(20):  # until the app knows who the Guard's owner is
            while not (await entry.runtime_data.client.command("tags/list", {}))["people"]:
                await asyncio.sleep(0.05)
        read = [" ".join(t[k] for k in ("id", "public_key", "challenge", "signature", "serial")) for t in TAGS]
        assert await ask(f"tag Keys add {read[0]}") == ("none", "Keys true")
        assert await ask(f"tag Keys add {read[0]}") == ("none", "Keys true")  # as after a lost answer
        problem, _ = await ask(f"tag Other add {read[0]}")
        assert "already_done" in problem
        assert await ask(f"tag Bag add {read[1]}") == ("none", "Bag true, Keys true")
        assert await ask("tag Bag enabled false") == ("none", "Bag false, Keys true")
        assert await ask("tag Bag name Car") == ("none", "Car false, Keys true")
        assert await ask("tag Car remove") == ("none", "Keys true")


async def test_a_lost_app_is_not_a_current_state(hass, entry, web, app_sim):  # noqa: F811
    await user(hass, admin=True)
    async with signed_in(web) as client:
        await client.until(connection="live", current="true")
        await hass.async_add_executor_job(app_sim.stop)
        state = await client.until(current="false")
        assert state["phase"] == "disarmed"  # still shown, as old
        await client.write("away")
        await client.saying("done")
        assert client.state.get("pending") is None


@pytest.mark.parametrize("expected_lingering_timers", [True])  # Home Assistant's own heartbeat
async def test_ending_the_session_signs_the_phone_out(hass, entry, web):
    person = await user(hass, admin=True)
    async with signed_in(web) as client:
        await client.until(connection="live")
        for token in list(person.refresh_tokens.values()):
            hass.auth.async_remove_refresh_token(token)
        state = await client.until(connection="interrupted(CompanionAPI.Interruption.signedOut)")
        assert "phase" not in state


async def test_without_the_integration(hass, web):
    async with probe(web) as client:
        assert "integrationMissing" in (await client.saying("sign_in_failed"))["error"]


@pytest.mark.parametrize("app_sim", ["empty"], indirect=True)
async def test_before_the_guard_is_set_up(hass, entry, web):
    await user(hass, admin=True)
    async with signed_in(web) as client:
        state = await client.until(connection="live", screen="setup(provision)")
        assert "phase" not in state
