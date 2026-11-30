"""Find this Home Assistant host's LAN IPv4 address through the Supervisor (ADR 0005).

The app runs on the Supervisor's bridge network, so the host's LAN address is
not visible inside the container. GET /network/info is allowed for an app with
hassio_api: true and the default role (Supervisor security.py, V1 pattern
"/.+/info").
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from .options import Options

log = logging.getLogger("sac.host")
NETWORK_INFO_URL = "http://supervisor/network/info"


def pick_ipv4(network_info: dict) -> Optional[str]:
    """Return the first usable IPv4 address, primary interface first."""
    data = network_info.get("data") if isinstance(network_info, dict) else None
    interfaces = data.get("interfaces") if isinstance(data, dict) else None
    if not isinstance(interfaces, list):
        return None
    usable = [i for i in interfaces
              if isinstance(i, dict) and i.get("enabled") and i.get("connected")]
    usable.sort(key=lambda i: not i.get("primary"))  # stable: primary first, then API order
    for iface in usable:
        ipv4 = iface.get("ipv4")
        if not isinstance(ipv4, dict):
            continue
        for addr in ipv4.get("address") or []:
            try:
                ip = ipaddress.IPv4Interface(str(addr)).ip
            except ValueError:
                continue
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
                continue
            return str(ip)
    return None


def fetch_network_info(token: str, *, url: str = NETWORK_INFO_URL,
                       timeout: float = 5) -> Optional[dict]:
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read())
    except (OSError, ValueError, http.client.HTTPException) as err:
        if isinstance(err, urllib.error.HTTPError):
            err.close()
        log.warning("cannot read the host's network info: %s", type(err).__name__)
        return None
    return body if isinstance(body, dict) else None


@dataclass(frozen=True)
class HostChoice:
    host: str    # "" when unknown
    source: str  # "option", "detected" or "none"


class HostResolver:
    """The advertise_host override if set, else the detected address (cached for ttl_s)."""

    def __init__(self, options_loader: Callable[[], Options], detect: Callable[[], Optional[str]],
                 *, clock: Callable[[], float] = time.monotonic, ttl_s: float = 60.0):
        self._options_loader = options_loader
        self._detect = detect
        self._clock = clock
        self._ttl = ttl_s
        self._cached: Optional[str] = None
        self._checked_at: Optional[float] = None

    def __call__(self) -> HostChoice:
        override = self._options_loader().advertise_host
        if override:
            return HostChoice(override, "option")
        now = self._clock()
        if self._checked_at is None or now - self._checked_at >= self._ttl:
            self._checked_at = now
            try:
                found = self._detect()
            except Exception as err:  # never let detection break the lifecycle loop
                log.warning("address detection failed: %s", type(err).__name__)
                found = None
            if found:
                self._cached = found
        return HostChoice(self._cached, "detected") if self._cached else HostChoice("", "none")
