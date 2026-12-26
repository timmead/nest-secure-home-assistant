"""Client for the app's REST + SSE API (upstream wyse_guard_api; contract/openapi.yaml)."""
from __future__ import annotations

from collections.abc import AsyncIterator
import json
from typing import Any

import aiohttp

PATHS = {
    "status": "/api/v1/status",
    "users": "/api/v1/users",
    "user": "/api/v1/users/{user_id}",
    "arm": "/api/v1/command/arm",
    "disarm": "/api/v1/command/disarm",
    "panic": "/api/v1/command/panic",
    "events": "/api/v1/events",
    "history": "/api/v1/history",
    "controller_state": "/controller/v1/state",
    "controller_command": "/controller/v2/commands/{name}",
    "controller_events": "/controller/v2/events",
}

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)
# upstream waits up to 9 s; the app may wait 20 s for a reconnect, 3 s more, and resend once
# (41 s), and a panic queued behind that waits 9 s more (50 s).
COMMAND_TIMEOUT = aiohttp.ClientTimeout(total=60)
# Upstream sends a keepalive comment every 15 s; ten missed (150 s) means the stream is dead.
STREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=150)


class SacError(Exception):
    """Base error."""


class SacConnectionError(SacError):
    """The app could not be reached or answered unexpectedly."""


class SacAuthError(SacError):
    """The API token was rejected."""


class SacCommandError(SacError):
    """The API refused a command or request."""

    def __init__(self, outcome: str, message: str, detail: str | None = None) -> None:
        super().__init__(message)
        self.outcome = outcome
        self.detail = detail  # the gateway's own word for what happened


class SacNotSentError(SacConnectionError):
    """No connection was made, so the app has not seen the request."""


class SacTooOldError(SacError):
    """The app does not have this command. It needs an update."""


class SacManageError(SacError):
    """The app's controller refused a command. `code` is for programs."""

    def __init__(self, code: str, message: str, field: str | None = None, job: str | None = None) -> None:
        super().__init__(message)
        self.code, self.field, self.job = code, field, job


class SseParser:
    """Incremental text/event-stream parser: event and data fields, comments ignored."""

    def __init__(self) -> None:
        self._buf = b""

    def feed(self, chunk: bytes) -> list[tuple[str, Any]]:
        self._buf = (self._buf + chunk).replace(b"\r\n", b"\n")
        out: list[tuple[str, Any]] = []
        while b"\n\n" in self._buf:
            block, self._buf = self._buf.split(b"\n\n", 1)
            name, data = "message", []
            for line in block.decode("utf-8", "replace").split("\n"):
                if not line or line.startswith(":"):
                    continue
                field, _, value = line.partition(":")
                value = value[1:] if value.startswith(" ") else value
                if field == "event":
                    name = value
                elif field == "data":
                    data.append(value)
            if not data:
                continue
            try:
                out.append((name, json.loads("\n".join(data))))
            except ValueError:
                continue
        return out


class SacClient:
    """Typed access to the upstream API and the controller state endpoint."""

    def __init__(self, session: aiohttp.ClientSession, host: str, port: int, token: str,
                 *, controller_port: int | None = None) -> None:
        self._session = session
        self.base_url = f"http://{host}:{port}"
        self._controller_url = f"http://{host}:{controller_port}" if controller_port else None
        self._headers = {"Authorization": f"Bearer {token}"}

    async def _request(self, method: str, url: str, *, body: dict | None = None,
                       timeout: aiohttp.ClientTimeout = REQUEST_TIMEOUT,
                       headers: dict[str, str] | None = None) -> tuple[int, Any]:
        try:
            async with self._session.request(method, url, json=body,
                                             headers={**self._headers, **(headers or {})},
                                             timeout=timeout) as resp:
                if resp.status == 401:
                    raise SacAuthError("The app rejected the API token")
                try:
                    payload = await resp.json(content_type=None)
                except ValueError:
                    payload = None
                return resp.status, payload
        except SacError:
            raise
        except (aiohttp.ClientError, TimeoutError) as err:
            not_sent = isinstance(err, (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError))
            raise (SacNotSentError if not_sent else SacConnectionError)(
                f"Cannot reach the app at {self.base_url}: {type(err).__name__}") from err

    @staticmethod
    def _refusal(status: int, payload: Any) -> SacCommandError:
        if isinstance(payload, dict):
            return SacCommandError(str(payload.get("outcome") or "FAILED"),
                                   str(payload.get("error") or payload.get("detail")
                                       or f"Request failed ({status})"), payload.get("detail"))
        return SacCommandError("FAILED", f"Request failed ({status})")

    async def get_status(self) -> dict | None:
        status, payload = await self._request("GET", self.base_url + PATHS["status"])
        if status == 503:
            return None  # no Guard yet: the gateway has written no state file
        if status != 200 or not isinstance(payload, dict):
            raise SacConnectionError(f"Unexpected status response ({status})")
        return payload

    async def get_history(self, category: str, limit: int) -> list[dict]:
        url = self.base_url + PATHS["history"] + f"?category={category}&limit={limit}"
        status, payload = await self._request("GET", url)
        if status != 200 or not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise SacConnectionError(f"Unexpected history response ({status})")
        return payload["events"]

    async def get_users(self) -> list[dict]:
        status, payload = await self._request("GET", self.base_url + PATHS["users"])
        if status != 200 or not isinstance(payload, dict) or not isinstance(payload.get("users"), list):
            raise SacConnectionError(f"Unexpected users response ({status})")
        return payload["users"]

    async def create_user(self, name: str, pin: str, role: str) -> dict:
        status, payload = await self._request(
            "POST", self.base_url + PATHS["users"], body={"name": name, "pin": pin, "role": role})
        if status != 201 or not isinstance(payload, dict) or not isinstance(payload.get("user"), dict):
            raise self._refusal(status, payload)
        return payload["user"]

    async def update_user(self, user_id: str, **fields: Any) -> dict:
        url = self.base_url + PATHS["user"].format(user_id=user_id)
        status, payload = await self._request("PUT", url, body=fields)
        if status != 200 or not isinstance(payload, dict) or not isinstance(payload.get("user"), dict):
            raise self._refusal(status, payload)
        return payload["user"]

    async def delete_user(self, user_id: str) -> None:
        url = self.base_url + PATHS["user"].format(user_id=user_id)
        status, payload = await self._request("DELETE", url)
        if status not in (200, 404):
            raise self._refusal(status, payload)

    async def _command(self, key: str, body: dict) -> dict:
        status, payload = await self._request(
            "POST", self.base_url + PATHS[key], body=body, timeout=COMMAND_TIMEOUT)
        if isinstance(payload, dict) and payload.get("ok"):
            return payload
        raise self._refusal(status, payload)

    async def arm(self, mode: str, pin: str | None) -> dict:
        body: dict[str, Any] = {"mode": mode}
        if pin:
            body["pin"] = pin
        return await self._command("arm", body)

    async def disarm(self, pin: str) -> dict:
        return await self._command("disarm", {"pin": pin})

    async def disarm_as(self, user_id: str, admin: bool, pin: str | None) -> dict:
        """Disarm for this Home Assistant user, if the app finds that they may."""
        return await self._command_as("alarm/disarm", user_id, {"admin": admin}, pin)

    async def arm_as(self, user_id: str, admin: bool, mode: str, pin: str | None) -> dict:
        return await self._command_as("alarm/arm", user_id, {"admin": admin, "mode": mode}, pin)

    async def _command_as(self, name: str, user_id: str, params: dict, pin: str | None) -> dict:
        if self._controller_url is None:
            raise SacTooOldError("No controller port configured")
        answer = await self.command(name, {**params, **({"pin": pin} if pin else {})}, user_id=user_id,
                                    timeout=COMMAND_TIMEOUT)
        if answer.get("ok"):
            return answer
        raise SacCommandError(str(answer.get("outcome") or "FAILED"), str(answer.get("message") or ""),
                              answer.get("detail"))

    async def panic(self) -> dict:
        return await self._command("panic", {"action": "TRIGGER"})

    async def get_controller_state(self) -> dict:
        if self._controller_url is None:
            raise SacConnectionError("No controller port configured")
        status, payload = await self._request("GET", self._controller_url + PATHS["controller_state"])
        if status != 200 or not isinstance(payload, dict):
            raise SacConnectionError(f"Unexpected controller response ({status})")
        return payload

    async def command(self, name: str, params: dict, *, user_id: str | None = None,
                      timeout: aiohttp.ClientTimeout = REQUEST_TIMEOUT) -> dict:
        """Run one of the controller's commands, for this Home Assistant user."""
        if self._controller_url is None:
            raise SacConnectionError("No controller port configured")
        url = self._controller_url + PATHS["controller_command"].format(name=name)
        status, payload = await self._request(
            "POST", url, body=params, timeout=timeout, headers={"X-Remote-User-Id": user_id} if user_id else None)
        payload = payload if isinstance(payload, dict) else {}
        if status == 200 and isinstance(payload.get("result"), dict):
            return payload["result"]
        error = payload.get("error")
        if isinstance(error, dict) and error.get("code") not in (None, "unknown_command"):
            raise SacManageError(str(error["code"]), str(error.get("message") or ""),
                                 error.get("field"), error.get("job"))
        if status == 404:
            raise SacTooOldError("The Secure Alarm Companion app needs an update")
        raise SacConnectionError(f"Unexpected controller response ({status})")

    def controller_events(self) -> AsyncIterator[tuple[str, Any]]:
        """As events(), from the controller. SacTooOldError if the app has no such stream."""
        if self._controller_url is None:
            raise SacConnectionError("No controller port configured")
        return self._events(self._controller_url + PATHS["controller_events"])

    def events(self) -> AsyncIterator[tuple[str, Any]]:
        """Yield (event, data) until the stream ends; raise on connection or auth errors."""
        return self._events(self.base_url + PATHS["events"])

    async def _events(self, url: str) -> AsyncIterator[tuple[str, Any]]:
        try:
            async with self._session.get(url, headers=self._headers, timeout=STREAM_TIMEOUT) as resp:
                if resp.status == 401:
                    raise SacAuthError("The app rejected the API token")
                if resp.status == 404:
                    raise SacTooOldError("The Secure Alarm Companion app needs an update")
                if resp.status != 200:
                    raise SacConnectionError(f"Unexpected event stream response ({resp.status})")
                parser = SseParser()
                async for chunk in resp.content.iter_any():
                    for event in parser.feed(chunk):
                        yield event
        except SacError:
            raise
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SacConnectionError(f"Event stream lost: {type(err).__name__}") from err
