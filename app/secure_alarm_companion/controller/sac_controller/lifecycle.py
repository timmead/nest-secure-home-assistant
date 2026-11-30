"""Lifecycle state (spec §5.4) and the gateway tunnel check (ADR 0001)."""
from __future__ import annotations

import ipaddress
from enum import Enum

from .provisioning import Provisioning

# Upstream start_v2_containers() checks these five of the gateway's ten
# endpoint ULAs. The gateway adds one /128 per entry of kGatewayEndpoints in
# wyse_owner_service_v2.cpp (log upload, software update, time, pairing, tunnel,
# router, file download, bastion, device CA, WDM), which is why ten appear.
TUNNEL_SUFFIXES = (":11", ":12", ":10", ":3", ":5")


class State(str, Enum):
    UNPROVISIONED = "UNPROVISIONED"
    PROVISIONED = "PROVISIONED"
    ENROLLED = "ENROLLED"
    FAULT = "FAULT"


def _ula_prefix(fabric_id: str) -> str:
    # Same formula as upstream deploy_owner_service_v2.ula_prefix_for_fabric().
    fid = int(fabric_id, 16)
    return f"fd{(fid >> 32) & 0xFF:02x}:{(fid >> 16) & 0xFFFF:04x}:{fid & 0xFFFF:04x}"


def expected_tunnel_addresses(fabric_id: str) -> dict[str, ipaddress.IPv6Address]:
    prefix = _ula_prefix(fabric_id)
    return {s: ipaddress.IPv6Address(f"{prefix}:5:1ab4:3002:0{s}") for s in TUNNEL_SUFFIXES}


def tunnel_problems(ip_output: str, fabric_id: str) -> list[str]:
    """Check `ip -6 addr show dev service-tun0` output for the five service ULAs."""
    present: dict[ipaddress.IPv6Address, bool] = {}
    for line in ip_output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "inet6":
            present[ipaddress.IPv6Address(parts[1].split("/")[0])] = "tentative" in parts
    if not present:
        return ["service-tun0 does not exist or has no addresses"]
    problems = []
    for suffix, addr in expected_tunnel_addresses(fabric_id).items():
        if addr not in present:
            problems.append(f"service-tun0 is missing {addr.compressed} (endpoint {suffix})")
        elif present[addr]:
            problems.append(f"service-tun0 address {addr.compressed} is tentative")
    return problems


def derive_state(*, provisioning: Provisioning | None, advertise_host: str, staged: bool,
                 enrolled: bool, tunnel_problems: list[str]) -> tuple[State, list[str]]:
    from .options import advertise_host_problem

    if provisioning is None:
        problem = advertise_host_problem(advertise_host)
        return State.UNPROVISIONED, [problem] if problem else []
    if advertise_host and provisioning.advertise_host != advertise_host:
        return State.FAULT, [
            f"This host's address is now {advertise_host!r}, but the Guard was set up to connect "
            f"to {provisioning.advertise_host!r}, so it cannot reach this app. Give the host its "
            "old address back (a DHCP reservation in your router keeps it fixed), or re-enrol "
            "the Guard (re-enrolment arrives in a later version)."
        ]
    if not staged:
        return State.FAULT, ["The service identity is provisioned but not staged."]
    if tunnel_problems:
        return State.FAULT, list(tunnel_problems)
    return (State.ENROLLED if enrolled else State.PROVISIONED), []
