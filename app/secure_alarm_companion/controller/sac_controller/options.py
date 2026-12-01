"""App options written by the Supervisor to /data/options.json."""
from __future__ import annotations

import ipaddress
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("sac.options")

DEFAULT_OPTIONS_FILE = Path("/data/options.json")
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOSTNAME = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})*$")


@dataclass(frozen=True)
class Options:
    advertise_host: str
    log_level: str


def load_options(path: Path = DEFAULT_OPTIONS_FILE) -> Options:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except PermissionError as err:
        # Same outcome as a missing file: advertise_host shows as not set.
        log.error("cannot read %s (%s); using defaults", path, err)
        raw = {}
    return Options(
        advertise_host=str(raw.get("advertise_host") or "").strip(),
        log_level=str(raw.get("log_level") or "info"),
    )


def advertise_host_problem(host: str) -> str | None:
    """Return why host cannot be given to the Guard, or None if it can."""
    if not host:
        return ("advertise_host is not set and this host's LAN address could not be detected. "
                "Set Advertised host in the app's Configuration tab (turn on \"Show unused "
                "optional configuration options\"), then restart the app.")
    try:
        ipaddress.IPv4Address(host)
        return None
    except ValueError:
        pass
    if ":" not in host and not host.replace(".", "").isdigit() and _HOSTNAME.fullmatch(host):
        return None
    return f"advertise_host {host!r} is not an IPv4 address or a hostname."
