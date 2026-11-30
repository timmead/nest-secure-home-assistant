"""Fake gateway: answers upstream's file-based command channel and mutates state."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from . import fixtures

ARM_PROFILE = "0x235a0303"
KEEPALIVE_S = 30.0


def atomic_write_json(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, path)


class SimGateway:
    def __init__(self, state_dir: Path, accounts_dir: Path, exit_delay_s: float = 0.5):
        self.state_file = state_dir / "guard-wdm-state.json"
        self.detects_file = state_dir / "detects-wdm-state.json"
        self.command_file = state_dir / "guard-command.json"
        self.result_file = state_dir / "guard-command-result.json"
        self.settings_file = accounts_dir / "guard-settings.json"
        self.exit_delay_s = exit_delay_s
        self._mode = 1
        self._state = 1
        self._armed_at: float | None = None
        self._deltas: list[dict] = []
        self._last_write = 0.0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="sim-gateway", daemon=True)

    def seed(self) -> None:
        atomic_write_json(self.settings_file, fixtures.settings())
        atomic_write_json(self.detects_file, fixtures.detects_snapshot())
        self._write_state()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _write_state(self) -> None:
        atomic_write_json(
            self.state_file, fixtures.guard_snapshot(self._mode, self._state, self._deltas))
        self._last_write = time.monotonic()

    def _loop(self) -> None:
        while not self._stop.wait(0.05):
            if self.command_file.exists():
                self._handle_command()
            if self._armed_at is not None and time.monotonic() >= self._armed_at:
                self._armed_at = None
                self._state = 3
                self._record_event(self._mode, self._state)
                self._write_state()
            if time.monotonic() - self._last_write > KEEPALIVE_S:
                self._write_state()

    def _handle_command(self) -> None:
        try:
            cmd = json.loads(self.command_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # half-written; retry on the next tick
        self.command_file.unlink(missing_ok=True)
        if cmd.get("profile_id") == ARM_PROFILE:
            self._apply_arm(int(cmd["args_tlv_hex"][6:8], 16))
        atomic_write_json(
            self.result_file,
            {
                "id": cmd["id"],
                "ok": True,
                "resp_profile": "0x00000000",
                "resp_msg_type": 0,
                "status_profile": "0x00000000",
                "status_code": "0x0000",
                "resp_hex": "",
                "detail": "command_accepted",
                "ts_utc": fixtures.utc_now(),
            },
        )

    def _apply_arm(self, mode: int) -> None:
        self._mode = mode
        if mode == 1:
            self._state = 1
            self._armed_at = None
        else:
            self._state = 2
            self._armed_at = time.monotonic() + self.exit_delay_s
        self._record_event(self._mode, self._state)
        self._write_state()

    def _record_event(self, mode: int, state: int) -> None:
        """Append an arm-transition event to the WDM deltas, as the real Guard does."""
        ts_ms = int(time.time() * 1000)
        self._deltas.append({
            "seq": len(self._deltas) + 2,  # seq 1 is the initial notify
            "ts_utc": fixtures.utc_now(),
            "hex": fixtures.security_event_notify(
                mode, state, ts_ms, actor_uid=int(fixtures.GUARD_NODE_ID, 16)),
        })
