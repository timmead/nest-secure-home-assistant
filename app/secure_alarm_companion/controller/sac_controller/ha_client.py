"""The app's connection to Home Assistant, through the Supervisor.

A websocket that signs in, subscribes to Z-Wave notifications and reconnects for
ever, and a REST service call. Tokens, messages and request bodies are never
logged; exceptions are logged by type only.
"""
from __future__ import annotations

import http.client
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

log = logging.getLogger("sac.ha_client")

WEBSOCKET_URL = "ws://supervisor/core/websocket"
REST_URL = "http://supervisor/core/api"
EVENT_TYPE = "zwave_js_notification"
SIGN_IN_S = 10
CALL_S = 10
PING_S = 30
PONG_S = 10
POLL_S = 1.0  # how often the reader looks at its deadlines
CLOSE_S = 1
SERVICE_S = 10
FIRST_BACKOFF_S = 1
MAX_BACKOFF_S = 30

CONNECTING = "Connecting to Home Assistant"
UNREACHABLE = "Can't reach Home Assistant"
LOST = "Lost the connection to Home Assistant"
SIGN_IN_REFUSED = "Home Assistant refused the app's sign-in"
NO_EVENTS = "Home Assistant didn't accept the app's request for lock events"


class HaError(Exception):
    """`code` is Home Assistant's error code or our own, never a message."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _SignInRefused(Exception):
    pass


class _Socket:
    def __init__(self, ws: Any, timed_out: type):
        self._ws, self._timed_out = ws, timed_out

    def send(self, text: str) -> None:
        self._ws.send(text)

    def recv(self, timeout: float) -> Optional[str]:
        self._ws.settimeout(timeout)
        try:
            data = self._ws.recv()
        except self._timed_out:
            return None
        if data == "":  # a close frame
            raise ConnectionError("closed")
        return data

    def close(self) -> None:
        try:
            self._ws.close(timeout=CLOSE_S)
        finally:
            self._ws.shutdown()  # close() leaves it open after the other end's close frame


def open_websocket(url: str = WEBSOCKET_URL) -> _Socket:
    import websocket  # only in the image

    ws = websocket.create_connection(url, timeout=SIGN_IN_S, enable_multithread=True)
    return _Socket(ws, websocket.WebSocketTimeoutException)


def _decode(text: Any) -> dict:
    try:
        message = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return {}
    return message if isinstance(message, dict) else {}


class _Waiter:
    def __init__(self):
        self.done = threading.Event()
        self.reply: Optional[dict] = None  # still None when done: the connection ended


class _Connection:
    def __init__(self, socket: Any):
        self.socket = socket
        self.send_lock = threading.Lock()  # choosing an ID and sending it
        self.last_id = 0
        self.pending: dict[int, _Waiter] = {}
        self.ended = threading.Event()


class HaClient:
    """run_forever() keeps the connection; call() and status() are for any thread.

    on_event runs in the reader thread and must return quickly. on_connected runs
    in the run_forever thread, so it may use call().
    """

    def __init__(self, token: str, *, connect: Callable[[], Any] = open_websocket,
                 on_event: Callable[[dict], Any], on_connected: Callable[[], Any],
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, call_timeout: float = CALL_S):
        self._token = token
        self._connect = connect
        self._on_event = on_event
        self._on_connected = on_connected
        self._clock = clock
        self._sleep = sleep
        self._call_timeout = call_timeout
        self._lock = threading.Lock()  # the state below, and each connection's pending
        self._connection: Optional[_Connection] = None
        self._reason: Optional[str] = CONNECTING  # None while listening
        self._delay = FIRST_BACKOFF_S

    def status(self) -> tuple[bool, Optional[str]]:
        with self._lock:
            return self._reason is None, self._reason

    def call(self, type: str, **fields: Any) -> Any:
        with self._lock:
            connection = self._connection
        if connection is None:
            raise HaError("not_connected")
        return self._call(connection, type, fields)

    def run_forever(self) -> None:
        while True:
            try:
                self._connect_once()
            except _SignInRefused:
                log.warning("Home Assistant refused the sign-in")
                self._set_reason(SIGN_IN_REFUSED)
            except Exception as err:
                log.warning("cannot connect to Home Assistant: %s", err.__class__.__name__)
                self._set_reason(UNREACHABLE)
            self._sleep(self._delay)
            self._delay = min(self._delay * 2, MAX_BACKOFF_S)

    # --- the run_forever thread -----------------------------------------------

    def _connect_once(self) -> None:
        """One connection, from sign-in until it has ended."""
        socket = self._connect()
        connection = _Connection(socket)
        reader = threading.Thread(target=self._read, args=(connection,), daemon=True)
        try:
            self._sign_in(socket)
            reader.start()  # from here the socket is the reader's
            with self._lock:
                self._connection = connection
            try:
                self._call(connection, "subscribe_events", {"event_type": EVENT_TYPE})
            except HaError as err:
                log.warning("cannot subscribe to Home Assistant's events: %s",
                            err.__class__.__name__)
                self._end(connection, NO_EVENTS)
                return
            with self._lock:
                if connection.ended.is_set():
                    return
                self._reason = None
            self._delay = FIRST_BACKOFF_S
            log.info("listening to Home Assistant")
            try:
                self._on_connected()
            except Exception as err:
                log.error("the catch-up after connecting failed: %s", err.__class__.__name__)
            connection.ended.wait()
        finally:
            if reader.ident is None:  # it never started
                socket.close()
            else:
                self._end(connection, LOST)
                reader.join()

    def _sign_in(self, socket: Any) -> None:
        deadline = self._clock() + SIGN_IN_S

        def receive(*types: str) -> str:
            while True:
                left = deadline - self._clock()
                if left <= 0:
                    raise TimeoutError
                kind = _decode(socket.recv(min(POLL_S, left))).get("type")
                if kind in types:
                    return kind

        receive("auth_required")
        socket.send(json.dumps({"type": "auth", "access_token": self._token}))
        if receive("auth_ok", "auth_invalid") == "auth_invalid":
            raise _SignInRefused

    # --- any thread -------------------------------------------------------------

    def _set_reason(self, reason: str) -> None:
        with self._lock:
            self._reason = reason

    def _send(self, connection: _Connection, type: str, fields: dict,
              waiter: Optional[_Waiter] = None) -> int:
        with connection.send_lock:
            connection.last_id += 1
            number = connection.last_id
            text = json.dumps({"id": number, "type": type, **fields})
            with self._lock:
                if connection.ended.is_set():
                    raise HaError("not_connected")
                if waiter is not None:
                    connection.pending[number] = waiter
            try:
                connection.socket.send(text)
            except Exception as err:
                log.warning("cannot send to Home Assistant: %s", err.__class__.__name__)
                self._end(connection, LOST)
                raise HaError("connection_lost") from None
        return number

    def _call(self, connection: _Connection, type: str, fields: dict) -> Any:
        waiter = _Waiter()
        number = self._send(connection, type, fields, waiter)
        if not waiter.done.wait(self._call_timeout):
            with self._lock:
                connection.pending.pop(number, None)
        reply = waiter.reply
        if reply is None:
            raise HaError("connection_lost" if waiter.done.is_set() else "timeout")
        if reply.get("success") is not True:
            error = reply.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            raise HaError(code if isinstance(code, str) else "unknown_error")
        return reply.get("result")

    def _end(self, connection: _Connection, reason: str) -> None:
        """Stop using a connection and release whoever waits on it. Only the first counts."""
        with self._lock:
            if connection.ended.is_set():
                return
            connection.ended.set()
            if self._connection is connection:
                self._connection = None
            self._reason = reason
            waiters, connection.pending = list(connection.pending.values()), {}
        for waiter in waiters:
            waiter.done.set()

    # --- the reader thread ------------------------------------------------------

    def _read(self, connection: _Connection) -> None:
        """Receives, pings, watches for the pong, and closes."""
        try:
            next_ping = self._clock() + PING_S
            ping, pong_by = None, None
            while not connection.ended.is_set():
                now = self._clock()
                if pong_by is not None and now >= pong_by:
                    log.warning("Home Assistant did not answer a ping")
                    return
                if now >= next_ping:
                    ping = self._send(connection, "ping", {})
                    next_ping, pong_by = now + PING_S, now + PONG_S
                text = connection.socket.recv(POLL_S)
                if text is None:
                    continue
                message = _decode(text)
                if type(message.get("id")) is not int:
                    continue
                if message.get("type") == "pong" and message["id"] == ping:
                    pong_by = None
                else:
                    self._receive(connection, message)
        except Exception as err:
            log.warning("the Home Assistant connection ended: %s", err.__class__.__name__)
        finally:
            self._end(connection, LOST)
            try:
                connection.socket.close()
            except Exception as err:
                log.debug("cannot close the connection: %s", err.__class__.__name__)

    def _receive(self, connection: _Connection, message: dict) -> None:
        if message.get("type") == "result":
            with self._lock:
                waiter = connection.pending.pop(message["id"], None)
            if waiter is not None:
                waiter.reply = message
                waiter.done.set()
        elif message.get("type") == "event" and isinstance(message.get("event"), dict):
            try:
                self._on_event(message["event"])
            except Exception as err:
                log.error("cannot handle an event: %s", err.__class__.__name__)


def call_service(token: str, domain: str, service: str, data: dict, *,
                 base_url: str = REST_URL) -> None:
    req = urllib.request.Request(f"{base_url}/services/{domain}/{service}",
                                 data=json.dumps(data).encode(), method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=SERVICE_S) as resp:
            resp.read()
    except urllib.error.HTTPError as err:
        with err:
            raise HaError(f"http_{err.code}") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise HaError("not_reachable") from None
