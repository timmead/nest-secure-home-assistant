import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sac_controller.guard_api import GuardApi, GuardApiError, fetch_timezone


@pytest.fixture
def fake():
    seen = []
    routes = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _do(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else None
            seen.append((self.command, self.path, self.headers.get("Authorization"), body))
            status, payload = routes.get((self.command, self.path), (404, {"error": "Not found"}))
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_PUT = do_POST = _do

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", routes, seen
    srv.shutdown()
    srv.server_close()


def test_calls_carry_token_and_bodies(fake):
    base, routes, seen = fake
    routes[("PUT", "/api/v1/settings")] = (200, {"timezone_name": "Australia/Sydney"})
    routes[("POST", "/api/v1/users")] = (201, {"user": {"name": "Tim", "role": "Owner"}})
    routes[("GET", "/api/v1/users")] = (200, {"users": [{"name": "Tim", "role": "Owner"}]})
    routes[("POST", "/sac/v1/fabric-secret/sync")] = (200, {"ok": True, "fabric_secret_configured": True})
    api = GuardApi(base, lambda: "tok")
    assert api.put_settings("Australia/Sydney")["timezone_name"] == "Australia/Sydney"
    assert api.create_user("Tim", "1234", "Owner")["user"]["role"] == "Owner"
    assert api.list_users() == [{"name": "Tim", "role": "Owner"}]
    assert api.sync_fabric_secret()["ok"] is True
    assert seen[0] == ("PUT", "/api/v1/settings", "Bearer tok", {"timezone_name": "Australia/Sydney"})
    assert seen[1][3] == {"name": "Tim", "pin": "1234", "role": "Owner"}
    routes[("PUT", "/api/v1/settings")] = (200, {})
    api.put_settings(None)
    assert seen[-1][3] == {}


def test_http_error_carries_upstream_message(fake):
    base, routes, _ = fake
    routes[("POST", "/api/v1/users")] = (400, {"error": "PIN must be 4 to 8 ASCII digits"})
    with pytest.raises(GuardApiError) as err:
        GuardApi(base, lambda: "tok").create_user("Tim", "12", "Owner")
    assert err.value.status == 400 and err.value.message == "PIN must be 4 to 8 ASCII digits"


def test_transport_error_is_status_zero():
    with pytest.raises(GuardApiError) as err:
        GuardApi("http://127.0.0.1:9", lambda: "tok", timeout=1).status()
    assert err.value.status == 0


def test_fetch_timezone(fake):
    base, routes, seen = fake
    routes[("GET", "/info")] = (200, {"result": "ok", "data": {"timezone": "Australia/Sydney"}})
    assert fetch_timezone("sup", url=base + "/info") == "Australia/Sydney"
    assert seen[-1][2] == "Bearer sup"
    assert fetch_timezone(None, url=base + "/info") is None
    routes[("GET", "/info")] = (200, {"data": {}})
    assert fetch_timezone("sup", url=base + "/info") is None
    assert fetch_timezone("sup", url="http://127.0.0.1:9/info", timeout=1) is None
