"""Start upstream's Guard API with our paths and without the Google Home bridge.

Upstream main() cannot be given accounts_db, detect_enroll_script,
gateway_container or ghome_enabled, so the context is built here instead
(the same way contract/simulator/harness.py does).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from . import command_retry, diag, history_names, lock_disarm, power_state, provisioning
from .paths import Layout

DEFAULT_UPSTREAM_DIR = Path("/opt/sac/upstream/owner-service")
DEFAULT_ENROLLMENT_DIR = Path("/opt/nest-guard-enrollment")

FABRIC_SECRET_PATH = "/sac/v1/fabric-secret/sync"
FABRIC_SECRET_TIMEOUT_S = 90.0
ARM_STATE_PATH = "/sac/v1/arm-state"
LOCK_DISARM_PATH = "/sac/v1/lock-disarm"


def subprocess_fabric_secret(guard_ip: str, node_id: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "sac_controller.fabric_secret_child",
         "--guard-ip", guard_ip, "--node-id", node_id],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
        timeout=FABRIC_SECRET_TIMEOUT_S, check=False)
    return proc.returncode, proc.stdout


def _child_result(rc: int, output: str) -> dict:
    for line in reversed(output.splitlines()):
        if line.startswith("{"):
            try:
                result = json.loads(line)
            except ValueError:
                break
            if isinstance(result, dict) and "ok" in result:
                return result
            break
    return {"ok": False, "error": f"The fabric-secret process exited with code {rc} without a result"}


BLOCKED_PREFIXES = ("/ghome/", "/api/v1/ghome/", "/api/v1/setup/", "/api/v1/homekit/")
BLOCKED_PATHS = ("/", "/setup", "/api/v1/ghome", "/api/v1/pairing-qr")
ARM_PATH = "/api/v1/command/arm"
PANIC_PATH = "/api/v1/command/panic"
# Counted for command_retry: a request on one of these, even one answered without
# reaching the Guard (ALREADY_APPLIED), cancels a pending resend of an earlier command.
COMMAND_PATHS = (ARM_PATH, "/api/v1/command/disarm", PANIC_PATH)


def _is_blocked(path: str) -> bool:
    return path in BLOCKED_PATHS or path.startswith(BLOCKED_PREFIXES)


def _always_allow(supplied_pin, users):
    return True, HTTPStatus.OK, {}


def configure_context(ctx) -> None:
    """Turn the Master Passcode gate off (the user chose to). Idempotent."""
    ctx.verify_master_pin = _always_allow


def load_upstream_api(upstream_dir: Path):
    if "wyse_guard_api" in sys.modules:
        return sys.modules["wyse_guard_api"]
    if str(upstream_dir) not in sys.path:
        sys.path.insert(0, str(upstream_dir))
    import wyse_guard_api  # type: ignore[import-not-found]

    return wyse_guard_api


def install_wrappers(api: Any, write: Callable[[str], None] = diag._stderr) -> lock_disarm.ArmWatch:
    """Wrap the loaded upstream API module once; later calls return the same watch.

    From the inside: diag logs each send, the watch times each send, command_retry sends
    again. A lock disarm goes through sac_dispatch_once, so it is never sent again.
    """
    arms = getattr(api, "sac_arm_watch", None)
    if arms is None:
        power_state.install(api)
        history_names.install(api)
        diag.install(api, write)
        arms = lock_disarm.ArmWatch()
        api.dispatch_guard_command = api.sac_dispatch_once = arms.wrap(api.dispatch_guard_command)
        command_retry.install(api, write=write)
        api.sac_arm_watch = arms
    return arms


def build_server(layout: Layout, *, host: str, port: int, upstream_dir: Path, enrollment_dir: Path,
                 fabric_secret_runner=subprocess_fabric_secret):
    api = load_upstream_api(upstream_dir)
    arms = install_wrappers(api)
    old_report = lock_disarm.report_times(layout.state_file)
    ctx = api.GuardApiContext(
        state_file=layout.state_file,
        settings_file=layout.settings_file,
        accounts_db=layout.accounts_db,
        detect_enroll_script=enrollment_dir / "detect_enroll.py",
        gateway_container=None,  # same network namespace: no docker/nsenter
        token_file=layout.token_file,
        history_db=layout.history_db,
        command_file=layout.command_file,
        command_result_file=layout.command_result_file,
        ghome_enabled=False,
        homekit_enabled=False,
    )
    configure_context(ctx)
    ctx.sac_old_report = old_report
    # Left by a process stopped during an attempt; the gateway would still send it.
    layout.command_file.unlink(missing_ok=True)
    base = api.make_handler(ctx)

    class Handler(base):  # type: ignore[misc, valid-type]
        def _reject_blocked(self) -> bool:
            if not _is_blocked(urlparse(self.path).path):
                return False
            self.close_connection = True
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return True

        def _sync_fabric_secret(self) -> None:
            if not self._require_auth():
                return
            record = provisioning.load(layout)
            guard_ip = provisioning.load_guard_ip(layout)
            if record is None or guard_ip is None:
                self._send_json(HTTPStatus.PRECONDITION_FAILED,
                                {"error": "Enrol the Guard before syncing its fabric secret"})
                return
            if not layout.settings_file.exists():
                self._send_json(HTTPStatus.PRECONDITION_FAILED,
                                {"error": "Save the Guard's settings before syncing its fabric secret"})
                return
            try:
                try:
                    rc, out = fabric_secret_runner(guard_ip, record.guard_node_id)
                    result = _child_result(rc, out)
                except subprocess.TimeoutExpired:
                    result = {"ok": False, "error": f"No result after {FABRIC_SECRET_TIMEOUT_S:.0f} seconds"}
                if not result.get("ok"):
                    self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(result.get("error"))})
                    return
                secret = str(result.get("fabric_secret_hex", ""))
                if not re.fullmatch(r"[0-9a-f]{72}", secret):
                    self._send_json(HTTPStatus.BAD_GATEWAY,
                                    {"error": "The Guard returned an invalid fabric secret"})
                    return
                with ctx._settings_lock:
                    raw = api.load_settings_raw(layout.settings_file)
                    raw["fabric_secret_hex"] = secret
                    api._atomic_write_json(layout.settings_file, raw, 0o600)
            except Exception as exc:  # never include the secret or the message
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": type(exc).__name__})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "fabric_secret_configured": True})

        def _local_caller(self) -> bool:
            """For routes only this container may call: loopback, then the token."""
            self.close_connection = True  # a refused request's body is never read
            if self.client_address[0] != "127.0.0.1":
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Local calls only"})
                return False
            return self._require_auth()

        def _arm_state(self) -> None:
            if not self._local_caller():
                return
            try:
                state = lock_disarm.read_arm_state(api, layout, ctx.sac_old_report)
            except Exception as exc:  # the type only, as for the fabric secret
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": type(exc).__name__})
                return
            self._send_json(HTTPStatus.OK, asdict(state))

        def _lock_disarm(self) -> None:
            if not self._local_caller():
                return
            try:
                try:
                    req = lock_disarm.parse_request(self._read_json_body())
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid lock-disarm request"})
                    return
                result = lock_disarm.attempt(api, ctx, layout, req, arms)
            except Exception as exc:  # users hold PINs: never the message
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": type(exc).__name__})
                return
            self._send_json(HTTPStatus.OK, result)

        def _read_json_body(self) -> dict:
            # Upstream reads it after checking the token. The same route also ends a panic.
            body = super()._read_json_body()
            if (urlparse(self.path).path == PANIC_PATH
                    and str(body.get("action") or "").upper() == "TRIGGER"):
                arms.note_panic()
            return body

        def _send_json(self, code, payload) -> None:
            # Upstream answers an arm for a mode that is already on without sending it.
            if (urlparse(self.path).path == ARM_PATH and isinstance(payload, dict)
                    and payload.get("outcome") == "ALREADY_APPLIED"):
                arms.note_arm(ctx.command_file)
            super()._send_json(code, payload)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            # The controller polls the arm state every second.
            if (self.command == "GET" and urlparse(self.path).path == ARM_STATE_PATH
                    and len(args) >= 2 and str(args[1]) == "200"):
                return
            super().log_message(format, *args)

        def do_GET(self) -> None:  # noqa: N802
            if self._reject_blocked():
                return
            if urlparse(self.path).path == ARM_STATE_PATH:
                self._arm_state()
                return
            super().do_GET()

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in COMMAND_PATHS:
                command_retry.command_requests.bump()  # before upstream's ALREADY_APPLIED check
            if self._reject_blocked():
                return
            if path == FABRIC_SECRET_PATH:
                self._sync_fabric_secret()
                return
            if path == LOCK_DISARM_PATH:
                self._lock_disarm()
                return
            if path == ARM_PATH:
                with arms.request(ctx.command_file, counter=lambda: lock_disarm.read_counter(
                        api, layout, ctx.sac_old_report)):
                    super().do_POST()
                return
            if path == PANIC_PATH:
                with arms.panic_request(ctx.command_file):
                    super().do_POST()
                return
            super().do_POST()

        def do_PUT(self) -> None:  # noqa: N802
            if not self._reject_blocked():
                super().do_PUT()

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._reject_blocked():
                super().do_DELETE()

    server = api.QuietThreadingHTTPServer((host, port), Handler)
    return server, ctx


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8420)
    args = p.parse_args(argv)
    layout = Layout.from_env()
    server, ctx = build_server(
        layout,
        host=args.host,
        port=args.port,
        upstream_dir=Path(os.environ.get("SAC_UPSTREAM_DIR", str(DEFAULT_UPSTREAM_DIR))),
        enrollment_dir=Path(os.environ.get("SAC_ENROLLMENT_DIR", str(DEFAULT_ENROLLMENT_DIR))),
    )
    sys.stderr.write(f"[sac-api] listening on {args.host}:{args.port}\n")
    try:
        server.serve_forever()
    finally:
        ctx.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
