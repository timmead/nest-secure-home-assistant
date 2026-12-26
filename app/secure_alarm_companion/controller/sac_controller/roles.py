"""How each long-running service is started (ADR 0001 'What plan 2 must do')."""
from __future__ import annotations

from .paths import Layout
from .provisioning import Provisioning
from .staging import ENDPOINTS

BINARY = "/usr/local/bin/owner-service-v2"
PYTHON = "/usr/bin/python3"
CONTROLLER_DIR = "/opt/sac/controller"
SERVICE_USER = "sac"
BASE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"}

ROLE_NODE_IDS = {
    "directory": ENDPOINTS["directory"],
    "pairing": ENDPOINTS["pairing"],
    "gateway": ENDPOINTS["tunnel"],
}
# In-container listen ports. The gateway keeps the compiled-in 11095 because
# tunnelled traffic arrives at the Guard's compiled-in port.
LISTEN_PORTS = {"directory": 11098, "pairing": 11097}
# Host ports the Guard is told about (config.yaml maps them to LISTEN_PORTS).
ADVERTISED_PORTS = {"directory": 11095, "gateway": 11096, "pairing": 11097}


def setpriv_prefix(*, net_admin: bool) -> list[str]:
    caps = "-all,+net_admin" if net_admin else "-all"
    argv = ["setpriv", f"--reuid={SERVICE_USER}", f"--regid={SERVICE_USER}", "--init-groups",
            f"--inh-caps={caps}"]
    if net_admin:
        argv.append(f"--ambient-caps={caps}")
    argv += [f"--bounding-set={caps}", "--no-new-privs"]
    return argv


def role_env(role: str, layout: Layout, prov: Provisioning) -> dict[str, str]:
    env = dict(BASE_ENV)
    env["WYSE_ALLOWED_GUARD_NODE_ID"] = prov.guard_node_id
    if role in LISTEN_PORTS:
        env["WYSE_LISTEN_PORT"] = str(LISTEN_PORTS[role])
    if role == "directory":
        host = prov.advertise_host
        env.update({
            "WYSE_ADVERTISE_HOST": host,
            "WYSE_GATEWAY_HOST": host,
            "WYSE_GATEWAY_PORT": str(ADVERTISED_PORTS["gateway"]),
            "WYSE_PAIRING_HOST": host,
            "WYSE_PAIRING_PORT": str(ADVERTISED_PORTS["pairing"]),
        })
    elif role == "pairing":
        env["GUARD_ENROLLMENT_DB"] = str(layout.accounts_db)
    elif role == "gateway":
        env.update({
            "WYSE_CERT_DIR": str(layout.certs_dir),
            "GUARD_ENROLLMENT_DB": str(layout.accounts_db),
            "WYSE_WDM_STATE_PATH": str(layout.state_file),
            "WYSE_GUARD_SETTINGS_PATH": str(layout.gateway_settings_file),
            "SAC_DETECT_SETTINGS_PATH": str(layout.detect_settings_file),
            "SAC_TUNNEL_LOG": str(layout.tunnel_log),
            "SAC_GUARD_ADDR_FILE": str(layout.guard_addr_file),
        })
    else:
        raise ValueError(f"unknown role {role!r}")
    return env


def role_argv(role: str, layout: Layout, prov: Provisioning) -> list[str]:
    rd = layout.role_dir(role)
    return [*setpriv_prefix(net_admin=role == "gateway"), "--", BINARY,
            "--role", role, "--node-id", ROLE_NODE_IDS[role], "--fabric-id", prov.fabric_id,
            "--node-cert", str(rd / "cert.weave"), "--node-key", str(rd / "key.weave"),
            "--no-ca-cert"]


def guard_api_command(layout: Layout) -> tuple[list[str], dict[str, str]]:
    argv = [*setpriv_prefix(net_admin=False), "--", PYTHON, "-m", "sac_controller.api_launcher",
            "--host", "0.0.0.0", "--port", "8420"]
    env = {**BASE_ENV, "PYTHONPATH": CONTROLLER_DIR, "SAC_DATA_ROOT": str(layout.root),
           "PYTHONDONTWRITEBYTECODE": "1", "NSR_SSE_KEEPALIVE_SEC": "15"}
    return argv, env
