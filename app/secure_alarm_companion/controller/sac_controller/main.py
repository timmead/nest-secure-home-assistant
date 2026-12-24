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

from . import discovery, guard_logs, host_address, staging
from .controller import Controller
from .enrolment import Enrolment
from .finish_setup import FinishSetup, _read_json
from .guard_api import GuardApi, fetch_timezone
from .init_data import read_token
from .options import DEFAULT_OPTIONS_FILE, load_options
from .paths import Layout
from .server import make_server
from .settings_push import SettingsPush, safe_cleanup

GUARD_API_URL = "http://127.0.0.1:8420"
API_HEALTH_URL = "http://127.0.0.1:8420/api/v1/health"
INGRESS_PORT = 8099
PKI_SCRIPT = Path("/opt/sac/upstream/owner-service/create_owner_pki_v2.py")
ENROLLMENT_DIR = Path("/opt/nest-guard-enrollment")
WEAVE_TOOL = "/usr/local/bin/weave"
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
    setup = FinishSetup(layout, GuardApi(GUARD_API_URL, token),
                        timezone=lambda: fetch_timezone(supervisor_token),
                        push_factory=lambda: SettingsPush(
                            layout, read_settings=partial(_read_json, layout.settings_file),
                            read_state=partial(_read_json, layout.state_file)))
    server = make_server(controller, host="0.0.0.0", port=INGRESS_PORT, token_reader=token,
                         enrolment=Enrolment(layout), setup=setup,
                         guard_logs=partial(guard_logs.build_zip, layout))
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

    safe_cleanup(layout, lambda: False)
    while True:
        safe_cleanup(layout, setup.push_running)
        refresh_once(controller)
        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
