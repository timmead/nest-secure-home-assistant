"""Ingress page and controller HTTP API.

Ingress requests arrive only from 172.30.32.2 (the Supervisor's proxy, which has
already checked that the user is a Home Assistant admin: panel_admin). Every
other caller may only read state, with the API bearer token.
"""
from __future__ import annotations

import hmac
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Callable
from urllib.parse import urlparse

from .controller import Controller, InvalidRequest, ProvisionError

INGRESS_PEERS = frozenset({"172.30.32.2"})
MAX_BODY = 4096


class ControllerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True


def make_server(controller: Controller, *, host: str, port: int, token_reader: Callable[[], str],
                ingress_peers: frozenset = INGRESS_PEERS, enrolment=None,
                setup=None, guard_logs: Callable[[], bytes] | None = None,
                lock_link=None, outbox=None) -> ControllerHTTPServer:
    page = resources.files("sac_controller").joinpath("page.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        server_version = "sac-controller"
        timeout = 30  # idle or stalled connections must not pin a thread forever

        def log_message(self, fmt, *args):  # quiet; never logs headers or bodies
            pass

        def _ingress(self) -> bool:
            return self.client_address[0] in ingress_peers

        def _bearer_ok(self) -> bool:
            auth = self.headers.get("Authorization") or ""
            if not auth.startswith("Bearer "):
                return False
            try:
                # Bytes, not str: compare_digest rejects non-ASCII str, and headers can carry it.
                return hmac.compare_digest(auth[7:].strip().encode("utf-8"),
                                           token_reader().encode("utf-8"))
            except Exception:
                return False

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload) -> None:
            self._send(status, (json.dumps(payload) + "\n").encode(), "application/json; charset=utf-8")

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                if not self._ingress():
                    return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                return self._send(HTTPStatus.OK, page, "text/html; charset=utf-8")
            if path == "/controller/v1/state":
                if not (self._ingress() or self._bearer_ok()):
                    return self._json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
                state = controller.snapshot()
                if outbox is not None:
                    state["settings"] = outbox.summary()  # no names: the integration reads this too
                return self._json(HTTPStatus.OK, state)
            if path == "/controller/v1/settings" and outbox is not None:
                if not self._ingress():
                    return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                return self._json(HTTPStatus.OK, outbox.status())
            if path == "/controller/v1/enrol" and enrolment is not None:
                if not self._ingress():
                    return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                return self._json(HTTPStatus.OK, enrolment.status())
            if path == "/controller/v1/setup" and setup is not None:
                if not self._ingress():
                    return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                return self._json(HTTPStatus.OK, setup.status())
            if path == "/controller/v1/lock-links" and lock_link is not None:
                if not self._ingress():
                    return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                return self._json(HTTPStatus.OK, lock_link.status())
            if path == "/controller/v1/guard-logs.zip" and guard_logs is not None:
                if not self._ingress():  # the Guard's own logs: admins only
                    return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                body = guard_logs()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="guard-logs.zip"')
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        _INVALID = object()

        def _read_json(self):
            """The request body as JSON, or _INVALID after an error response was sent."""
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Expected application/json"})
                return self._INVALID
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            if length < 0:
                self.close_connection = True
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                return self._INVALID
            if length > MAX_BODY:
                self.close_connection = True
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Body too large"})
                return self._INVALID
            try:
                return json.loads(self.rfile.read(length) or b"null")
            except OSError:  # the client stalled past the socket timeout
                self.close_connection = True
                self._json(HTTPStatus.REQUEST_TIMEOUT, {"error": "Request timed out"})
            except ValueError:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Body is not valid JSON"})
            return self._INVALID

        def _settings(self, action) -> None:
            action()
            self._json(HTTPStatus.OK, outbox.status())

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            routes = {"/controller/v1/provision": self._provision}
            if enrolment is not None:
                routes["/controller/v1/enrol"] = self._enrol
            if setup is not None:
                routes["/controller/v1/setup"] = self._setup
            if lock_link is not None:
                routes["/controller/v1/lock-links"] = self._lock_links
            if outbox is not None:
                routes["/controller/v1/settings/retry"] = lambda body: self._settings(outbox.retry_now)
                routes["/controller/v1/settings/resend"] = lambda body: self._settings(outbox.resend_all)
            route = routes.get(path)
            if route is None:
                return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            if not self._ingress():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
            body = self._read_json()
            if body is self._INVALID:
                return None
            # Nothing the controller raises may be reported as a malformed body.
            try:
                if not isinstance(body, dict):
                    raise InvalidRequest("Body must be a JSON object")
                return route(body)
            except ProvisionError as err:
                return self._json(err.status, {"error": str(err)})

        def _provision(self, body: dict) -> None:
            node, fabric = body.get("guard_node_id"), body.get("fabric_id")
            if not isinstance(node, str) or not isinstance(fabric, str):
                raise InvalidRequest("guard_node_id and fabric_id are required strings")
            host = body.get("advertise_host")
            if host is not None and not isinstance(host, str):
                raise InvalidRequest("advertise_host must be a string")
            self._json(HTTPStatus.OK, controller.provision(node, fabric, advertise_host=host))

        def _enrol(self, body: dict) -> None:
            ip, key = body.get("guard_ip"), body.get("entry_key")
            if not isinstance(ip, str) or not isinstance(key, str):
                raise InvalidRequest("guard_ip and entry_key are required strings")
            self._json(HTTPStatus.ACCEPTED, enrolment.start(ip, key))

        def _lock_links(self, body: dict) -> None:
            self._json(HTTPStatus.OK, lock_link.update(body))

        def _setup(self, body: dict) -> None:
            name, pin = body.get("owner_name"), body.get("pin")
            if not isinstance(name, str) or not isinstance(pin, str):
                raise InvalidRequest("owner_name and pin are required strings")
            self._json(HTTPStatus.ACCEPTED, setup.start(name, pin))

    return ControllerHTTPServer((host, port), Handler)
