"""Ingress page and controller HTTP API.

Ingress requests arrive only from 172.30.32.2 (the Supervisor's proxy, which has
already checked that the user is a Home Assistant admin: panel_admin). Every
other caller needs the API bearer token, which only Home Assistant is given. With
it, it may read state and use the commands and the event stream; the integration
checks what each Home Assistant user may do.
"""
from __future__ import annotations

import hmac
import json
import logging
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Callable
from urllib.parse import urlparse

from .controller import Controller, InvalidRequest, ProvisionError

INGRESS_PEERS = frozenset({"172.30.32.2"})
MAX_BODY = 4096
MAX_LIST = 256 * 1024      # what the integration sends: Home Assistant's people or areas
LISTS = ("people/sync", "rooms/sync")
COMMANDS = "/controller/v2/commands/"
EVENT_POLL_S = 0.5       # how soon a change is noticed
EVENT_KEEPALIVE_S = 15.0
MAX_STREAMS = 8          # each one keeps a thread
log = logging.getLogger("sac.server")


class ControllerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True


def make_server(controller: Controller, *, host: str, port: int, token_reader: Callable[[], str],
                ingress_peers: frozenset = INGRESS_PEERS, commands=None,
                guard_logs: Callable[[], bytes] | None = None,
                lock_link=None, outbox=None) -> ControllerHTTPServer:
    page = resources.files("sac_controller").joinpath("page.html").read_bytes()
    streams = threading.BoundedSemaphore(MAX_STREAMS)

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

        def _error(self, status: int, code: str, message: str) -> None:
            self._json(status, {"error": {"code": code, "message": message}})

        def _events(self) -> None:
            """The whole state at connect and after each change."""
            if not streams.acquire(blocking=False):
                return self._error(HTTPStatus.SERVICE_UNAVAILABLE, "busy", "Too many event streams")
            try:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                last, written = None, 0.0
                while True:
                    data = json.dumps(commands.state(), sort_keys=True)
                    now = time.monotonic()
                    if data != last:
                        self.wfile.write(f"event: state\ndata: {data}\n\n".encode())
                        last, written = data, now
                    elif now - written >= EVENT_KEEPALIVE_S:
                        self.wfile.write(b": keepalive\n\n")
                        written = now
                    time.sleep(EVENT_POLL_S)
            except OSError:
                pass  # the client left
            except Exception as err:  # the client reconnects
                log.error("event stream failed: %s", type(err).__name__)
            finally:
                self.close_connection = True
                streams.release()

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
            if path == "/controller/v2/events" and commands is not None:
                if not (self._ingress() or self._bearer_ok()):
                    return self._error(HTTPStatus.UNAUTHORIZED, "unauthorized", "Unauthorized")
                return self._events()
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

        def _read_json(self, limit: int = MAX_BODY):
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
            if length > limit:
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

        def _command(self, name: str) -> None:
            if not (self._ingress() or self._bearer_ok()):
                return self._error(HTTPStatus.UNAUTHORIZED, "unauthorized", "Unauthorized")
            params = self._read_json(MAX_LIST if name in LISTS else MAX_BODY)
            if params is self._INVALID:
                return None
            # Set by the Supervisor for the page, and by the integration for its clients.
            caller = (self.headers.get("X-Remote-User-Id") or "")[:64] or None
            try:
                result = commands.run(name, params, caller)
            except ProvisionError as err:
                return self._json(err.status, err.body())
            except Exception as err:  # never the message: it could quote a parameter
                log.error("command %s failed: %s", name, type(err).__name__)
                return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "failed", "The app had an internal error")
            return self._json(HTTPStatus.OK, {"result": result})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if commands is not None and path.startswith(COMMANDS):
                return self._command(path[len(COMMANDS):])
            routes = {}
            if lock_link is not None:
                routes["/controller/v1/lock-links"] = self._lock_links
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

        def _lock_links(self, body: dict) -> None:
            self._json(HTTPStatus.OK, lock_link.update(body))

    return ControllerHTTPServer((host, port), Handler)
