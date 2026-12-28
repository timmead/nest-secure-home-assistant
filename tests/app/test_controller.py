import http.client
import threading

import pytest

from sac_controller import __version__, main as sac_main
from sac_controller import provisioning
from sac_controller.controller import AlreadyProvisioned, Controller, HostMismatch, InvalidRequest, NotReady, ProvisionFailed
from sac_controller.lifecycle import expected_tunnel_addresses
from sac_controller.options import Options
from sac_controller.staging import StagingError, stage
from tests.app.test_staging import Recorder, fake_identity

FABRIC = "0011223344556677"


def good_tunnel():
    return "\n".join(f"    inet6 {a.compressed}/128 scope global"
                     for a in expected_tunnel_addresses(FABRIC).values())


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(layout, tmp_path, *, host="192.168.1.20", detected=None, tunnel=good_tunnel,
         health=lambda: {"guard_connected": False}):
    clock = Clock()
    opts = {"value": Options(host, "info")}
    pki_calls = []

    def gen(lay, advertise_host):
        pki_calls.append(advertise_host)
        fake_identity(lay)

    c = Controller(
        layout,
        options_loader=lambda: opts["value"],
        generate_pki=gen,
        stage=lambda lay: stage(lay, enrollment_dir=tmp_path, run=Recorder(lay)),
        read_tunnel=lambda: tunnel(),
        api_health=lambda: health(),
        detect_host=lambda: detected,
        clock=clock,
        tunnel_grace_s=30.0,
    )
    return c, clock, opts, pki_calls


def test_unprovisioned_snapshot(layout, tmp_path):
    c, *_ = make(layout, tmp_path, host="")
    snap = c.refresh()
    assert snap["state"] == "UNPROVISIONED"
    assert snap["guard_node_id"] is None and snap["fabric_id"] is None
    assert "advertise_host" in snap["problems"][0]
    assert snap["version"] == __version__


def test_provision_then_tunnel_grace(layout, tmp_path):
    calls = {"n": 0}

    def tunnel():
        calls["n"] += 1
        return good_tunnel()

    c, clock, _, pki = make(layout, tmp_path, tunnel=tunnel)
    snap = c.provision("18B430000000A001", "11223344556677")
    assert pki == ["192.168.1.20"]
    assert snap["state"] == "PROVISIONED"
    assert snap["guard_node_id"] == "18b430000000a001" and snap["fabric_id"] == FABRIC
    assert calls["n"] == 0  # inside the grace period the tunnel is not checked
    clock.t += 31
    assert c.refresh()["state"] == "PROVISIONED"
    assert calls["n"] == 1


def test_tunnel_fault_after_grace(layout, tmp_path):
    c, clock, *_ = make(layout, tmp_path, tunnel=lambda: "")
    c.provision("18b430000000a001", FABRIC)
    clock.t += 31
    snap = c.refresh()
    assert snap["state"] == "FAULT"
    assert snap["problems"] == ["service-tun0 does not exist or has no addresses"]


def test_enrolled_is_sticky(layout, tmp_path):
    connected = {"v": False}
    c, clock, *_ = make(layout, tmp_path, health=lambda: {"guard_connected": connected["v"]})
    c.provision("18b430000000a001", FABRIC)
    clock.t += 31
    connected["v"] = True
    snap = c.refresh()
    assert snap["state"] == "ENROLLED" and snap["guard_connected"] is True
    connected["v"] = False
    snap = c.refresh()
    assert snap["state"] == "ENROLLED" and snap["guard_connected"] is False


def test_api_down_is_not_connected(layout, tmp_path):
    c, *_ = make(layout, tmp_path, health=lambda: None)
    assert c.refresh()["guard_connected"] is False


def test_provision_errors(layout, tmp_path):
    c, _, opts, _ = make(layout, tmp_path, host="")
    with pytest.raises(NotReady):
        c.provision("18b430000000a001", FABRIC)
    opts["value"] = Options("192.168.1.20", "info")
    with pytest.raises(InvalidRequest):
        c.provision("zz", FABRIC)
    c.provision("18b430000000a001", FABRIC)
    with pytest.raises(AlreadyProvisioned):
        c.provision("18b430000000a001", FABRIC)


def test_provision_failure_writes_no_record(layout, tmp_path):
    def boom(lay):
        raise StagingError("enrollment.py failed (1): nope")

    c = Controller(layout, options_loader=lambda: Options("192.168.1.20", "info"),
                   generate_pki=lambda lay, host: fake_identity(lay), stage=boom,
                   read_tunnel=lambda: "", api_health=lambda: None)
    with pytest.raises(ProvisionFailed, match="nope"):
        c.provision("18b430000000a001", FABRIC)
    assert provisioning.load(layout) is None


def test_host_change_after_provisioning_faults(layout, tmp_path):
    c, _, opts, _ = make(layout, tmp_path)
    c.provision("18b430000000a001", FABRIC)
    opts["value"] = Options("192.168.1.99", "info")
    snap = c.refresh()
    assert snap["state"] == "FAULT" and "re-enrol" in snap["problems"][0]
    assert snap["advertise_host"] == "192.168.1.20"  # the address the Guard was given


def test_provision_unexpected_error_is_a_500(layout, tmp_path):
    def missing(lay):
        raise FileNotFoundError("/data/missing")

    c = Controller(layout, options_loader=lambda: Options("192.168.1.20", "info"),
                   generate_pki=lambda lay, host: fake_identity(lay), stage=missing,
                   read_tunnel=lambda: "", api_health=lambda: None)
    with pytest.raises(ProvisionFailed, match="/data/missing"):
        c.provision("18b430000000a001", FABRIC)
    assert provisioning.load(layout) is None


def test_tunnel_read_error_is_a_fault_not_a_crash(layout, tmp_path):
    def boom():
        raise OSError("ip not found")

    c, clock, *_ = make(layout, tmp_path, tunnel=boom)
    c.provision("18b430000000a001", FABRIC)
    clock.t += 31
    snap = c.refresh()
    assert snap["state"] == "FAULT"
    assert snap["problems"] == ["service-tun0 check failed: ip not found"]


def test_non_object_health_counts_as_not_connected(layout, tmp_path):
    c = Controller(layout, options_loader=lambda: Options("192.168.1.20", "info"),
                   generate_pki=lambda lay, host: fake_identity(lay),
                   stage=lambda lay: None, read_tunnel=lambda: "",
                   api_health=lambda: [1, 2])
    snap = c.refresh()
    assert snap["guard_connected"] is False and snap["state"] == "UNPROVISIONED"


def test_refresh_once_logs_and_continues(layout, caplog):
    def bad_options():
        raise OSError("options unreadable")

    c = Controller(layout, options_loader=bad_options, generate_pki=lambda lay, h: None,
                   stage=lambda lay: None, read_tunnel=lambda: "", api_health=lambda: None)
    sac_main.refresh_once(c)  # must not raise
    assert "refresh failed" in caplog.text


class _Resp:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_main_api_health_ignores_non_object_and_transport_errors(monkeypatch):
    monkeypatch.setattr(sac_main.urllib.request, "urlopen", lambda *a, **k: _Resp(b"[1]"))
    assert sac_main.api_health() is None
    monkeypatch.setattr(sac_main.urllib.request, "urlopen", lambda *a, **k: _Resp(b'{"guard_connected": true}'))
    assert sac_main.api_health() == {"guard_connected": True}

    def broken(*a, **k):
        raise http.client.BadStatusLine("junk")

    monkeypatch.setattr(sac_main.urllib.request, "urlopen", broken)
    assert sac_main.api_health() is None


def test_health_probe_runs_outside_the_lock(layout):
    seen = {"n": 0, "other_thread_finished": None}
    holder = {}

    def health():
        seen["n"] += 1
        if seen["n"] == 2:  # second refresh: ask another thread for the snapshot
            t = threading.Thread(target=holder["c"].snapshot, daemon=True)
            t.start()
            t.join(2)
            seen["other_thread_finished"] = not t.is_alive()
        return {"guard_connected": False}

    c = Controller(layout, options_loader=lambda: Options("192.168.1.20", "info"),
                   generate_pki=lambda lay, host: fake_identity(lay), stage=lambda lay: None,
                   read_tunnel=lambda: "", api_health=health)
    holder["c"] = c
    c.refresh()
    c.refresh()
    assert seen["other_thread_finished"] is True


def _corrupt(layout):
    layout.provisioning_file.parent.mkdir(parents=True, exist_ok=True)
    layout.provisioning_file.write_text('{"guard_node_id": "18b4')


def test_refresh_reports_a_corrupt_record_as_fault(layout, tmp_path):
    c, *_ = make(layout, tmp_path)
    _corrupt(layout)
    snap = c.refresh()
    assert snap["state"] == "FAULT"
    assert snap["problems"][0].startswith("The provisioning record is unreadable (")
    assert snap["guard_node_id"] is None


def test_provision_with_a_corrupt_record_is_a_500(layout, tmp_path):
    c, *_ = make(layout, tmp_path)
    _corrupt(layout)
    with pytest.raises(ProvisionFailed, match="unreadable"):
        c.provision("18b430000000a001", FABRIC)


def test_detected_host_is_used_when_no_override(layout, tmp_path):
    c, _, _, pki_calls = make(layout, tmp_path, host="", detected="192.168.1.50")
    snap = c.refresh()
    assert snap["state"] == "UNPROVISIONED" and snap["problems"] == []
    assert snap["advertise_host"] == "192.168.1.50" and snap["advertise_host_source"] == "detected"
    c.provision("18b430000000a001", FABRIC, advertise_host="192.168.1.50")
    assert pki_calls == ["192.168.1.50"]
    assert c.refresh()["advertise_host_source"] == "recorded"


def test_confirmed_host_must_match(layout, tmp_path):
    c, *_ = make(layout, tmp_path, host="", detected="192.168.1.50")
    with pytest.raises(HostMismatch):
        c.provision("18b430000000a001", FABRIC, advertise_host="192.168.1.51")
    assert provisioning.load(layout) is None


def test_nothing_detected_blocks_provisioning(layout, tmp_path):
    c, *_ = make(layout, tmp_path, host="", detected=None)
    assert "could not be detected" in c.refresh()["problems"][0]
    with pytest.raises(NotReady):
        c.provision("18b430000000a001", FABRIC)


def test_detected_drift_faults(layout, tmp_path):
    state = {"ip": "192.168.1.50"}
    c, *_ = make(layout, tmp_path, host="")
    c._resolver._detect = lambda: state["ip"]  # same object the controller consults
    c.provision("18b430000000a001", FABRIC)
    state["ip"] = "192.168.1.77"
    c._resolver._checked_at = None  # expire the 60 s cache
    snap = c.refresh()
    assert snap["state"] == "FAULT" and "192.168.1.77" in snap["problems"][0]
    assert snap["advertise_host"] == "192.168.1.50"


def test_env_file_written_on_provision_and_refresh(layout, tmp_path):
    c, *_ = make(layout, tmp_path)
    c.provision("18B430000000A001", "11223344556677")
    assert "NSR_GUARD_NODE_ID=18b430000000a001\n" in layout.nsr_env_file.read_text()
    layout.nsr_env_file.unlink()  # an install provisioned before 0.2.0 has no file
    provisioning.save_guard_ip(layout, "192.168.1.159")
    c.refresh()
    assert "NSR_GUARD_IP=192.168.1.159\n" in layout.nsr_env_file.read_text()


def test_no_env_file_while_unprovisioned(layout, tmp_path):
    c, *_ = make(layout, tmp_path)
    c.refresh()
    assert not layout.nsr_env_file.exists()


def _provisioned_with_state(layout, tmp_path, lan_addr="192.168.1.160"):
    c, *_ = make(layout, tmp_path)
    c.provision("18B430000000A001", "11223344556677")
    provisioning.save_guard_ip(layout, "192.168.1.159")
    layout.guard_addr_file.parent.mkdir(parents=True, exist_ok=True)
    layout.guard_addr_file.write_text(
        '{"node_id":"18b430000000a001","lan_addr":"%s","at_utc":"2026-12-24T19:01:15.310Z"}\n' % lan_addr)
    return c


def test_refresh_adopts_the_learned_guard_address(layout, tmp_path):
    c = _provisioned_with_state(layout, tmp_path)
    provisioning.mark_enrolled(layout)
    snap = c.refresh()
    assert snap["guard_ip"] == "192.168.1.160" and snap["guard_ip_source"] == "tunnel"
    assert "NSR_GUARD_IP=192.168.1.160\n" in layout.nsr_env_file.read_text()


def test_unprovisioned_snapshot_has_no_guard_ip(layout, tmp_path):
    c, *_ = make(layout, tmp_path, host="")
    snap = c.refresh()
    assert snap["guard_ip"] is None and snap["guard_ip_source"] is None


def test_refresh_keeps_the_stored_address_on_a_corrupt_state_file(layout, tmp_path):
    c = _provisioned_with_state(layout, tmp_path)
    provisioning.mark_enrolled(layout)
    layout.guard_addr_file.write_text('{"node_id": "18b4')
    snap = c.refresh()
    assert snap["guard_ip"] == "192.168.1.159" and snap["guard_ip_source"] == "enrol"


def test_refresh_adopts_only_after_enrolment(layout, tmp_path):
    c = _provisioned_with_state(layout, tmp_path)
    snap = c.refresh()
    assert snap["guard_ip"] == "192.168.1.159" and snap["guard_ip_source"] == "enrol"
    provisioning.mark_enrolled(layout)
    snap = c.refresh()
    assert snap["guard_ip"] == "192.168.1.160" and snap["guard_ip_source"] == "tunnel"


def test_refresh_adopts_on_the_refresh_that_first_sees_the_guard(layout, tmp_path):
    c, *_ = make(layout, tmp_path, health=lambda: {"guard_connected": True})
    c.provision("18B430000000A001", "11223344556677")
    provisioning.save_guard_ip(layout, "192.168.1.159")
    layout.guard_addr_file.parent.mkdir(parents=True, exist_ok=True)
    layout.guard_addr_file.write_text(
        '{"node_id":"18b430000000a001","lan_addr":"192.168.1.160","at_utc":"x"}\n')
    assert c.refresh()["guard_ip"] == "192.168.1.160"
    assert "NSR_GUARD_IP=192.168.1.160\n" in layout.nsr_env_file.read_text()


def test_refresh_survives_an_unreadable_guard_file(layout, tmp_path):
    c = _provisioned_with_state(layout, tmp_path)
    layout.guard_file.unlink()
    layout.guard_file.mkdir()
    snap = c.refresh()
    assert snap["guard_ip"] is None and snap["guard_ip_source"] is None
