import aiohttp
import pytest

from custom_components.secure_alarm_companion import api

from custom_components.secure_alarm_companion.api import (
    SacAuthError, SacClient, SacCommandError, SacConnectionError, SseParser)

from .conftest import OWNER_PIN


def test_stream_timeout_outlasts_keepalive():
    assert api.STREAM_TIMEOUT.sock_read >= 150


def test_command_timeout_covers_one_resend():
    assert api.COMMAND_TIMEOUT.total >= 60  # 9 + 20 + 3 + 9 s, plus a panic queued behind it (9 s)


def test_sse_parser_frames_split_across_chunks():
    p = SseParser()
    assert p.feed(b'event: state\ndata: {"a"') == []
    assert p.feed(b': 1}\n\n: keepalive\n\nevent: alarm\ndata: {"level": "ALARMING"}\n\n') == [
        ("state", {"a": 1}), ("alarm", {"level": "ALARMING"})]


def test_sse_parser_crlf_multiline_and_garbage():
    p = SseParser()
    out = p.feed(b'event: state\r\ndata: {"a":\r\ndata: 2}\r\n\r\ndata: not json\n\n')
    assert out == [("state", {"a": 2})]


async def test_status_users_and_commands(sim):
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, sim.host, sim.port, sim.token)
        status = await client.get_status()
        assert status["arm_mode"] == "DISARMED" and status["device"]["node_id"] == "18b4300000000001"
        assert [u["name"] for u in await client.get_users()] == ["Owner"]
        assert (await client.arm("HOME_AND_GUARDING", None))["ok"] is True
        with pytest.raises(SacCommandError) as err:
            await client.disarm("0000")
        assert err.value.outcome == "INVALID_PIN"
        assert (await client.disarm(OWNER_PIN))["ok"] is True


async def test_user_crud(sim):
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, sim.host, sim.port, sim.token)
        user = await client.create_user("Home Assistant", "12345678", "Service")
        assert user["name"] == "Home Assistant" and user["role"] == "Service"
        updated = await client.update_user(user["id"], pin="87654321")
        assert updated["id"] == user["id"]
        other = await client.create_user("Spare", "11223344", "Service")
        await client.delete_user(user["id"])
        # Already gone: not an error. (Upstream checks "last user" before "not found",
        # so this needs at least two users left; Owner and the spare remain.)
        await client.delete_user(user["id"])
        await client.delete_user(other["id"])
        with pytest.raises(SacCommandError):
            await client.create_user("x", "12", "Service")  # upstream: 4-8 digits


async def test_events_first_frame_is_state(sim):
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, sim.host, sim.port, sim.token)
        async for name, payload in client.events():
            assert name == "state" and payload["arm_mode"] == "DISARMED"
            break


async def test_no_guard_yet(empty_sim):
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, empty_sim.host, empty_sim.port, empty_sim.token)
        assert await client.get_status() is None
        assert await client.get_users() == []


def _assert_no_secret(err: BaseException, *secrets: str) -> None:
    texts = [str(err), repr(err)]
    if err.__cause__ is not None:
        texts += [str(err.__cause__), repr(err.__cause__)]
    for secret in secrets:
        assert all(secret not in text for text in texts)


async def test_bad_token_and_unreachable(sim, socket_enabled):
    wrong = "leak-check-" + "0123456789abcdef0123"
    async with aiohttp.ClientSession() as session:
        with pytest.raises(SacAuthError) as auth_err:
            await SacClient(session, sim.host, sim.port, wrong).get_users()
        _assert_no_secret(auth_err.value, wrong, sim.token)
        sim.stop()
        with pytest.raises(SacConnectionError) as err:
            await SacClient(session, sim.host, sim.port, sim.token).get_status()
        _assert_no_secret(err.value, sim.token)
