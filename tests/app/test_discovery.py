import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sac_controller import discovery
from sac_controller.discovery import DiscoveryError, announce, announce_forever, build_config


class FakeSupervisor:
    def __init__(self, failures=0):
        self.requests = []
        self.failures = failures
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append((self.path, self.headers.get("Authorization"), body))
                if outer.failures > 0:
                    outer.failures -= 1
                    self.send_response(500)
                    self.end_headers()
                    return
                payload = json.dumps({"result": "ok", "data": {"uuid": "u-123"}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def supervisor():
    made = []

    def make(failures=0):
        s = FakeSupervisor(failures)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def test_build_config():
    assert build_config(host="abc-secure-alarm-companion", token="T") == {
        "host": "abc-secure-alarm-companion", "port": 8420, "token": "T", "controller_port": 8099}


def test_announce(supervisor):
    sup = supervisor()
    uuid = announce({"host": "h"}, supervisor_url=sup.url, supervisor_token="ST")
    assert uuid == "u-123"
    path, auth, body = sup.requests[0]
    assert path == "/discovery"
    assert auth == "Bearer ST"
    assert body == {"service": "secure_alarm_companion", "config": {"host": "h"}}


def test_announce_error(supervisor):
    sup = supervisor(failures=1)
    with pytest.raises(DiscoveryError):
        announce({}, supervisor_url=sup.url, supervisor_token="ST")


def test_announce_forever_waits_for_api_and_retries(supervisor):
    sup = supervisor(failures=2)
    ready = iter([False, False, True])
    sleeps = []
    uuid = announce_forever(lambda: {"host": "h"}, supervisor_url=sup.url, supervisor_token="ST",
                            api_ready=lambda: next(ready), sleep=sleeps.append)
    assert uuid == "u-123"
    assert len(sup.requests) == 3
    assert sleeps == [2.0, 2.0, 5.0, 10.0]


def test_announce_forever_survives_config_errors(supervisor):
    sup = supervisor()
    calls = {"n": 0}

    def config():
        calls["n"] += 1
        if calls["n"] == 1:
            raise FileNotFoundError("/data/options.json")
        return {"host": "h"}

    sleeps = []
    uuid = announce_forever(config, supervisor_url=sup.url, supervisor_token="ST",
                            api_ready=lambda: True, sleep=sleeps.append)
    assert uuid == "u-123"
    assert sleeps == [5.0]
    assert len(sup.requests) == 1


class _Resp:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_announce_wraps_transport_and_shape_errors(monkeypatch):
    monkeypatch.setattr(discovery.urllib.request, "urlopen", lambda *a, **k: _Resp(b"[]"))
    with pytest.raises(DiscoveryError):
        announce({}, supervisor_url="http://x", supervisor_token="ST")

    def broken(*a, **k):
        raise http.client.BadStatusLine("junk")

    monkeypatch.setattr(discovery.urllib.request, "urlopen", broken)
    with pytest.raises(DiscoveryError):
        announce({}, supervisor_url="http://x", supervisor_token="ST")
