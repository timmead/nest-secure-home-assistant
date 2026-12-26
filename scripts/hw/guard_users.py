"""Add, change and remove Guard users, for the hardware checks of the settings outbox.

Run it on the Home Assistant machine, for example in the Terminal & SSH app. It takes the
Guard API's address and token from the integration's saved entry and never prints them.
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DOMAIN = "secure_alarm_companion"


def connection(config: Path) -> tuple[str, str]:
    entries = json.loads((config / ".storage/core.config_entries").read_text())["data"]["entries"]
    data = next((e["data"] for e in entries if e["domain"] == DOMAIN), None)
    if data is None:
        sys.exit("The integration is not set up in Home Assistant")
    return f"http://{data['host']}:{data['port']}", data["token"]


def call(base: str, token: str, method: str, path: str, body: dict | None = None, pin: str = "") -> dict:
    req = urllib.request.Request(base + path, method=method,
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    if pin:
        req.add_header("X-Auth-Pin", pin)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as err:
        with err:
            sys.exit(f"HTTP {err.code}: {err.read().decode(errors='replace')[:200]}")


def ending_in(minutes: int) -> dict:
    now = time.localtime()
    start = now.tm_hour * 60 + now.tm_min
    if start + minutes >= 1440:
        sys.exit("Too close to midnight for this check")
    return {"mode": "scheduled", "days": [1, 2, 3, 4, 5, 6, 7], "start_min": 0, "end_min": start + minutes}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/config"), help="Home Assistant's config folder")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    add = sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--minutes", type=int, help="let the PIN work for this long only")
    for name in ("pin", "remove"):
        sub.add_parser(name).add_argument("id", help="as shown by list")
    args = parser.parse_args()
    base, token = connection(args.config)

    if args.action != "list":
        master = getpass.getpass("Master Passcode: ")
        if args.action == "remove":
            call(base, token, "DELETE", f"/api/v1/users/{args.id}", pin=master)
        elif args.action == "pin":
            call(base, token, "PUT", f"/api/v1/users/{args.id}", {"pin": getpass.getpass("New PIN: ")}, master)
        else:
            body = {"name": args.name, "role": "Guest", "pin": getpass.getpass("PIN for the new user: ")}
            if args.minutes:
                body["schedule"] = ending_in(args.minutes)
            call(base, token, "POST", "/api/v1/users", body, master)
        print("Saved at", time.strftime("%H:%M:%S"))
    for user in call(base, token, "GET", "/api/v1/users")["users"]:
        print(f"{user['id']:10} {user['name']:20} {'on' if user.get('enabled') else 'off'}")


if __name__ == "__main__":
    main()
