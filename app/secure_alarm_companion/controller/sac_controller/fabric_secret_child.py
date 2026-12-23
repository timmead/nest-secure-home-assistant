"""Fetch the Guard's fabric secret over CASE (access token), as a child process.

    python3 -m sac_controller.fabric_secret_child --guard-ip IP --node-id HEX

The last stdout line is JSON: {"ok": true, "fabric_secret_hex": "<72 hex>"} or
{"ok": false, "error": "..."}. Only the Guard API process runs this and reads
the secret; it is never logged. guard_alarm.fetch_fabric_secret_hex wakes the
Guard, connects with the service access token and reads GetFabricConfig.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from .paths import Layout

DEFAULT_ENROLLMENT_DIR = "/opt/nest-guard-enrollment"
_SECRET = re.compile(r"[0-9a-f]{72}")


def fetch(guard_ip: str, node_id: str, *, access_token: Path, ga: Any) -> dict:
    try:
        secret = str(ga.fetch_fabric_secret_hex(int(node_id, 16), guard_ip, access_token)).lower()
    except Exception as exc:  # report every failure; the message cannot contain the secret
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if not _SECRET.fullmatch(secret):
        return {"ok": False, "error": "The Guard returned a fabric secret of the wrong length"}
    return {"ok": True, "fabric_secret_hex": secret}


def _load_guard_alarm():
    enrollment_dir = os.environ.get("SAC_ENROLLMENT_DIR", DEFAULT_ENROLLMENT_DIR)
    if enrollment_dir not in sys.path:
        sys.path.insert(0, enrollment_dir)
    import guard_alarm  # type: ignore[import-not-found]

    return guard_alarm


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--guard-ip", required=True)
    p.add_argument("--node-id", required=True)
    args = p.parse_args(argv)
    try:
        ga = _load_guard_alarm()
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    else:
        result = fetch(args.guard_ip, args.node_id,
                       access_token=Layout.from_env().identity_dir / "access-token.bin", ga=ga)
    print(flush=True)  # C-library output without a newline cannot glue onto the JSON
    print(json.dumps(result), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
