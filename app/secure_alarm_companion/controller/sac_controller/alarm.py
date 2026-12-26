"""Arm and disarm as a user of Home Assistant.

The integration passes on who is signed in. What that person may do is decided here, at the
moment of the command, and then the command goes through upstream's own route with the PIN of
whoever it is recorded for. So the command lock, the resend after a reconnect, the schedule and
the check for a turned-off PIN are the same as for a PIN that somebody types.
"""
from __future__ import annotations

from typing import Callable, Optional

from .controller import InvalidRequest, NotReady, ProvisionError
from .guard_api import GuardApi
from .people import People

MODES = ("HOME_AND_GUARDING", "AWAY_AND_GUARDING")


class NotAllowed(ProvisionError):
    status, code = 403, "not_allowed"


class PinRequired(ProvisionError):
    status, code = 403, "pin_required"


class Alarm:
    def __init__(self, api: GuardApi, people: People, *, read_settings: Callable[[], dict]):
        self._api, self._people, self._read_settings = api, people, read_settings

    def _right(self, caller: Optional[str], admin: bool) -> str:
        if caller is None:
            raise InvalidRequest("There is no user")
        return self._people.right(caller, admin)

    def disarm(self, admin: bool, pin: Optional[str] = None, caller: Optional[str] = None) -> dict:
        right = self._right(caller, admin)
        if right == "no":
            raise NotAllowed("An administrator has not allowed you to disarm")
        if not pin:
            if right != "yes":
                raise PinRequired("Enter a PIN to disarm", field="pin")
            # One's own PIN also when it is off or outside its schedule: upstream refuses it then.
            own, service = self._people.pins_to_act(caller)
            pin = own or service
            if pin is None:
                raise PinRequired("Enter a PIN, because you have none that can be used for you", field="pin")
        return self._send("disarm", {"pin": pin})

    def arm(self, mode: str, admin: bool, pin: Optional[str] = None, caller: Optional[str] = None) -> dict:
        right = self._right(caller, admin)
        if mode not in MODES:
            raise InvalidRequest("There is no such mode", field="mode")
        if not pin:
            if self._read_settings().get("arming_requires_auth") and right != "yes":
                raise PinRequired("Enter a PIN to arm", field="pin")
            own, service = self._people.pins_to_act(caller)
            if own:
                answer = self._send("arm", {"mode": mode, "pin": own})
                if answer["outcome"] not in ("PASSCODE_DISABLED", "OUTSIDE_SCHEDULE"):
                    return answer
                # Everyone may arm, so a PIN that does not work now is no reason to refuse.
            pin = service
        return self._send("arm", {"mode": mode, **({"pin": pin} if pin else {})})

    def _send(self, name: str, body: dict) -> dict:
        if not self._people.guard_ready():
            raise NotReady("Finish setup first")
        answer = self._api.command(name, body)
        return {"ok": answer.get("ok") is True, "outcome": str(answer.get("outcome") or "FAILED"),
                "detail": answer.get("detail"), "message": str(answer.get("error") or answer.get("detail") or "")}
