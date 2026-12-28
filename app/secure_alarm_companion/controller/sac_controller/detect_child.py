"""Pair one Detect by way of the Guard, run as a child process by the controller.

    python3 -m sac_controller.detect_child   (Entry Key on stdin)

The pairing itself is upstream's detect_enroll.py. It blocks for up to minutes and says nothing
until it has cleaned up, so its device manager is replaced by one that reports where it is. Each
report and the result is a line of JSON on stdout:

    {"step": "connect" | "find" | "join" | "register"}
    {"registered": "<node ID>"}   the Detect is paired, and may connect at any moment
    {"ok": true, "node_id": ...} or {"ok": false, "error": "..."}

Like the Guard's own, the Entry Key arrives only on stdin and is never printed.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable

from .enroll_child import DEFAULT_ENROLLMENT_DIR
from .paths import Layout

RENDEZVOUS_S = 60   # how long the Guard looks for the Detect; upstream's own app uses the same
INACTIVITY_S = 30


def say(report: dict) -> None:
    # The C library may have left a line without an end.
    print("\n" + json.dumps(report), flush=True)


def reporting(manager: type, report: Callable[[dict], None]) -> type:
    class Reporting(manager):  # type: ignore[misc, valid-type]
        sac_node = None

        def RemotePassiveRendezvous(self, *args: Any, **kwargs: Any) -> Any:  # noqa: N802
            report({"step": "find"})
            return super().RemotePassiveRendezvous(*args, **kwargs)

        def IdentifyDevice(self, *args: Any, **kwargs: Any) -> Any:  # noqa: N802
            report({"step": "join"})
            found = super().IdentifyDevice(*args, **kwargs)
            self.sac_node = getattr(found, "DeviceId", None)
            return found

        def RegisterServicePairAccount(self, *args: Any, **kwargs: Any) -> Any:  # noqa: N802
            report({"step": "register"})
            answer = super().RegisterServicePairAccount(*args, **kwargs)
            if self.sac_node:
                report({"registered": f"{self.sac_node:016x}"})
            return answer

    return Reporting


def pair(entry_key: str, *, layout: Layout, enroll: Any, device_manager: Any,
         report: Callable[[dict], None] = say) -> dict:
    """`device_manager` is openweave's WeaveDeviceMgr module, which upstream imports when it runs."""
    try:
        if not enroll.GUARD_NODE_ID or not enroll.FABRIC_ID:
            raise RuntimeError("Guard IDs missing from /etc/nest-secure-resurrection.env")
        try:
            code = enroll.validate_setup_code(entry_key)
        except ValueError:
            raise ValueError("The Entry Key must be 6 letters or digits") from None
        device_manager.WeaveDeviceManager = reporting(device_manager.WeaveDeviceManager, report)
        report({"step": "connect"})
        summary = enroll.run_thread_assisted_detect(
            mode="pair", detect_code=code, guard_code=None, device_addr="",
            rendezvous_timeout=RENDEZVOUS_S, inactivity_timeout=INACTIVITY_S,
            service_config_path=layout.identity_dir / "service-config.weave",
            access_token_path=layout.identity_dir / "access-token.bin",
            database_path=layout.accounts_db)
    except Exception as exc:  # report every failure
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    node = (summary.get("detect") or {}).get("node_id")
    if not summary.get("paired") or not node:
        return {"ok": False, "error": str(summary.get("error") or "The Detect was not paired"), "summary": summary}
    return {"ok": True, "node_id": node, "summary": summary}


def main() -> int:
    entry_key = sys.stdin.readline().strip()
    try:
        enrollment_dir = os.environ.get("SAC_ENROLLMENT_DIR", DEFAULT_ENROLLMENT_DIR)
        if enrollment_dir not in sys.path:
            sys.path.insert(0, enrollment_dir)
        import detect_enroll  # type: ignore[import-not-found]
        from openweave import WeaveDeviceMgr  # type: ignore[import-not-found]
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    else:
        result = pair(entry_key, layout=Layout.from_env(), enroll=detect_enroll, device_manager=WeaveDeviceMgr)
    say(result)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
