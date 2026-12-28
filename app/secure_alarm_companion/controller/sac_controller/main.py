"""Controller process: lifecycle loop, ingress server, discovery."""
from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from functools import partial
from pathlib import Path
from typing import Any, Callable, Optional

from . import discovery, guard_logs, host_address, staging
from .alarm import Alarm
from .arm_history import ArmHistory
from .commands import Commands
from .controller import Controller
from .detects import Detects
from .disarm_job import DisarmJobs
from .enrolment import Enrolment
from .finish_setup import FinishSetup, _read_json, ready_target
from .guard_api import GuardApi, fetch_timezone
from .guard_options import GuardOptions
from .ha_client import HaClient, call_service, open_websocket
from .home import Home
from .init_data import read_token
from .jobs import Hardware, Jobs
from .lock_links import LinkStore, LockLink
from .lock_notify import Notifier
from .options import DEFAULT_OPTIONS_FILE, load_options
from .outbox import Outbox, make_gate
from .paths import Layout
from .people import People
from .rooms import Rooms
from .server import make_server
from .settings_push import GatewayPush, safe_cleanup
from .tags import Tags, within_limits

GUARD_API_URL = "http://127.0.0.1:8420"
API_HEALTH_URL = "http://127.0.0.1:8420/api/v1/health"
INGRESS_PORT = 8099
PKI_SCRIPT = Path("/opt/sac/upstream/owner-service/create_owner_pki_v2.py")
ENROLLMENT_DIR = Path("/opt/nest-guard-enrollment")
WEAVE_TOOL = "/usr/local/bin/weave"
OBSERVE_S = 1.0  # how often the arm state is read while a lock is linked
log = logging.getLogger("sac")


def read_tunnel() -> str:
    proc = subprocess.run(["ip", "-6", "addr", "show", "dev", "service-tun0"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False)
    return proc.stdout if proc.returncode == 0 else ""


def api_health() -> dict | None:
    try:
        with urllib.request.urlopen(API_HEALTH_URL, timeout=3) as resp:
            body = json.loads(resp.read())
    except (OSError, ValueError, http.client.HTTPException) as err:
        if isinstance(err, urllib.error.HTTPError):
            err.close()
        return None
    return body if isinstance(body, dict) else None


def refresh_once(controller: Controller) -> None:
    try:
        controller.refresh()
    except Exception:
        log.exception("refresh failed; the lifecycle loop continues")


def tick_people(people: People) -> None:
    try:
        people.tick()
    except Exception as err:  # never the message: users hold PINs
        log.error("following Home Assistant's users failed: %s", type(err).__name__)


def observe_arm_state(api: GuardApi, history: ArmHistory, links: LinkStore, *,
                      clock: Callable[[], float], sleep: Callable[[float], Any]) -> None:
    """Keep the arming history up to date: a disarm is decided from it."""
    failing = False
    while True:
        try:
            if links.links():
                state = api.arm_state()
                now = clock()  # after the answer: the counter is not known to be older
                history.observe(state, now)
            failing = False
        except Exception as err:
            if not failing:
                log.warning("cannot watch the arm state: %s", type(err).__name__)
            failing = True
        sleep(OBSERVE_S)


def start_lock_link(layout: Layout, supervisor_token: Optional[str], api: GuardApi, *,
                    connect: Callable[[], Any] = open_websocket,
                    send: Optional[Callable[[str, str, dict], Any]] = None,
                    clock: Callable[[], float] = time.time,
                    sleep: Callable[[float], Any] = time.sleep) -> Optional[LockLink]:
    """Build the lock link and start its threads. None without a Supervisor token."""
    if not supervisor_token:
        return None
    store = LinkStore(layout.lock_links_file)
    history = ArmHistory(layout.arm_history_file)
    jobs = DisarmJobs(layout.pending_disarm_file, history, api, clock=clock)
    # The client and the lock link call each other; nothing does until the threads run.
    client = HaClient(supervisor_token, connect=connect, sleep=sleep,
                      on_event=lambda event: link.on_event(event),
                      on_connected=lambda: link.on_connected())
    notifier = Notifier(jobs, store, send or partial(call_service, supervisor_token), client.call)
    link = LockLink(store, jobs, call=client.call, status=client.status, clock=clock)
    for name, target in (
            ("lock-ha", client.run_forever),
            ("lock-disarm", jobs.run_forever),
            ("lock-notify", partial(notifier.run_forever, sleep=sleep)),
            ("lock-observe", partial(observe_arm_state, api, history, store,
                                     clock=clock, sleep=sleep)),
            ("lock-catch-up", link.catch_up_forever)):
        threading.Thread(target=target, name=name, daemon=True).start()
    return link


def main() -> int:
    options_file = Path(os.environ.get("SAC_OPTIONS_FILE", str(DEFAULT_OPTIONS_FILE)))
    level = load_options(options_file).log_level.upper()
    logging.basicConfig(stream=sys.stdout, level=getattr(logging, level, logging.INFO),
                        format="[sac] %(levelname)s %(name)s: %(message)s")
    layout = Layout.from_env()
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")

    def detect_host() -> str | None:
        if not supervisor_token:
            return None  # outside the Supervisor (container.sh): only the override applies
        return host_address.pick_ipv4(host_address.fetch_network_info(supervisor_token) or {})

    controller = Controller(
        layout,
        options_loader=partial(load_options, options_file),
        generate_pki=partial(staging.generate_pki, pki_script=PKI_SCRIPT, weave_tool=WEAVE_TOOL,
                             run=staging.subprocess_runner),
        stage=partial(staging.stage, enrollment_dir=ENROLLMENT_DIR, run=staging.subprocess_runner),
        read_tunnel=read_tunnel,
        api_health=api_health,
        detect_host=detect_host,
    )
    token = partial(read_token, layout.token_file)
    push = GatewayPush(layout, read_state=partial(_read_json, layout.state_file))
    hardware, jobs = Hardware(), Jobs(layout)
    read_settings = partial(_read_json, layout.settings_file)
    rooms = Rooms(layout, read_settings=read_settings)
    outbox = Outbox(layout, push, read_settings=lambda: within_limits(rooms.applied(read_settings())),
                    target=partial(ready_target, layout), hardware=hardware,
                    gate=make_gate(layout, push, GuardApi(GUARD_API_URL, token, timeout=3.0), hardware))
    people = People(layout, GuardApi(GUARD_API_URL, token), outbox,
                    ready=lambda: ready_target(layout) is not None,
                    read_settings=partial(_read_json, layout.settings_file))
    commands = Commands(
        controller=controller, jobs=jobs, outbox=outbox,
        enrolment=Enrolment(layout, jobs, hardware),
        setup=FinishSetup(layout, GuardApi(GUARD_API_URL, token), jobs, hardware,
                          timezone=lambda: fetch_timezone(supervisor_token), outbox=outbox),
        options=GuardOptions(GuardApi(GUARD_API_URL, token), ready=lambda: ready_target(layout) is not None),
        people=people, rooms=rooms,
        detects=Detects(GuardApi(GUARD_API_URL, token), jobs, hardware, outbox, rooms,
                        ready=partial(ready_target, layout), read_settings=read_settings),
        tags=Tags(GuardApi(GUARD_API_URL, token), people, outbox, ready=partial(ready_target, layout),
                  read_settings=read_settings),
        alarm=Alarm(GuardApi(GUARD_API_URL, token), people,
                    read_settings=partial(_read_json, layout.settings_file)),
        home=Home(GuardApi(GUARD_API_URL, token, timeout=5.0), rooms))
    try:
        lock_link = start_lock_link(layout, supervisor_token, GuardApi(GUARD_API_URL, token))
    except Exception as err:  # the rest of the app works without it
        log.error("cannot start the lock link: %s", type(err).__name__)
        lock_link = None
    server = make_server(controller, host="0.0.0.0", port=INGRESS_PORT, token_reader=token,
                         commands=commands,
                         guard_logs=partial(guard_logs.build_zip, layout), lock_link=lock_link,
                         outbox=outbox)
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()

    if supervisor_token:
        threading.Thread(
            target=discovery.announce_forever, name="discovery", daemon=True,
            args=(lambda: discovery.build_config(host=socket.gethostname(), token=token()),),
            kwargs=dict(supervisor_url="http://supervisor", supervisor_token=supervisor_token,
                        api_ready=lambda: api_health() is not None),
        ).start()
    else:
        log.warning("SUPERVISOR_TOKEN not set; not announcing discovery")

    safe_cleanup(layout, lambda: False)  # before the outbox starts, or it could remove its file
    layout.push_result_file.unlink(missing_ok=True)  # written by 0.5.3 and older
    threading.Thread(target=outbox.run_forever, name="outbox", daemon=True).start()
    while True:
        safe_cleanup(layout, push.running)
        refresh_once(controller)
        tick_people(people)
        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
