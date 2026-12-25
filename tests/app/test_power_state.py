"""Mains and battery state through upstream's decoder, from the packets a Guard sends.

The plugged-in bytes come from upstream's capture. The unplug changes are built from the
Weave schema and are not a capture from a real Guard.
"""
import json

import pytest

from contract.simulator import fixtures as f
from contract.simulator.harness import UPSTREAM_API, load_upstream_api
from sac_controller import diag, power_state

MAINS, BATTERY = power_state.MAINS, power_state.BATTERY


@pytest.fixture
def api():
    if not UPSTREAM_API.is_file():
        pytest.skip("upstream not fetched")
    return load_upstream_api()


@pytest.fixture
def power(api, tmp_path):
    """Returns a call: the API's status after the initial report and these changes."""
    def read(*changes):
        state, settings = tmp_path / "state.json", tmp_path / "settings.json"
        state.write_text(json.dumps(snapshot(*changes)))
        settings.write_text(json.dumps(f.settings()))
        return api.build_normalized_status(state, settings, detects_state_file=tmp_path / "none.json")
    return read


def change(profile, data, *path):
    """One WDM data element: a change at the trait's root, or at a field below it."""
    instance = f._struct(1, f._uint(2, profile, 1), f._uint(1, int(f.GUARD_NODE_ID, 16), 8))
    return f._struct(None, bytes([0x37, 1]) + instance + b"".join(path) + b"\x18", f._uint(2, 9, 8), data)


def field(tag):
    return bytes([0x34, tag])  # a null with a context tag: one path step


def fields(**values):
    return f._struct(10, *(f._uint(int(k[1:]), v, 2) for k, v in values.items()))


def snapshot(*changes):
    return f.guard_snapshot(recent_deltas=[
        {"seq": n, "ts_utc": f.utc_now(), "hex": f._struct(None, f._array(10, c)).hex()}
        for n, c in enumerate(changes, 2)])


def test_plugged_in(power):
    status = power()
    assert status["power"]["ac_present"] is True
    assert (status["power"]["battery_mv"], status["power"]["battery_pct"]) == (4178, 100)
    assert status["health_badge"] == ""


def test_unplugged_as_root_changes(power):
    """The reported bug: mains stayed on and the battery level became unknown."""
    status = power(change(MAINS, fields(_5=1, _6=3)), change(BATTERY, fields(_5=1, _6=1)))
    assert status["power"]["ac_present"] is False
    assert status["power"]["battery_pct"] == 100 and status["power"]["battery_health"] == "OK"
    assert status["health_badge"] == "POWER_OUT"
    assert [a["id"] for a in status["health_alerts"]] == ["power_out"]


@pytest.mark.parametrize("changes", [
    [change(MAINS, f._uint(10, 3, 1), field(6))],               # mains inactive
    [change(MAINS, bytes([0x28, 10]), field(7))],               # mains not present
    [change(BATTERY, f._uint(10, 1, 1), field(6))],             # running from the battery
])
def test_each_sign_of_mains_loss(power, changes):
    assert power(*changes)["power"]["ac_present"] is False


def test_plugged_in_again(power):
    status = power(change(MAINS, fields(_6=3)), change(BATTERY, fields(_2=3900, _6=1)),
                   change(MAINS, fields(_6=1)), change(BATTERY, fields(_6=2)))
    assert status["power"]["ac_present"] is True and status["power"]["battery_mv"] == 3900


def test_null_voltage_is_unknown_not_stale(power):
    """The Guard saying it has no reading is not the same as leaving the reading out."""
    status = power(change(BATTERY, bytes([0x34, 10]), field(2)))
    assert status["power"]["battery_pct"] is None


def test_other_traits_are_not_merged(api):
    arm = f._struct(
        None, bytes([0x37, 1]) + f._struct(1, f._uint(2, 0x235A0303, 4)) + b"\x18", fields(_1=3))
    raw = api.guard_alarm.reconstruct_guard_state(snapshot(arm), include_raw=True)
    assert raw["raw_traits"]["0x235a0303"]["data"] == {"1": 3}


def test_raw_only_on_request(api):
    for include_raw in (False, True):
        raw = api.guard_alarm.reconstruct_guard_state(snapshot(), include_raw=include_raw)
        assert ("raw_traits" in raw, "events" in raw) == (include_raw, include_raw)


def test_install_is_idempotent(api):
    before = api.guard_alarm.reconstruct_guard_state, api.guard_alarm._apply_data_element
    power_state.install(api)
    assert before == (api.guard_alarm.reconstruct_guard_state, api.guard_alarm._apply_data_element)


def test_power_fields_logged_but_not_for_voltage_drift():
    lines = []
    watch = diag.SecurityWatch(lines.append)
    for battery in ({"2": 4178, "6": 2}, {"2": 4170, "6": 2}, {"2": None, "6": 2}, {"2": 4100, "6": 1}):
        watch.observe({"sac_power": {"0x0000001c": battery}})
    assert [line.split("0x0000001c ")[1] for line in lines] == [
        '{"2": 4178, "6": 2}', '{"2": null, "6": 2}', '{"2": 4100, "6": 1}']
