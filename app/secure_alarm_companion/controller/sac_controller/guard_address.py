"""Follow the Guard's LAN address as the gateway sees it on each tunnel open."""
from __future__ import annotations

import ipaddress
import json
import logging

from . import provisioning
from .paths import Layout
from .provisioning import Provisioning, normalise_id

log = logging.getLogger("sac.guard_address")

_SUPERVISOR_NET = ipaddress.ip_network("172.30.32.0/23")
_DOCKER_NET = ipaddress.ip_network("172.17.0.0/16")


def learned(layout: Layout, *, node_id: str, host: str) -> str | None:
    """The Guard's address from the gateway's state file, or None if absent or unsafe."""
    try:
        raw = json.loads(layout.guard_addr_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        if normalise_id(raw["node_id"]) != normalise_id(node_id):
            return None
        addr = ipaddress.ip_address(raw["lan_addr"])
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if not isinstance(addr, ipaddress.IPv4Address) or not addr.is_private:
            return None
        host_addr = ipaddress.IPv4Address(host)
        if addr == host_addr:
            return None
        if addr not in ipaddress.ip_network(f"{host_addr}/24", strict=False):
            return None
        if addr in _SUPERVISOR_NET or addr in _DOCKER_NET:
            return None
        return str(addr)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def adopt(layout: Layout, record: Provisioning) -> bool:
    """Store the learned address if it changed. True only when the address changed."""
    new = learned(layout, node_id=record.guard_node_id, host=record.advertise_host)
    if new is None:
        return False
    old = provisioning.load_guard_ip(layout)
    changed = new != old
    if not changed and provisioning.load_guard_source(layout) == "tunnel":
        return False
    try:
        provisioning.save_guard_ip(layout, new, source="tunnel")
    except OSError as err:
        log.error("could not store the Guard address %s: %s", new, err)
        return False
    if changed:
        log.info("Guard address changed: %s -> %s", old or "none", new)
    return changed
