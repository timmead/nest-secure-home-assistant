"""Fake gateway: answers upstream's file-based command channel and mutates state."""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import fixtures

ARM_PROFILE = "0x235a0303"
PANIC_PROFILE = "0x235a0307"
# PROVENANCE: the security events this simulator emits are SYNTHETIC. They are
# built to match what upstream's decoder reads and echo the actor carried by the
# arm command (as upstream's _build_arm_command_args_hex encodes it). They are
# not a capture from a real Guard; reconcile with one in plan 4 / spike S1.
KEEPALIVE_S = 30.0
PUSH_MODES = ("accept", "refuse", "silent", "reconnect")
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
    def __init__(self, state_dir: Path, accounts_dir: Path, exit_delay_s: float = 0.5,
                 counter: int | None = None, push_file: Path | None = None,
                 detect_settings_file: Path | None = None):
        fixtures.check_counter(counter)
        self.state_file = state_dir / "guard-wdm-state.json"
        self.detects_file = state_dir / "detects-wdm-state.json"
        self.command_file = state_dir / "guard-command.json"
        self.result_file = state_dir / "guard-command-result.json"
        self.settings_file = accounts_dir / "guard-settings.json"
        self.exit_delay_s = exit_delay_s
        self._mode = 1
        self._state = 1
        self._counter = counter  # rises at each mode change; None models no counter
        self._silent = False
        self.sent: list[int] = []  # modes of the arm commands received
        self.panics = 0  # panic commands received, those that end one included
        self._arm_failure: str | None = None
        self._panic_failure: str | None = None
        self._armed_at: float | None = None
        self._actor: tuple[int, bytes] | None = None  # actor of the last arm command
        self._deltas: list[dict] = []
        self._last_write = 0.0
        self._lock = threading.Lock()
        self._guard = {"alarm": 1, "online": True, "ac_present": True}
        self._detect = {"open": True, "motion": True, "tamper": False}
        self._provisioned = True
        self._push_file = push_file  # the settings the app sends; None: no controller here
        self._push_mode, self._pin_delay_s = "accept", 0.0
        self._push: dict | None = None  # the Guard's answer to the last settings
        self._push_due: tuple[float, dict] | None = None
        self.pushed: list[str] = []  # the traits of each settings push
        self._detect_settings_file = detect_settings_file
        self._detect_answer: dict = {}  # the Detect's answer to its settings
        self._new_detects: dict[str, dict] = {}  # those paired later, and their answers
        self._subscribed_at: str | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="sim-gateway", daemon=True)

    def seed(self, *, empty: bool = False) -> None:
        """Write the initial files. empty=True models an unprovisioned app: no files at all."""
        self._provisioned = not empty
        if not empty:
            self.provision()

    def provision(self, *, report: bool = True) -> None:
        with self._lock:
            self._provisioned = report
            atomic_write_json(self.settings_file, fixtures.settings())
            atomic_write_json(self.detects_file, self._detects_snapshot())
            self._write_state_locked()

    def connect(self) -> None:
        """The Guard connects for the first time. The app has saved no settings yet."""
        with self._lock:
            self._provisioned = True
            self._write_state_locked()

    def set_push(self, *, mode: str = "accept", pin_delay_s: float = 0.0) -> None:
        """How the Guard answers settings. "silent" is what a lost answer looks like to the app."""
        if mode not in PUSH_MODES:
            raise ValueError(f"mode must be one of {PUSH_MODES}, got {mode!r}")
        with self._lock:
            self._push_mode, self._pin_delay_s = mode, float(pin_delay_s)

    def _take_push_locked(self) -> None:
        """Answer a new settings file as the gateway would record the Guard's answer."""
        try:
            sent = json.loads(self._push_file.read_text(encoding="utf-8"))
            version, traits = sent["version"], str(sent.get("sac_push_traits", ""))
        except (OSError, ValueError, KeyError):
            return
        last = self._push_due[1] if self._push_due else self._push
        if last is not None and last["data_version"] == version:
            return
        self.pushed.append(traits)
        answer = {"data_version": version, "pushed_at_utc": fixtures.utc_now(), "phase": "sent",
                  "complete": False}
        if self._push_mode == "accept":
            answer.update(phase="done", complete=True, ack_profile="0x00000000", ack_code="0x0000",
                          pincodes_configured=True, config_done=True)
        elif self._push_mode == "refuse":
            answer.update(ack_profile="0x0000000b", ack_code="0x0021")
        else:  # silent, or a restarted connection instead of an answer
            answer.update(phase="p1-timeout")
            if self._push_mode == "reconnect":
                self._subscribed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        slow = self._pin_delay_s if "0e01" in traits else 0.0  # the trait that carries PINs
        self._push_due = (time.monotonic() + slow, answer)

    def _take_detect_settings_locked(self) -> None:
        try:
            sent = json.loads(self._detect_settings_file.read_text(encoding="utf-8"))
            version, listed = sent["version"], [d["node_id"] for d in sent["detects"]]
        except (OSError, ValueError, KeyError, TypeError):
            return
        waiting = [answer for node, answer in ((fixtures.DETECT_NODE_ID, self._detect_answer), *self._new_detects.items())
                   if node in listed and answer.get("sac_settings_sent") != version]
        if not waiting:
            return
        outcome = {"accept": "sac_settings_acked", "refuse": "sac_settings_refused"}.get(self._push_mode)
        for answer in waiting:
            answer["sac_settings_sent"] = version
            if outcome:
                answer[outcome] = version
        atomic_write_json(self.detects_file,
                          self._detects_snapshot())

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
            atomic_write_json(self.detects_file, self._detects_snapshot())

    def _detects_snapshot(self) -> dict:
        return fixtures.detects_snapshot(**self._detect, settings=self._detect_answer, new=self._new_detects)

    def add_detect(self, node: str) -> None:
        """A Detect was paired, and connects."""
        with self._lock:
            self._new_detects[node] = {}
            atomic_write_json(self.detects_file, self._detects_snapshot())

    def set_silent(self, silent: bool) -> None:
        """A silent Guard takes commands but never answers, and reports nothing."""
        _require_bools(silent=silent)
        if silent is None:
            raise ValueError("silent must be a bool, got None")
        with self._lock:
            self._silent = silent
            self._write_state_locked()  # does nothing while silent

    def fail_arm_commands(self, detail: str | None) -> None:
        """Answer arm commands with this failure and do not act on them; None stops."""
        with self._lock:
            self._arm_failure = detail

    def fail_panic_commands(self, detail: str | None) -> None:
        """Answer panic commands with this failure; None stops. An accepted one is not reported."""
        with self._lock:
            self._panic_failure = detail

    def keypad_arm(self, mode: int) -> None:
        """Arm or disarm at the Guard's own keypad: no command, so no actor."""
        if type(mode) is not int or mode not in (1, 2, 3):
            raise ValueError(f"mode must be 1, 2 or 3, got {mode!r}")
        with self._lock:
            self._apply_arm_locked(mode, None)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _write_state_locked(self) -> None:
        if not self._provisioned or self._silent:
            return
        state = fixtures.guard_snapshot(
            self._mode, self._state, self._deltas, counter=self._counter, **self._guard)
        if self._push_file is not None:
            state.pop("settings_push")
            if self._push is not None:
                state["settings_push"] = self._push
            if self._guard["online"]:  # stays the same until the Guard connects again
                self._subscribed_at = self._subscribed_at or state["subscribed_at_utc"]
                state["subscribed_at_utc"] = self._subscribed_at
        atomic_write_json(self.state_file, state)
        self._last_write = time.monotonic()

    def _loop(self) -> None:
        while not self._stop.wait(0.05):
            try:
                if self.command_file.exists():
                    self._handle_command()
                with self._lock:
                    if self._detect_settings_file is not None:
                        self._take_detect_settings_locked()
                    if self._push_file is not None and self._guard["online"]:
                        self._take_push_locked()
                        if self._push_due is not None and time.monotonic() >= self._push_due[0]:
                            self._push, self._push_due = self._push_due[1], None
                            self._write_state_locked()
                    if self._armed_at is not None and time.monotonic() >= self._armed_at:
                        self._armed_at = None
                        self._state = 3
                        self._record_event(self._mode, self._state)
                        self._write_state_locked()
                    if time.monotonic() - self._last_write > KEEPALIVE_S:
                        self._write_state_locked()
            except Exception as err:  # one bad tick must never end the thread
                print(f"[sim-gateway] loop error: {err}", flush=True)

    def _handle_command(self) -> None:
        try:
            cmd = json.loads(self.command_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # half-written; retry on the next tick
        self.command_file.unlink(missing_ok=True)
        with self._lock:  # so nothing is answered once set_silent(True) has returned
            failure = None
            try:
                if cmd.get("profile_id") == ARM_PROFILE:
                    args = cmd["args_tlv_hex"]
                    mode = int(args[6:8], 16)
                    self.sent.append(mode)
                    failure = self._arm_failure
                    # A silent Guard never acts on the command, nor does a failed one.
                    if not self._silent and failure is None:
                        self._apply_arm_locked(mode, parse_arm_actor(args))
                elif cmd.get("profile_id") == PANIC_PROFILE:
                    self.panics += 1
                    failure = self._panic_failure
                result_id = cmd["id"]
            except (KeyError, TypeError, ValueError, AttributeError) as err:
                print(f"[sim-gateway] ignoring malformed command: {type(err).__name__}", flush=True)
                return
            if self._silent:
                return
            atomic_write_json(
                self.result_file,
                {
                    "id": result_id,
                    "ok": failure is None,
                    "resp_profile": "0x00000000",
                    "resp_msg_type": 0,
                    "status_profile": "0x00000000",
                    "status_code": "0x0000",
                    "resp_hex": "",
                    "detail": failure or "command_accepted",
                    "ts_utc": fixtures.utc_now(),
                },
            )

    def _apply_arm_locked(self, mode: int, actor: tuple[int, bytes] | None) -> None:
        if mode != self._mode and self._counter is not None:
            fixtures.check_counter(self._counter + 1)  # fail before changing anything
            self._counter += 1
        self._actor = actor
        self._mode = mode
        if mode == 1:
            self._state = 1
            self._armed_at = None
        else:
            self._state = 2
            self._armed_at = time.monotonic() + self.exit_delay_s
        self._record_event(self._mode, self._state)
        self._write_state_locked()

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
