from sac_controller import command_compat

RES = "0200010000000030b418"  # type 2 (user) + 0x18b4300000000001, little-endian
ARGS = "1524010235022401043002" + "0a" + RES + "1818"  # upstream's arm HOME, method 4
BAD = {"ok": False, "status_profile": "0x00000000", "status_code": "0x0010", "detail": "command_rejected"}
OK = {"ok": True, "status_profile": "0x00000000", "status_code": "0x0000", "detail": "command_accepted"}


class Guard:
    def __init__(self, accepts):
        self.accepts, self.calls = accepts, []

    def __call__(self, cmd, res, **kw):
        self.calls.append(kw)
        return dict(self.accepts(kw))


def arm(dispatch, args=ARGS):
    return dispatch("cmd", "res", profile_id="0x235a0303", command_type=1, schema_version=5,
                    args_tlv_hex=args)


def test_upstream_builder_matches_the_parsed_shape():
    assert command_compat._parse(ARGS) == ("02", RES)
    assert command_compat.build_args("02", RES, 4, True) == ARGS
    assert command_compat.build_args("01", RES, 2, False) == "152401013502240102" + "1818"


def test_upstream_method_5_is_sent_first_and_once():
    g, lines = Guard(lambda kw: OK), []
    assert arm(command_compat.wrap(g, lines.append))["ok"]
    assert [c["args_tlv_hex"] for c in g.calls] == [ARGS.replace("350224010430", "350224010530")]
    assert g.calls[0]["schema_version"] == 5 and lines == []


def test_tries_actor_methods_and_remembers_the_accepted_one():
    want = command_compat.build_args("02", RES, 6, True)  # third form
    g, lines = Guard(lambda kw: OK if kw["args_tlv_hex"] == want else BAD), []
    d = command_compat.wrap(g, lines.append)
    assert arm(d)["ok"]
    assert [c["args_tlv_hex"] for c in g.calls] == [
        command_compat.build_args("02", RES, m, True) for m in (5, 4, 6)]
    assert lines[-1] == "[sac-api] command accepted with actor form method-6"
    g.calls.clear()
    # a later disarm (mode 1) goes straight to the remembered form
    arm(d, args=ARGS.replace("15240102", "15240101", 1))
    assert g.calls[0]["args_tlv_hex"] == command_compat.build_args("01", RES, 6, True)


def test_all_forms_rejected_returns_the_last_answer():
    g = Guard(lambda kw: BAD)
    res = arm(command_compat.wrap(g, lambda line: None))
    assert res["status_code"] == "0x0010" and len(g.calls) == len(command_compat.FORMS)
    assert len({c["args_tlv_hex"] for c in g.calls}) == len(command_compat.FORMS)


def test_timeout_or_other_refusal_stops_the_sequence():
    for answer in ({"ok": False, "detail": "gateway_command_timeout"},
                   {"ok": False, "status_profile": "0x00000000", "status_code": "0x0014"}):
        g = Guard(lambda kw, a=answer: a)
        assert arm(command_compat.wrap(g, lambda line: None)) == answer
        assert len(g.calls) == 1


def test_panic_also_gets_method_5():
    g = Guard(lambda kw: OK)
    panic = "152401033502240104" + "30020a" + RES + "1818"
    command_compat.wrap(g, lambda line: None)("c", "r", profile_id="0x235a0307", command_type=1,
                                               schema_version=3, args_tlv_hex=panic)
    assert g.calls == [{"profile_id": "0x235a0307", "command_type": 1, "schema_version": 3,
                        "args_tlv_hex": panic.replace("2401043002", "2401053002")}]


def test_other_profiles_and_unknown_shapes_pass_through_untouched():
    g = Guard(lambda kw: BAD)
    d = command_compat.wrap(g, lambda line: None)
    d("c", "r", profile_id="0x235a0305", command_type=1, schema_version=1, args_tlv_hex="1524010218")
    d("c", "r", profile_id="0x235a0307", command_type=1, schema_version=3, args_tlv_hex="15240103")
    arm(d, args="1524010218")
    assert [c["args_tlv_hex"] for c in g.calls] == ["1524010218", "15240103", "1524010218"]
