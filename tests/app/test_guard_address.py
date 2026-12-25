import json

import pytest

from sac_controller import guard_address, provisioning
from sac_controller.provisioning import Provisioning

NODE = "18b43000004052c7"
HOST = "192.168.1.42"
REC = Provisioning(NODE, "0011223344556677", HOST)


@pytest.fixture(autouse=True)
def _reset_ignored_memo():
    guard_address._ignored_logged.clear()


def write_addr(layout, node_id=NODE, lan_addr="192.168.1.159"):
    layout.guard_addr_file.parent.mkdir(parents=True, exist_ok=True)
    layout.guard_addr_file.write_text(json.dumps(
        {"node_id": node_id, "lan_addr": lan_addr, "at_utc": "2026-12-24T19:01:15.310Z"}) + "\n")


def test_learned_accepts_guard_on_host_subnet(layout):
    write_addr(layout, node_id="18b43000004052c7", lan_addr="192.168.1.159")
    assert guard_address.learned(layout, node_id="18B43000004052C7", host="192.168.1.42") == "192.168.1.159"


def test_learned_normalises_ipv4_mapped(layout):
    write_addr(layout, lan_addr="::ffff:192.168.1.159")
    assert guard_address.learned(layout, node_id=NODE, host=HOST) == "192.168.1.159"


@pytest.mark.parametrize("addr", ["192.168.2.159", "192.168.1.42", "172.30.32.1",
                                  "172.17.0.1", "8.8.8.8", "fe80::1", "not-an-ip", ""])
def test_learned_rejects_unsafe_addresses(layout, addr):
    write_addr(layout, lan_addr=addr)
    assert guard_address.learned(layout, node_id=NODE, host=HOST) is None


def test_learned_rejects_other_node(layout):
    write_addr(layout, node_id="18b43000004052c8")
    assert guard_address.learned(layout, node_id=NODE, host=HOST) is None


@pytest.mark.parametrize("raw", ["", "{", "[]", '{"node_id": 5}', '{"lan_addr": "192.168.1.159"}'])
def test_learned_ignores_corrupt_file(layout, raw):
    layout.guard_addr_file.parent.mkdir(parents=True, exist_ok=True)
    layout.guard_addr_file.write_text(raw)
    assert guard_address.learned(layout, node_id=NODE, host=HOST) is None


def test_learned_none_without_file(layout):
    assert guard_address.learned(layout, node_id=NODE, host=HOST) is None


def test_learned_none_for_bad_host(layout):
    write_addr(layout)
    assert guard_address.learned(layout, node_id=NODE, host="not-a-host") is None


def test_adopt_updates_store_and_logs_once(layout, caplog):
    caplog.set_level("INFO")
    provisioning.save_guard_ip(layout, "192.168.1.159")
    write_addr(layout, lan_addr="192.168.1.160")
    assert guard_address.adopt(layout, REC) is True
    assert provisioning.load_guard_ip(layout) == "192.168.1.160"
    assert provisioning.load_guard_source(layout) == "tunnel"
    assert guard_address.adopt(layout, REC) is False
    assert [r.getMessage() for r in caplog.records if "Guard address changed" in r.getMessage()] == \
        ["Guard address changed: 192.168.1.159 -> 192.168.1.160"]


def test_adopt_from_nothing_logs_none(layout, caplog):
    caplog.set_level("INFO")
    write_addr(layout, lan_addr="192.168.1.160")
    assert guard_address.adopt(layout, REC) is True
    assert "Guard address changed: none -> 192.168.1.160" in caplog.text


def test_adopt_same_address_marks_tunnel_silently(layout, caplog):
    caplog.set_level("INFO")
    provisioning.save_guard_ip(layout, "192.168.1.159")
    write_addr(layout, lan_addr="192.168.1.159")
    assert guard_address.adopt(layout, REC) is False
    assert provisioning.load_guard_source(layout) == "tunnel"
    assert "Guard address changed" not in caplog.text


def test_adopt_keeps_store_when_rejected(layout):
    provisioning.save_guard_ip(layout, "192.168.1.159")
    write_addr(layout, lan_addr="172.30.32.1")
    assert guard_address.adopt(layout, REC) is False
    assert provisioning.load_guard_ip(layout) == "192.168.1.159"
    assert provisioning.load_guard_source(layout) == "enrol"


def test_adopt_logs_and_survives_a_failed_save(layout, caplog, monkeypatch):
    write_addr(layout, lan_addr="192.168.1.160")

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(provisioning, "save_guard_ip", boom)
    assert guard_address.adopt(layout, REC) is False
    assert "disk full" in caplog.text


def test_rejected_address_is_logged_once(layout, caplog):
    caplog.set_level("INFO")
    write_addr(layout, lan_addr="172.30.32.1")
    assert guard_address.learned(layout, node_id=NODE, host=HOST) is None
    assert guard_address.learned(layout, node_id=NODE, host=HOST) is None
    lines = [r.getMessage() for r in caplog.records if "Guard address ignored" in r.getMessage()]
    assert lines == ["Guard address ignored: 172.30.32.1 (outside this host's subnet)"]


def test_missing_or_corrupt_file_logs_nothing(layout, caplog):
    caplog.set_level("INFO")
    guard_address.learned(layout, node_id=NODE, host=HOST)
    layout.guard_addr_file.parent.mkdir(parents=True, exist_ok=True)
    layout.guard_addr_file.write_text("{")
    guard_address.learned(layout, node_id=NODE, host=HOST)
    assert "ignored" not in caplog.text
