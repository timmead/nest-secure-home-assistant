import json
import os
import stat

import pytest

from sac_controller import provisioning
from sac_controller.provisioning import Provisioning, normalise_id


@pytest.mark.parametrize("raw,expected", [
    ("18B430000000A001", "18b430000000a001"),
    ("0x18b430000000a001", "18b430000000a001"),
    ("  11223344556677 ", "0011223344556677"),
    ("1", "0000000000000001"),
])
def test_normalise_id_accepts(raw, expected):
    assert normalise_id(raw) == expected


@pytest.mark.parametrize("raw", ["", "0", "0x0", "xyz", "1" * 17, "12 34"])
def test_normalise_id_rejects(raw):
    with pytest.raises(ValueError):
        normalise_id(raw)


def test_normalise_id_matches_upstream_identifier():
    from tests.app.conftest import load_upstream
    enrollment = load_upstream("enrollment/enrollment.py", "upstream_enrollment")
    for raw in ("18B430000000A001", "11223344556677", "1"):
        assert normalise_id(raw) == enrollment.identifier(raw)


def test_save_and_load_round_trip(layout):
    assert provisioning.load(layout) is None
    p = Provisioning("18b430000000a001", "0011223344556677", "192.168.1.20")
    provisioning.save(layout, p)
    assert provisioning.load(layout) == p
    mode = stat.S_IMODE(os.stat(layout.provisioning_file).st_mode)
    assert mode == 0o600
    assert json.loads(layout.provisioning_file.read_text())["fabric_id"] == "0011223344556677"


def test_mark_enrolled(layout):
    assert not layout.enrolled_file.exists()
    provisioning.mark_enrolled(layout)
    assert "enrolled_at" in json.loads(layout.enrolled_file.read_text())
