import os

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
