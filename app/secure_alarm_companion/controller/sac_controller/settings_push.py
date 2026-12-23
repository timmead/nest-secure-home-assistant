"""Send the Guard's settings in stages, rolling back at the first refusal.

Pushing every trait at once broke the Guard's subscription on real hardware, so
the controller writes the gateway's settings file once per stage with a
`sac_push_traits` allowlist, waits for the gateway's recorded outcome for that
exact data version, and removes the file again. The settings file holds the
fabric secret, app keys and PINs: nothing from it is logged or returned.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from .paths import Layout
from .provisioning import fsync_dir

log = logging.getLogger("sac.settings_push")

STAGES: tuple[tuple[str, Optional[str]], ...] = (
    ("setup_complete", "00001401"),
    ("app_keys", "00001401,0000001d"),
    ("passcodes", "00001401,0000001d,00000e01,00000d02"),
    ("all", None),
)
ACK_OK = ("0x00000000", "0x0000")
LIVE_WAIT_S = 300
ACK_WAIT_S = 30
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


def is_live(state: dict, now: float) -> bool:
    """Mirror upstream's _is_subscription_fresh, plus the gateway's own confirmation."""
    if not isinstance(state, dict) or state.get("counter_sub_confirmed") is not True:
        return False
    parsed = [dt for dt in (_parse_utc(state.get(k)) for k in
                            ("last_notify_utc", "last_keepalive_utc", "subscribed_at_utc")) if dt]
    if not parsed:
        return False
    return max(0.0, now - max(parsed).timestamp()) <= STALE_S


def _write_atomic(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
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
    removed = remove_gateway_file(layout)
    if removed:
        log.info("removed a leftover gateway settings file")
    return removed


def write_gateway_file(layout: Layout, settings: dict, traits: Optional[str], version: int) -> None:
    doc = dict(settings)
    doc["version"] = int(version)
    if traits is not None:
        doc["sac_push_traits"] = traits
    _write_atomic(layout.gateway_settings_file, json.dumps(doc))


def load_result(layout: Layout) -> dict:
    try:
        data = json.loads(layout.push_result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class SettingsPush:
    def __init__(self, layout: Layout, *, read_settings: Callable[[], dict],
                 read_state: Callable[[], dict], clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep):
        self._layout = layout
        self._read_settings = read_settings
        self._read_state = read_state
        self._clock = clock
        self._sleep = sleep

    def _state(self) -> dict:
        try:
            state = self._read_state()
        except Exception:  # a missing or half-written state file means "not live"
            return {}
        return state if isinstance(state, dict) else {}

    def _wait_live(self, limit: float) -> bool:
        deadline = self._clock() + limit
        while True:
            if is_live(self._state(), self._clock()):
                return True
            if self._clock() >= deadline:
                return False
            self._sleep(POLL_S)

    def run(self, on_progress: Callable[[list], None] = lambda s: None) -> dict:
        stages = [{"stage": name, "state": "pending", "detail": ""} for name, _ in STAGES]
        result = {"stages": stages, "accepted": None, "live_after": None}

        def progress():
            on_progress([dict(s) for s in stages])

        def finish() -> dict:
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
        if not self._wait_live(LIVE_WAIT_S):
            stages[0].update(state="not_live", detail="The Guard is not connected")
            skip_rest(1)
            return finish()

        last_version = 0
        for i, (name, traits) in enumerate(STAGES):
            version = max(int(self._clock()), last_version + 1)
            last_version = version
            try:
                write_gateway_file(self._layout, settings, traits, version)
                verdict, detail = self._await_verdict(version)
            finally:
                remove_gateway_file(self._layout)
            stages[i].update(state=verdict, detail=detail)
            log.info("settings push stage %s: %s", name, verdict)
            if verdict != "accepted":
                skip_rest(i + 1)
                progress()
                result["live_after"] = self._wait_live(RECOVER_WAIT_S)
                return finish()
            result["accepted"] = name
            progress()
        return finish()

    def _await_verdict(self, version: int) -> tuple[str, str]:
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
