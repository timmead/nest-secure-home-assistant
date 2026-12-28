"""The settings file for Detects, and what each Detect has accepted.

The Guard's file exists only during a push, because its presence starts one. Detects
connect whenever they wake, so theirs is always there once one is paired. It is also the
gateway's list of the Detects that may connect. It holds the app keys, never users or PINs.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

from .paths import Layout
from .provisioning import write_private_json
from .settings_push import for_gateway

log = logging.getLogger("sac.detects")

# What the gateway reads when it writes a Detect's traits (BuildDetectSettingsNotification).
TOP = ("epoch_key_hex", "master_key_physical_hex", "master_key_structure_hex", "master_key_control_hex",
       "motion_detection_enabled", "bypass_feature_enabled", "pet_rejection_enabled")
DETECT = ("node_id", "major_fixture_type", "minor_fixture_type", "where_id", "where_label", "fixture_label",
          "motion_enabled", "quiet_open_enabled", "pathlight_brightness")
OFFLINE = "detect_offline"


def _read(path: Any) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _rows(settings: dict) -> list[dict]:
    rows = settings.get("detects")
    return [d for d in rows if isinstance(d, dict) and d.get("node_id")] if isinstance(rows, list) else []


def _number(value: Any) -> int:
    return value if type(value) is int else 0


class DetectSettings:
    def __init__(self, layout: Layout, *, clock: Callable[[], float] = time.time):
        self._layout, self._clock = layout, clock

    def update(self, settings: dict, *, again: bool = False) -> None:
        """Write the file if the saved settings differ from it. `again` sends it in any case."""
        path, rows = self._layout.detect_settings_file, _rows(settings)
        if not rows and not path.exists():
            return  # but once written it stays, so that a removed Detect is no longer let in
        wanted = for_gateway({**{k: settings[k] for k in TOP if k in settings},
                              "detects": [{k: d[k] for k in DETECT if k in d} for d in rows]})
        current = _read(path)
        version = _number(current.pop("version", None))
        if version and current == wanted and not again:
            return
        try:
            # The version comes first: the gateway takes the first match of a key. It is a time, so
            # it also rises when the file was lost, and a Detect never sees an older one.
            write_private_json(path, {"version": max(int(self._clock()), version + 1), **wanted},
                               ensure_ascii=False)  # the gateway does not know escapes
        except OSError as err:
            log.error("cannot save the Detect settings: %s", type(err).__name__)

    def status(self, settings: dict) -> list[dict]:
        version = _number(_read(self._layout.detect_settings_file).get("version"))
        states = _read(self._layout.detects_state_file).get("detects")
        states = states if isinstance(states, dict) else {}
        out = []
        for d in _rows(settings):
            node = str(d["node_id"]).lower()
            seen = states.get(node)
            seen = seen if isinstance(seen, dict) else {}
            state, reason = "pending", None
            if version and _number(seen.get("sac_settings_acked")) >= version:
                state = "delivered"
            elif version and seen.get("sac_settings_refused") == version:
                state = "refused"
            elif seen.get("counter_sub_confirmed") is not True:
                reason = OFFLINE
            name = " ".join(str(d[k]) for k in ("where_label", "fixture_label") if d.get(k))
            out.append({"id": node, "name": name or node, "state": state, "reason": reason})
        return out
