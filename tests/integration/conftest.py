"""Integration test fixtures: upstream's real API behind the simulator, in a subprocess.

A subprocess, not a thread: the Home Assistant harness fails tests that leave
threads behind. Sockets must be enabled (socket_enabled) before any is opened.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.secure_alarm_companion.const import CONF_CONTROLLER_PORT, CONF_TOKEN, DOMAIN

REPO = Path(__file__).resolve().parents[2]
OWNER_PIN = "5566"  # contract/simulator/fixtures.py


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class Sim:
    host: str
    port: int
    token: str = field(repr=False)
    control_url: str
    proc: subprocess.Popen
    log: object = field(default=None, repr=False)
    controller_port: int | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _post(self, path: str, body: dict) -> None:
        req = urllib.request.Request(self.control_url + path, data=json.dumps(body).encode(),
                                     method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read())
        assert payload == {"ok": True}, payload

    async def control(self, hass, path: str, **body) -> None:
        await hass.async_add_executor_job(self._post, path, body)

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        if self.log is not None and not self.log.closed:
            self.log.close()


def _start(tmp_path: Path, *, empty: bool, whole_app: bool = False) -> Sim:
    port, cport = _free_port(), _free_port()
    workdir = tmp_path / "sim"
    log = open(tmp_path / "sim.log", "w")  # a file, never a pipe: a full pipe would block the sim
    cmd = [sys.executable, "-u", "-m", "contract.simulator", "--port", str(port),
           "--control-port", str(cport), "--exit-delay", "0.5", "--workdir", str(workdir)]
    if empty:
        cmd.append("--empty")
    controller_port = _free_port() if whole_app else None
    if whole_app:
        cmd += ["--controller-port", str(controller_port)]
    proc = subprocess.Popen(cmd, cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=1):
                    break
            except (OSError, urllib.error.URLError):
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("simulator did not start:\n" + (tmp_path / "sim.log").read_text())
                time.sleep(0.1)
        while whole_app:  # this port opens last, once the simulated Guard is connected
            try:
                socket.create_connection(("127.0.0.1", controller_port), timeout=1).close()
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("simulator did not start:\n" + (tmp_path / "sim.log").read_text())
                time.sleep(0.1)
        token = (workdir / ("owner-service-v2" if whole_app else "") / "accounts" / "api-token").read_text().strip()
    except BaseException:
        proc.kill()
        proc.wait(5)
        log.close()
        raise
    return Sim("127.0.0.1", port, token, f"http://127.0.0.1:{cport}", proc, log, controller_port)


@pytest.fixture
def sim(socket_enabled, tmp_path):
    s = _start(tmp_path, empty=False)
    yield s
    s.stop()


@pytest.fixture
def empty_sim(socket_enabled, tmp_path):
    s = _start(tmp_path, empty=True)
    yield s
    s.stop()


@pytest.fixture
def app_sim(socket_enabled, tmp_path, request):
    """The whole app, after setup, or before it with indirect parameter "empty"."""
    s = _start(tmp_path, empty=getattr(request, "param", None) == "empty", whole_app=True)
    yield s
    s.stop()


def make_entry(s: Sim, *, options: dict | None = None, **extra) -> MockConfigEntry:
    if s.controller_port:
        extra = {CONF_CONTROLLER_PORT: s.controller_port, **extra}
    return MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, title="Secure Alarm Companion",
                           data={"host": s.host, "port": s.port, CONF_TOKEN: s.token, **extra},
                           options=options or {})


@pytest.fixture
def mock_entry(sim) -> MockConfigEntry:
    return make_entry(sim)


async def wait_for(hass, predicate, timeout: float = 10.0):
    """Let the event loop run until predicate() is truthy (real time: the simulator is real)."""
    import asyncio
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await hass.async_block_till_done()
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met in time")
