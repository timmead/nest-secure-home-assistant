import http.client
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from sac_controller import enrolment as enrolment_mod
from sac_controller.controller import Controller
from sac_controller.lock_links import LinkStore, LockLink
from sac_controller.options import Options
from sac_controller.server import make_server
from sac_controller.staging import stage
from tests.app.test_lock_links import Home, Jobs, entity
from tests.app.test_staging import Recorder, fake_identity

TOKEN = "t" * 64


@pytest.fixture
def serve(layout, tmp_path):
    servers = []

    def start(ingress: bool, host="192.168.1.20", stage_fn=None, detected=None, enrol=None, setup=None,
              lock_link=None, outbox=None):
        c = Controller(layout, options_loader=lambda: Options(host, "info"),
                       generate_pki=lambda lay, h: fake_identity(lay),
                       stage=stage_fn or (lambda lay: stage(lay, enrollment_dir=tmp_path, run=Recorder(lay))),
                       read_tunnel=lambda: "", api_health=lambda: None,
                       detect_host=lambda: detected)
        srv = make_server(c, host="127.0.0.1", port=0, token_reader=lambda: TOKEN,
                          ingress_peers=frozenset({"127.0.0.1"}) if ingress else frozenset(),
                          enrolment=enrol, setup=setup, lock_link=lock_link, outbox=outbox)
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


def test_provision_over_ingress(serve):
    base = serve(ingress=True)
    status, _, body = call(base + "/controller/v1/provision", "POST",
                           {"guard_node_id": "18b430000000a001", "fabric_id": "0011223344556677"})
    assert status == 200 and json.loads(body)["state"] == "PROVISIONED"
    status, _, body = call(base + "/controller/v1/provision", "POST",
                           {"guard_node_id": "18b430000000a001", "fabric_id": "0011223344556677"})
    assert status == 409 and "error" in json.loads(body)


@pytest.mark.parametrize("kwargs,expected", [
    (dict(body={"guard_node_id": "zz", "fabric_id": "1"}), 400),
    (dict(body={"fabric_id": "1"}), 400),
    (dict(raw=b"not json"), 400),
    (dict(body={"guard_node_id": "1", "fabric_id": "1"}, ctype="text/plain"), 415),
    (dict(raw=b"{" + b" " * 5000 + b"}"), 413),
])
def test_provision_rejects_bad_requests(serve, kwargs, expected):
    assert call(serve(ingress=True) + "/controller/v1/provision", "POST", **kwargs)[0] == expected


def test_provision_needs_host(serve):
    status, _, body = call(serve(ingress=True, host="") + "/controller/v1/provision", "POST",
                           {"guard_node_id": "1", "fabric_id": "1"})
    assert status == 412 and "advertise_host" in json.loads(body)["error"]


def test_provision_refused_outside_ingress(serve):
    status, *_ = call(serve(ingress=False) + "/controller/v1/provision", "POST",
                      {"guard_node_id": "1", "fabric_id": "1"}, token=TOKEN)
    assert status == 403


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
    status, body = raw_request(serve(ingress=True), "/controller/v1/provision",
                               [("Content-Type", "application/json"), ("Content-Length", value)],
                               method="POST")
    assert status == 400 and "error" in json.loads(body)


def test_provision_unexpected_error_is_a_500(serve):
    def missing(lay):
        raise FileNotFoundError("/data/missing")

    status, _, body = call(serve(ingress=True, stage_fn=missing) + "/controller/v1/provision", "POST",
                           {"guard_node_id": "18b430000000a001", "fabric_id": "0011223344556677"})
    assert status == 500 and "/data/missing" in json.loads(body)["error"]


def test_provision_with_a_corrupt_record_is_a_500_not_a_400(serve, layout):
    layout.provisioning_file.parent.mkdir(parents=True, exist_ok=True)
    layout.provisioning_file.write_text("")
    status, _, body = call(serve(ingress=True) + "/controller/v1/provision", "POST",
                           {"guard_node_id": "18b430000000a001", "fabric_id": "0011223344556677"})
    assert status == 500 and "unreadable" in json.loads(body)["error"]


def test_handler_has_a_socket_timeout():
    from sac_controller import server as srv_mod
    srv = srv_mod.make_server(None, host="127.0.0.1", port=0, token_reader=lambda: "x")
    try:
        assert srv.RequestHandlerClass.timeout == 30
    finally:
        srv.server_close()


def test_provision_with_mismatched_host_is_409(serve):
    url = serve(ingress=True, host="", detected="192.168.1.50") + "/controller/v1/provision"
    body = {"guard_node_id": "18b430000000a001", "fabric_id": "0011223344556677"}
    status, _, text = call(url, "POST", {**body, "advertise_host": "192.168.1.51"})
    assert status == 409 and "192.168.1.50" in json.loads(text)["error"]
    status, _, text = call(url, "POST", {**body, "advertise_host": 7})
    assert status == 400 and "advertise_host must be a string" in json.loads(text)["error"]
    status, _, text = call(url, "POST", {**body, "advertise_host": "192.168.1.50"})
    assert status == 200 and json.loads(text)["advertise_host"] == "192.168.1.50"


class FakeEnrolment:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    def start(self, guard_ip, entry_key):
        self.calls.append((guard_ip, entry_key))
        if self.error:
            raise self.error
        return {"state": "running", "guard_ip": guard_ip, "started_at": 1.0}

    def status(self):
        return {"state": "idle"}


def test_enrol_post_starts_job(serve):
    fake = FakeEnrolment()
    base = serve(ingress=True, enrol=fake)
    status, _, body = call(base + "/controller/v1/enrol", "POST",
                           {"guard_ip": "192.168.1.159", "entry_key": "AB12CD"})
    assert status == 202 and json.loads(body)["state"] == "running"
    assert fake.calls == [("192.168.1.159", "AB12CD")]
    assert "AB12CD" not in body


def test_enrol_get_status(serve):
    status, _, body = call(serve(ingress=True, enrol=FakeEnrolment()) + "/controller/v1/enrol")
    assert status == 200 and json.loads(body) == {"state": "idle"}


def test_enrol_is_ingress_only(serve):
    base = serve(ingress=False, enrol=FakeEnrolment())
    assert call(base + "/controller/v1/enrol", "POST", {"guard_ip": "x", "entry_key": "y"},
                token=TOKEN)[0] == 403
    assert call(base + "/controller/v1/enrol", token=TOKEN)[0] == 403


def test_enrol_error_status_passes_through(serve):
    base = serve(ingress=True, enrol=FakeEnrolment(enrolment_mod.EnrolmentBusy("busy")))
    status, _, body = call(base + "/controller/v1/enrol", "POST",
                           {"guard_ip": "192.168.1.159", "entry_key": "AB12CD"})
    assert status == 409 and json.loads(body) == {"error": "busy"}


@pytest.mark.parametrize("payload", [[], {"guard_ip": "192.168.1.159"}, {"guard_ip": 1, "entry_key": "AB12CD"}])
def test_enrol_rejects_bad_body(serve, payload):
    fake = FakeEnrolment()
    status, _, _ = call(serve(ingress=True, enrol=fake) + "/controller/v1/enrol", "POST", payload)
    assert status == 400 and fake.calls == []


def test_enrol_absent_without_enrolment(serve):
    assert call(serve(ingress=True) + "/controller/v1/enrol")[0] == 404


def test_page_has_enrol_form(serve):
    _, _, body = call(serve(ingress=True) + "/")
    assert 'id="enrol"' in body and 'id="guardcode"' in body and 'autocomplete="off"' in body
    # Safari offers saved logins for anything that looks like a login form, whatever
    # autocomplete says: no form element, no password field, no masked text.
    enrol = body[body.index('id="enrol"'):body.index("</div>", body.index('id="enrol"'))]
    assert body.count("<form") == 1 and '<form id="provision"' in body  # only the IDs form
    assert 'type="password"' not in body and "text-security" not in body
    assert 'type="button"' in enrol


class FakeSetup:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    def start(self, owner_name, pin):
        self.calls.append((owner_name, pin))
        if self.error:
            raise self.error
        return {"state": "running", "steps": [], "checklist": {}}

    def status(self):
        return {"state": "idle", "steps": [], "checklist": {"settings_saved": False}}


def test_setup_post_starts_job_without_echoing_pin(serve):
    fake = FakeSetup()
    status, _, body = call(serve(ingress=True, setup=fake) + "/controller/v1/setup", "POST",
                           {"owner_name": "Tim", "pin": "482915"})
    assert status == 202 and json.loads(body)["state"] == "running"
    assert fake.calls == [("Tim", "482915")] and "482915" not in body


def test_setup_get_and_ingress_only(serve):
    assert json.loads(call(serve(ingress=True, setup=FakeSetup()) + "/controller/v1/setup")[2])["state"] == "idle"
    base = serve(ingress=False, setup=FakeSetup())
    assert call(base + "/controller/v1/setup", token=TOKEN)[0] == 403
    assert call(base + "/controller/v1/setup", "POST", {"owner_name": "a", "pin": "1234"}, token=TOKEN)[0] == 403


@pytest.mark.parametrize("payload", [{"owner_name": "Tim"}, {"owner_name": 1, "pin": "1234"}, []])
def test_setup_rejects_bad_body(serve, payload):
    fake = FakeSetup()
    assert call(serve(ingress=True, setup=fake) + "/controller/v1/setup", "POST", payload)[0] == 400
    assert fake.calls == []


def test_page_has_setup_panel_without_login_signals(serve):
    _, _, body = call(serve(ingress=True) + "/")
    panel = body[body.index('id="setup"'):body.index("</div>", body.index('id="setup"'))]
    assert 'id="ownername"' in panel and 'id="ownerpin"' in panel and 'inputmode="numeric"' in panel
    assert "<form" not in panel and 'type="password"' not in body and "text-security" not in body


def test_page_setup_checklist_and_single_timer(serve):
    _, _, body = call(serve(ingress=True) + "/")
    assert "not needed if an owner exists" in body
    assert "Guard acknowledged settings:" in body and "Then test the Master Passcode at the Guard's keypad." in body
    assert "Guard left setup mode" in body and "All settings accepted" in body
    assert 'id="setuppush"' in body
    assert "setTimeout(pollSetup" not in body and body.count("setTimeout(() => { setupTimer = null") == 1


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
                                     "last"}
    status, answer = post_link(base, {"device_id": "front", "linked": True})
    assert status == 200 and [r["linked"] for r in answer["locks"]] == [True, False]
    assert locks.store.links()["front"].name == "Front Door Lock"
    status, answer = post_link(base, {"device_id": "front", "linked": False})
    assert status == 200 and [r["linked"] for r in answer["locks"]] == [False, False]
    assert locks.store.links() == {}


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
    def __init__(self):
        self.calls = []

    def status(self):
        return {"state": "pending", "users": [{"id": "1", "name": "Ann", "state": "active"}], "groups": []}

    def summary(self):
        return {"state": "pending", "pins": {"delivered": False, "refused": False, "overdue": True}}

    def retry_now(self):
        self.calls.append("retry")

    def resend_all(self):
        self.calls.append("resend")


def test_state_has_the_settings_summary_without_names(serve):
    status, _, body = call(serve(ingress=False, outbox=FakeOutbox()) + "/controller/v1/state", token=TOKEN)
    assert status == 200 and json.loads(body)["settings"]["pins"]["overdue"] is True
    assert "Ann" not in body
    assert "settings" not in json.loads(call(serve(ingress=True) + "/controller/v1/state")[2])


def test_settings_status_and_actions(serve):
    box = FakeOutbox()
    base = serve(ingress=True, outbox=box) + "/controller/v1/settings"
    assert json.loads(call(base)[2])["users"][0]["name"] == "Ann"
    for action in ("retry", "resend"):
        status, _, body = call(f"{base}/{action}", "POST", {})
        assert status == 200 and json.loads(body)["state"] == "pending"
    assert box.calls == ["retry", "resend"]


def test_settings_are_ingress_only(serve):
    box = FakeOutbox()
    base = serve(ingress=False, outbox=box) + "/controller/v1/settings"
    assert call(base, token=TOKEN)[0] == 403
    for action in ("retry", "resend"):
        assert call(f"{base}/{action}", "POST", {}, token=TOKEN)[0] == 403
    assert box.calls == []
