import json
import threading
import urllib.error
import urllib.request

import pytest

from sac_controller.api_launcher import build_server
from sac_controller.init_data import init_data, read_token
from tests.app.conftest import UPSTREAM_SERVER


@pytest.fixture
def running(layout):
    if not (UPSTREAM_SERVER / "owner-service/wyse_guard_api.py").is_file():
        pytest.skip("upstream not fetched")
    init_data(layout)
    enrollment_dir = UPSTREAM_SERVER / "enrollment"
    server, ctx = build_server(layout, host="127.0.0.1", port=0,
                               upstream_dir=UPSTREAM_SERVER / "owner-service",
                               enrollment_dir=enrollment_dir)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", ctx, read_token(layout.token_file)
    ctx.stop()
    server.shutdown()
    server.server_close()
    t.join(timeout=5)


def call(url, method="GET", token=None, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def test_context_uses_layout_paths(running, layout):
    _, ctx, token = running
    assert ctx.state_file == layout.state_file
    assert ctx.settings_file == layout.settings_file
    assert ctx.accounts_db == layout.accounts_db
    assert ctx.command_file == layout.command_file
    assert ctx.command_result_file == layout.command_result_file
    assert ctx.detect_enroll_script.name == "detect_enroll.py"
    assert ctx.gateway_container is None
    assert ctx.ghome.enabled is False
    assert ctx.token == token


def test_health_is_open(running):
    base, _, _ = running
    status, body = call(base + "/api/v1/health")
    assert status == 200 and body["ok"] is True


@pytest.mark.parametrize("method,path", [
    ("GET", "/ghome/oauth/authorize"),
    ("POST", "/ghome/oauth/token"),
    ("POST", "/api/v1/ghome/sync"),
    ("GET", "/api/v1/ghome"),
])
def test_ghome_routes_are_gone(running, method, path):
    base, _, token = running
    status, body = call(base + path, method=method, token=token,
                        body={} if method == "POST" else None)
    assert status == 404
    assert body == {"error": "Not found"}


def test_auth_still_enforced(running):
    base, _, token = running
    assert call(base + "/api/v1/status")[0] == 401
    assert call(base + "/api/v1/status", token=token)[0] != 401


def test_diagnostics_wrap_the_upstream_module(running):
    import sys
    api = sys.modules["wyse_guard_api"]
    assert hasattr(api.dispatch_guard_command, "__wrapped__")
    assert hasattr(api.guard_alarm.read_status, "__wrapped__")
    assert getattr(api.dispatch_guard_command, "__sac_retry__", False) is True


def test_command_posts_are_counted_for_the_retry_gate(running):
    from sac_controller import command_retry
    base, _, token = running
    counter = command_retry.command_requests
    for path in ("/api/v1/command/arm", "/api/v1/command/disarm", "/api/v1/command/panic"):
        before = counter.value()
        call(base + path, method="POST", token=token, body={"mode": "bogus"})
        assert counter.value() == before + 1, path
    before = counter.value()
    call(base + "/api/v1/command/armx", method="POST", token=token, body={})
    call(base + "/api/v1/users", method="POST", token=token, body={})
    call(base + "/api/v1/status", token=token)
    assert counter.value() == before


def test_user_changes_need_no_master_passcode(running):
    base, _, token = running
    status, body = call(base + "/api/v1/users", "POST", token,
                        {"name": "Owner", "pin": "123456", "role": "Owner"})
    assert status == 201, body
    status, body = call(base + "/api/v1/users", "POST", token,
                        {"name": "Alex", "pin": "246810", "role": "Family"})
    assert status == 201, body
    uid = body["user"]["id"]
    status, body = call(f"{base}/api/v1/users/{uid}", "PUT", token, {"name": "Alexa"})
    assert status == 200, body
    status, body = call(f"{base}/api/v1/users/{uid}", "DELETE", token)
    assert status == 200, body


def test_new_upstream_routes_are_blocked(running):
    base, _, token = running
    for tok in (None, token):
        for method, path in (("GET", "/"), ("GET", "/setup"), ("GET", "/api/v1/setup/state"),
                             ("POST", "/api/v1/setup/scan"), ("GET", "/api/v1/homekit/status"),
                             ("POST", "/api/v1/pairing-qr")):
            status, _ = call(base + path, method, tok, {} if method == "POST" else None)
            assert status == 404, (method, path, tok is not None)
    assert call(base + "/api/v1/health")[0] == 200


def test_homekit_is_off(running):
    _, ctx, _ = running
    assert ctx.homekit.enabled is False
