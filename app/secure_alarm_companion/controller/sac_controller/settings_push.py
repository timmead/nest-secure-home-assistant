"""Send the Guard's settings in stages.

Pushing every trait at once broke the Guard's subscription on real hardware, so
the controller writes the gateway's settings file once per stage with a
`sac_push_traits` allowlist, waits for the gateway's recorded outcome for that
exact data version, and removes the file again.

The core stages build on each other and stop at the first one the Guard does
not accept. Each optional stage then sends the core traits plus one more; one
the Guard does not accept is recorded and skipped, and the push carries on once
the Guard is connected again. The settings file holds the fabric secret, app
keys and PINs: nothing from it is logged or returned.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from .paths import Layout
from .provisioning import fsync_dir

log = logging.getLogger("sac.settings_push")

CORE_STAGES: tuple[tuple[str, str], ...] = (
    ("setup_complete", "00001401"),
    ("app_keys", "00001401,0000001d"),
    ("passcodes", "00001401,0000001d,00000e01,00000d02"),
)
CORE_TRAITS = CORE_STAGES[-1][1]
# On the real Guard, sending these together with part 2 made it restart its
# subscription instead of answering, so each one goes on its own.
OPTIONAL_STAGES: tuple[tuple[str, str], ...] = (
    ("time_zone", "00001103"),
    ("arm_settings", "235a0304"),
    ("alarm_settings", "235a0302"),
    ("motion", "235a020b"),
    ("intrusion", "235a0212"),  # the gateway sends it as part 2, after the core traits
    ("detects", "00001301"),
    ("nest_tags", "00000e0f"),
    ("security_030c", "235a030c"),
    ("location", "235a2103"),  # only sent once the Guard or a Detect has a room set
    ("chimes", "235a0250"),  # one per paired Detect
)
# Never sent. 0x235a0802 is the Guard's built-in Google Assistant: the gateway
# would only ever send it switched off, Assistant cannot work without Google's
# servers, and on the real Guard it made the Guard restart its connection.
NEVER_SENT: tuple[str, ...] = ("235a0802",)
STAGES: tuple[tuple[str, str], ...] = CORE_STAGES + tuple(
    (name, f"{CORE_TRAITS},{trait}") for name, trait in OPTIONAL_STAGES)
ACK_OK = ("0x00000000", "0x0000")
LIVE_WAIT_S = 300
ACK_WAIT_S = 150  # 30 s per part; location and chimes span 1 + ceil(detects/4) parts
LOST_GRACE_S = 20
RECOVER_WAIT_S = 600
POLL_S = 2
STALE_S = 300  # upstream's STALE_THRESHOLD_SECONDS


def _parse_utc(ts) -> Optional[datetime]:
    if not isinstance(ts, str):
        return None
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def is_live(state: dict, now: float, since: Optional[float] = None) -> bool:
    """Mirror upstream's _is_subscription_fresh, plus the gateway's own confirmation.

    With `since`, the newest notify or keepalive must also be at or after that time.
    """
    if not isinstance(state, dict) or state.get("counter_sub_confirmed") is not True:
        return False
    parsed = [dt for dt in (_parse_utc(state.get(k)) for k in
                            ("last_notify_utc", "last_keepalive_utc", "subscribed_at_utc")) if dt]
    if not parsed:
        return False
    if since is not None:
        seen = [dt for dt in (_parse_utc(state.get(k)) for k in
                              ("last_notify_utc", "last_keepalive_utc")) if dt]
        if not seen or max(seen).timestamp() < since:
            return False
    return max(0.0, now - max(parsed).timestamp()) <= STALE_S


_file_lock = threading.Lock()  # a push writing the gateway file vs the cleanup unlinking it


def _write_atomic(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:  # closes fd even if fchmod fails
            os.fchmod(fh.fileno(), 0o600)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    fsync_dir(path.parent)


def remove_gateway_file(layout: Layout) -> bool:
    try:
        layout.gateway_settings_file.unlink()
    except FileNotFoundError:
        return False
    fsync_dir(layout.gateway_settings_file.parent)
    return True


def cleanup_gateway_file(layout: Layout, push_running: Callable[[], bool]) -> bool:
    """Remove a leftover gateway settings file unless a push is using it right now."""
    if push_running():
        return False
    with _file_lock:
        if push_running():  # re-check while holding the lock
            return False
        removed = remove_gateway_file(layout)
    if removed:
        log.info("removed a leftover gateway settings file")
    return removed


def safe_cleanup(layout: Layout, push_running: Callable[[], bool]) -> bool:
    """cleanup_gateway_file that never raises, so the controller loop keeps running."""
    try:
        return cleanup_gateway_file(layout, push_running)
    except Exception as err:
        log.warning("gateway settings cleanup failed: %s", type(err).__name__)
        return False


def clear_gateway_leftovers(layout: Layout) -> None:
    """Before the gateway starts: drop a stale settings file and stale temp files."""
    path = layout.gateway_settings_file
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    try:
        stale = list(path.parent.glob("." + path.name + ".*"))
    except OSError:
        return
    for tmp in stale:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def write_gateway_file(layout: Layout, settings: dict, traits: Optional[str], version: int) -> None:
    """Write the gateway's settings file; `traits` None means no allowlist (every trait)."""
    # The gateway's JSON parser takes the first occurrence of a key anywhere in the
    # text, so our keys come first and cannot be shadowed by anything in the settings.
    doc = {"version": int(version),
           **({"sac_push_traits": traits} if traits is not None else {}),
           **{k: v for k, v in settings.items() if k not in ("version", "sac_push_traits")}}
    _write_atomic(layout.gateway_settings_file, json.dumps(doc))


def load_result(layout: Layout) -> dict:
    try:
        data = json.loads(layout.push_result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class GatewayPush:
    """Sends one set of traits to the Guard and waits for its answer."""

    def __init__(self, layout: Layout, *, read_state: Callable[[], dict],
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        self._layout = layout
        self._read_state = read_state
        self._clock = clock
        self._sleep = sleep
        self._last_version = 0
        self._running = False

    def running(self) -> bool:
        return self._running

    def _state(self) -> dict:
        try:
            state = self._read_state()
        except Exception as exc:  # a missing or half-written state file means "not live"
            log.debug("state unreadable: %s", type(exc).__name__)
            return {}
        return state if isinstance(state, dict) else {}

    def live(self) -> bool:
        return is_live(self._state(), self._clock())

    def subscribed_at(self):
        return self._state().get("subscribed_at_utc")

    def _next_version(self, state: dict) -> int:
        """Above everything the gateway has used, even after the clock was set back."""
        push = state.get("settings_push")
        used = push.get("data_version") if isinstance(push, dict) else None
        self._last_version = max(int(self._clock()), self._last_version + 1,
                                 used + 1 if type(used) is int else 0)
        return self._last_version

    def send(self, settings: dict, traits: str) -> tuple[str, str]:
        """(verdict, detail). The caller has checked that the Guard is connected."""
        state = self._state()
        version = self._next_version(state)
        self._running = True
        try:
            with _file_lock:
                write_gateway_file(self._layout, settings, traits, version)
            return self._await_verdict(version, state.get("subscribed_at_utc"))
        finally:
            try:
                remove_gateway_file(self._layout)
            finally:
                self._running = False

    def _await_verdict(self, version: int, subscribed_at=None) -> tuple[str, str]:
        verdict, detail = self._gateway_verdict(version)
        if verdict == "no_reply":
            now_at = self._state().get("subscribed_at_utc")
            if subscribed_at is not None and now_at is not None and now_at != subscribed_at:
                return "resubscribed", "The Guard restarted its connection instead of answering"
        return verdict, detail

    def _gateway_verdict(self, version: int) -> tuple[str, str]:
        deadline = self._clock() + ACK_WAIT_S
        lost_since: Optional[float] = None
        while True:
            state = self._state()
            now = self._clock()
            push = state.get("settings_push")
            push = push if isinstance(push, dict) else {}
            if push.get("data_version") == version:
                ack = (push.get("ack_profile"), push.get("ack_code"))
                phase = str(push.get("phase") or "")
                if phase.endswith("-timeout"):
                    return "no_reply", "No answer from the Guard"
                if push.get("complete") is True and ack == ACK_OK:
                    return "accepted", ""
                if ack != ACK_OK and ack != (None, None):
                    return "refused", f"Guard answered {ack[0]}:{ack[1]}"
            if is_live(state, now):
                lost_since = None
            else:
                lost_since = now if lost_since is None else lost_since
                if now - lost_since > LOST_GRACE_S:
                    return "lost_subscription", "The Guard dropped its connection"
            if now >= deadline:
                return "no_reply", "No answer from the Guard"
            self._sleep(POLL_S)


class SettingsPush(GatewayPush):
    def __init__(self, layout: Layout, *, read_settings: Callable[[], dict],
                 read_state: Callable[[], dict], clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep):
        self._layout = layout
        self._read_settings = read_settings
        self._read_state = read_state
        self._clock = clock
        self._sleep = sleep

    def _wait_live(self, limit: float, since: Optional[float] = None) -> bool:
        deadline = self._clock() + limit
        while True:
            if is_live(self._state(), self._clock(), since):
                return True
            if self._clock() >= deadline:
                return False
            self._sleep(POLL_S)

    def run(self, on_progress: Callable[[list], None] = lambda s: None) -> dict:
        stages = [{"stage": name, "state": "pending", "detail": ""} for name, _ in STAGES]
        result = {"stages": stages, "accepted": None, "complete": False, "live_after": None}

        def progress():
            on_progress([dict(s) for s in stages])

        def finish() -> dict:
            result["complete"] = all(s["state"] == "accepted" for s in stages)
            result["finished_at"] = int(self._clock())
            _write_atomic(self._layout.push_result_file, json.dumps(result))
            progress()
            return result

        def skip_rest(start: int) -> None:
            for s in stages[start:]:
                s["state"] = "skipped"

        progress()
        settings = self._read_settings()
        if not settings:
            skip_rest(0)
            stages[0]["detail"] = "No settings saved yet"
            return finish()
        stages[0]["detail"] = "Waiting for the Guard to connect (up to 5 minutes)"
        progress()
        if not self._wait_live(LIVE_WAIT_S):
            stages[0].update(state="not_live", detail="The Guard is not connected")
            skip_rest(1)
            return finish()
        stages[0]["detail"] = ""

        last_version = 0
        for i, (name, traits) in enumerate(STAGES):
            # Wall-clock based so it exceeds the gateway's counter. A clock near the
            # epoch, or stepped backwards, would make every stage no_reply, which fails safe.
            version = max(int(self._clock()), last_version + 1)
            last_version = version
            subscribed_at = self._state().get("subscribed_at_utc")
            try:
                with _file_lock:
                    write_gateway_file(self._layout, settings, traits, version)
                verdict, detail = self._await_verdict(version, subscribed_at)
            finally:
                remove_gateway_file(self._layout)
            stages[i].update(state=verdict, detail=detail)
            log.info("settings push stage %s: %s", name, verdict)
            if verdict == "accepted":
                if i < len(CORE_STAGES):
                    result["accepted"] = name
                progress()
                continue
            progress()
            result["live_after"] = self._wait_live(RECOVER_WAIT_S, since=self._clock())
            if i < len(CORE_STAGES) or not result["live_after"]:
                skip_rest(i + 1)
                return finish()
        return finish()

