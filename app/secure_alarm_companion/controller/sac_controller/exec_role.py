"""s6 entry point for one long-running service.

Runs as root only long enough to wait for provisioning, then execs setpriv,
which drops to the sac user before the service starts. Never exits while waiting,
because any exit of a longrun stops the container (spec §5.2).
"""
from __future__ import annotations

import os
import sys
import time
from typing import Callable, NoReturn

from . import provisioning, staging
from .paths import ROLES, Layout
from .provisioning import Provisioning
from .roles import guard_api_command, role_argv, role_env


def wait_for_provisioning(layout: Layout, role: str, *, sleep: Callable[[float], None] = time.sleep,
                          poll_s: float = 2.0) -> Provisioning:
    announced = False
    while True:
        record = provisioning.load(layout)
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
    print(f"[sac] starting {role}", flush=True)
    os.execvpe(cmd[0], cmd, env)


if __name__ == "__main__":
    main()
