import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from sac_controller import fabric_secret_child, provisioning
from sac_controller.api_launcher import build_server
from sac_controller.init_data import init_data, read_token
from sac_controller.provisioning import Provisioning
from tests.app.conftest import UPSTREAM_SERVER

SECRET = "ab" * 36


class FakeGA:
    def __init__(self, result=SECRET, exc=None):
        self.result, self.exc, self.calls = result, exc, []

    def fetch_fabric_secret_hex(self, node_id, device_addr, access_token_path):
        self.calls.append((node_id, device_addr, Path(access_token_path).name))
        if self.exc:
            raise self.exc
        return self.result


def test_child_fetch_ok(tmp_path):
    ga = FakeGA()
    r = fabric_secret_child.fetch("192.168.1.159", "18b43000004052c7",
                                  access_token=tmp_path / "access-token.bin", ga=ga)
    assert r == {"ok": True, "fabric_secret_hex": SECRET}
    assert ga.calls == [(0x18B43000004052C7, "192.168.1.159", "access-token.bin")]


def test_child_fetch_rejects_malformed_secret(tmp_path):
    r = fabric_secret_child.fetch("192.168.1.159", "18b43000004052c7",
                                  access_token=tmp_path / "t", ga=FakeGA(result="zz"))
    assert r["ok"] is False and "zz" not in r["error"]


def test_child_fetch_reports_errors(tmp_path):
    r = fabric_secret_child.fetch("192.168.1.159", "18b43000004052c7", access_token=tmp_path / "t",
                                  ga=FakeGA(exc=TimeoutError("Timed out waking Guard")))
    assert r == {"ok": False, "error": "TimeoutError: Timed out waking Guard"}


@pytest.fixture
def serve(layout):
    if not (UPSTREAM_SERVER / "owner-service/wyse_guard_api.py").is_file():
        pytest.skip("upstream not fetched")
    init_data(layout)
    started = []

    def start(runner):
        server, ctx = build_server(layout, host="127.0.0.1", port=0,
                                   upstream_dir=UPSTREAM_SERVER / "owner-service",
                                   enrollment_dir=UPSTREAM_SERVER / "enrollment",
                                   fabric_secret_runner=runner)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append((server, ctx))
        return f"http://127.0.0.1:{server.server_address[1]}", read_token(layout.token_file)

    yield start
    for server, ctx in started:
        ctx.stop()
        server.shutdown()
        server.server_close()


def post(url, token=None):
    req = urllib.request.Request(url, data=b"{}", method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def enrolled(layout, settings: dict | None = None):
    provisioning.save(layout, Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.42"))
    provisioning.save_guard_ip(layout, "192.168.1.159")
    if settings is not None:
        layout.settings_file.write_text(json.dumps(settings))


def child_ok(ip, node):
    return 0, "openweave chatter\n" + json.dumps({"ok": True, "fabric_secret_hex": SECRET})


def test_sync_requires_token(serve, layout):
    base, _ = serve(child_ok)
    assert post(base + "/sac/v1/fabric-secret/sync")[0] == 401


def test_sync_merges_secret_and_keeps_everything_else(serve, layout):
    calls = []

    def runner(ip, node):
        calls.append((ip, node))
        return child_ok(ip, node)

    existing = {"version": 3, "users": [{"name": "Tim", "pin": "1234"}], "detects": [{"node_id": "x"}],
                "timezone_name": "Australia/Sydney"}
    enrolled(layout, existing)
    base, token = serve(runner)
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 200 and body == {"ok": True, "fabric_secret_configured": True}
    assert SECRET not in json.dumps(body)
    saved = json.loads(layout.settings_file.read_text())
    assert saved == {**existing, "fabric_secret_hex": SECRET}
    assert calls == [("192.168.1.159", "18b43000004052c7")]
    assert oct(layout.settings_file.stat().st_mode & 0o777) == "0o600"


def test_sync_needs_settings_first(serve, layout):
    enrolled(layout, settings=None)
    base, token = serve(child_ok)
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 412 and "settings" in body["error"].lower()


def test_sync_needs_guard_ip(serve, layout):
    provisioning.save(layout, Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.42"))
    layout.settings_file.write_text("{}")
    base, token = serve(child_ok)
    assert post(base + "/sac/v1/fabric-secret/sync", token)[0] == 412


def test_sync_child_failure_is_502_without_secret(serve, layout):
    enrolled(layout, {"version": 1})

    def runner(ip, node):
        return 1, json.dumps({"ok": False, "error": "TimeoutError: Timed out waking Guard"})

    base, token = serve(runner)
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 502 and "Timed out" in body["error"]
    assert "fabric_secret_hex" not in json.loads(layout.settings_file.read_text())


def test_sync_unparseable_child_output(serve, layout):
    enrolled(layout, {"version": 1})
    base, token = serve(lambda ip, node: (-11, "Segmentation fault\n"))
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 502 and "-11" in body["error"]


def test_sync_rejects_ok_without_secret(serve, layout):
    enrolled(layout, {"version": 1})
    base, token = serve(lambda ip, node: (0, json.dumps({"ok": True})))
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 502 and body == {"error": "The Guard returned an invalid fabric secret"}
    assert json.loads(layout.settings_file.read_text()) == {"version": 1}


def test_sync_rejects_non_hex_secret(serve, layout):
    enrolled(layout, {"version": 1})
    base, token = serve(lambda ip, node: (0, json.dumps({"ok": True, "fabric_secret_hex": "zz" * 36})))
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 502 and "zz" not in json.dumps(body)
    assert json.loads(layout.settings_file.read_text()) == {"version": 1}


def test_sync_runner_exception_is_500_json(serve, layout):
    enrolled(layout, {"version": 1})

    def runner(ip, node):
        raise OSError("no exec")

    base, token = serve(runner)
    status, body = post(base + "/sac/v1/fabric-secret/sync", token)
    assert status == 500 and body == {"error": "OSError"}
    assert json.loads(layout.settings_file.read_text()) == {"version": 1}
