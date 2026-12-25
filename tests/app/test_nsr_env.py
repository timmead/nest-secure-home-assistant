import os
import threading

from sac_controller import nsr_env, provisioning
from sac_controller.provisioning import Provisioning
from tests.app.conftest import load_upstream

REC = Provisioning("18b43000004052c7", "0d4f87e913021285", "192.168.1.20")


def test_render_has_upstream_keys():
    text = nsr_env.render(REC)
    assert text == ("NSR_GUARD_NODE_ID=18b43000004052c7\n"
                    "NSR_FABRIC_ID=0d4f87e913021285\n"
                    "NSR_DIRECTORY_IP=192.168.1.20\n"
                    "NSR_ACCOUNT_ID=my-home\n")
    assert nsr_env.render(REC, "192.168.1.159").endswith("NSR_GUARD_IP=192.168.1.159\n")


def test_write_is_idempotent(layout):
    assert nsr_env.write(layout, REC) is True
    assert nsr_env.write(layout, REC) is False
    assert nsr_env.write(layout, REC, "192.168.1.159") is True
    assert layout.nsr_env_file.read_text().endswith("NSR_GUARD_IP=192.168.1.159\n")
    assert oct(os.stat(layout.nsr_env_file).st_mode & 0o777) == "0o644"


def test_upstream_loader_reads_it(layout, monkeypatch):
    nsr_env.write(layout, REC, "192.168.1.159")
    ge = load_upstream("enrollment/guard_enroll.py", "guard_enroll_envtest")
    for key in ("NSR_GUARD_NODE_ID", "NSR_FABRIC_ID", "NSR_DIRECTORY_IP", "NSR_GUARD_IP", "NSR_ACCOUNT_ID"):
        # setenv then delenv registers a restore, so values set by the loader do not leak.
        monkeypatch.setenv(key, "x")
        monkeypatch.delenv(key)
    ge._load_default_env(layout.nsr_env_file)
    assert os.environ["NSR_GUARD_NODE_ID"] == "18b43000004052c7"
    assert os.environ["NSR_FABRIC_ID"] == "0d4f87e913021285"
    assert os.environ["NSR_DIRECTORY_IP"] == "192.168.1.20"
    assert os.environ["NSR_GUARD_IP"] == "192.168.1.159"


def test_guard_ip_record(layout):
    assert provisioning.load_guard_ip(layout) is None
    provisioning.save_guard_ip(layout, "192.168.1.159")
    assert provisioning.load_guard_ip(layout) == "192.168.1.159"
    layout.guard_file.write_text("not json")
    assert provisioning.load_guard_ip(layout) is None


def test_concurrent_writers_are_safe(layout):
    texts = {nsr_env.render(REC, f"192.168.1.{i}") for i in range(100, 108)}
    errors = []

    def work(i):
        try:
            for _ in range(20):
                nsr_env.write(layout, REC, f"192.168.1.{100 + i}")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert layout.nsr_env_file.read_text() in texts
    assert [p.name for p in layout.nsr_env_file.parent.iterdir()
            if p.name.startswith(".nsr.env.") or p.name.endswith(".tmp")] == []


def test_failed_write_cleans_up_temp(layout, monkeypatch):
    def boom(src, dst):
        raise OSError("disk")
    monkeypatch.setattr(nsr_env.os, "replace", boom)
    try:
        nsr_env.write(layout, REC)
    except OSError:
        pass
    assert [p.name for p in layout.nsr_env_file.parent.iterdir()
            if p.name.startswith(".nsr.env.")] == []


def test_guard_source_defaults_to_enrol_for_a_0_4_1_file(layout):
    assert provisioning.load_guard_source(layout) is None
    layout.guard_file.parent.mkdir(parents=True, exist_ok=True)
    layout.guard_file.write_text('{"guard_ip": "192.168.1.159"}')
    assert provisioning.load_guard_source(layout) == "enrol"
    provisioning.save_guard_ip(layout, "192.168.1.159", source="tunnel")
    assert provisioning.load_guard_source(layout) == "tunnel"


def test_save_guard_ip_rejects_an_unknown_source(layout):
    import pytest
    with pytest.raises(ValueError):
        provisioning.save_guard_ip(layout, "192.168.1.159", source="bogus")


def test_guard_file_that_is_a_directory_reads_as_none(layout):
    layout.guard_file.mkdir(parents=True)
    assert provisioning.load_guard_ip(layout) is None
    assert provisioning.load_guard_source(layout) is None
