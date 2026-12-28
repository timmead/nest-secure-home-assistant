"""One table of named commands, used by the app's page and by the integration.

A command has a name, its parameters and a function. Who may call it is decided before it
gets here: the page is for administrators, and the integration checks its own list.
"""
from __future__ import annotations

from typing import Any, Callable, NamedTuple, Optional

from .alarm import Alarm
from .controller import InvalidRequest, ProvisionError
from .detects import Detects
from .guard_options import GuardOptions
from .home import Home
from .jobs import Jobs
from .people import People
from .rooms import Rooms
from .tags import Tags

STATE_VERSION = 1


class UnknownCommand(ProvisionError):
    status, code = 404, "unknown_command"


class NotFound(ProvisionError):
    status, code = 404, "not_found"


class Command(NamedTuple):
    run: Callable[..., dict]
    params: dict[str, type] = {}
    optional: dict[str, type] = {}
    caller: bool = False    # also gets the ID of the Home Assistant user who asks
    internal: bool = False  # for the page or the integration itself; the integration's clients cannot call it


_TYPE_NAMES = {str: "text", dict: "an object", int: "a number", bool: "true or false", list: "a list"}


class Commands:
    def __init__(self, *, controller, enrolment, setup, jobs: Jobs, outbox, options: GuardOptions,
                 people: People, rooms: Rooms, detects: Detects, tags: Tags, alarm: Alarm, home: Home):
        self._controller, self._setup, self._jobs, self._outbox = controller, setup, jobs, outbox
        self._options, self._people, self._rooms, self._detects, self._tags = options, people, rooms, detects, tags
        self.table: dict[str, Command] = {
            "setup/get": Command(self._setup_get),
            "setup/provision": Command(self._provision, {"guard_node_id": str, "fabric_id": str},
                                       {"advertise_host": str}),
            "setup/enrol": Command(enrolment.start, {"guard_ip": str, "entry_key": str}),
            "setup/finish": Command(setup.start, {"owner_name": str, "pin": str}),
            "options/get": Command(options.get),
            "options/set": Command(self._set_options, {"revision": str, "values": dict}),
            "settings/get": Command(outbox.status),
            "settings/retry": Command(self._retry),
            "settings/resend": Command(self._resend),
            "jobs/get": Command(self._job, {"id": str}),
            "people/list": Command(people.list),
            "people/set": Command(people.set, {"id": str, "revision": str, "values": dict}),
            "people/clear": Command(people.clear, {"id": str}),
            "people/view_pin": Command(people.view_pin, {"id": str}, caller=True),
            "people/suggest_pin": Command(people.suggest_pin),
            "people/connect": Command(people.connect, {"id": str, "guard_user": str}),
            "people/remove_other": Command(people.remove_other, {"guard_user": str}),
            "people/sync": Command(people.sync, {"people": list, "persons_known": bool, "digest": str},
                                   internal=True),
            "rooms/list": Command(rooms.list),
            "rooms/set": Command(rooms.set, {"device": str, "area": str}),
            "rooms/sync": Command(self._sync_rooms, {"areas": list, "devices": list, "done": list, "digest": str},
                                  internal=True),
            "detects/list": Command(detects.list),
            "detects/set": Command(detects.set, {"id": str, "revision": str, "values": dict}),
            "detects/pair": Command(detects.pair, {"entry_key": str, "placement": str, "name": str}, {"area": str}),
            "detects/remove": Command(detects.remove, {"id": str}),
            "tags/list": Command(tags.list),
            "tags/add": Command(tags.add, {"id": str, "public_key": str, "challenge": str, "signature": str,
                                           "serial": str, "person": str, "name": str}),
            "tags/set": Command(tags.set, {"id": str, "revision": str, "values": dict}),
            "tags/remove": Command(tags.remove, {"id": str}),
            "alarm/get": Command(home.get, internal=True),
            "alarm/arm": Command(alarm.arm, {"mode": str, "admin": bool}, {"pin": str}, caller=True, internal=True),
            "alarm/disarm": Command(alarm.disarm, {"admin": bool}, {"pin": str}, caller=True, internal=True),
        }

    def run(self, name: str, params: Any, caller: Optional[str] = None) -> dict:
        command = self.table.get(name)
        if command is None:
            raise UnknownCommand("The app does not know this command. It may need an update.")
        if not isinstance(params, dict):
            raise InvalidRequest("The parameters must be a JSON object")
        known = {**command.params, **command.optional}
        for key, value in params.items():
            if key not in known:
                # Not ignored: the caller would think it was used. Not repeated: it could be a
                # misplaced PIN.
                raise InvalidRequest("There is a parameter this command does not have")
            if type(value) is not known[key]:
                raise InvalidRequest(f"{key} must be {_TYPE_NAMES[known[key]]}", field=key)
        for key in command.params:
            if key not in params:
                raise InvalidRequest(f"{key} is missing", field=key)
        return command.run(**params, **({"caller": caller} if command.caller else {}))

    def state(self) -> dict:
        """Everything a client shows about setup. Sent whole, so a missed change does no harm."""
        return {"version": STATE_VERSION, "setup": self._setup_state(), "settings": self._outbox.status(),
                "job": self._jobs.latest(), "people": self._people.state(),
                "rooms": self._rooms.state(), "detects": self._detects.state(),
                "tags": self._tags.state()}

    def _setup_state(self) -> dict:
        snapshot = self._controller.snapshot()
        checklist = self._setup.checklist()
        # Later pending changes do not reopen setup: those are the settings section's business.
        finished = checklist["owner"] and checklist["fabric_secret"]
        step = {"UNPROVISIONED": "provision", "PROVISIONED": "enrol", "FAULT": None}.get(
            snapshot["state"], "done" if finished else "finish")
        return {**snapshot, "step": step, "checklist": checklist}

    def _setup_get(self) -> dict:
        return {"setup": self._setup_state(), "job": self._jobs.latest()}

    def _provision(self, guard_node_id: str, fabric_id: str, advertise_host: Optional[str] = None) -> dict:
        self._controller.provision(guard_node_id, fabric_id, advertise_host=advertise_host)
        return self._setup_get()

    def _set_options(self, revision: str, values: dict) -> dict:
        saved = self._options.set(revision, values)
        self._outbox.refresh()
        return saved

    def _sync_rooms(self, **what: Any) -> dict:
        answer = self._rooms.sync(**what)
        self._outbox.refresh()
        return answer

    def _retry(self) -> dict:
        self._outbox.retry_now()
        return self._outbox.status()

    def _resend(self) -> dict:
        self._outbox.resend_all()
        return self._outbox.status()

    def _job(self, id: str) -> dict:
        job = self._jobs.get(id)
        if job is None:
            raise NotFound("There is no such job")
        return job
