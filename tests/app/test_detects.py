import json
from types import SimpleNamespace

import pytest

from sac_controller import detect_child, detects as mod
from sac_controller.controller import Conflict, InvalidRequest, NotReady
from sac_controller.detects import Armed, DetectNotFound, Detects, FIELDS, GuardOffline
from sac_controller.guard_api import GuardApiError
from sac_controller.jobs import Busy, Hardware, Jobs
from sac_controller.rooms import RoomNotFound, Rooms
from tests.app.conftest import load_upstream

GUARD, DOOR, NEW = "18b4300000000001", "18b4300000000002", "18b43000000000aa"
KEY = "AB12CD"


@pytest.fixture(scope="module")
def upstream():
    return load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api")


class FakeApi:
    """Keeps the settings as upstream does, with its own function."""

    def __init__(self, upstream):
        self.up, self.fail, self.calls = upstream, [], []
        self.settings = {"detects": [], "bypass_feature_enabled": True}
        self.state = {"arm_mode": "DISARMED", "online": True, "combined_alarm_state": "NOT_ALARMING"}
        self.put_detect(DOOR, {"fixture_label": "Front door"})
        self.calls.clear()

    def _check(self):
        if self.fail:
            raise self.fail.pop(0)

    def status(self):
        self._check()
        return self.state

    def detects(self):
        # A real Guard can be listed among its own Detects.
        return [{**d, "online": True, "battery_health": "OK"} for d in self.settings["detects"]] + [{"node_id": GUARD}]

    def put_detect(self, node, values):
        self._check()
        self.calls.append((node, values))
        old = next((d for d in self.settings["detects"] if d["node_id"] == node), {})
        self.settings["detects"] = [d for d in self.settings["detects"] if d["node_id"] != node] + [
            self.up.normalize_detect_entry({**old, **values, "node_id": node})]

    def delete_detect(self, node):
        self._check()
        self.settings["detects"] = [d for d in self.settings["detects"] if d["node_id"] != node]


class FakeOutbox:
    refreshed = 0

    def refresh(self):
        self.refreshed += 1

    def status(self):
        return {"detects": [{"id": DOOR, "state": "delivered"}]}


def lines(*reports):
    return [json.dumps(r) if isinstance(r, dict) else r for r in reports]


PAIRED = lines({"step": "connect"}, "noise", {"step": "find"}, {"step": "join"}, {"step": "register"},
               {"registered": NEW}, {"ok": True, "node_id": NEW})


class Rig:
    def __init__(self, layout, upstream):
        self.api, self.outbox, self.said, self.keys, self.slept = FakeApi(upstream), FakeOutbox(), PAIRED, [], []
        self.jobs = Jobs(layout, spawn=lambda fn, *args: fn(*args))
        self.rooms = Rooms(layout, read_settings=lambda: self.api.settings)
        self.rooms.sync([{"id": "hall", "name": "Hall", "aliases": []}],
                        [{"id": GUARD, "name": "Guard", "kind": "guard", "area": None}], [], "d1")
        self.record = SimpleNamespace(guard_node_id=GUARD)
        self.detects = Detects(self.api, self.jobs, Hardware(), self.outbox, self.rooms, ready=lambda: self.record,
                               read_settings=lambda: self.api.settings, run_child=self.child, sleep=self.slept.append)

    def child(self, key):
        self.keys.append(key)
        yield from self.said

    def pair(self, **more):
        job = self.detects.pair(**{"entry_key": " ab12cd ", "placement": "window", "name": "Kitchen", **more})
        return self.jobs.get(job["id"])

    def one(self, node=DOOR):
        return next(d for d in self.detects.list()["detects"] if d["id"] == node)


@pytest.fixture
def rig(layout, upstream):
    return Rig(layout, upstream)


def test_the_list_leaves_out_the_guard(rig):
    [door] = rig.detects.list()["detects"]
    assert door["values"] == {"name": "Front door", "placement": "door", "chime": "single", "quiet_open": True,
                              "motion": True, "pathlight": "low", "alarm_home": True, "alarm_away": True}
    assert door["settings"] == "delivered" and door["online"] and door["battery"] == "ok"
    assert rig.detects.list()["quiet_open"] is True and rig.detects.list()["pairing"] is None
    rig.record = None
    with pytest.raises(NotReady):
        rig.detects.list()


def test_every_choice_is_kept_by_upstream(rig):
    """Upstream replaces what it does not know with a default, without a word."""
    for name, field in FIELDS.items():
        for value in field.get("choices") or ([False, True] if field["type"] == "boolean" else ["A", "x" * 40]):
            door = rig.one()
            rig.detects.set(DOOR, door["revision"], {name: value})
            assert rig.one()["values"][name] == value, name
    assert rig.outbox.refreshed > 0


def test_the_kind_of_fixture_follows_the_placement(rig):
    for placement, minor in (("window", 1), ("door", 2), ("wall", 1)):
        rig.detects.set(DOOR, rig.one()["revision"], {"placement": placement})
        assert rig.api.settings["detects"][0]["minor_fixture_type"] == minor


@pytest.mark.parametrize("values,field", [
    ({"placement": "object"}, "placement"), ({"placement": "DOOR"}, "placement"), ({"chime": 1}, "chime"),
    ({"motion": 1}, "motion"), ({"name": "  "}, "name"), ({"name": "x" * 41}, "name"), ({"name": "a\nb"}, "name"),
    ({"name": None}, "name"), ({"where_id": 1}, "values")])
def test_refused_values(rig, values, field):
    with pytest.raises(InvalidRequest) as err:
        rig.detects.set(DOOR, rig.one()["revision"], values)
    assert err.value.field == field and rig.api.calls == []


def test_an_old_revision_is_a_conflict(rig):
    old = rig.one()["revision"]
    rig.detects.set(DOOR, old, {"motion": False})
    with pytest.raises(Conflict):
        rig.detects.set(DOOR, old, {"motion": True})
    for other in (NEW, GUARD):
        with pytest.raises(DetectNotFound):
            rig.detects.set(other, old, {})


def test_pairing(rig):
    job = rig.pair(area="hall")
    assert rig.keys == [KEY]
    assert (job["state"], job["result"]) == ("succeeded", {"detect": NEW})
    assert [s["state"] for s in job["steps"]] == ["done"] * 5
    new = rig.one(NEW)["values"]
    assert (new["name"], new["placement"]) == ("Kitchen", "window")
    assert rig.rooms.state()["wanted"][NEW]["area"] == "hall" and rig.outbox.refreshed == 1
    assert rig.detects.state() == {"paired": [DOOR, NEW]}
    assert KEY not in json.dumps(job)


def test_it_is_saved_before_the_child_ends(rig):
    """The gateway refuses a Detect that is not on the list, and it may connect at once."""
    def child(key):
        for line in PAIRED:
            yield line
            if "registered" in line:
                assert rig.outbox.refreshed == 1 and rig.one(NEW)
        raise OSError("the clean-up failed")  # which does not undo the pairing
    rig.detects._run_child = child
    assert rig.pair()["state"] == "succeeded"


@pytest.mark.parametrize("said,code,step", [
    ([], "guard_unreachable", 0), (PAIRED[:1], "guard_unreachable", 0), (PAIRED[:3], "detect_not_found", 1),
    (PAIRED[:4], "detect_not_joined", 2), (PAIRED[:5], "detect_not_joined", 3)])
def test_a_failure_says_what_to_do(rig, said, code, step):
    rig.said = [*said, *lines(f"trace {KEY}", {"ok": False, "error": f"DeviceError: {KEY.lower()}"})]
    job = rig.pair()
    assert (job["state"], job["error"]["code"], job["result"]) == ("failed", code, None)
    assert [s["state"] for s in job["steps"]] == ["done"] * step + ["failed"] + ["pending"] * (4 - step)
    assert "DeviceError" in job["log"][-1] and KEY not in json.dumps(job).upper()
    assert len(rig.detects.list()["detects"]) == 1


def test_saving_is_tried_again(rig, monkeypatch):
    real, failures = rig.api.put_detect, [GuardApiError(0, "x")] * 2

    def put(*args):
        if failures:
            raise failures.pop()
        real(*args)
    monkeypatch.setattr(rig.api, "put_detect", put)
    assert rig.pair()["state"] == "succeeded" and len(rig.slept) == 2
    failures[:] = [GuardApiError(0, "x")] * mod.SAVE_TRIES
    job = rig.pair()
    assert (job["state"], job["error"]["code"]) == ("failed", "not_saved")


@pytest.mark.parametrize("more,error,field", [
    ({"entry_key": "AB12C"}, InvalidRequest, "entry_key"), ({"placement": "object"}, InvalidRequest, "placement"),
    ({"name": ""}, InvalidRequest, "name"), ({"area": "attic"}, RoomNotFound, "area")])
def test_pairing_is_refused_before_it_starts(rig, more, error, field):
    with pytest.raises(error) as err:
        rig.pair(**more)
    assert err.value.field == field and rig.keys == []


def test_not_while_the_alarm_is_on(rig):
    for state in ({"arm_mode": "HOME_AND_GUARDING"}, {"combined_alarm_state": "ALARMING"}):
        rig.api.state = {"arm_mode": "DISARMED", "online": True, **state}
        with pytest.raises(Armed):
            rig.pair()
        with pytest.raises(Armed):
            rig.detects.remove(DOOR)
    rig.api.state = {"arm_mode": "DISARMED", "online": False}
    with pytest.raises(GuardOffline):
        rig.pair()
    rig.api.fail = [GuardApiError(503, "no state")]
    with pytest.raises(GuardOffline):
        rig.pair()


def test_removing(rig):
    rig.rooms.expect(DOOR, "hall")
    assert rig.detects.remove(DOOR)["detects"] == []
    assert rig.detects.state() == {"paired": []} and rig.rooms.state()["wanted"] == {} and rig.outbox.refreshed == 1
    with pytest.raises(DetectNotFound):
        rig.detects.remove(DOOR)


def test_removing_when_it_was_armed_in_between(rig):
    rig.api.fail = [None, GuardApiError(409, "Disarm")]
    rig.api.status = lambda: {"arm_mode": "DISARMED"}
    rig.api.fail.pop(0)
    with pytest.raises(Armed):
        rig.detects.remove(DOOR)


def test_one_thing_at_a_time(layout, rig):
    rig.jobs._spawn = lambda fn, *args: None  # stays running
    first = rig.detects.pair("AB12CD", "door", "A")
    assert rig.detects.list()["pairing"]["id"] == first["id"]
    assert rig.detects.pair("ZZ99ZZ", "door", "B")["attached"] is True
    with pytest.raises(Busy):
        rig.detects.remove(DOOR)


# -- the child --

class FakeManager:
    fail_at = None
    seen: list = []

    def _do(self, name):
        FakeManager.seen.append(name)
        if FakeManager.fail_at == name:
            raise RuntimeError(f"{name} failed")

    def SetLogFilter(self, level): pass
    def Close(self): pass
    def ConnectDirectWithAccessToken(self, node, deviceAddr, accessToken): self._do("connect")
    def GetNetworks(self, flags): return [SimpleNamespace(NetworkType=2, NetworkId=1, **{k: 1 for k in (
        "ThreadNetworkName", "ThreadExtendedPANId", "ThreadNetworkKey", "ThreadPSKc", "ThreadPANId", "ThreadChannel")})]
    def GetFabricConfig(self): return b"x"
    def SetRendezvousMode(self, mode): FakeManager.seen.append(f"mode {mode}")
    def RemotePassiveRendezvous(self, **kw): FakeManager.code = kw["pairingCode"]; self._do("find")
    def IdentifyDevice(self): self._do("identify"); return SimpleNamespace(DeviceId=int(NEW, 16), FabricId=0)
    def ArmFailSafe(self, a, b): pass
    def JoinExistingFabric(self, config): self._do("join")
    def AddNetwork(self, network): return 1
    def EnableNetwork(self, number): pass
    def TestNetworkConnectivity(self, number): pass
    def RegisterServicePairAccount(self, *args): self._do("register")
    def DisarmFailSafe(self): pass


@pytest.fixture
def child(layout, monkeypatch):
    # It takes the IDs when it is imported, from the environment or the file that the app writes.
    for name, value in (("GUARD_NODE_ID", GUARD), ("FABRIC_ID", "0011223344556677"), ("GUARD_IP", "192.0.2.1")):
        monkeypatch.setenv(f"NSR_{name}", value)
    enroll = load_upstream("enrollment/detect_enroll.py", "detect_enroll_under_test")
    manager = SimpleNamespace(WeaveDeviceManager=FakeManager, NetworkInfo=lambda **kw: kw)
    monkeypatch.setitem(__import__("sys").modules, "openweave", SimpleNamespace(WeaveDeviceMgr=manager))
    monkeypatch.setattr(enroll, "wake_guard", lambda *a, **kw: None)
    layout.identity_dir.mkdir(parents=True, exist_ok=True)
    (layout.identity_dir / "service-config.weave").write_bytes(b"\xd5x")
    (layout.identity_dir / "access-token.bin").write_bytes(b"t")
    monkeypatch.setattr(enroll.validate_service_config, "__defaults__", ("/nonexistent",))
    FakeManager.fail_at, FakeManager.seen = None, []
    reports = []

    def run(key=KEY):
        answer = detect_child.pair(key, layout=layout, enroll=enroll, device_manager=manager, report=reports.append)
        return answer, reports
    return run


def test_the_child_reports_what_upstream_does(child):
    answer, reports = child()
    assert answer["ok"] and answer["node_id"] == NEW, answer
    assert reports == [{"step": s} for s in ("connect", "find", "join", "register")] + [{"registered": NEW}]
    assert FakeManager.code == KEY and answer["summary"]["db_binding"]["node"] == NEW
    assert FakeManager.seen[-1] == "mode 0"  # the Guard stops looking for Detects


@pytest.mark.parametrize("at,steps", [("connect", 1), ("find", 2), ("join", 3), ("register", 4)])
def test_the_child_says_why_it_failed(child, at, steps):
    FakeManager.fail_at = at
    answer, reports = child()
    assert not answer["ok"] and f"{at} failed" in answer["error"]
    assert len(reports) == steps and "registered" not in str(reports)


def test_the_child_does_not_repeat_a_bad_key(child):
    answer, _ = child("TOOLONGKEY")
    assert not answer["ok"] and "TOOLONGKEY" not in str(answer)


def test_a_real_child_ends_with_a_reason(monkeypatch, tmp_path):
    monkeypatch.setenv("SAC_ENROLLMENT_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(__import__("pathlib").Path(mod.__file__).parents[1]))
    said = list(mod.subprocess_child(KEY))
    assert json.loads(said[-1])["ok"] is False and KEY not in "\n".join(said)
