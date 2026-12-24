import types

from sac_controller import diag


def test_dispatch_logs_the_answer_but_not_the_arguments():
    lines = []
    res = {"id": "1", "ok": False, "detail": "command_rejected", "status_profile": "0x00000000",
           "status_code": "0x0010", "resp_hex": "00000000100018"}
    wrapped = diag.wrap_dispatch(lambda *a, **k: res, lines.append)
    assert wrapped("cmd", "res", profile_id="0x235a0303", command_type=1,
                   schema_version=5, args_tlv_hex="15240102350224010430020a0200c752400000b4181818") is res
    assert len(lines) == 1
    assert "profile=0x235a0303 type=1 ver=5 args_len=23" in lines[0]
    assert '"status_code": "0x0010"' in lines[0] and '"resp_hex": "00000000100018"' in lines[0]
    assert "15240102" not in lines[0] and "c752" not in lines[0]  # never the arguments


def status(arm_state):
    return {"security": {
        "0x235a0303": {"schema_version": 5, "fields": {"field_1": 1, "field_3": arm_state}},
        "0x235a0301": {"schema_version": 1, "fields": {"field_1": 1}},
        "observed_baseline": "ignored"}}


def test_security_fields_logged_only_on_change():
    lines = []
    reads = iter([status(1), status(1), status(3)])
    watched = diag.SecurityWatch(lines.append).wrap(lambda *a, **k: next(reads))
    watched(); watched()
    assert len(lines) == 2  # 0x235a0301 and 0x235a0303, once each
    watched()
    assert len(lines) == 3 and "0x235a0303" in lines[-1] and '"field_3": 3' in lines[-1]


def test_watch_never_breaks_a_read():
    watched = diag.SecurityWatch(lambda line: 1 / 0).wrap(lambda: status(1))
    assert watched() == status(1)
    assert diag.SecurityWatch(lambda line: None).wrap(lambda: "odd")() == "odd"


def test_install_is_idempotent():
    api = types.SimpleNamespace(dispatch_guard_command=lambda **k: {},
                                guard_alarm=types.SimpleNamespace(read_status=lambda *a, **k: {}))
    diag.install(api, lambda line: None)
    first = (api.dispatch_guard_command, api.guard_alarm.read_status)
    diag.install(api, lambda line: None)
    assert (api.dispatch_guard_command, api.guard_alarm.read_status) == first
