"""Enrolment jobs: validate, run enroll_child in a subprocess, keep the result.

A job takes up to ~2 minutes (wake_guard up to 25 s, RegisterServicePairAccount
up to 60 s), longer than a browser or the ingress proxy should hold one request,
so POST starts the job and the page polls its status. The Entry Key is passed
straight to the child's stdin and is not stored anywhere, including the status.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
import subprocess
import sys
import threading
import time
from typing import Callable

from . import nsr_env, provisioning
from .controller import InvalidRequest, NotReady, ProvisionError, ProvisionFailed
from .paths import Layout
from .provisioning import CorruptRecord

log = logging.getLogger("sac.enrolment")
CHILD_TIMEOUT_S = 150.0
LOG_TAIL_LINES = 200


class EnrolmentBusy(ProvisionError):
    status = 409


class AlreadyEnrolled(ProvisionError):
    status = 409


def subprocess_child(guard_ip: str, entry_key: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "sac_controller.enroll_child", "--guard-ip", guard_ip],
        input=entry_key + "\n", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
        timeout=CHILD_TIMEOUT_S, check=False)
    return proc.returncode, proc.stdout


def thread_spawn(fn: Callable, *args) -> None:
    threading.Thread(target=fn, args=args, name="enrolment", daemon=True).start()


def _guard_ip(value: str) -> str:
    try:
        ip = ipaddress.IPv4Address(value.strip())
    except ValueError:
        raise InvalidRequest("Enter the Guard's IPv4 address, for example 192.168.1.50") from None
    if not ip.is_private or ip.is_loopback or ip.is_unspecified or ip.is_link_local:
        raise InvalidRequest("The Guard's address must be a private LAN address")
    return str(ip)


def _entry_key(value: str) -> str:
    key = value.strip().upper()
    if len(key) != 6 or not key.isalnum() or not key.isascii():
        raise InvalidRequest("The Entry Key is the 6 letters and digits on the back of the Guard")
    return key


def _parse(rc: int, output: str) -> dict:
    lines = output.splitlines()
    result: dict = {}
    for line in reversed(lines):
        if line.startswith("{"):
            try:
                result = json.loads(line)
            except ValueError:
                result = {}
            lines.remove(line)
            break
    if not isinstance(result, dict) or "ok" not in result:
        result = {"ok": False, "stage": "child",
                  "error": f"The enrolment process exited with code {rc} without a result"}
    result["exit_code"] = rc
    result["log_tail"] = lines[-LOG_TAIL_LINES:]
    return result


class Enrolment:
    def __init__(self, layout: Layout, *, run_child: Callable[[str, str], tuple[int, str]] = subprocess_child,
                 spawn: Callable = thread_spawn, clock: Callable[[], float] = time.time):
        self._layout = layout
        self._run_child = run_child
        self._spawn = spawn
        self._clock = clock
        self._lock = threading.Lock()
        self._job: dict = {"state": "idle"}

    def status(self) -> dict:
        with self._lock:
            return dict(self._job)

    def start(self, guard_ip: str, entry_key: str) -> dict:
        ip, key = _guard_ip(guard_ip), _entry_key(entry_key)
        try:
            record = provisioning.load(self._layout)
        except CorruptRecord as err:
            raise ProvisionFailed(f"The provisioning record is unreadable ({err})") from None
        if record is None:
            raise NotReady("Enter the Guard's IDs first")
        if self._layout.enrolled_file.exists():
            raise AlreadyEnrolled("The Guard is already enrolled with this app")
        with self._lock:
            if self._job["state"] == "running":
                raise EnrolmentBusy("An enrolment attempt is already running")
            self._job = {"state": "running", "guard_ip": ip, "started_at": self._clock()}
        try:
            provisioning.save_guard_ip(self._layout, ip)
            nsr_env.write(self._layout, record, ip)
        except OSError as err:
            with self._lock:
                self._job = {"state": "idle"}
            raise ProvisionFailed(f"Cannot save the Guard's address: {err}") from None
        log.info("enrolment started for guard at %s", ip)
        self._spawn(self._run, ip, key)
        return self.status()

    def _run(self, ip: str, key: str) -> None:
        def redact(text: str) -> str:
            return re.sub(re.escape(key), "******", text, flags=re.I)

        try:
            rc, out = self._run_child(ip, key)
            result = _parse(rc, redact(out))
        except subprocess.TimeoutExpired as err:
            out = err.output.decode(errors="replace") if isinstance(err.output, bytes) else (err.output or "")
            result = {"ok": False, "stage": "timeout",
                      "error": f"No result after {CHILD_TIMEOUT_S:.0f} seconds",
                      "log_tail": redact(out).splitlines()[-LOG_TAIL_LINES:]}
        except Exception as err:  # never leave the job "running"
            result = {"ok": False, "stage": "child",
                      "error": redact(f"{type(err).__name__}: {err}"), "log_tail": []}
        state = "succeeded" if result.get("ok") else "failed"
        log.info("enrolment %s at stage %s: %s", state, result.get("stage"), result.get("error"))
        with self._lock:
            self._job = {**self._job, "state": state, "finished_at": self._clock(), "result": result}
