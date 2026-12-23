"""s6 entry point for one long-running service.

Runs as root while waiting for provisioning (it only polls files), then execs
setpriv, which drops to the sac user before the service starts. Never exits while
waiting, because any exit of a longrun stops the container (spec §5.2).
"""
from __future__ import annotations

import os
import sys
import time
from typing import Callable, NoReturn

from . import provisioning, staging
from .paths import ROLES, Layout
from .provisioning import CorruptRecord, Provisioning
from .settings_push import clear_gateway_leftovers
from .roles import guard_api_command, role_argv, role_env


def wait_for_provisioning(layout: Layout, role: str, *, sleep: Callable[[float], None] = time.sleep,
                          poll_s: float = 2.0) -> Provisioning:
    announced = False
    corrupt_reported = False
    while True:
        try:
            record = provisioning.load(layout)
        except CorruptRecord as err:
            if not corrupt_reported:
                print(f"[sac] {role}: the provisioning record is unreadable ({err}); waiting",
                      flush=True)
                corrupt_reported = True
            sleep(poll_s)
            continue
        if record is not None and staging.is_staged(layout):
            return record
        if not announced:
            print(f"[sac] {role}: waiting for the Guard to be provisioned", flush=True)
            announced = True
        sleep(poll_s)


def main(argv: list[str] | None = None) -> NoReturn:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] not in (*ROLES, "guard-api"):
        raise SystemExit(f"usage: exec_role {{{'|'.join((*ROLES, 'guard-api'))}}}")
    role = args[0]
    layout = Layout.from_env()
    if role == "guard-api":
        cmd, env = guard_api_command(layout)
    else:
        record = wait_for_provisioning(layout, role)
        cmd, env = role_argv(role, layout, record), role_env(role, layout, record)
    if role == "gateway":
        try:
            clear_gateway_leftovers(layout)
        except OSError as err:
            print(f"[sac] gateway: could not clear leftover settings files ({type(err).__name__})",
                  flush=True)
    print(f"[sac] starting {role}", flush=True)
    os.execvpe(cmd[0], cmd, env)


if __name__ == "__main__":
    main()
