#!/usr/bin/env python3
"""Prepare the Nest Guard for having its power cable pulled: disarm it and prove it.

While armed, the Guard treats a pulled power cable (or being moved) as tampering
and sounds the alarm. While Off it does not. There is no known remote power-off
command, so "shutting down" means: disarm, then check that the Guard itself
reports Off, and keeps reporting it for a few seconds.

The Guard KEEPS RUNNING on its backup battery after you unplug it. Do not re-arm it.

Goes through Home Assistant because the app's Guard API is not exposed on the LAN.
Needs a long-lived access token of an admin user (HA profile page > Security).
Standard library only:

    export HA_URL=http://homeassistant.local:8123
    export HA_TOKEN=...
    python3 scripts/guard_shutdown.py            # asks for the passcode
    python3 scripts/guard_shutdown.py --no-code  # uses the integration's own user

Exit status: 0 = disarmed, safe to unplug; 1 = not confirmed, do NOT unplug.
"""
from __future__ import annotations

import argparse
import getpass
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

# The integration waits up to 60 s for a disarm (it may be resent after a reconnect).
COMMAND_TIMEOUT_S = 75.0
# Home Assistant's coordinator re-reads the app at most every 10 s when asked, and
# otherwise relies on pushed events. Holding longer than that forces a real re-read.
HOLD_S = 12.0
UNKNOWN = ("unavailable", "unknown")

FIND_PANELS = ("{{ integration_entities('secure_alarm_companion')"
               " | select('match', 'alarm_control_panel[.]') | list | tojson }}")
FIND_MAINS = ("{{ device_entities(device_id('%s')) | select('match', 'binary_sensor[.]')"
              " | select('is_state_attr', 'device_class', 'power') | list | tojson }}")


class ShutdownError(Exception):
    """The Guard is not confirmed safe to unplug."""


class HomeAssistant:
    def __init__(self, url: str, token: str):
        self._url, self._token = url.rstrip("/"), token

    def call(self, method: str, path: str, body: dict | None = None, timeout: float = 15.0) -> Any:
        req = urllib.request.Request(
            self._url + path, method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as err:
            with err:
                hint = " (is HA_TOKEN valid, and its user an admin?)" if err.code in (401, 403) else ""
                raise ShutdownError(f"Home Assistant answered {err.code} to {path}{hint}") from None
        except (OSError, ValueError, http.client.HTTPException) as err:
            raise ShutdownError(f"No usable answer from Home Assistant at {self._url}: {err}") from None

    def template(self, template: str) -> Any:
        return self.call("POST", "/api/template", {"template": template})

    def fresh_state(self, entity: str) -> str:
        """The state, after asking the integration to re-read the app (see HOLD_S)."""
        self.call("POST", "/api/services/homeassistant/update_entity", {"entity_id": [entity]})
        return self.call("GET", f"/api/states/{entity}")["state"]


def find_panel(ha: HomeAssistant) -> str:
    panels = ha.template(FIND_PANELS)
    if len(panels) != 1:
        raise ShutdownError(f"Expected one Guard alarm panel in Home Assistant, found {panels or 'none'}; "
                            "choose one with --entity")
    return panels[0]


def wait_disarmed(ha: HomeAssistant, panel: str, *, timeout: float, hold: float) -> None:
    """Return once the panel has been 'disarmed' in every reading for `hold` seconds."""
    deadline = time.monotonic() + timeout
    since: float | None = None
    while True:
        state = ha.fresh_state(panel)
        now = time.monotonic()
        if state != "disarmed":
            since = None
            if now >= deadline:
                raise ShutdownError(f"The Guard still reports '{state}', not 'disarmed'")
        elif since is None:
            since = now
        if since is not None and now - since >= hold:
            return
        time.sleep(0.5)


def shut_down(ha: HomeAssistant, panel: str | None, get_code, *,
              timeout: float = 20.0, hold: float = HOLD_S) -> None:
    panel = panel or find_panel(ha)
    state = ha.fresh_state(panel)
    print(f"{panel}: {state}")
    if state in UNKNOWN:
        raise ShutdownError("The Guard is offline or not set up, so its real state is not known. "
                            "Disarm it at its keypad instead")
    if state != "disarmed":
        body = {"entity_id": panel}
        if code := get_code():
            body["code"] = code
        print("Disarming...")
        try:
            ha.call("POST", "/api/services/alarm_control_panel/alarm_disarm", body, COMMAND_TIMEOUT_S)
        except ShutdownError as err:
            # The Guard can act on a command that was reported as failed: its state decides.
            # Never retried here: five wrong passcodes lock out remote disarming.
            print(f"Disarm command failed (wrong passcode, or the Guard did not answer): {err}")
    print(f"Checking that it stays disarmed for {hold:g} s...")
    wait_disarmed(ha, panel, timeout=timeout, hold=hold)

    mains = ha.template(FIND_MAINS % panel)
    if mains and ha.call("GET", f"/api/states/{mains[0]}")["state"] == "off":
        print("Note: the Guard is already running on its backup battery.")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default=os.environ.get("HA_URL", "http://homeassistant.local:8123"),
                   help="Home Assistant URL (default: $HA_URL, else %(default)s)")
    p.add_argument("--entity", help="the Guard's alarm_control_panel entity (default: found automatically)")
    p.add_argument("--no-code", action="store_true",
                   help="disarm without a passcode, if the integration allows it")
    args = p.parse_args(argv)
    token = os.environ.get("HA_TOKEN")
    if not token:
        p.error("set HA_TOKEN to a Home Assistant long-lived access token")

    def get_code() -> str:
        return "" if args.no_code else getpass.getpass("Guard passcode: ").strip()

    try:
        shut_down(HomeAssistant(args.url, token), args.entity, get_code)
    except (ShutdownError, KeyboardInterrupt, EOFError) as err:
        print(f"\nDO NOT UNPLUG: {err or type(err).__name__}", file=sys.stderr)
        return 1
    print("\nDISARMED: you can unplug the Guard now.\n"
          "It keeps running on its backup battery; it is not powered off. Do not re-arm it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
