from sac_controller import command_compat

ARGS = "1524010235022401043002" + "0a" + "0200010000000030b418" + "1818"
BAD = {"ok": False, "status_profile": "0x00000000", "status_code": "0x0010", "detail": "command_rejected"}
OK = {"ok": True, "status_profile": "0x00000000", "status_code": "0x0000", "detail": "command_accepted"}


class Guard:
    def __init__(self, accepts):
        self.accepts, self.calls = accepts, []

    def __call__(self, cmd, res, **kw):
        self.calls.append(kw)
        return dict(self.accepts(kw))


def arm(dispatch):
    return dispatch("cmd", "res", profile_id="0x235a0303", command_type=1, schema_version=5,
                    args_tlv_hex=ARGS)


def test_v5_accepted_is_sent_once():
    g, lines = Guard(lambda kw: OK), []
    assert arm(command_compat.wrap(g, lines.append))["ok"]
    assert len(g.calls) == 1 and g.calls[0]["schema_version"] == 5 and lines == []


def test_falls_back_to_v1_and_remembers_it():
    g, lines = Guard(lambda kw: OK if kw["schema_version"] == 1 else BAD), []
    d = command_compat.wrap(g, lines.append)
    assert arm(d)["ok"]
    assert [(c["schema_version"], c["args_tlv_hex"]) for c in g.calls] == [(5, ARGS), (1, ARGS)]
    assert lines[-1] == "[sac-api] arm command accepted in form v1"
    g.calls.clear()
    assert arm(d)["ok"] and len(g.calls) == 1 and g.calls[0]["schema_version"] == 1


def test_mode_only_form_drops_the_actor():
    g = Guard(lambda kw: OK if kw["args_tlv_hex"] == "1524010218" else BAD)
    assert arm(command_compat.wrap(g, lambda line: None))["ok"]
    assert g.calls[-1] == {"profile_id": "0x235a0303", "command_type": 1, "schema_version": 1,
                           "args_tlv_hex": "1524010218"}


def test_all_forms_malformed_returns_the_last_answer():
    g = Guard(lambda kw: BAD)
    res = arm(command_compat.wrap(g, lambda line: None))
    assert res["status_code"] == "0x0010" and len(g.calls) == 3


def test_timeout_or_other_refusal_stops_the_sequence():
    for answer in ({"ok": False, "detail": "gateway_command_timeout"},
                   {"ok": False, "status_profile": "0x00000000", "status_code": "0x0014"}):
        g = Guard(lambda kw, a=answer: a)
        assert arm(command_compat.wrap(g, lambda line: None)) == answer
        assert len(g.calls) == 1


def test_other_profiles_pass_through_untouched():
    g = Guard(lambda kw: BAD)
    command_compat.wrap(g, lambda line: None)("c", "r", profile_id="0x235a0307", command_type=1,
                                               schema_version=3, args_tlv_hex="15240103")
    assert g.calls == [{"profile_id": "0x235a0307", "command_type": 1, "schema_version": 3,
                        "args_tlv_hex": "15240103"}]
