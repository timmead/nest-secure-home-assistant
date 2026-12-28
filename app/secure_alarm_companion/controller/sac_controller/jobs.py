"""Work that takes longer than a request: enrolment, Finish setup and pairing a Detect.

A job is started by a command and watched by polling or over the event stream. It outlives
the browser or phone that started it, and a restart of the app cannot leave it "running".
Parameters are never saved, and the secrets given to `start` are removed from every text.
"""
from __future__ import annotations

import json
import logging
import re
import secrets as random
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Callable, Iterator, Optional

from .controller import ProvisionError
from .paths import Layout
from .provisioning import write_private_json

log = logging.getLogger("sac.jobs")
STATES = ("running", "succeeded", "partial", "failed")


class Busy(ProvisionError):
    status, code = 409, "busy"


class JobFailed(Exception):
    """Ends a job. The code is for programs, the message for people."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class Hardware:
    """Only one thing at a time makes the Guard do something slow.

    A job goes before the outbox: a push that has started ends first, but no new one starts
    while a job is waiting.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._held = False
        self._jobs = 0  # jobs that hold it or wait for it

    def wanted(self) -> bool:
        with self._cond:
            return self._jobs > 0

    @contextmanager
    def job(self) -> Iterator[None]:
        with self._cond:
            self._jobs += 1
            while self._held:
                self._cond.wait()
            self._held = True
        try:
            yield
        finally:
            with self._cond:
                self._jobs -= 1
                self._held = False
                self._cond.notify_all()

    def try_push(self) -> bool:
        with self._cond:
            if self._held or self._jobs:
                return False
            self._held = True
            return True

    def push_done(self) -> None:
        with self._cond:
            self._held = False
            self._cond.notify_all()


def thread_spawn(fn: Callable, *args) -> None:
    threading.Thread(target=fn, args=args, name="job", daemon=True).start()


class Job:
    """What running work sees of its job."""

    def __init__(self, jobs: "Jobs", data: dict, secrets: tuple[str, ...]):
        self._jobs, self._data = jobs, data
        self._secrets = [re.compile(re.escape(s), re.I) for s in secrets if s]

    def clean(self, text: str) -> str:
        for secret in self._secrets:
            text = secret.sub("****", text)
        return text

    def step(self, name: str, state: str, detail: str = "") -> None:
        self._jobs._change(self._data, lambda d: next(s for s in d["steps"] if s["name"] == name).update(
            state=state, detail=self.clean(detail)))

    def result(self, result: dict) -> None:
        """What it made, for the client that started it."""
        self._jobs._change(self._data, lambda d: d.update(result=result))

    def log(self, lines: list[str]) -> None:
        cleaned = [self.clean(line) for line in lines]
        self._jobs._change(self._data, lambda d: d.update(log=cleaned))


class Jobs:
    """At most one job at a time, and the last one of each kind."""

    def __init__(self, layout: Layout, *, spawn: Callable = thread_spawn,
                 clock: Callable[[], float] = time.time):
        self._file, self._spawn, self._clock = layout.jobs_file, spawn, clock
        self._lock = threading.Lock()
        self._last: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        try:
            saved = json.loads(self._file.read_text(encoding="utf-8"))
            jobs = {job["kind"]: job for job in saved
                    if job["state"] in STATES and isinstance(job["id"], str)
                    and isinstance(job["started_at"], str) and isinstance(job["log"], list)
                    and all(isinstance(s["name"], str) for s in job["steps"])}
        except (OSError, ValueError, KeyError, TypeError):
            return {}
        for job in jobs.values():
            if job["state"] == "running":
                for step in job["steps"]:
                    if step.get("state") == "running":
                        step["state"] = "failed"
                job.update(state="failed", finished_at=self._now(), error={
                    "code": "interrupted", "message": "The app restarted before this was finished"})
        return jobs

    def _now(self) -> str:
        return datetime.fromtimestamp(self._clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _save(self) -> None:
        try:
            write_private_json(self._file, list(self._last.values()))
        except OSError as err:
            log.error("cannot save the jobs: %s", type(err).__name__)

    def _change(self, data: dict, change: Callable[[dict], object]) -> None:
        with self._lock:
            change(data)
            self._save()

    def _running(self) -> Optional[dict]:
        return next((j for j in self._last.values() if j["state"] == "running"), None)

    def attach(self, kind: str) -> Optional[dict]:
        """The running job of this kind. Another kind that is running raises Busy."""
        with self._lock:
            return self._attach(kind)

    def _attach(self, kind: str) -> Optional[dict]:
        job = self._running()
        if job is not None and job["kind"] != kind:
            raise Busy(f"Wait until this is finished: {job['kind']}", job=job["id"])
        return None if job is None else {**_copy(job), "attached": True}

    def start(self, kind: str, steps: tuple[str, ...], work: Callable[[Job], str], *,
              secrets: tuple[str, ...] = ()) -> dict:
        """Run `work(job)`, which returns "succeeded" or "partial" or raises JobFailed."""
        with self._lock:
            running = self._attach(kind)
            if running is not None:
                return running
            data = {"id": f"j-{random.token_hex(4)}", "kind": kind, "state": "running",
                    "steps": [{"name": s, "state": "pending", "detail": ""} for s in steps],
                    "error": None, "result": None, "started_at": self._now(), "finished_at": None, "log": []}
            self._last.pop(kind, None)
            self._last[kind] = data  # the newest is last, also after a restart
            self._save()
        log.info("job %s started: %s", data["id"], kind)
        self._spawn(self._run, Job(self, data, secrets), work)
        with self._lock:
            return {**_copy(data), "attached": False}

    def _run(self, job: Job, work: Callable[[Job], str]) -> None:
        state, error = "failed", None
        try:
            state = work(job)
        except JobFailed as err:
            error = {"code": err.code, "message": job.clean(err.message)}
        except Exception as err:  # never leave the job "running"; the message could hold anything
            error = {"code": "failed", "message": type(err).__name__}
        finally:
            def end(data: dict) -> None:
                data.update(state=state, error=error, finished_at=self._now())
            self._change(job._data, end)
            log.info("job %s %s%s", job._data["id"], state, f": {error['code']}" if error else "")

    def get(self, job_id: str) -> Optional[dict]:
        with self._lock:
            return next((_copy(j) for j in self._last.values() if j["id"] == job_id), None)

    def latest(self) -> Optional[dict]:
        """The job started last, running or not. Without its log, which can be long."""
        with self._lock:
            job = next(reversed(self._last.values()), None)
            return None if job is None else {k: v for k, v in _copy(job).items() if k != "log"}


def _copy(job: dict) -> dict:
    return json.loads(json.dumps(job))
