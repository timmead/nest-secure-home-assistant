import pytest

from sac_controller import provisioning
from sac_controller.controller import AlreadyProvisioned, Controller, InvalidRequest, NotReady, ProvisionFailed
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


def make(layout, tmp_path, *, host="192.168.1.20", tunnel=good_tunnel, health=lambda: {"guard_connected": False}):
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
    assert snap["version"] == "0.1.0"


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
