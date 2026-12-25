import base64
import hashlib
import json
import logging
import queue
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sac_controller import ha_client
from sac_controller.ha_client import HaClient, HaError, call_service, open_websocket

TOKEN = "secret-token"
TIMEOUT = 5  # generous: only a failing test waits this long


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeSocket:
    """A scripted Home Assistant. Waiting for a message costs fake time only.

    `reply(socket, message)` returns True when it has dealt with a message itself.
    """

    def __init__(self, clock, reply=None, hello=True):
        self.clock, self.reply = clock, reply
        self.inbox, self.sent = queue.Queue(), []
        self.closed, self.aborted = threading.Event(), threading.Event()
        self.pinged_at, self.closed_at = [], None
        self.pongs = True
        if hello:
            self.push({"type": "auth_required"})

    def push(self, message):
        self.inbox.put(message if isinstance(message, (str, Exception)) else json.dumps(message))

    def last(self, type):
        """The last message of this type; pings keep coming, as fake time flies."""
        return next((m for m in reversed(list(self.sent)) if m["type"] == type), None)

    def drop(self):
        self.push(ConnectionError("closed"))

    def result(self, message, result=None, success=True, **extra):
        self.push({"id": message["id"], "type": "result", "success": success,
                   "result": result, **extra})

    def send(self, text):
        if self.closed.is_set():
            raise ConnectionError("closed")
        message = json.loads(text)
        self.sent.append(message)
        if message.get("type") == "ping":
            self.pinged_at.append(self.clock())
        if self.reply and self.reply(self, message):
            return
        if message["type"] == "auth":
            self.push({"type": "auth_ok"})
        elif message["type"] == "subscribe_events":
            self.result(message)
        elif message["type"] == "ping" and self.pongs:
            self.push({"id": message["id"], "type": "pong"})

    def recv(self, timeout):
        assert timeout > 0
        try:
            item = self.inbox.get(timeout=0.001)
        except queue.Empty:
            self.clock.t += timeout
            return None
        if isinstance(item, Exception):
            raise item
        return item

    def abort(self):
        self.aborted.set()
        self.drop()

    def close(self):
        self.closed_at = self.clock()
        self.closed.set()


class Harness:
    """Runs a client. Each backoff wait stops until the test calls resume()."""

    def __init__(self):
        self.clock = Clock()
        self.sockets = queue.Queue()  # each socket, as it is connected
        self.plan = []  # what the coming connects give: a socket or an exception
        self.events, self.connected = queue.Queue(), queue.Queue()
        self.delays = queue.Queue()
        self.permits = threading.Semaphore(0)
        self.previous = None
        self.overlapped = False
        self.stopping = False
        self.client = self.thread = None

    def start(self, *plan, on_event=None, on_connected=None, **kwargs):
        self.plan = list(plan)
        self.client = HaClient(TOKEN, **{
            "connect": self._connect, "on_event": on_event or self.events.put,
            "on_connected": on_connected
            or (lambda: self.connected.put(self.client.status())),
            "clock": self.clock, "sleep": self._sleep, **kwargs})
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self.client

    def _run(self):
        try:
            self.client.run_forever()
        except SystemExit:
            pass

    def socket(self, **kwargs):
        return FakeSocket(self.clock, **kwargs)

    def _connect(self):
        if self.previous is not None and not self.previous.closed.is_set():
            self.overlapped = True
        item = self.plan.pop(0) if self.plan else self.socket()
        if isinstance(item, Exception):
            raise item
        self.previous = item
        self.sockets.put(item)
        return item

    def _sleep(self, delay):
        self.delays.put(delay)
        self.permits.acquire()
        if self.stopping:
            raise SystemExit

    def delay(self):
        return self.delays.get(timeout=TIMEOUT)

    def resume(self):
        self.permits.release()

    def listening(self):
        return self.connected.get(timeout=TIMEOUT)

    def stop(self):
        if self.thread is None:
            return
        self.stopping = True
        self.permits.release()
        if self.previous is not None:
            self.previous.abort()
        self.thread.join(TIMEOUT)
        assert not self.thread.is_alive()
        assert not self.overlapped, "a connection started before the last one was closed"


@pytest.fixture
def harness():
    h = Harness()
    yield h
    h.stop()


def wait_for(condition):
    end = time.monotonic() + TIMEOUT
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.001)


def in_thread(function):
    """The result or the exception of `function`, in a queue."""
    done = queue.Queue()

    def run():
        try:
            done.put(function())
        except Exception as err:
            done.put(err)

    threading.Thread(target=run, daemon=True).start()
    return done


def test_signs_in_then_subscribes(harness):
    sock = harness.socket()
    sent_when_connected = []
    harness.start(sock, on_connected=lambda: sent_when_connected.append(list(sock.sent)))
    wait_for(lambda: sent_when_connected)
    assert sent_when_connected[0][:2] == [
        {"type": "auth", "access_token": TOKEN},
        {"id": 1, "type": "subscribe_events", "event_type": "zwave_js_notification"}]
    assert harness.client.status() == (True, None)


def test_never_listening_before_the_subscription_is_confirmed(harness):
    held = []
    sock = harness.socket(reply=lambda s, m: m["type"] == "subscribe_events"
                          and (held.append(m) or True))
    client = harness.start(sock)
    wait_for(lambda: held)
    listening, reason = client.status()
    assert not listening and reason
    assert harness.connected.empty()
    sock.result(held[0])
    assert harness.listening() == (True, None)


@pytest.mark.parametrize("answer", ["refused", "silent"])
def test_refused_subscription_reconnects(harness, answer, caplog):
    def reply(sock, message):
        if message["type"] != "subscribe_events":
            return False
        if answer == "refused":
            sock.result(message, success=False,
                        error={"code": "unauthorized", "message": "secret text"})
        return True

    sock = harness.socket(reply=reply)
    client = harness.start(sock, call_timeout=0.2)
    assert harness.delay() == 1
    listening, reason = client.status()
    assert not listening and reason
    assert "secret text" not in reason + caplog.text
    assert ("unauthorized" if answer == "refused" else "timeout") in caplog.text
    assert harness.connected.empty() and sock.closed.is_set()
    harness.resume()
    assert harness.listening() == (True, None)


def test_a_drop_right_after_the_confirmation_is_not_listening(harness):
    sock = harness.socket()
    client = harness.start(sock)
    harness.listening()
    sock.drop()
    harness.delay()
    second = harness.socket()
    harness.plan = [second]
    original = client._call

    def call_then_drop(*args):
        result = original(*args)
        second.drop()
        assert second.closed.wait(TIMEOUT)
        return result

    client._call = call_then_drop
    harness.resume()
    harness.delay()
    assert client.status()[0] is False
    assert harness.connected.empty()


def test_auth_invalid_reports_a_reason_and_retries(harness, caplog):
    caplog.set_level(logging.DEBUG)
    sock = harness.socket(reply=lambda s, m: m["type"] == "auth" and (
        s.push({"type": "auth_invalid", "message": f"bad token {TOKEN}"}) or True))
    client = harness.start(sock)
    assert harness.delay() == 1
    assert client.status() == (False, "Home Assistant refused the app's sign-in")
    assert TOKEN not in caplog.text
    assert sock.closed.is_set() and len(sock.sent) == 1
    harness.resume()
    assert harness.listening() == (True, None)


def test_sign_in_has_a_10_second_limit(harness):
    sock = harness.socket(hello=False)
    client = harness.start(sock)
    assert harness.delay() == 1
    assert 10 <= sock.closed_at <= 11
    assert client.status() == (False, "Can't reach Home Assistant")
    assert not sock.sent  # the token is only sent when asked for


def test_quiet_socket_stays_connected(harness):
    sock = harness.socket()
    client = harness.start(sock)
    harness.listening()
    wait_for(lambda: harness.clock.t > 300)
    assert client.status() == (True, None)
    assert not sock.closed.is_set() and harness.delays.empty()
    gaps = [b - a for a, b in zip(sock.pinged_at, sock.pinged_at[1:])]
    assert len(gaps) >= 8 and all(30 <= gap <= 31 for gap in gaps)


def test_missed_pong_reconnects(harness):
    sock = harness.socket()
    sock.pongs = False
    client = harness.start(sock)
    harness.delay()
    assert len(sock.pinged_at) == 1 and 30 <= sock.pinged_at[0] <= 32
    assert 10 <= sock.closed_at - sock.pinged_at[0] <= 11
    listening, reason = client.status()
    assert not listening and reason


def test_an_unrelated_pong_does_not_count(harness):
    sock = harness.socket(reply=lambda s, m: m["type"] == "ping" and (
        s.push({"id": m["id"] + 100, "type": "pong"}) or True))
    harness.start(sock)
    harness.delay()
    assert sock.closed.is_set()


def test_a_pong_behind_a_busy_reader_still_counts(harness):
    def reply(sock, message):
        if message["type"] != "ping":
            return False
        sock.push({"id": 1, "type": "event", "event": {}})
        sock.push({"id": message["id"], "type": "pong"})
        return True

    def slow(event):
        harness.clock.t += 20  # past the pong deadline, with the pong still unread

    sock = harness.socket(reply=reply)
    client = harness.start(sock, on_event=slow)
    harness.listening()
    wait_for(lambda: len(sock.pinged_at) >= 3 or sock.closed.is_set())
    assert not sock.closed.is_set() and client.status() == (True, None)


def test_a_call_on_an_ended_connection_raises_at_once(harness):
    sock = harness.socket()
    client = harness.start(sock)
    harness.listening()
    connection = client._connection
    sock.drop()
    harness.delay()
    sent = []
    sock.send = sent.append  # as if the socket still took it
    err = in_thread(lambda: client._call(connection, "thing", {})).get(timeout=TIMEOUT)
    assert isinstance(err, HaError) and err.code == "not_connected"
    assert not sent


def test_a_reader_busy_with_an_event_is_waited_for(harness):
    busy, release = threading.Event(), threading.Event()

    def on_event(event):
        busy.set()
        assert release.wait(TIMEOUT)

    sock = harness.socket()
    client = harness.start(sock, on_event=on_event, stuck_after=0.3, clock=time.monotonic)
    harness.listening()
    sock.push({"id": 1, "type": "event", "event": {}})
    assert busy.wait(TIMEOUT)
    wait_for(lambda: client.status()[0] is False)
    assert sock.aborted.wait(0.15)  # at once, not after waiting for the reader
    time.sleep(0.45)  # well past that wait
    assert harness.delays.empty()  # no new connection beside a live reader
    release.set()
    assert harness.delay() == 1
    assert sock.closed.is_set()


def test_backoff_doubles_to_30_seconds(harness):
    def refuse(sock, message):
        if message["type"] == "subscribe_events":
            sock.result(message, success=False, error={"code": "unauthorized"})
            return True
        return False

    good = harness.socket()
    harness.start(*[OSError("down")] * 6, harness.socket(reply=refuse), good,
                  OSError("down"), OSError("down"))
    delays = []
    for _ in range(7):
        delays.append(harness.delay())
        harness.resume()
    # The seventh sign-in worked, but without a subscription the wait keeps its length.
    assert delays == [1, 2, 4, 8, 16, 30, 30]
    harness.listening()
    good.drop()
    delays = []
    for _ in range(3):
        delays.append(harness.delay())
        harness.resume()
    assert delays == [1, 2, 4]
    harness.listening()


def test_lost_connection_fails_waiting_calls_at_once(harness):
    sock = harness.socket()
    client = harness.start(sock)
    harness.listening()
    done = in_thread(lambda: client.call("slow"))
    wait_for(lambda: sock.last("slow"))
    sock.drop()
    err = done.get(timeout=TIMEOUT)  # well before the 10 s timeout
    assert isinstance(err, HaError) and err.code == "connection_lost"
    harness.delay()
    assert client.status()[0] is False
    with pytest.raises(HaError) as raised:
        client.call("anything")
    assert raised.value.code == "not_connected"


def test_a_call_before_connecting_raises():
    client = HaClient(TOKEN, on_event=None, on_connected=None)
    listening, reason = client.status()
    assert not listening and reason
    with pytest.raises(HaError):
        client.call("anything")


def test_call_times_out_and_the_late_result_is_ignored(harness):
    sock = harness.socket()
    client = harness.start(sock, call_timeout=0.2)
    harness.listening()
    with pytest.raises(HaError) as err:
        client.call("slow")
    assert err.value.code == "timeout"
    sock.result(sock.last("slow"), "late")
    done = in_thread(lambda: client.call("next"))
    wait_for(lambda: sock.last("next"))
    sock.result(sock.last("next"), "right")
    assert done.get(timeout=TIMEOUT) == "right"
    assert client.status() == (True, None)


def test_the_default_timeouts():
    assert (ha_client.SIGN_IN_S, ha_client.CALL_S) == (10, 10)
    assert (ha_client.PING_S, ha_client.PONG_S) == (30, 10)
    assert ha_client.STUCK_S == 15
    defaults = HaClient.__init__.__kwdefaults__
    assert defaults["clock"] is time.monotonic
    assert (defaults["sign_in_timeout"], defaults["stuck_after"]) == (10, 15)


def test_call_error_carries_the_code_not_the_message(harness):
    sock = harness.socket(reply=lambda s, m: m["type"] == "bad" and (
        s.result(m, success=False, error={"code": "not_found", "message": "PIN 1234"}) or True))
    client = harness.start(sock)
    harness.listening()
    with pytest.raises(HaError) as err:
        client.call("bad")
    assert err.value.code == "not_found" and "1234" not in str(err.value)


def test_concurrent_calls_get_their_own_results(harness):
    held = []
    sock = harness.socket(reply=lambda s, m: m["type"] == "echo" and (held.append(m) or True))
    client = harness.start(sock)
    harness.listening()
    results = [in_thread(lambda n=n: client.call("echo", n=n)) for n in range(8)]
    wait_for(lambda: len(held) == 8)
    for message in reversed(held):
        sock.result(message, message["n"])
    assert [r.get(timeout=TIMEOUT) for r in results] == list(range(8))
    ids = [m["id"] for m in sock.sent if "id" in m]
    assert ids == sorted(set(ids))


def test_an_id_is_sent_before_the_next_is_chosen(harness):
    release, sending = threading.Event(), threading.Event()
    sock = harness.socket()
    original = sock.send

    def send(text):
        if json.loads(text)["type"] == "first":
            sending.set()
            assert release.wait(TIMEOUT)
        original(text)

    sock.send = send
    client = harness.start(sock, call_timeout=0.3)
    harness.listening()
    first = in_thread(lambda: client.call("first"))
    assert sending.wait(TIMEOUT)
    second = in_thread(lambda: client.call("second"))
    time.sleep(0.05)
    release.set()
    first.get(timeout=TIMEOUT), second.get(timeout=TIMEOUT)
    calls = [m for m in sock.sent if m["type"] in ("first", "second")]
    assert [m["type"] for m in calls] == ["first", "second"]
    assert calls[0]["id"] < calls[1]["id"]


@pytest.mark.parametrize("failing", ["call", "ping"])
def test_failed_send_ends_the_connection(harness, failing):
    sock = harness.socket()
    original = sock.send

    def send(text):
        if json.loads(text)["type"] == ("ping" if failing == "ping" else "thing"):
            raise OSError("broken pipe")
        original(text)

    sock.send = send
    client = harness.start(sock)
    if failing == "call":
        harness.listening()
        with pytest.raises(HaError):
            client.call("thing")
    harness.delay()
    assert sock.closed.is_set() and client.status()[0] is False
    harness.resume()


def test_malformed_messages_are_ignored(harness):
    sock = harness.socket()
    client = harness.start(sock)
    harness.listening()
    for message in ("not json", "[1]", '"text"', "null", "[" * 10**6, b"\xff",
                    {"type": "result"}, {"id": [1], "type": "result"},
                    {"id": True, "type": "event", "event": {"n": 0}},
                    {"id": 99, "type": "result"},
                    {"id": 1, "type": "event"}, {"id": 1, "type": "event", "event": 3},
                    {"id": 1, "type": ["event"]}, {"id": 1, "type": "surprise"}):
        sock.inbox.put(message if isinstance(message, (str, bytes)) else json.dumps(message))
    sock.push({"id": 1, "type": "event", "event": {"n": 1}})
    assert harness.events.get(timeout=TIMEOUT) == {"n": 1}
    assert harness.events.empty()
    assert client.status() == (True, None) and not sock.closed.is_set()


def test_event_during_a_call(harness):
    def reply(sock, message):
        if message["type"] != "thing":
            return False
        sock.push({"id": 1, "type": "event", "event": {"n": 1}})
        sock.result(message, "done")
        return True

    client = harness.start(harness.socket(reply=reply))
    harness.listening()
    assert client.call("thing") == "done"
    assert harness.events.get(timeout=TIMEOUT) == {"n": 1}


def test_handler_error_does_not_end_the_connection(harness, caplog):
    seen = queue.Queue()

    def on_event(event):
        seen.put(event)
        raise ValueError("code 1234")

    def on_connected():
        seen.put("connected")
        raise KeyError("code 1234")

    sock = harness.socket()
    client = harness.start(sock, on_event=on_event, on_connected=on_connected)
    assert seen.get(timeout=TIMEOUT) == "connected"
    for n in (1, 2):
        sock.push({"id": 1, "type": "event", "event": {"n": n}})
        assert seen.get(timeout=TIMEOUT) == {"n": n}
    assert client.status() == (True, None) and not sock.closed.is_set()
    assert "ValueError" in caplog.text and "KeyError" in caplog.text
    assert "1234" not in caplog.text


def test_on_connected_may_call(harness):
    results = queue.Queue()
    sock = harness.socket(reply=lambda s, m: m["type"] == "thing"
                          and (s.result(m, "done") or True))
    client = harness.start(sock, on_connected=lambda: results.put(harness.client.call("thing")))
    assert results.get(timeout=TIMEOUT) == "done"
    assert client.status() == (True, None)


def test_nothing_ends_run_forever(harness):
    harness.start(RuntimeError("?"), TypeError("?"))
    for _ in range(2):
        harness.delay()
        harness.resume()
    assert harness.listening() == (True, None)


def handshake(conn):
    conn.settimeout(TIMEOUT)
    request = b""
    while b"\r\n\r\n" not in request:
        request += conn.recv(4096)
    key = next(line.split(b":", 1)[1].strip() for line in request.split(b"\r\n")
               if line.lower().startswith(b"sec-websocket-key:"))
    accept = base64.b64encode(hashlib.sha1(
        key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
    conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                 b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")


def ws_server(steps):
    """A one-connection websocket server; `steps(conn)` runs after the handshake."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(TIMEOUT)

    def serve():
        conn, _ = listener.accept()
        with conn:
            handshake(conn)
            steps(conn)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return listener, thread


def test_open_websocket_against_a_local_server():
    half, close = threading.Event(), threading.Event()

    def steps(conn):
        conn.sendall(b"\x81\x05hello" + b"\x81\x05wo")
        half.wait(TIMEOUT)
        conn.sendall(b"rld")
        close.wait(TIMEOUT)
        conn.sendall(b"\x88\x02\x03\xe8")

    listener, thread = ws_server(steps)
    with listener:
        sock = open_websocket(f"ws://127.0.0.1:{listener.getsockname()[1]}/")
        assert sock.recv(TIMEOUT) == "hello"
        assert sock.recv(0.05) is None  # half a message is kept for later
        half.set()
        assert sock.recv(TIMEOUT) == "world"
        assert sock.recv(0.05) is None
        close.set()
        with pytest.raises(ConnectionError):
            sock.recv(TIMEOUT)
        sock.close()
        thread.join(TIMEOUT)


def read_message(conn):
    """One short, masked frame from the client."""
    def read(count):
        data = b""
        while len(data) < count:
            chunk = conn.recv(count - len(data))
            assert chunk
            data += chunk
        return data

    length = read(2)[1] & 0x7F
    if length == 126:
        length = int.from_bytes(read(2), "big")
    mask, payload = read(4), read(length)
    return json.loads(bytes(b ^ mask[n % 4] for n, b in enumerate(payload)))


def write_message(conn, message):
    data = json.dumps(message).encode()
    conn.sendall(bytes([0x81, len(data)]) + data)


def trickle(conn, stop):
    """A long frame, a byte at a time: the library's recv never returns."""
    try:
        conn.sendall(b"\x81\x7e\x10\x00")
        while not stop.wait(0.02):
            conn.sendall(b"x")
    except OSError:
        pass


def sign_in(conn):
    write_message(conn, {"type": "auth_required"})
    assert read_message(conn)["type"] == "auth"
    write_message(conn, {"type": "auth_ok"})


def subscribe(conn):
    number = read_message(conn)["id"]
    write_message(conn, {"id": number, "type": "result", "success": True, "result": None})


@pytest.fixture
def real(harness):
    """The client and the real library, against a server that follows one script per connection."""
    stop, listeners = threading.Event(), []

    def start(*scripts, **limits):
        listener = socket.socket()
        listeners.append(listener)
        listener.bind(("127.0.0.1", 0))
        listener.listen(len(scripts))

        def serve():
            for script in scripts:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                threading.Thread(target=run, args=(script, conn), daemon=True).start()

        def run(script, conn):
            with conn:
                handshake(conn)
                script(conn, stop)
                stop.wait(TIMEOUT)

        threading.Thread(target=serve, daemon=True).start()
        url = f"ws://127.0.0.1:{listener.getsockname()[1]}/"
        opened = []

        def connect():
            opened.append(open_websocket(url))
            return opened[-1]

        client = harness.start(connect=connect, clock=time.monotonic, **limits)
        return client, opened

    yield start
    harness.stopping = True
    stop.set()  # ends the trickles, so a client that failed to abort gets free
    for listener in listeners:
        listener.close()


def listen(conn, stop):
    sign_in(conn)
    subscribe(conn)


def test_stuck_reader_is_aborted(harness, real):
    def stick(conn, stop):
        listen(conn, stop)
        trickle(conn, stop)

    client, opened = real(stick, listen, stuck_after=0.6)
    harness.listening()
    started = time.monotonic()
    assert harness.delay() == 1
    assert time.monotonic() - started < 3
    assert client.status()[0] is False
    harness.resume()
    assert harness.listening() == (True, None)
    assert len(opened) == 2
    opened[-1].abort()


def test_a_reader_stuck_when_the_subscription_times_out_is_aborted(harness, real):
    def stick(conn, stop):
        sign_in(conn)
        trickle(conn, stop)

    # No watchdog yet: only the abort before the join can free run_forever.
    client, _ = real(stick, call_timeout=0.2, stuck_after=0.6)
    assert harness.delay() == 1
    assert client.status()[0] is False


def test_stuck_sign_in_is_aborted(harness, real):
    client, _ = real(trickle, sign_in_timeout=0.5)
    started = time.monotonic()
    assert harness.delay() == 1
    assert time.monotonic() - started < 3
    assert client.status() == (False, "Can't reach Home Assistant")


def test_abort_ends_a_blocked_recv_and_never_raises():
    stop = threading.Event()
    listener, thread = ws_server(lambda conn: trickle(conn, stop))
    with listener:
        sock = open_websocket(f"ws://127.0.0.1:{listener.getsockname()[1]}/")
        done = in_thread(lambda: sock.recv(TIMEOUT))
        time.sleep(0.05)
        assert done.empty()
        sock.abort()
        assert isinstance(done.get(timeout=TIMEOUT), Exception)
        sock.abort()
        sock.close()
        sock.abort()
        stop.set()
        thread.join(TIMEOUT)


@pytest.fixture
def rest():
    seen, status = [], [200]

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers["Authorization"],
                         self.headers["Content-Type"], body))
            self.send_response(status[0])
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"[]")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01},
                     daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/core/api", seen, status
    srv.shutdown()
    srv.server_close()


def test_call_service(rest, caplog):
    base, seen, status = rest
    call_service(TOKEN, "notify", "mobile_app_phone", {"message": "hi"}, base_url=base)
    assert seen == [("/core/api/services/notify/mobile_app_phone", f"Bearer {TOKEN}",
                     "application/json", {"message": "hi"})]
    status[0] = 500
    with pytest.raises(HaError) as err:
        call_service(TOKEN, "notify", "x", {"message": "private"}, base_url=base)
    for text in (str(err.value), caplog.text):
        assert TOKEN not in text and "private" not in text
    with pytest.raises(HaError):
        call_service(TOKEN, "notify", "x", {}, base_url="http://127.0.0.1:9")
    with pytest.raises(HaError) as err:  # http.client quotes a bad header in its error
        call_service(TOKEN + "\n", "notify", "x", {}, base_url=base)
    assert TOKEN not in str(err.value) and err.value.__suppress_context__


def test_call_service_goes_to_the_supervisor():
    assert call_service.__kwdefaults__["base_url"] == "http://supervisor/core/api"
    assert open_websocket.__defaults__ == ("ws://supervisor/core/websocket",)
