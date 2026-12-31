"""Minimal client for upstream's local Guard API, and the Supervisor time zone.

The controller writes Guard settings only through the Guard API, so upstream's
settings lock serialises every write. Request bodies may carry a passcode; they
are never logged.
"""
from __future__ import annotations

import http.client
import json
import logging
import math
import urllib.error
import urllib.request
from dataclasses import asdict
from typing import Any, Callable, Optional
from urllib.parse import quote

from .arm_decision import ArmState, Request

log = logging.getLogger("sac.guard_api")
SUPERVISOR_INFO_URL = "http://supervisor/info"
SYNC_TIMEOUT_S = 120.0
COMMAND_TIMEOUT_S = 55.0  # upstream may wait, resend and wait again (50 s); the integration waits 60 s
LOCK_DISARM_TIMEOUT_S = 25.0  # up to 10 s for the command lock, then 9 s for the Guard


class GuardApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class GuardApi:
    def __init__(self, base_url: str, token_reader: Callable[[], str], *, timeout: float = 10.0):
        self._base = base_url.rstrip("/")
        self._token = token_reader
        self._timeout = timeout

    def _call(self, method: str, path: str, body: Optional[dict] = None,
              timeout: Optional[float] = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self._base + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self._token()}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self._timeout) as resp:
                return json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as err:
            with err:
                try:
                    message = str(json.loads(err.read()).get("error") or err.reason)
                except (ValueError, AttributeError):
                    message = str(err.reason)
            raise GuardApiError(err.code, message) from None
        except (OSError, ValueError, http.client.HTTPException) as err:
            raise GuardApiError(0, f"The Guard API is not reachable ({type(err).__name__})") from None

    def put_settings(self, timezone_name: Optional[str]) -> dict:
        body = {} if timezone_name is None else {"timezone_name": timezone_name}
        return self._call("PUT", "/api/v1/settings", body)

    def sync_fabric_secret(self) -> dict:
        return self._call("POST", "/sac/v1/fabric-secret/sync", {}, timeout=SYNC_TIMEOUT_S)

    def guard_options(self) -> dict:
        options = (self._call("GET", "/api/v1/guard-options") or {}).get("guard_options")
        if not isinstance(options, dict):
            raise GuardApiError(0, "The Guard API gave no options")
        return options

    def put_guard_options(self, values: dict) -> None:
        self._call("PUT", "/api/v1/guard-options", values)

    def detects(self) -> list[dict]:
        rows = (self._call("GET", "/api/v1/detects") or {}).get("detects")
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def put_detect(self, node: str, values: dict) -> None:
        """Also adds a Detect that is not listed yet."""
        self._call("PUT", f"/api/v1/detects/{quote(node, safe='')}/settings", values)

    def delete_detect(self, node: str) -> None:
        self._call("DELETE", f"/api/v1/detects/{quote(node, safe='')}")

    def tags(self) -> list[dict]:
        rows = (self._call("GET", "/api/v1/nfc-tags") or {}).get("tags")
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def add_tag(self, values: dict) -> None:
        self._call("POST", "/api/v1/nfc-tags", values)

    def put_tag(self, tag: str, values: dict) -> None:
        self._call("PUT", f"/api/v1/nfc-tags/{quote(tag, safe='')}", values)

    def delete_tag(self, tag: str) -> None:
        self._call("DELETE", f"/api/v1/nfc-tags/{quote(tag, safe='')}")

    def list_users(self) -> list[dict]:
        users = (self._call("GET", "/api/v1/users") or {}).get("users")
        return users if isinstance(users, list) else []

    def create_user(self, name: str, pin: str, role: str, **more: Any) -> dict:
        return self._call("POST", "/api/v1/users", {"name": name, "pin": pin, "role": role, **more})

    def update_user(self, user_id: str, **fields: Any) -> dict:
        return self._call("PUT", f"/api/v1/users/{quote(user_id, safe='')}", fields)

    def delete_user(self, user_id: str) -> None:
        self._call("DELETE", f"/api/v1/users/{quote(user_id, safe='')}")

    def status(self) -> dict:
        result = self._call("GET", "/api/v1/status")
        return result if isinstance(result, dict) else {}

    def command(self, name: str, body: dict) -> dict:
        """Arm or disarm. The Guard's answer, also a refusal; `detail` says what is known."""
        data = json.dumps(body).encode()
        req = urllib.request.Request(f"{self._base}/api/v1/command/{name}", data=data, method="POST")
        req.add_header("Authorization", f"Bearer {self._token()}")
        req.add_header("Content-Type", "application/json")
        detail = "no_answer"  # it may have been sent
        try:
            try:
                with urllib.request.urlopen(req, timeout=COMMAND_TIMEOUT_S) as resp:
                    answer = json.loads(resp.read())
            except urllib.error.HTTPError as err:
                with err:
                    answer = json.loads(err.read())
            if isinstance(answer, dict):
                return answer
        except urllib.error.URLError as err:
            if isinstance(err.reason, ConnectionRefusedError):
                detail = "send_failed"
        except (OSError, ValueError, http.client.HTTPException):
            pass
        return {"ok": False, "outcome": "FAILED", "detail": detail}

    def arm_state(self) -> ArmState:
        return _parse_arm_state(self._call("GET", "/sac/v1/arm-state"))

    def lock_disarm(self, req: Request) -> dict:
        body = asdict(req)
        if not body["inside"]:
            del body["inside"]  # a code unlock asks as it always did
        result = self._call("POST", "/sac/v1/lock-disarm", body, timeout=LOCK_DISARM_TIMEOUT_S)
        return result if isinstance(result, dict) else {}


def _parse_arm_state(body: Any) -> ArmState:
    """An answer that is not exactly an ArmState counts as not ready."""
    if not isinstance(body, dict):
        return ArmState(ready=False)
    ready, mode, counter, heard_at, alarm = (
        body.get(k) for k in ("ready", "mode", "counter", "heard_at", "alarm"))
    ints_ok = all(v is None or type(v) is int for v in (mode, counter))
    try:
        heard_ok = heard_at is None or (type(heard_at) in (int, float) and math.isfinite(heard_at))
    except OverflowError:  # an integer too large for a float
        heard_ok = False
    alarm_ok = alarm is None or type(alarm) is bool
    if (type(ready) is not bool or not ints_ok or not heard_ok or not alarm_ok
            or (ready and None in (mode, counter))):
        return ArmState(ready=False)
    return ArmState(ready=ready, mode=mode, counter=counter, heard_at=heard_at, alarm=alarm)


def fetch_timezone(supervisor_token: Optional[str], *, url: str = SUPERVISOR_INFO_URL,
                   timeout: float = 5) -> Optional[str]:
    """Home Assistant's IANA time zone from the Supervisor, or None."""
    if not supervisor_token:
        return None
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {supervisor_token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read())
    except (OSError, ValueError, http.client.HTTPException) as err:
        if isinstance(err, urllib.error.HTTPError):
            err.close()
        log.warning("cannot read the time zone from the Supervisor: %s", type(err).__name__)
        return None
    tz = ((body or {}).get("data") or {}).get("timezone") if isinstance(body, dict) else None
    return tz if isinstance(tz, str) and tz else None
