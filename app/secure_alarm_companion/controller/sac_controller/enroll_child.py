"""One LAN enrolment attempt, run as a child process by the controller.

    python3 -m sac_controller.enroll_child --guard-ip 192.168.1.159   (Entry Key on stdin)

The Entry Key arrives only on stdin: argv and the environment are readable by
other processes. The last stdout line is a JSON result; nothing printed
contains the key.

guard_enroll reads NSR_GUARD_NODE_ID, NSR_FABRIC_ID and NSR_DIRECTORY_IP from
/etc/nest-secure-resurrection.env when it is imported (nsr_env.py writes that
file), so it is imported here, in a fresh process. The sequence mirrors
upstream guard_enroll.main() without its Docker checks, pcaps and docker logs.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .paths import Layout

SERVICE_ID = 0x18B4300100000001  # upstream guard_enroll.SERVICE_ID
ACCOUNT_ID = "my-home"
DEFAULT_ENROLLMENT_DIR = "/opt/nest-guard-enrollment"


def enrol(guard_ip: str, entry_key: str, *, layout: Layout, ge: Any,
          device_manager: Callable[[], Any], clock: Callable[[], float] = time.monotonic) -> dict:
    result: dict[str, Any] = {
        "ok": False, "stage": "validate", "error": None, "elapsed_s": None, "db_row": None,
        "guard_node_id": ge.GUARD_NODE_ID, "fabric_id": ge.FABRIC_ID,
    }
    try:
        if not ge.GUARD_NODE_ID or not ge.FABRIC_ID:
            raise RuntimeError("Guard IDs missing from /etc/nest-secure-resurrection.env; "
                               "the app is not provisioned")
        try:
            code = ge.validate_setup_code(entry_key)
        except ValueError:
            raise ValueError("The Entry Key must be 6 letters or digits") from None
        service_config = ge.validate_service_config(layout.identity_dir / "service-config.weave")
        result["stage"] = "token"
        token = ge.issue_token(layout.accounts_db)
        result["stage"] = "wake"
        ge.wake_guard(guard_ip)
        result["stage"] = "connect"
        dm = device_manager()
        try:
            dm.ConnectDirectWithPairingCode(int(ge.GUARD_NODE_ID, 16), deviceAddr=guard_ip,
                                            pairingCode=code)
            result["stage"] = "register"
            t0 = clock()
            try:
                dm.RegisterServicePairAccount(SERVICE_ID, ACCOUNT_ID, service_config, token, b"")
            finally:
                result["elapsed_s"] = round(clock() - t0, 3)
        finally:
            dm.Close()
        result["stage"] = "done"
    except Exception as exc:  # report every failure with its stage
        result["error"] = f"{type(exc).__name__}: {exc}"
    try:
        result["db_row"] = ge.query_db_binding(layout.accounts_db)
    except Exception as exc:
        result["db_error"] = f"{type(exc).__name__}: {exc}"
    row = result["db_row"]
    result["ok"] = result["error"] is None and bool(row) and row.get("bound_at") is not None
    return result


def _load_modules():
    enrollment_dir = os.environ.get("SAC_ENROLLMENT_DIR", DEFAULT_ENROLLMENT_DIR)
    if enrollment_dir not in sys.path:
        sys.path.insert(0, enrollment_dir)
    import guard_enroll  # type: ignore[import-not-found]
    from openweave import WeaveDeviceMgr  # type: ignore[import-not-found]

    return guard_enroll, WeaveDeviceMgr.WeaveDeviceManager


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--guard-ip", required=True)
    args = p.parse_args(argv)
    entry_key = sys.stdin.readline().strip()
    try:
        ge, device_manager = _load_modules()
    except Exception as exc:
        result = {"ok": False, "stage": "import", "error": f"{type(exc).__name__}: {exc}"}
    else:
        result = enrol(args.guard_ip, entry_key, layout=Layout.from_env(), ge=ge,
                       device_manager=device_manager)
    sys.stdout.flush()
    print(json.dumps(result), flush=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
