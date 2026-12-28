"""The Detects: pairing one, its own settings, and removing it.

Pairing goes by way of the Guard, which finds the Detect over Thread. It takes up to minutes, so
it is a job, and the work itself runs in a child process (detect_child.py). Settings are kept in
upstream's settings file, through its API. The outbox takes them to the Guard and the Detect.

The room is not kept here: it is the area of the device in Home Assistant (rooms.py).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterable, Optional

from .controller import Conflict, InvalidRequest, NotReady, ProvisionError
from .enrolment import LOG_TAIL_LINES, entry_key as valid_key
from .guard_api import GuardApi, GuardApiError
from .guard_options import Unreachable
from .jobs import Hardware, Job, JobFailed, Jobs
from .rooms import Rooms

log = logging.getLogger("sac.detects")
KIND, STEPS = "pair_detect", ("connect", "find", "join", "register", "save")
CHILD_TIMEOUT_S = 240.0
SAVE_TRIES, SAVE_WAIT_S = 20, 3.0
NAME_MAX = 40  # upstream cuts it here
# Upstream's number for the exact fixture; it follows from the placement, as in upstream's own app.
FIXTURES = {"door": 2, "window": 1, "wall": 1}
OPENS, SENSES, LIGHTS = ["door", "window"], ["door"], ["door", "wall"]
# `placements`: where the setting has an effect. A window has no motion detection and a wall always does.
FIELDS: dict[str, dict] = {
    "name": {"type": "text", "max": NAME_MAX},
    "placement": {"type": "choice", "choices": list(FIXTURES)},
    "chime": {"type": "choice", "choices": ["off", "single", "double"], "placements": OPENS},
    "quiet_open": {"type": "boolean", "placements": OPENS},
    "motion": {"type": "boolean", "placements": SENSES},
    "pathlight": {"type": "choice", "choices": ["off", "low", "medium", "high"], "placements": LIGHTS},
    "alarm_home": {"type": "boolean"},
    "alarm_away": {"type": "boolean"},
}
SAVED_AS = {"name": "fixture_label", "placement": "placement", "chime": "chime_mode",
            "quiet_open": "quiet_open_enabled", "motion": "motion_enabled", "pathlight": "pathlight_mode",
            "alarm_home": "home_enabled", "alarm_away": "away_enabled"}
# By the step it failed in. The exact error is in the job's log.
FAILURES = {
    "connect": ("guard_unreachable", "The Guard did not answer. Check that it is online, then try again."),
    "find": ("detect_not_found", "The Detect was not found. Check the Entry Key and that the Detect's light "
                                 "pulses blue, and bring it closer to the Guard."),
    "join": ("detect_not_joined", "The Detect was found, but could not join the Guard. Reset it, then try again."),
    "register": ("detect_not_joined", "The Detect was found, but could not join the Guard. Reset it, then try again."),
    "save": ("not_saved", "The Detect was paired, but could not be saved. Reset it, then pair it again."),
}


class Armed(ProvisionError):
    status, code = 409, "armed"


class GuardOffline(ProvisionError):
    status, code = 409, "guard_offline"


class DetectNotFound(ProvisionError):
    status, code = 404, "not_found"


def subprocess_child(entry_key: str) -> Iterable[str]:
    """What the child prints, line by line. It is stopped when it takes too long."""
    proc = subprocess.Popen([sys.executable, "-m", "sac_controller.detect_child"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    timer = threading.Timer(CHILD_TIMEOUT_S, proc.kill)
    timer.start()
    try:
        try:
            proc.stdin.write(entry_key + "\n")
            proc.stdin.close()
        except OSError:
            pass  # it has ended already, and has said why
        for line in proc.stdout:
            yield line.rstrip("\n")
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()


def _report(line: str) -> dict:
    if not line.startswith("{"):
        return {}
    try:
        report = json.loads(line)
    except ValueError:
        return {}
    return report if isinstance(report, dict) else {}


def _checked(name: str, value: Any) -> Any:
    field = FIELDS[name]
    if field["type"] == "boolean":
        ok = type(value) is bool
    elif field["type"] == "choice":
        ok = isinstance(value, str) and value in field["choices"]
    else:
        ok = isinstance(value, str) and value.isprintable() and 0 < len(value.strip()) <= field["max"]
    if not ok:
        raise InvalidRequest(f"Give it a name of up to {NAME_MAX} characters" if name == "name"
                             else f"{name} cannot have this value", field=name)
    return value.strip() if field["type"] == "text" else value


def _to_save(values: dict) -> dict:
    out = {SAVED_AS[k]: v.upper() if FIELDS[k]["type"] == "choice" else v for k, v in values.items()}
    if "placement" in values:
        out["minor_fixture_type"] = FIXTURES[values["placement"]]
    return out


def _values(row: dict) -> dict:
    out = {}
    for name, saved in SAVED_AS.items():
        value = row.get(saved)
        out[name] = str(value or "").lower() if FIELDS[name]["type"] == "choice" else value
    return out


def _revision(values: dict) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:16]


class Detects:
    def __init__(self, api: GuardApi, jobs: Jobs, hardware: Hardware, outbox: Any, rooms: Rooms, *,
                 ready: Callable[[], Any], read_settings: Callable[[], dict],
                 run_child: Callable[[str], Iterable[str]] = subprocess_child,
                 sleep: Callable[[float], Any] = time.sleep):
        self._api, self._jobs, self._hardware, self._outbox, self._rooms = api, jobs, hardware, outbox, rooms
        self._ready, self._read_settings, self._run_child, self._sleep = ready, read_settings, run_child, sleep
        self._lock = threading.Lock()  # compare and write as one: two clients may save at once

    # -- what there is --

    def _guard_id(self) -> str:
        record = self._ready()
        if not record:
            raise NotReady("Finish setup first")
        return record.guard_node_id.lower()

    def _rows(self) -> list[dict]:
        guard = self._guard_id()
        try:
            rows = self._api.detects()
        except GuardApiError as err:
            raise Unreachable(err.message) from None
        paired = self.state()["paired"]
        # The Guard can be listed among its own Detects.
        return [r for r in rows if r.get("node_id") not in (None, guard) and (paired is None or r["node_id"] in paired)]

    def list(self) -> dict:
        rows = self._rows()
        sent = {d["id"]: d for d in self._outbox.status()["detects"]}
        out = []
        for row in rows:
            values = _values(row)
            delivery = sent.get(row["node_id"]) or {}
            out.append({"id": row["node_id"], "values": values, "revision": _revision(values),
                        "online": bool(row.get("online")), "battery": str(row.get("battery_health") or "").lower() or None,
                        "serial": row.get("serial_number"), "version": row.get("sw_version"),
                        "settings": delivery.get("state", "pending")})
        job = self._jobs.latest()
        return {"detects": sorted(out, key=lambda d: (d["values"]["name"].casefold(), d["id"])), "fields": FIELDS,
                # Without this option of the Guard, no Detect has Quiet open.
                "quiet_open": bool(self._read_settings().get("bypass_feature_enabled")),
                "pairing": job if job and job["kind"] == KIND and job["state"] == "running" else None}

    def state(self) -> dict:
        """For the integration, which removes the device of a Detect that is no longer here."""
        rows = self._read_settings().get("detects")
        return {"paired": None if not isinstance(rows, list) else
                sorted(str(d["node_id"]).lower() for d in rows if isinstance(d, dict) and d.get("node_id"))}

    def _check_disarmed(self) -> dict:
        try:
            status = self._api.status()
        except GuardApiError:
            raise GuardOffline("The Guard is offline") from None
        if status.get("arm_mode") != "DISARMED" or status.get("combined_alarm_state") in ("ALARMING", "PREALARMING"):
            raise Armed("Turn the alarm off first")
        return status

    # -- changes --

    def set(self, id: str, revision: str, values: dict) -> dict:
        for name in values:
            if name not in FIELDS:
                raise InvalidRequest("There is a setting this app does not have", field="values")
        values = {k: _checked(k, v) for k, v in values.items()}
        with self._lock:
            row = next((r for r in self._rows() if r["node_id"] == id), None)
            if row is None:
                raise DetectNotFound("There is no such Detect", field="id")
            if revision != _revision(_values(row)):
                raise Conflict("The Detect was changed in the meantime. Check it and save again.")
            if values:
                self._save(id, values)
        self._outbox.refresh()
        return self.list()

    def _save(self, node: str, values: dict) -> None:
        try:
            self._api.put_detect(node, _to_save(values))
        except GuardApiError as err:
            raise Unreachable(err.message) from None

    def remove(self, id: str) -> dict:
        self._jobs.attach("remove_detect")  # refused while anything is running
        if not any(r["node_id"] == id for r in self._rows()):
            raise DetectNotFound("There is no such Detect", field="id")
        try:
            self._check_disarmed()
        except GuardOffline:
            pass  # upstream allows it too: the Guard hears of it when it is back
        try:
            self._api.delete_detect(id)
        except GuardApiError as err:
            raise (Armed("Turn the alarm off first") if err.status == 409 else Unreachable(err.message)) from None
        self._rooms.forget(id)
        self._outbox.refresh()
        return self.list()

    # -- pairing --

    def pair(self, entry_key: str, placement: str, name: str, area: Optional[str] = None) -> dict:
        running = self._jobs.attach(KIND)
        if running is not None:
            return running
        self._guard_id()
        key = valid_key(entry_key, "Detect")
        values = {"placement": _checked("placement", placement), "name": _checked("name", name)}
        if area:
            self._rooms.check_area(area)
        if not self._check_disarmed().get("online"):
            raise GuardOffline("The Guard is offline")
        return self._jobs.start(KIND, STEPS, lambda job: self._run(job, key, values, area), secrets=(key,))

    def _run(self, job: Job, key: str, values: dict, area: Optional[str]) -> str:
        at, lines, node, result = "connect", [], None, {}

        def move(step: str) -> None:
            nonlocal at
            if step != at:
                job.step(at, "done")
            at = step
            job.step(step, "running")

        move(at)
        try:
            with self._hardware.job():
                for line in self._run_child(key):
                    report = _report(line)
                    if not report:
                        lines.append(line)
                    elif report.get("step") in STEPS:
                        move(report["step"])
                    elif isinstance(report.get("registered"), str) and node is None:
                        # Saved before the child has cleaned up: the gateway only lets in a Detect
                        # that is on the list, and this one may connect at any moment.
                        node = report["registered"].lower()
                        move("save")
                        self._save_paired(job, node, values, area)
                    elif "ok" in report:
                        result = report
        except JobFailed:
            raise
        except Exception as err:  # never the message: it could hold anything
            lines.append(type(err).__name__)
        finally:
            job.log([*lines[-LOG_TAIL_LINES:], json.dumps(result)])
        if node is None:
            code, message = FAILURES[at]
            job.step(at, "failed", message)
            raise JobFailed(code, message)
        job.step("save", "done")
        log.info("a Detect was paired")
        return "succeeded"

    def _save_paired(self, job: Job, node: str, values: dict, area: Optional[str]) -> None:
        for attempt in range(SAVE_TRIES):
            if attempt:
                self._sleep(SAVE_WAIT_S)
            try:
                self._api.put_detect(node, _to_save(values))
                break
            except GuardApiError as err:
                log.warning("cannot save the new Detect: %s", err.status)
        else:
            code, message = FAILURES["save"]
            job.step("save", "failed", message)
            raise JobFailed(code, message)
        if area:
            self._rooms.expect(node, area)
        job.result({"detect": node})
        self._outbox.refresh()
