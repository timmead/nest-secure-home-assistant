"""Enrolment: validate, then run enroll_child in a subprocess as a job.

It takes up to ~2 minutes (wake_guard up to 25 s, RegisterServicePairAccount up to
60 s). The Entry Key is passed straight to the child's stdin and is not stored
anywhere, and `jobs` removes it from whatever the child prints.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import subprocess
import sys
from typing import Callable

from . import nsr_env, provisioning
from .controller import InvalidRequest, NotReady, ProvisionError, ProvisionFailed
from .jobs import Hardware, Job, JobFailed, Jobs
from .paths import Layout
from .provisioning import CorruptRecord

log = logging.getLogger("sac.enrolment")
CHILD_TIMEOUT_S = 150.0
LOG_TAIL_LINES = 200


class AlreadyEnrolled(ProvisionError):
    status, code = 409, "already_done"


def subprocess_child(guard_ip: str, entry_key: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "sac_controller.enroll_child", "--guard-ip", guard_ip],
        input=entry_key + "\n", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
        timeout=CHILD_TIMEOUT_S, check=False)
    return proc.returncode, proc.stdout


def _guard_ip(value: str) -> str:
    try:
        ip = ipaddress.IPv4Address(value.strip())
    except ValueError:
        raise InvalidRequest("Enter the Guard's IPv4 address, for example 192.168.1.50", field="guard_ip") from None
    if not ip.is_private or ip.is_loopback or ip.is_unspecified or ip.is_link_local:
        raise InvalidRequest("The Guard's address must be a private LAN address", field="guard_ip")
    return str(ip)


def entry_key(value: str, device: str) -> str:
    key = value.strip().upper()
    if len(key) != 6 or not key.isalnum() or not key.isascii():
        raise InvalidRequest(f"The Entry Key is the 6 letters and digits on the back of the {device}",
                             field="entry_key")
    return key


_valid_key = entry_key  # where a parameter has its name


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
    result["log_tail"] = lines[-LOG_TAIL_LINES:]
    return result


class Enrolment:
    KIND, STEP = "enrol", "enrol"

    def __init__(self, layout: Layout, jobs: Jobs, hardware: Hardware, *,
                 run_child: Callable[[str, str], tuple[int, str]] = subprocess_child):
        self._layout, self._jobs, self._hardware, self._run_child = layout, jobs, hardware, run_child

    def start(self, guard_ip: str, entry_key: str) -> dict:
        running = self._jobs.attach(self.KIND)
        if running is not None:
            return running
        ip, key = _guard_ip(guard_ip), _valid_key(entry_key, "Guard")
        try:
            record = provisioning.load(self._layout)
        except CorruptRecord as err:
            raise ProvisionFailed(f"The provisioning record is unreadable ({err})") from None
        if record is None:
            raise NotReady("Enter the Guard's IDs first")
        if self._layout.enrolled_file.exists():
            raise AlreadyEnrolled("The Guard is already enrolled with this app")
        try:
            provisioning.save_guard_ip(self._layout, ip)
            nsr_env.write(self._layout, record, ip)
        except OSError as err:
            raise ProvisionFailed(f"Cannot save the Guard's address: {err}") from None
        log.info("enrolment requested for guard at %s", ip)
        return self._jobs.start(self.KIND, (self.STEP,), lambda job: self._run(job, ip, key), secrets=(key,))

    def _run(self, job: Job, ip: str, key: str) -> str:
        job.step(self.STEP, "running")
        try:
            with self._hardware.job():
                rc, out = self._run_child(ip, key)
            result = _parse(rc, out)
        except subprocess.TimeoutExpired as err:
            out = err.output.decode(errors="replace") if isinstance(err.output, bytes) else (err.output or "")
            result = {"ok": False, "stage": "timeout",
                      "error": f"No result after {CHILD_TIMEOUT_S:.0f} seconds",
                      "log_tail": out.splitlines()[-LOG_TAIL_LINES:]}
        except Exception as err:
            result = {"ok": False, "stage": "child", "error": f"{type(err).__name__}: {err}", "log_tail": []}
        job.log([str(line) for line in result["log_tail"]])
        if result.get("ok"):
            job.step(self.STEP, "done")
            return "succeeded"
        message = f"{result.get('stage')}: {result.get('error')}"
        job.step(self.STEP, "failed", message)
        raise JobFailed("enrol_failed", message)
