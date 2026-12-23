import json
import types

import pytest

from sac_controller import enroll_child


class FakeGE(types.SimpleNamespace):
    def __init__(self, **kw):
        kw.setdefault("bound", True)
        kw.setdefault("pre_bound", False)
        kw.setdefault("pre_raises", False)
        super().__init__(GUARD_NODE_ID="18b43000004052c7", FABRIC_ID="0d4f87e913021285",
                         calls=[], **kw)

    def validate_setup_code(self, code):
        code = code.strip().upper()
        if len(code) != 6:
            raise ValueError("Setup code must be 6 alphanumeric characters")
        return code

    def validate_service_config(self, path):
        self.calls.append(("sc", path.name))
        return b"\xd5config"

    def issue_token(self, db):
        self.calls.append(("token", db.name))
        return b"t" * 64

    def wake_guard(self, addr):
        self.calls.append(("wake", addr))

    def query_db_binding(self, db):
        issued = any(c[0] == "token" for c in self.calls)
        if not issued:
            if self.pre_raises:
                raise RuntimeError("no such table: enrollment")
            return {"node": self.GUARD_NODE_ID, "bound_at": 1766400000} if self.pre_bound else None
        bound = self.pre_bound or self.bound
        return {"node": self.GUARD_NODE_ID, "bound_at": 1766400000 if bound else None}


class FakeDM:
    def __init__(self, fail_at=None):
        self.fail_at, self.calls = fail_at, []

    def ConnectDirectWithPairingCode(self, node, deviceAddr, pairingCode):  # noqa: N802,N803
        self.calls.append(("connect", node, deviceAddr, pairingCode))
        if self.fail_at == "connect":
            raise RuntimeError("Weave Error 4099: Timeout")

    def RegisterServicePairAccount(self, svc, account, sc, token, init):  # noqa: N802
        self.calls.append(("register", svc, account, sc, token, init))
        if self.fail_at == "register":
            raise RuntimeError("Device Error: [ Common(00000000):20 ] Timeout")

    def Close(self):  # noqa: N802
        self.calls.append(("close",))


def test_success_runs_upstream_sequence(layout):
    ge, dm = FakeGE(), FakeDM()
    ticks = iter([10.0, 13.5])
    r = enroll_child.enrol("192.168.1.159", "ab12cd", layout=layout, ge=ge,
                           device_manager=lambda: dm, clock=lambda: next(ticks))
    assert r["ok"] is True and r["stage"] == "done" and r["error"] is None
    assert r["elapsed_s"] == 3.5 and r["db_row"]["bound_at"] == 1766400000
    assert ge.calls == [("sc", "service-config.weave"), ("token", "accounts.sqlite"),
                        ("wake", "192.168.1.159")]
    assert dm.calls[0] == ("connect", 0x18B43000004052C7, "192.168.1.159", "AB12CD")
    assert dm.calls[1] == ("register", 0x18B4300100000001, "my-home", b"\xd5config", b"t" * 64, b"")
    assert dm.calls[-1] == ("close",)


@pytest.mark.parametrize("fail_at,stage", [("connect", "connect"), ("register", "register")])
def test_failure_reports_stage_and_error(layout, fail_at, stage):
    ge, dm = FakeGE(bound=False), FakeDM(fail_at)
    r = enroll_child.enrol("192.168.1.159", "AB12CD", layout=layout, ge=ge,
                           device_manager=lambda: dm, clock=lambda: 1.0)
    assert r["ok"] is False and r["stage"] == stage
    assert r["error"].startswith("RuntimeError: ")
    assert dm.calls[-1] == ("close",)
    assert "AB12CD" not in json.dumps(r)


def test_unbound_row_is_not_success(layout):
    r = enroll_child.enrol("192.168.1.159", "AB12CD", layout=layout, ge=FakeGE(bound=False),
                           device_manager=FakeDM, clock=lambda: 1.0)
    assert r["ok"] is False and r["stage"] == "done"
    assert r["error"] == "The Guard did not bind to this service"


def test_already_bound_stops_before_token(layout):
    ge, dm = FakeGE(pre_bound=True), FakeDM()
    r = enroll_child.enrol("192.168.1.159", "AB12CD", layout=layout, ge=ge,
                           device_manager=lambda: dm, clock=lambda: 1.0)
    assert r["ok"] is False and r["stage"] == "already_bound"
    assert "already bound" in r["error"] and r["db_row"]["bound_at"] == 1766400000
    assert [c[0] for c in ge.calls] == ["sc"] and dm.calls == []


def test_precheck_error_is_ignored(layout):
    r = enroll_child.enrol("192.168.1.159", "AB12CD", layout=layout, ge=FakeGE(pre_raises=True),
                           device_manager=FakeDM, clock=lambda: 1.0)
    assert r["ok"] is True


def test_error_notes_when_guard_bound_anyway(layout):
    r = enroll_child.enrol("192.168.1.159", "AB12CD", layout=layout, ge=FakeGE(bound=True),
                           device_manager=lambda: FakeDM("register"), clock=lambda: 1.0)
    assert r["ok"] is False and r["stage"] == "register"
    assert r["error"].endswith(" (the Guard did bind; wait for it to connect before retrying)")


def test_missing_ids_fail_before_contacting_guard(layout):
    ge = FakeGE()
    ge.GUARD_NODE_ID = ""
    r = enroll_child.enrol("192.168.1.159", "AB12CD", layout=layout, ge=ge,
                           device_manager=FakeDM, clock=lambda: 1.0)
    assert r["ok"] is False and r["stage"] == "validate"
    assert "nest-secure-resurrection.env" in r["error"]
    assert ge.calls == []


def test_bad_code_fails_validation_without_echoing_it(layout):
    r = enroll_child.enrol("192.168.1.159", "SECRET-TOO-LONG", layout=layout, ge=FakeGE(),
                           device_manager=FakeDM, clock=lambda: 1.0)
    assert r["stage"] == "validate" and "SECRET" not in json.dumps(r)


def test_main_prints_json_on_last_line(monkeypatch, capsys, layout):
    monkeypatch.setattr(enroll_child, "_load_modules",
                        lambda: (FakeGE(), FakeDM))
    monkeypatch.setattr(enroll_child.Layout, "from_env", classmethod(lambda cls: layout))
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(readline=lambda: "AB12CD\n"))
    rc = enroll_child.main(["--guard-ip", "192.168.1.159"])
    out = capsys.readouterr().out.splitlines()
    assert rc == 0 and json.loads(out[-1])["ok"] is True
    assert out[-2] == ""


def test_main_reports_import_failure(monkeypatch, capsys):
    def boom():
        raise ImportError("No module named 'openweave'")
    monkeypatch.setattr(enroll_child, "_load_modules", boom)
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(readline=lambda: "AB12CD\n"))
    rc = enroll_child.main(["--guard-ip", "192.168.1.159"])
    result = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 1 and result["stage"] == "import" and "openweave" in result["error"]
