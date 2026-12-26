"""The Guard's options, with what each may be set to.

Upstream rounds a value that is not allowed to the nearest one. Here it is refused, so that
nobody sees something other than what was saved. The allowed values are compared with
upstream's own in tests/app/test_guard_options.py.
"""
from __future__ import annotations

import hashlib
import json
import threading
from typing import Any

from .controller import Conflict, InvalidRequest, NotReady, ProvisionError
from .guard_api import GuardApi, GuardApiError

EXIT_S = (0, 10, 15, 30, 45, 60, 120, 180, 300)
ENTRY_S = (0, 15, 30, 45, 60, 120, 180, 300)
ROOMS = {
    0: "Entryway", 1: "Basement", 2: "Hallway", 3: "Den", 4: "Attic", 5: "Master Bedroom", 6: "Downstairs",
    7: "Garage", 8: "Kids Room", 9: "Bathroom", 10: "Kitchen", 11: "Family Room", 12: "Living Room",
    13: "Bedroom", 14: "Office", 15: "Upstairs", 16: "Dining Room", 22: "Shed",
}
_SWITCH: dict[str, Any] = {"type": "boolean"}
FIELDS: dict[str, dict] = {
    "exit_allowance_sec": {"type": "choice", "choices": list(EXIT_S)},
    "prealarm_home_sec": {"type": "choice", "choices": list(ENTRY_S)},
    "prealarm_away_sec": {"type": "choice", "choices": list(ENTRY_S)},
    "arming_requires_auth": _SWITCH,
    "motion_detection_enabled": _SWITCH,
    "home_motion_enabled": _SWITCH,
    "away_motion_enabled": _SWITCH,
    "pet_rejection_enabled": _SWITCH,
    "bypass_feature_enabled": _SWITCH,
    "microphone_enabled": _SWITCH,
    "home_glass_break_enabled": {"type": "boolean", "requires": "microphone_enabled"},
    "away_glass_break_enabled": {"type": "boolean", "requires": "microphone_enabled"},
    "where_id": {"type": "choice", "choices": list(ROOMS),
                 "labels": {str(k): v for k, v in ROOMS.items()}},
}


class Unreachable(ProvisionError):
    status, code = 502, "failed"


def _allowed(name: str, value: Any) -> bool:
    field = FIELDS[name]
    if field["type"] == "boolean":
        return type(value) is bool
    return type(value) is int and value in field["choices"]


class GuardOptions:
    def __init__(self, api: GuardApi, *, ready):
        self._api, self._ready = api, ready
        self._lock = threading.Lock()  # compare and write as one: two clients may save at once

    def _read(self) -> dict:
        if not self._ready():
            raise NotReady("Finish setup first")
        try:
            saved = self._api.guard_options()
        except GuardApiError as err:
            raise Unreachable(err.message) from None
        return {name: saved.get(name) for name in FIELDS}

    @staticmethod
    def _answer(values: dict) -> dict:
        revision = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:16]
        return {"revision": revision, "values": values, "fields": FIELDS}

    def get(self) -> dict:
        return self._answer(self._read())

    def set(self, revision: str, values: dict) -> dict:
        for name, value in values.items():
            if name not in FIELDS:
                raise InvalidRequest("There is an option this app does not have", field="values")
            if not _allowed(name, value):
                raise InvalidRequest(f"{name} cannot have this value", field=name)
        with self._lock:
            current = self._answer(self._read())
            if revision != current["revision"]:
                raise Conflict("The options were changed in the meantime. Check them and save again.")
            after = {**current["values"], **values}
            for name in values:
                needs = FIELDS[name].get("requires")
                if needs and values[name] and not after[needs]:
                    raise InvalidRequest(f"{name} needs {needs}", field=name)
            if values:
                try:
                    self._api.put_guard_options(values)
                except GuardApiError as err:
                    raise Unreachable(err.message) from None
            return self._answer(self._read())
