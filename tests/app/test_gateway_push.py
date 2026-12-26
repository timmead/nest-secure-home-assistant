import json
import os
import stat
import time

import pytest

from sac_controller import settings_push as sp
from sac_controller.settings_push import GatewayPush

T0 = 1_800_000_000
OK = ("0x00000000", "0x0000")
SETTINGS = {"fabric_secret_hex": "s3cr3tfabric", "users": [{"name": "a", "pin": "424242"}], "version": 3}


def iso(e):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(e))


class FakeGuard:
    def __init__(
        self,
        layout,
        answer=lambda v, age: ("complete", OK),
        live=lambda t: True,
        sub=lambda t: "s1",
        used=None,
    ):
        self.layout, self.t = layout, float(T0)
        self.answer, self.is_live, self.sub, self.used = answer, live, sub, used
        self.seen, self.wrote = [], None
        self.push = GatewayPush(layout, read_state=self.state, clock=lambda: self.t, sleep=self.sleep)

    def sleep(self, s):
        self.t += s

    def state(self):
        rel = self.t - T0
        out = {
            "counter_sub_confirmed": self.is_live(rel),
            "subscribed_at_utc": self.sub(rel),
            "last_notify_utc": iso(self.t - 1),
        }
        if self.used is not None:
            out["settings_push"] = {"data_version": self.used}
        try:
            f = json.loads(self.layout.gateway_settings_file.read_text())
        except FileNotFoundError:
            return out
        if self.wrote is None:
            self.wrote = self.t
            self.seen.append(
                (f, stat.S_IMODE(os.stat(self.layout.gateway_settings_file).st_mode), self.push.running())
            )
        got = self.answer(f["version"], self.t - self.wrote)
        if got:
            kind, ack = got
            out["settings_push"] = {
                "data_version": f["version"] - (kind == "stale"),
                "complete": kind in ("complete", "stale"),
                "ack_profile": ack[0],
                "ack_code": ack[1],
                "phase": "p1-timeout" if kind == "timeout" else "p1",
            }
        return out

    def send(self, traits="00001401"):
        self.wrote = None
        return self.push.send(dict(SETTINGS), traits)


@pytest.mark.parametrize(
    "answer,want",
    [
        (lambda v, a: ("complete", OK), "accepted"),
        (lambda v, a: ("complete", ("0x0000000b", "0x0020")), "refused"),
        (lambda v, a: ("timeout", OK), "no_reply"),
        (lambda v, a: None, "no_reply"),
        (lambda v, a: ("stale", OK), "no_reply"),
        (lambda v, a: ("partial", OK), "no_reply"),
    ],
)
def test_verdicts(layout, answer, want):
    g = FakeGuard(layout, answer)
    assert g.send()[0] == want
    assert not layout.gateway_settings_file.exists() and g.push.running() is False


def test_resubscribed_and_lost(layout):
    assert (
        FakeGuard(layout, lambda v, a: None, sub=lambda t: "s1" if t < 5 else "s2").send()[0]
        == "resubscribed"
    )
    assert FakeGuard(layout, lambda v, a: None, live=lambda t: t < 1).send()[0] == "lost_subscription"


def test_file(layout):
    g = FakeGuard(layout)
    g.send("00001401,0000001d")
    f, mode, running = g.seen[0]
    assert f["sac_push_traits"] == "00001401,0000001d" and mode == 0o600 and running is True
    assert set(f) == set(SETTINGS) | {"sac_push_traits"}


def test_versions_climb_even_if_the_clock_goes_back(layout):
    g = FakeGuard(layout, used=T0 + 500)
    g.send()
    g.t = T0 - 1000
    g.used = None
    g.send()
    assert [f["version"] for f, _, _ in g.seen] == [T0 + 501, T0 + 502]


def test_file_removed_when_the_wait_raises(layout, monkeypatch):
    monkeypatch.setattr(GatewayPush, "_await_verdict", lambda *a: 1 / 0)
    g = FakeGuard(layout)
    with pytest.raises(ZeroDivisionError):
        g.push.send(dict(SETTINGS), "00001401")
    assert not layout.gateway_settings_file.exists() and g.push.running() is False


def test_cleanup_gateway_file_respects_a_running_push(layout):
    layout.gateway_settings_file.parent.mkdir(parents=True, exist_ok=True)
    layout.gateway_settings_file.write_text("{}")
    assert sp.cleanup_gateway_file(layout, lambda: True) is False
    assert layout.gateway_settings_file.exists()
    assert sp.cleanup_gateway_file(layout, lambda: False) is True
    assert not layout.gateway_settings_file.exists()
    assert sp.cleanup_gateway_file(layout, lambda: False) is False
