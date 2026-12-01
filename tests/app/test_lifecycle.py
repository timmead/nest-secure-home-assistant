import ipaddress

from sac_controller.lifecycle import State, derive_state, expected_tunnel_addresses, tunnel_problems
from sac_controller.provisioning import Provisioning

FABRIC = "0011223344556677"
PROV = Provisioning("18b430000000a001", FABRIC, "192.168.1.20")


def ip_output(fabric, *, drop=(), tentative=()):
    lines = ["5: service-tun0: <POINTOPOINT,MULTICAST,NOARP,UP,LOWER_UP> mtu 1500 state UNKNOWN qlen 500"]
    for suffix, addr in expected_tunnel_addresses(fabric).items():
        if suffix in drop:
            continue
        flag = " tentative" if suffix in tentative else ""
        lines.append(f"    inet6 {addr.compressed}/128 scope global{flag} ")
        lines.append("       valid_lft forever preferred_lft forever")
    return "\n".join(lines) + "\n"


def test_expected_addresses_match_upstream_formula():
    from tests.app.conftest import load_upstream
    deploy = load_upstream("owner-service/deploy_owner_service_v2.py", "upstream_deploy")
    prefix = deploy.ula_prefix_for_fabric(FABRIC)
    for suffix, addr in expected_tunnel_addresses(FABRIC).items():
        assert addr == ipaddress.IPv6Address(f"{prefix}:5:1ab4:3002:0{suffix}")
    assert set(expected_tunnel_addresses(FABRIC)) == {":11", ":12", ":10", ":3", ":5"}


def test_tunnel_ok():
    assert tunnel_problems(ip_output(FABRIC), FABRIC) == []


def test_tunnel_ok_for_fabric_with_zero_groups():
    # ip prints compressed addresses; compare parsed addresses, not strings.
    fabric = "0000000100020003"
    assert tunnel_problems(ip_output(fabric), fabric) == []


def test_tunnel_missing_and_tentative():
    problems = tunnel_problems(ip_output(FABRIC, drop=(":3",), tentative=(":11",)), FABRIC)
    assert len(problems) == 2
    assert any("missing" in p and ":3" in p for p in problems)
    assert any("tentative" in p for p in problems)


def test_tunnel_absent():
    assert tunnel_problems("", FABRIC) == ["service-tun0 does not exist or has no addresses"]


def test_derive_unprovisioned_reports_missing_host():
    state, problems = derive_state(provisioning=None, advertise_host="", staged=False,
                                   enrolled=False, tunnel_problems=[])
    assert state is State.UNPROVISIONED
    assert len(problems) == 1 and "could not be detected" in problems[0]


def test_derive_unknown_current_host_is_not_drift():
    # Detection briefly failing after provisioning must not FAULT a working system.
    kw = dict(provisioning=PROV, advertise_host="", staged=True, tunnel_problems=[])
    assert derive_state(enrolled=True, **kw) == (State.ENROLLED, [])


def test_derive_provisioned_and_enrolled():
    kw = dict(provisioning=PROV, advertise_host="192.168.1.20", staged=True, tunnel_problems=[])
    assert derive_state(enrolled=False, **kw) == (State.PROVISIONED, [])
    assert derive_state(enrolled=True, **kw) == (State.ENROLLED, [])


def test_derive_faults():
    base = dict(provisioning=PROV, advertise_host="192.168.1.20", staged=True,
                enrolled=False, tunnel_problems=[])
    state, problems = derive_state(**{**base, "advertise_host": "192.168.1.99"})
    assert state is State.FAULT and "re-enrol" in problems[0] and "192.168.1.99" in problems[0]
    state, problems = derive_state(**{**base, "staged": False})
    assert state is State.FAULT and "staged" in problems[0]
    state, problems = derive_state(**{**base, "tunnel_problems": ["service-tun0 is missing x"]})
    assert state is State.FAULT and problems == ["service-tun0 is missing x"]
