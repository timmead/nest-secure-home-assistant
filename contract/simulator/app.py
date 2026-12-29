"""The whole app in one process, with a simulated Guard: the backend for iOS development.

The controller, its commands and the Guard API are the app's own code. Only what needs
hardware is replaced: the child processes that talk Weave, the PKI and the tunnel. The Guard
answers settings as told by `SimGateway.set_push`.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
import zlib
from functools import partial
from pathlib import Path

from . import fixtures
from .harness import CONTROLLER_DIR, REPO_ROOT, load_upstream_api
from .sim_gateway import SimGateway, atomic_write_json

FABRIC_ID = "0011223344556677"
HOST = "192.0.2.10"  # documentation address: never a real machine
BAD_ENTRY_KEY = "BADKEY"  # enrolling or pairing with it fails


def _start(server, name: str) -> None:
    threading.Thread(target=server.serve_forever, name=name, daemon=True).start()


class AppSimulator:
    def __init__(self, workdir: Path, port: int = 0, controller_port: int = 0, exit_delay_s: float = 0.5,
                 empty: bool = False, enrol_s: float = 0.2, ingress: bool = False):
        load_upstream_api()  # also makes sac_controller importable
        from sac_controller.paths import Layout
        self.layout = Layout(workdir)
        self._ports, self._empty, self._enrol_s = (port, controller_port), empty, enrol_s
        self._ingress = ingress  # let a browser on this computer open the app's page
        for path in (self.layout.state_dir, self.layout.accounts_dir, self.layout.sac_dir):
            path.mkdir(parents=True, exist_ok=True)
        self.gateway = SimGateway(self.layout.state_dir, self.layout.accounts_dir, exit_delay_s,
                                  counter=0, push_file=self.layout.gateway_settings_file,
                                  detect_settings_file=self.layout.detect_settings_file)
        self._stop = threading.Event()

    # -- what needs hardware in the real app --

    def _enrol_child(self, guard_ip: str, entry_key: str) -> tuple[int, str]:
        time.sleep(self._enrol_s)
        ok = entry_key != BAD_ENTRY_KEY
        if ok:
            self.gateway.connect()
        return (0 if ok else 1), "simulated enrolment\n" + json.dumps(
            {"ok": ok, "stage": "bound" if ok else "connect", "error": None if ok else "Wrong Entry Key"})

    def _detect_child(self, entry_key: str):
        """Each key is a Detect of its own, so pairing it again finds the same one."""
        for step in ("connect", "find", "join", "register"):
            yield json.dumps({"step": step})
            time.sleep(self._enrol_s)
            if step == "find" and entry_key == BAD_ENTRY_KEY:
                yield json.dumps({"ok": False, "error": "Timeout"})
                return
        node = f"18b43000{zlib.crc32(entry_key.encode()):08x}"
        self.gateway.add_detect(node)
        yield json.dumps({"registered": node})
        yield json.dumps({"ok": True, "node_id": node})

    @staticmethod
    def _secret_child(guard_ip: str, guard_node_id: str) -> tuple[int, str]:
        return 0, json.dumps({"ok": True, "fabric_secret_hex": "aa" * 36})

    @staticmethod
    def _stage(layout) -> None:
        from sac_controller import staging
        for path in staging.staged_files(layout):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    def _health(self) -> dict | None:
        try:
            with urllib.request.urlopen(self.base_url + "/api/v1/health", timeout=3) as resp:
                return json.loads(resp.read())
        except (OSError, ValueError):
            return None

    def _seed(self) -> None:
        """An enrolled Guard whose setup is finished."""
        from sac_controller import provisioning
        self._stage(self.layout)
        provisioning.save(self.layout, provisioning.Provisioning(fixtures.GUARD_NODE_ID, FABRIC_ID, HOST))
        provisioning.mark_enrolled(self.layout)
        self.gateway.provision(report=False)
        atomic_write_json(self.layout.settings_file, {**fixtures.settings(), "users": [
            {"id": "user_1", "dict_key": 1, "user_id": fixtures.GUARD_NODE_ID, "name": "Owner",
             "role": "Owner", "pin": fixtures.OWNER_PIN, "user_enabled": True}]})

    # -- the app --

    def start(self) -> None:
        from sac_controller import api_launcher
        from sac_controller.alarm import Alarm
        from sac_controller.commands import Commands
        from sac_controller.controller import Controller
        from sac_controller.detects import Detects
        from sac_controller.enrolment import Enrolment
        from sac_controller.finish_setup import FinishSetup, _read_json, ready_target
        from sac_controller.guard_api import GuardApi
        from sac_controller.guard_options import GuardOptions
        from sac_controller.home import Home
        from sac_controller.jobs import Hardware, Jobs
        from sac_controller.options import Options
        from sac_controller.outbox import Outbox, make_gate
        from sac_controller.people import People
        from sac_controller.rooms import Rooms
        from sac_controller.server import make_server
        from sac_controller.settings_push import GatewayPush
        from sac_controller.tags import Tags, within_limits

        layout = self.layout
        self.gateway.seed(empty=True)
        if not self._empty:
            self._seed()
        self._api, self._ctx = api_launcher.build_server(
            layout, host="127.0.0.1", port=self._ports[0],
            upstream_dir=REPO_ROOT / ".upstream/server/owner-service", enrollment_dir=CONTROLLER_DIR,
            fabric_secret_runner=self._secret_child)
        self.base_url = f"http://127.0.0.1:{self._api.server_address[1]}"
        self.token = self._ctx.token
        self.gateway.start()
        _start(self._api, "sim-api")
        api = GuardApi(self.base_url, lambda: self.token)
        if not self._empty:
            api.put_guard_options({})  # upstream completes the seeded file as it does its own
            self.gateway.connect()  # after the API starts: older reports may be out of date
        self._controller = Controller(
            layout, options_loader=lambda: Options(HOST, "info"), generate_pki=lambda *a: None,
            stage=self._stage, read_tunnel=lambda: "", api_health=self._health,
            tunnel_grace_s=float("inf"))
        hardware, jobs = Hardware(), Jobs(layout)
        quick = lambda seconds: time.sleep(min(seconds, 0.05))  # noqa: E731
        push = GatewayPush(layout, read_state=partial(_read_json, layout.state_file), sleep=quick)
        read_settings = partial(_read_json, layout.settings_file)
        rooms = Rooms(layout, read_settings=read_settings)
        outbox = Outbox(layout, push, read_settings=lambda: within_limits(rooms.applied(read_settings())),
                        target=partial(ready_target, layout), hardware=hardware,
                        mono=lambda: time.monotonic() * 20, sleep=quick,  # its waits, 20 times faster
                        gate=make_gate(layout, push, api, hardware))
        self._people = People(layout, api, outbox, ready=lambda: ready_target(layout) is not None,
                              read_settings=partial(_read_json, layout.settings_file))
        commands = Commands(
            controller=self._controller, jobs=jobs, outbox=outbox,
            enrolment=Enrolment(layout, jobs, hardware, run_child=self._enrol_child),
            setup=FinishSetup(layout, api, jobs, hardware, timezone=lambda: "UTC", outbox=outbox, sleep=quick),
            options=GuardOptions(api, ready=lambda: ready_target(layout) is not None),
            people=self._people, rooms=rooms,
            detects=Detects(api, jobs, hardware, outbox, rooms, ready=partial(ready_target, layout),
                            read_settings=read_settings, run_child=self._detect_child, sleep=quick),
            tags=Tags(api, self._people, outbox, ready=partial(ready_target, layout), read_settings=read_settings),
            alarm=Alarm(api, self._people, read_settings=partial(_read_json, layout.settings_file)),
            home=Home(api, rooms))
        self._server = make_server(
            self._controller, host="127.0.0.1", port=self._ports[1], token_reader=lambda: self.token,
            commands=commands, outbox=outbox,
            **({"ingress_peers": frozenset({"127.0.0.1"})} if self._ingress else {}))
        self.controller_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        _start(self._server, "sim-controller")
        threading.Thread(target=outbox.run_forever, name="sim-outbox", daemon=True).start()
        self._thread = threading.Thread(target=self._refresh, name="sim-refresh", daemon=True)
        self._thread.start()

    def _refresh(self) -> None:
        while not self._stop.is_set():
            try:
                self._controller.refresh()
                self._people.tick()
            except Exception:
                logging.getLogger("sim").exception("refresh failed")
            self._stop.wait(0.2)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._ctx.stop()
        for server in (self._server, self._api):
            server.shutdown()
            server.server_close()
        self.gateway.stop()
