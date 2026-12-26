"""The controller's model: lifecycle snapshot and manual provisioning."""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from . import __version__, guard_address, nsr_env, provisioning, staging
from .host_address import HostChoice, HostResolver
from .lifecycle import State, derive_state, tunnel_problems
from .options import Options, advertise_host_problem
from .paths import Layout
from .provisioning import CorruptRecord, Provisioning, normalise_id

log = logging.getLogger("sac.controller")


class ProvisionError(Exception):
    """Something a client asked for that was not done. Clients act on `code`, never on the text."""
    status, code = 400, "failed"

    def __init__(self, message: str = "", *, field: Optional[str] = None, job: Optional[str] = None):
        super().__init__(message)
        self.field, self.job = field, job

    def body(self) -> dict:
        extra = {k: v for k, v in (("field", self.field), ("job", self.job)) if v is not None}
        return {"error": {"code": self.code, "message": str(self), **extra}}


class InvalidRequest(ProvisionError):
    status, code = 400, "invalid"


class AlreadyProvisioned(ProvisionError):
    status, code = 409, "already_done"


class NotReady(ProvisionError):
    status, code = 412, "not_ready"


class Conflict(ProvisionError):
    status, code = 409, "conflict"


class HostMismatch(Conflict):
    pass


class ProvisionFailed(ProvisionError):
    status = 500


def _corrupt_message(err: Exception) -> str:
    return (f"The provisioning record is unreadable ({err}); the Guard cannot be served. "
            "Restore the app's data from a backup or reinstall the app; re-provisioning "
            "arrives in a later version.")


class Controller:
    def __init__(self, layout: Layout, *, options_loader: Callable[[], Options],
                 generate_pki: Callable[[Layout, str], None], stage: Callable[[Layout], None],
                 read_tunnel: Callable[[], str], api_health: Callable[[], Optional[dict]],
                 detect_host: Callable[[], Optional[str]] = lambda: None,
                 clock: Callable[[], float] = time.monotonic, tunnel_grace_s: float = 30.0):
        self._layout = layout
        self._options_loader = options_loader
        self._generate_pki = generate_pki
        self._stage = stage
        self._resolver = HostResolver(options_loader, detect_host, clock=clock)
        self._read_tunnel = read_tunnel
        self._api_health = api_health
        self._clock = clock
        self._grace = tunnel_grace_s
        self._lock = threading.RLock()
        self._provisioned_at: Optional[float] = None
        self._last_state: Optional[State] = None
        self._snapshot: Optional[dict] = None

    def provision(self, guard_node_id: str, fabric_id: str,
                  advertise_host: Optional[str] = None) -> dict:
        with self._lock:
            ids = []
            for field, value in (("guard_node_id", guard_node_id), ("fabric_id", fabric_id)):
                try:
                    ids.append(normalise_id(value))
                except ValueError as err:
                    raise InvalidRequest(str(err), field=field) from None
            node, fabric = ids
            try:
                existing = provisioning.load(self._layout)
            except CorruptRecord as err:
                raise ProvisionFailed(_corrupt_message(err)) from None
            if existing is not None:
                raise AlreadyProvisioned("This app is already provisioned. Re-provisioning "
                                         "arrives in a later version.")
            choice = self._resolver()
            host = choice.host
            problem = advertise_host_problem(host)
            if problem:
                raise NotReady(problem)
            if advertise_host is not None and advertise_host != host:
                raise HostMismatch(
                    f"This host's address is now {host!r}, not {advertise_host!r}. "
                    "Reload the page, check the address and try again.")
            try:
                self._generate_pki(self._layout, host)
                self._stage(self._layout)
            except Exception as err:
                log.error("provisioning failed: %s: %s", type(err).__name__, err)
                raise ProvisionFailed(str(err) or type(err).__name__) from None
            # Written last: the roles start as soon as this record exists.
            provisioning.save(self._layout, Provisioning(node, fabric, host))
            self._write_env(Provisioning(node, fabric, host))
            self._provisioned_at = self._clock()
            log.info("provisioned guard=%s fabric=%s host=%s", node, fabric, host)
        return self.refresh()

    def refresh(self) -> dict:
        choice: HostChoice = self._resolver()  # may do I/O: no lock held
        health = self._probe_health()  # blocking I/O: no lock held
        with self._lock:
            corrupt: Optional[str] = None
            try:
                record = provisioning.load(self._layout)
            except CorruptRecord as err:
                record, corrupt = None, _corrupt_message(err)
            staged = staging.is_staged(self._layout)
            if record is not None:
                self._write_env(record)
            if record is not None and self._provisioned_at is None:
                self._provisioned_at = self._clock()  # provisioned before this boot
            check_tunnel = (record is not None and staged and self._provisioned_at is not None
                            and self._clock() - self._provisioned_at >= self._grace)
        tunnel: list[str] = self._probe_tunnel(record.fabric_id) if check_tunnel else []  # no lock held
        with self._lock:
            connected = bool(health and health.get("guard_connected"))
            if record is not None and connected and not self._layout.enrolled_file.exists():
                provisioning.mark_enrolled(self._layout)
                log.info("guard connected; state is ENROLLED")
            if record is not None and self._layout.enrolled_file.exists():
                if guard_address.adopt(self._layout, record):
                    self._write_env(record)
            guard_ip = provisioning.load_guard_ip(self._layout) if record else None
            guard_ip_source = provisioning.load_guard_source(self._layout) if record else None
            if corrupt is not None:
                state, problems = State.FAULT, [corrupt]
            else:
                state, problems = derive_state(
                    provisioning=record, advertise_host=choice.host, staged=staged,
                    enrolled=self._layout.enrolled_file.exists(), tunnel_problems=tunnel)
            if state is State.FAULT and self._last_state is not State.FAULT:
                for p in problems:
                    log.error("FAULT: %s", p)
            elif state is not self._last_state:
                log.info("state %s", state.value)
            self._last_state = state
            self._snapshot = {
                "state": state.value,
                "problems": problems,
                "guard_node_id": record.guard_node_id if record else None,
                "fabric_id": record.fabric_id if record else None,
                "advertise_host": record.advertise_host if record else choice.host,
                "advertise_host_source": "recorded" if record else choice.source,
                "guard_ip": guard_ip,
                "guard_ip_source": guard_ip_source,
                "guard_connected": connected,
                "version": __version__,
            }
            return dict(self._snapshot)

    def _probe_health(self) -> Optional[dict]:
        health = self._api_health()
        return health if isinstance(health, dict) else None

    def _probe_tunnel(self, fabric_id: str) -> list[str]:
        try:
            output = self._read_tunnel()
        except Exception as err:
            return [f"service-tun0 check failed: {err}"]
        return tunnel_problems(output, fabric_id)

    def snapshot(self) -> dict:
        with self._lock:
            if self._snapshot is None:
                return self.refresh()
            return dict(self._snapshot)

    def _write_env(self, record: Provisioning) -> None:
        try:
            if nsr_env.write(self._layout, record, provisioning.load_guard_ip(self._layout)):
                log.info("wrote %s", self._layout.nsr_env_file)
        except OSError as err:
            log.error("cannot write %s: %s", self._layout.nsr_env_file, err)
