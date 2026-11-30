"""Supervisor discovery: tell Home Assistant where the API is (spec §5.4, §6.1)."""
from __future__ import annotations

import http.client
import json
import logging
import time
import urllib.error
import urllib.request
from typing import Callable

SERVICE = "secure_alarm_companion"
log = logging.getLogger("sac.discovery")


class DiscoveryError(RuntimeError):
    pass


def build_config(*, host: str, token: str, api_port: int = 8420, controller_port: int = 8099) -> dict:
    return {"host": host, "port": api_port, "token": token, "controller_port": controller_port}


def announce(config: dict, *, supervisor_url: str, supervisor_token: str, timeout: float = 10) -> str:
    body = json.dumps({"service": SERVICE, "config": config}).encode()
    req = urllib.request.Request(f"{supervisor_url}/discovery", data=body, method="POST")
    req.add_header("Authorization", f"Bearer {supervisor_token}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read())
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as err:
        if isinstance(err, urllib.error.HTTPError):
            err.close()  # release the socket; the status is in the message
        raise DiscoveryError(f"discovery request failed: {err}") from None
    if not isinstance(payload, dict):
        raise DiscoveryError("unexpected discovery response: not a JSON object")
    data = payload.get("data")
    if payload.get("result") != "ok" or not isinstance(data, dict) or "uuid" not in data:
        raise DiscoveryError(f"unexpected discovery response: {payload.get('result')!r}")
    return data["uuid"]


def announce_forever(config_factory: Callable[[], dict], *, supervisor_url: str,
                     supervisor_token: str, api_ready: Callable[[], bool],
                     sleep: Callable[[float], None] = time.sleep, max_backoff: float = 60.0) -> str:
    while not api_ready():
        sleep(2.0)
    backoff = 5.0
    while True:
        try:
            uuid = announce(config_factory(), supervisor_url=supervisor_url,
                            supervisor_token=supervisor_token)
        except DiscoveryError as err:
            log.warning("%s; retrying in %.0fs", err, backoff)
        except Exception as err:  # e.g. the options file is briefly unreadable; never log config or token
            log.warning("discovery failed (%s); retrying in %.0fs", type(err).__name__, backoff)
        else:
            log.info("announced to Home Assistant (discovery %s)", uuid)
            return uuid
        sleep(backoff)
        backoff = min(backoff * 2, max_backoff)
