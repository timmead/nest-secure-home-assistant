"""Fake gateway: answers upstream's file-based command channel and mutates state."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from . import fixtures

ARM_PROFILE = "0x235a0303"
# PROVENANCE: the security events this simulator emits are SYNTHETIC. They are
# built to match what upstream's decoder reads and echo the actor carried by the
# arm command (as upstream's _build_arm_command_args_hex encodes it). They are
# not a capture from a real Guard; reconcile with one in plan 4 / spike S1.
KEEPALIVE_S = 30.0
MAX_DELTAS = 50


def parse_arm_actor(args_tlv_hex: str) -> tuple[int, bytes] | None:
    """Decode (method, 10-byte blob) from upstream's arm args: {1: mode, 2: {1: method, 2: blob}}."""
    try:
        raw = bytes.fromhex(args_tlv_hex)
    except ValueError:
        return None
    # 15 | 24 01 <mode> | 35 02 | 24 01 <method> | 30 02 0a <blob 10> | 18 | 18
    if len(raw) < 20 or raw[4:6] != b"\x35\x02" or raw[6:8] != b"\x24\x01" \
            or raw[9:12] != b"\x30\x02\x0a":
        return None
    return raw[8], raw[12:22]


def atomic_write_json(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, path)


def _require_bools(**values) -> None:
    for name, value in values.items():
        if value is not None and not isinstance(value, bool):
            raise ValueError(f"{name} must be a bool, got {value!r}")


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
        self._actor: tuple[int, bytes] | None = None  # actor of the last arm command
        self._deltas: list[dict] = []
        self._last_write = 0.0
        self._lock = threading.Lock()
        self._guard = {"alarm": 1, "online": True, "ac_present": True}
        self._detect = {"open": True, "motion": True, "tamper": False}
        self._provisioned = True
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="sim-gateway", daemon=True)

    def seed(self, *, empty: bool = False) -> None:
        """Write the initial files. empty=True models an unprovisioned app: no files at all."""
        self._provisioned = not empty
        if not empty:
            self.provision()

    def provision(self) -> None:
        with self._lock:
            self._provisioned = True
            atomic_write_json(self.settings_file, fixtures.settings())
            atomic_write_json(self.detects_file, fixtures.detects_snapshot(**self._detect))
            self._write_state_locked()

    def set_guard(self, *, alarm: int | None = None, online: bool | None = None,
                  ac_present: bool | None = None) -> None:
        if alarm is not None and (type(alarm) is not int or alarm not in (1, 2, 3)):
            raise ValueError(f"alarm must be 1, 2 or 3, got {alarm!r}")
        _require_bools(online=online, ac_present=ac_present)
        with self._lock:
            for key, value in (("alarm", alarm), ("online", online), ("ac_present", ac_present)):
                if value is not None:
                    self._guard[key] = value
            self._write_state_locked()

    def set_detect(self, *, open: bool | None = None, motion: bool | None = None,
                   tamper: bool | None = None) -> None:
        _require_bools(open=open, motion=motion, tamper=tamper)
        with self._lock:
            for key, value in (("open", open), ("motion", motion), ("tamper", tamper)):
                if value is not None:
                    self._detect[key] = value
            atomic_write_json(self.detects_file, fixtures.detects_snapshot(**self._detect))

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _write_state(self) -> None:
        with self._lock:
            self._write_state_locked()

    def _write_state_locked(self) -> None:
        if not self._provisioned:
            return
        atomic_write_json(self.state_file, fixtures.guard_snapshot(
            self._mode, self._state, self._deltas, **self._guard))
        self._last_write = time.monotonic()

    def _loop(self) -> None:
        while not self._stop.wait(0.05):
            try:
                if self.command_file.exists():
                    self._handle_command()
                if self._armed_at is not None and time.monotonic() >= self._armed_at:
                    self._armed_at = None
                    self._state = 3
                    self._record_event(self._mode, self._state)
                    self._write_state()
                if time.monotonic() - self._last_write > KEEPALIVE_S:
                    self._write_state()
            except Exception as err:  # one bad tick must never end the thread
                print(f"[sim-gateway] loop error: {err}", flush=True)

    def _handle_command(self) -> None:
        try:
            cmd = json.loads(self.command_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # half-written; retry on the next tick
        self.command_file.unlink(missing_ok=True)
        try:
            if cmd.get("profile_id") == ARM_PROFILE:
                args = cmd["args_tlv_hex"]
                self._actor = parse_arm_actor(args)
                self._apply_arm(int(args[6:8], 16))
            result_id = cmd["id"]
        except (KeyError, TypeError, ValueError, AttributeError) as err:
            print(f"[sim-gateway] ignoring malformed command: {type(err).__name__}", flush=True)
            return
        atomic_write_json(
            self.result_file,
            {
                "id": result_id,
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
        """Append a synthetic arm-transition event to the WDM deltas.

        The actor is the one from the command that started arming, also for the
        exit-delay completion (ARMING -> ARMED), which has no command of its own.
        """
        ts_ms = int(time.time() * 1000)
        self._deltas.append({
            "seq": len(self._deltas) + 2,  # seq 1 is the initial notify
            "ts_utc": fixtures.utc_now(),
            "hex": fixtures.security_event_notify(mode, state, ts_ms, actor=self._actor),
        })
        del self._deltas[:-MAX_DELTAS]
