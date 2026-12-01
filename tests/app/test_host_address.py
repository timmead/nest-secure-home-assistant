import json

from sac_controller.host_address import HostChoice, HostResolver, fetch_network_info, pick_ipv4
from sac_controller.options import Options


def iface(name, *, primary=False, enabled=True, connected=True, addresses=("192.168.1.50/24",)):
    return {"interface": name, "type": "ethernet", "enabled": enabled, "connected": connected,
            "primary": primary, "ipv4": {"method": "auto", "address": list(addresses),
                                          "gateway": "192.168.1.1"}}


def info(*interfaces):
    return {"result": "ok", "data": {"interfaces": list(interfaces)}}


def test_primary_interface_wins():
    payload = info(iface("wlan0", addresses=("10.0.0.9/24",)), iface("end0", primary=True))
    assert pick_ipv4(payload) == "192.168.1.50"


def test_falls_back_to_any_connected_interface():
    payload = info(iface("end0", connected=False), iface("wlan0", addresses=("10.0.0.9/24",)))
    assert pick_ipv4(payload) == "10.0.0.9"


def test_skips_loopback_link_local_and_garbage():
    payload = info(iface("end0", primary=True,
                         addresses=("127.0.0.1/8", "169.254.3.4/16", "nonsense", "192.168.1.7/24")))
    assert pick_ipv4(payload) == "192.168.1.7"


def test_nothing_usable():
    assert pick_ipv4({}) is None
    assert pick_ipv4(info()) is None
    assert pick_ipv4(info(iface("end0", enabled=False, primary=True))) is None
    assert pick_ipv4({"data": {"interfaces": [{"ipv4": None, "enabled": True, "connected": True}]}}) is None


def test_fetch_network_info_sends_the_token(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(info(iface("end0", primary=True))).encode()

    def fake_urlopen(req, timeout):
        seen["auth"] = req.get_header("Authorization")
        seen["url"] = req.full_url
        return Resp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert pick_ipv4(fetch_network_info("tok")) == "192.168.1.50"
    assert seen == {"auth": "Bearer tok", "url": "http://supervisor/network/info"}


def test_fetch_network_info_failure_is_none(monkeypatch, caplog):
    def boom(req, timeout):
        raise OSError("refused")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert fetch_network_info("secret-token") is None
    assert "secret-token" not in caplog.text


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_resolver_prefers_the_override():
    calls = []
    r = HostResolver(lambda: Options("10.1.1.1", "info"), lambda: calls.append(1) or "192.168.1.50")
    assert r() == HostChoice("10.1.1.1", "option")
    assert calls == []


def test_resolver_detects_and_caches():
    clock, calls = Clock(), []

    def detect():
        calls.append(1)
        return "192.168.1.50"

    r = HostResolver(lambda: Options("", "info"), detect, clock=clock, ttl_s=60)
    assert r() == HostChoice("192.168.1.50", "detected")
    clock.t = 59
    r()
    assert len(calls) == 1
    clock.t = 61
    r()
    assert len(calls) == 2


def test_resolver_keeps_last_good_answer_and_survives_errors():
    clock = Clock()
    answers = iter(["192.168.1.50", None])

    def detect():
        value = next(answers, "boom")
        if value == "boom":
            raise RuntimeError("supervisor down")
        return value

    r = HostResolver(lambda: Options("", "info"), detect, clock=clock, ttl_s=1)
    assert r().host == "192.168.1.50"
    clock.t = 2
    assert r() == HostChoice("192.168.1.50", "detected")  # None keeps the last answer
    clock.t = 4
    assert r() == HostChoice("192.168.1.50", "detected")  # an exception does too


def test_resolver_none():
    r = HostResolver(lambda: Options("", "info"), lambda: None)
    assert r() == HostChoice("", "none")
