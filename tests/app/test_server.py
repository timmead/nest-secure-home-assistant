import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

import pytest

from sac_controller.controller import Controller
from sac_controller.lock_links import LinkStore, LockLink
from sac_controller.options import Options
from sac_controller.server import make_server
from sac_controller.staging import stage
from tests.app.test_lock_links import Home, Jobs
from tests.app.test_staging import Recorder, fake_identity

TOKEN = "t" * 64


@pytest.fixture
def serve(layout, tmp_path):
    servers = []

    def start(ingress: bool, host="192.168.1.20", stage_fn=None, detected=None, commands=None,
              lock_link=None, outbox=None):
        c = Controller(layout, options_loader=lambda: Options(host, "info"),
                       generate_pki=lambda lay, h: fake_identity(lay),
                       stage=stage_fn or (lambda lay: stage(lay, enrollment_dir=tmp_path, run=Recorder(lay))),
                       read_tunnel=lambda: "", api_health=lambda: None,
                       detect_host=lambda: detected)
        srv = make_server(c, host="127.0.0.1", port=0, token_reader=lambda: TOKEN,
                          ingress_peers=frozenset({"127.0.0.1"}) if ingress else frozenset(),
                          commands=commands(c) if callable(commands) else commands,
                          lock_link=lock_link, outbox=outbox)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def call(url, method="GET", body=None, token=None, ctype="application/json", raw=None):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", ctype)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode()
    except urllib.error.HTTPError as err:
        with err:
            return err.code, err.headers.get("Content-Type", ""), err.read().decode()


def test_page_is_ingress_only(serve):
    status, ctype, body = call(serve(ingress=True) + "/")
    assert status == 200 and ctype.startswith("text/html") and "Secure Alarm Companion" in body
    assert call(serve(ingress=False) + "/")[0] == 403


def test_state_needs_ingress_or_token(serve):
    outside = serve(ingress=False)
    assert call(outside + "/controller/v1/state")[0] == 401
    assert call(outside + "/controller/v1/state", token="wrong")[0] == 401
    status, _, body = call(outside + "/controller/v1/state", token=TOKEN)
    assert status == 200 and json.loads(body)["state"] == "UNPROVISIONED"
    assert call(serve(ingress=True) + "/controller/v1/state")[0] == 200


def provisioner(controller):
    """Just enough of Commands to reach the real controller."""
    from sac_controller.commands import Commands

    class Rest:
        start = get = set = status = None

        def checklist(self):
            return {"owner": False, "fabric_secret": False}

    class NoJobs:
        def latest(self):
            return None

    return Commands(controller=controller, enrolment=Rest(), setup=Rest(), jobs=NoJobs(), outbox=Rest(),
                    options=Rest(), people=mock.Mock(), rooms=mock.Mock(), detects=mock.Mock(), tags=mock.Mock(),
                    alarm=mock.Mock(), home=mock.Mock())


PROVISION = "/controller/v2/commands/setup/provision"
IDS = {"guard_node_id": "18b430000000a001", "fabric_id": "0011223344556677"}


def test_provision_over_ingress(serve):
    url = serve(ingress=True, commands=provisioner) + PROVISION
    status, _, body = call(url, "POST", IDS)
    setup = json.loads(body)["result"]["setup"]
    assert status == 200 and setup["state"] == "PROVISIONED" and setup["step"] == "enrol"
    status, _, body = call(url, "POST", IDS)
    assert status == 409 and json.loads(body)["error"]["code"] == "already_done"


@pytest.mark.parametrize("kwargs,expected,code", [
    (dict(body={"guard_node_id": "zz", "fabric_id": "1"}), 400, "invalid"),
    (dict(body={"fabric_id": "1"}), 400, "invalid"),
    (dict(body=[]), 400, "invalid"),
    (dict(raw=b"not json"), 400, None),
    (dict(body={"guard_node_id": "1", "fabric_id": "1"}, ctype="text/plain"), 415, None),
    (dict(raw=b"{" + b" " * 5000 + b"}"), 413, None),
])
def test_provision_rejects_bad_requests(serve, kwargs, expected, code):
    status, _, body = call(serve(ingress=True, commands=provisioner) + PROVISION, "POST", **kwargs)
    assert status == expected
    if code:
        assert json.loads(body)["error"]["code"] == code


def test_a_bad_id_names_its_field(serve):
    url = serve(ingress=True, commands=provisioner) + PROVISION
    for field in IDS:
        assert json.loads(call(url, "POST", {**IDS, field: "zz"})[2])["error"]["field"] == field


def test_provision_needs_host(serve):
    status, _, body = call(serve(ingress=True, host="", commands=provisioner) + PROVISION, "POST", IDS)
    error = json.loads(body)["error"]
    assert status == 412 and error["code"] == "not_ready" and "advertise_host" in error["message"]


def test_unknown_path(serve):
    assert call(serve(ingress=True) + "/nope")[0] == 404


def raw_request(base, path, headers, method="GET"):
    """Send exact header bytes, which urllib would not let us do with non-ASCII values."""
    parts = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    try:
        conn.putrequest(method, path)
        for name, value in headers:
            conn.putheader(name, value)
        conn.endheaders()
        resp = conn.getresponse()
        return resp.status, resp.read().decode()
    finally:
        conn.close()


def test_non_ascii_bearer_is_unauthorised(serve):
    status, _ = raw_request(serve(ingress=False), "/controller/v1/state",
                            [("Authorization", b"Bearer \xc3\xa9" + b"x" * 10)])
    assert status == 401


@pytest.mark.parametrize("value", ["abc", "-1"])
def test_malformed_content_length_is_400(serve, value):
    status, body = raw_request(serve(ingress=True, commands=provisioner), PROVISION,
                               [("Content-Type", "application/json"), ("Content-Length", value)],
                               method="POST")
    assert status == 400 and "error" in json.loads(body)


def test_provision_unexpected_error_is_a_500(serve):
    def missing(lay):
        raise FileNotFoundError("/data/missing")

    url = serve(ingress=True, stage_fn=missing, commands=provisioner) + PROVISION
    status, _, body = call(url, "POST", IDS)
    assert status == 500 and "/data/missing" in json.loads(body)["error"]["message"]


def test_provision_with_a_corrupt_record_is_a_500_not_a_400(serve, layout):
    layout.provisioning_file.parent.mkdir(parents=True, exist_ok=True)
    layout.provisioning_file.write_text("")
    status, _, body = call(serve(ingress=True, commands=provisioner) + PROVISION, "POST", IDS)
    assert status == 500 and "unreadable" in json.loads(body)["error"]["message"]


def test_handler_has_a_socket_timeout():
    from sac_controller import server as srv_mod
    srv = srv_mod.make_server(None, host="127.0.0.1", port=0, token_reader=lambda: "x")
    try:
        assert srv.RequestHandlerClass.timeout == 30
    finally:
        srv.server_close()


def test_provision_with_mismatched_host_is_409(serve):
    url = serve(ingress=True, host="", detected="192.168.1.50", commands=provisioner) + PROVISION
    status, _, text = call(url, "POST", {**IDS, "advertise_host": "192.168.1.51"})
    error = json.loads(text)["error"]
    assert status == 409 and error["code"] == "conflict" and "192.168.1.50" in error["message"]
    status, _, text = call(url, "POST", {**IDS, "advertise_host": 7})
    assert status == 400 and json.loads(text)["error"]["field"] == "advertise_host"
    status, _, text = call(url, "POST", {**IDS, "advertise_host": "192.168.1.50"})
    assert status == 200 and json.loads(text)["result"]["setup"]["advertise_host"] == "192.168.1.50"


class FakeCommands:
    def __init__(self, error=None):
        self.error, self.calls, self.number = error, [], 1

    def run(self, name, params, caller=None):
        self.caller = caller
        self.calls.append((name, params))
        if self.error:
            raise self.error
        return {"ran": name}

    def state(self):
        return {"number": self.number}


def test_commands_need_ingress_or_the_token(serve):
    fake = FakeCommands()
    outside = serve(ingress=False, commands=fake) + "/controller/v2/commands/options/get"
    for token in (None, "wrong"):
        status, _, body = call(outside, "POST", {}, token=token)
        assert status == 401 and json.loads(body)["error"]["code"] == "unauthorized"
    assert fake.calls == []
    for base, token in ((outside, TOKEN), (serve(ingress=True, commands=fake) +
                                           "/controller/v2/commands/options/get", None)):
        status, _, body = call(base, "POST", {"a": 1}, token=token)
        assert status == 200 and json.loads(body) == {"result": {"ran": "options/get"}}
    assert fake.calls == [("options/get", {"a": 1})] * 2


def test_command_errors(serve, caplog):
    from sac_controller.jobs import Busy
    url = serve(ingress=True, commands=FakeCommands(Busy("wait", job="j-1"))) + "/controller/v2/commands/x"
    status, _, body = call(url, "POST", {})
    assert status == 409 and json.loads(body) == {"error": {"code": "busy", "message": "wait", "job": "j-1"}}
    url = serve(ingress=True, commands=FakeCommands(RuntimeError("PIN 482915"))) + "/controller/v2/commands/x"
    status, _, body = call(url, "POST", {})
    assert status == 500 and json.loads(body)["error"]["code"] == "failed"
    assert "482915" not in body and "482915" not in caplog.text and "RuntimeError" in caplog.text


def test_a_command_knows_who_asks(serve):
    fake = FakeCommands()
    url = serve(ingress=True, commands=fake) + "/controller/v2/commands/people/view_pin"
    for headers, caller in (({}, None), ({"X-Remote-User-Id": "u1"}, "u1")):
        req = urllib.request.Request(url, data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", **headers})
        urllib.request.urlopen(req, timeout=10).close()
        assert fake.caller == caller


def test_only_lists_from_the_integration_may_be_long(serve):
    base = serve(ingress=True, commands=FakeCommands()) + "/controller/v2/commands/"
    long = b'{"x": "' + b"x" * 50_000 + b'"}'
    for part in ("people", "rooms"):
        assert call(f"{base}{part}/sync", "POST", raw=long)[0] == 200
        assert call(f"{base}{part}/set", "POST", raw=long)[0] == 413


@pytest.mark.parametrize("path", ["provision", "enrol", "setup", "settings", "settings/retry"])
def test_the_replaced_routes_are_gone(serve, path):
    base = serve(ingress=True, commands=FakeCommands()) + f"/controller/v1/{path}"
    assert call(base)[0] == 404 and call(base, "POST", {})[0] == 404


def read_event(resp):
    lines = []
    while True:
        line = resp.readline().decode().rstrip("\n")
        if not line:
            return lines
        lines.append(line)


def test_event_stream(serve, monkeypatch):
    from sac_controller import server
    monkeypatch.setattr(server, "EVENT_POLL_S", 0.02)
    monkeypatch.setattr(server, "EVENT_KEEPALIVE_S", 0.1)
    fake = FakeCommands()
    url = serve(ingress=False, commands=fake) + "/controller/v2/events"
    assert call(url)[0] == 401
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        assert resp.headers["Content-Type"] == "text/event-stream"
        assert read_event(resp) == ["event: state", 'data: {"number": 1}']
        assert read_event(resp) == [": keepalive"]
        fake.number = 2
        event = read_event(resp)
        while event == [": keepalive"]:
            event = read_event(resp)
        assert event == ["event: state", 'data: {"number": 2}']


def test_event_streams_are_limited(serve, monkeypatch):
    from sac_controller import server
    monkeypatch.setattr(server, "MAX_STREAMS", 1)
    monkeypatch.setattr(server, "EVENT_POLL_S", 0.02)
    monkeypatch.setattr(server, "EVENT_KEEPALIVE_S", 0.02)
    url = serve(ingress=True, commands=FakeCommands()) + "/controller/v2/events"
    with urllib.request.urlopen(url, timeout=10) as resp:
        read_event(resp)
        assert call(url)[0] == 503
    for _ in range(200):  # a client that left makes room
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                assert read_event(resp)
            return
        except urllib.error.HTTPError as err:
            err.close()
            time.sleep(0.02)
    pytest.fail("the stream was never released")


def test_page_has_enrol_form(serve):
    _, _, body = call(serve(ingress=True) + "/")
    assert 'id="enrol"' in body and 'id="guardcode"' in body and 'autocomplete="off"' in body
    # Safari offers saved logins for anything that looks like a login form, whatever
    # autocomplete says: no form element, no password field, no masked text.
    enrol = body[body.index('id="enrol"'):body.index('id="setup"')]
    assert body.count("<form") == 1 and '<form id="provision"' in body  # only the IDs form
    assert 'type="password"' not in body and "text-security" not in body
    assert 'type="button"' in enrol


def test_page_has_setup_panel_without_login_signals(serve):
    _, _, body = call(serve(ingress=True) + "/")
    panel = body[body.index('id="setup"'):body.index('id="ready"')]
    assert 'id="ownername"' in panel and 'id="ownerpin"' in panel and 'inputmode="numeric"' in panel
    assert "<form" not in panel and 'type="password"' not in body and "text-security" not in body


def test_page_setup_checklist(serve):
    _, _, body = call(serve(ingress=True) + "/")
    assert "Not needed if there is an owner already" in body
    assert "Now test the Master Passcode at the Guard's keypad." in body
    assert "Guard left setup mode" in body and "All settings accepted" in body


def test_guard_logs_zip_is_ingress_only(layout, tmp_path):
    import io
    import zipfile
    from sac_controller import guard_logs
    layout.bdx_dir.mkdir(parents=True)
    (layout.bdx_dir / "00001-syslog-flintstone.bin").write_bytes(b"syslog line\n")
    c = Controller(layout, options_loader=lambda: Options("192.168.1.20", "info"),
                   generate_pki=lambda lay, h: fake_identity(lay), stage=lambda lay: None,
                   read_tunnel=lambda: "", api_health=lambda: None, detect_host=lambda: None)
    for ingress, expected in ((True, 200), (False, 403)):
        srv = make_server(c, host="127.0.0.1", port=0, token_reader=lambda: TOKEN,
                          ingress_peers=frozenset({"127.0.0.1"}) if ingress else frozenset(),
                          guard_logs=lambda: guard_logs.build_zip(layout))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/controller/v1/guard-logs.zip"
            try:
                with urllib.request.urlopen(url, timeout=10) as resp:
                    status, ctype, body = resp.status, resp.headers["Content-Type"], resp.read()
                    disp = resp.headers["Content-Disposition"]
            except urllib.error.HTTPError as err:
                status, ctype, body, disp = err.code, "", b"", ""
            assert status == expected
            if ingress:
                assert ctype == "application/zip" and "guard-logs.zip" in disp
                assert zipfile.ZipFile(io.BytesIO(body)).read("00001-syslog-flintstone.bin") == b"syslog line\n"
        finally:
            srv.shutdown()
            srv.server_close()


LOCK_LINKS = "/controller/v1/lock-links"


@pytest.fixture
def locks(tmp_path):
    """A LockLink with a fake Home Assistant: one Z-Wave lock and one Matter lock."""
    store, jobs, home = LinkStore(tmp_path / "links.json"), Jobs(), Home()
    link = LockLink(store, jobs, call=home, status=home.status)
    link.store, link.jobs, link.home = store, jobs, home
    return link


def post_link(base, body):
    status, _, answer = call(base + LOCK_LINKS, "POST", body)
    return status, json.loads(answer)


def test_lock_links_are_ingress_only(serve, locks):
    outside = serve(ingress=False, lock_link=locks)
    assert call(outside + LOCK_LINKS)[0] == 403
    assert call(outside + LOCK_LINKS, token=TOKEN)[0] == 403
    body = {"device_id": "front", "linked": True}
    assert call(outside + LOCK_LINKS, "POST", body)[0] == 403
    assert call(outside + LOCK_LINKS, "POST", body, token=TOKEN)[0] == 403
    assert locks.store.links() == {} and locks.home.calls == []


def test_without_a_lock_link_there_is_no_route(serve):
    base = serve(ingress=True)
    assert call(base + LOCK_LINKS)[0] == 404
    assert post_link(base, {"phone": None})[0] == 404


def test_link_and_unlink(serve, locks):
    base = serve(ingress=True, lock_link=locks)
    status, _, body = call(base + LOCK_LINKS)
    assert status == 200
    assert set(json.loads(body)) == {"listening", "reason", "locks", "phones", "phone", "job",
                                     "last", "time_zone"}
    status, answer = post_link(base, {"device_id": "front", "linked": True})
    assert status == 200 and [r["linked"] for r in answer["locks"]] == [True, False]
    assert locks.store.links()["front"].name == "Front Door Lock"
    status, answer = post_link(base, {"device_id": "front", "linked": False})
    assert status == 200 and [r["linked"] for r in answer["locks"]] == [False, False]
    assert locks.store.links() == {}


def test_set_and_remove_the_inside_window(serve, locks):
    base = serve(ingress=True, lock_link=locks)
    window = {"days": [1, 5], "start_min": 420, "end_min": 660}
    status, answer = post_link(base, {"device_id": "front", "inside": window})
    assert status == 200 and [r["inside"] for r in answer["locks"]] == [window, None]
    assert json.loads(call(base + LOCK_LINKS)[2])["locks"][0]["inside"] == window
    status, answer = post_link(base, {"device_id": "front", "inside": {**window, "days": []}})
    assert status == 400 and "at least one day" in answer["error"]
    status, answer = post_link(base, {"device_id": "front", "inside": None})
    assert status == 200 and [r["inside"] for r in answer["locks"]] == [None, None]


@pytest.mark.parametrize("device_id", ["matter", "unknown"])
def test_cannot_link_an_unsupported_or_unknown_lock(serve, locks, device_id):
    base = serve(ingress=True, lock_link=locks)
    status, answer = post_link(base, {"device_id": device_id, "linked": True})
    assert status == 400 and "error" in answer
    assert locks.store.links() == {}


def test_can_unlink_a_lock_that_is_gone(serve, locks):
    locks.store.set_linked("gone", "Attic", True, 1.0)
    base = serve(ingress=True, lock_link=locks)
    row = json.loads(call(base + LOCK_LINKS)[2])["locks"][0]
    assert (row["device_id"], row["found"], row["linked"]) == ("gone", False, True)
    assert post_link(base, {"device_id": "gone", "linked": False})[0] == 200
    assert locks.store.links() == {}


def test_unlink_drops_the_job(serve, locks):
    locks.store.set_linked("front", "Front Door Lock", True, 1.0)
    base = serve(ingress=True, lock_link=locks)
    assert post_link(base, {"device_id": "front", "linked": False})[0] == 200
    assert locks.jobs.calls == [("drop", "front")]


def test_phone_must_be_in_the_list(serve, locks):
    base = serve(ingress=True, lock_link=locks)
    status, answer = post_link(base, {"phone": "mobile_app_other"})
    assert status == 400 and "error" in answer and locks.store.phone() is None
    assert post_link(base, {"phone": "mobile_app_tims_phone"})[1]["phone"] == "mobile_app_tims_phone"
    assert post_link(base, {"phone": None})[1]["phone"] is None


def test_a_failed_save_answers_with_an_error(serve, locks, monkeypatch):
    def full_disk(path, text):
        raise OSError("private detail")

    base = serve(ingress=True, lock_link=locks)
    monkeypatch.setattr("sac_controller.lock_links._write_atomic", full_disk)
    status, answer = post_link(base, {"device_id": "front", "linked": True})
    assert status == 500 and "not saved" in answer["error"] and "private" not in answer["error"]


class FakeOutbox:
    def summary(self):
        return {"state": "pending", "pins": {"delivered": False, "refused": False, "overdue": True}}


def test_state_has_the_settings_summary_without_names(serve):
    status, _, body = call(serve(ingress=False, outbox=FakeOutbox()) + "/controller/v1/state", token=TOKEN)
    assert status == 200 and json.loads(body)["settings"]["pins"]["overdue"] is True
    assert "settings" not in json.loads(call(serve(ingress=True) + "/controller/v1/state")[2])
