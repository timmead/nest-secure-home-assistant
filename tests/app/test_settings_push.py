import json
import os
import stat
import time

import pytest

from sac_controller import settings_push as sp
from sac_controller.settings_push import SettingsPush, is_live, load_result

T0 = 1_800_000_000
OK = ("0x00000000", "0x0000")
SETTINGS = {"fabric_secret_hex": "s3cr3tfabric", "users": [{"name": "a", "pin": "424242"}],
            "detects": [{"id": 1}], "version": 3}


def iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


class FakeGuard:
    """A scripted Guard whose state is a function of fake time and the file on disk."""

    def __init__(self, layout, respond=None, live=lambda t: True):
        self.layout, self.t = layout, float(T0)
        self.respond = respond or (lambda tr, v, age: ("complete", OK))
        self.live = live  # seconds since start -> bool
        self.seen = []  # (traits, version, mode, keys) for every distinct file
        self.times = {}

    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def file(self):
        try:
            return json.loads(self.layout.gateway_settings_file.read_text())
        except FileNotFoundError:
            return None

    def read_state(self):
        rel = self.t - T0
        state = {"counter_sub_confirmed": True}
        if self.live(rel):
            state["last_notify_utc"] = iso(self.t - 1)
        else:
            state["counter_sub_confirmed"] = False
        f = self.file()
        if f is not None:
            key = f["version"]
            if key not in self.times:
                self.times[key] = self.t
                st = os.stat(self.layout.gateway_settings_file)
                self.seen.append((f.get("sac_push_traits"), f["version"], stat.S_IMODE(st.st_mode), set(f)))
            out = self.respond(f.get("sac_push_traits"), f["version"], self.t - self.times[key])
            if out:
                kind, ack = out
                state["settings_push"] = {
                    "data_version": ack_version(f["version"], kind), "complete": kind == "complete",
                    "ack_profile": ack[0], "ack_code": ack[1],
                    "phase": "update-p2-timeout" if kind == "timeout" else "update-p2"}
        return state

    def push(self, progress=lambda s: None, settings=None):
        p = SettingsPush(self.layout, read_settings=lambda: dict(SETTINGS) if settings is None else settings,
                         read_state=self.read_state, clock=self.clock, sleep=self.sleep)
        return p.run(progress)


def ack_version(v, kind):
    return v - 1 if kind == "stale" else v


def states(result):
    return [s["state"] for s in result["stages"]]


def test_is_live_requires_confirmed_and_fresh():
    now = 1_800_000_000
    assert is_live({"counter_sub_confirmed": True, "last_notify_utc": iso(now - 10)}, now)
    assert not is_live({"counter_sub_confirmed": True, "last_notify_utc": iso(now - 301)}, now)
    assert not is_live({"counter_sub_confirmed": False, "last_notify_utc": iso(now - 10)}, now)
    # the newest of the three counts
    assert is_live({"counter_sub_confirmed": True, "last_notify_utc": iso(now - 900),
                    "last_keepalive_utc": iso(now - 5)}, now)


def test_unreadable_state_is_not_live():
    now = 1_800_000_000
    assert not is_live({}, now)
    assert not is_live({"counter_sub_confirmed": True, "last_notify_utc": "garbage",
                        "last_keepalive_utc": None, "subscribed_at_utc": 12}, now)


def test_all_stages_accepted(layout):
    g = FakeGuard(layout)
    r = g.push()
    assert states(r) == ["accepted"] * 4
    assert [s["stage"] for s in r["stages"]] == ["setup_complete", "app_keys", "passcodes", "all"]
    assert r["accepted"] == "all" and r["live_after"] is None
    assert not layout.gateway_settings_file.exists()
    versions = [v for _, v, _, _ in g.seen]
    assert versions == sorted(set(versions)) and len(versions) == 4


def test_gateway_file_has_allowlist_and_version(layout):
    g = FakeGuard(layout)
    g.push()
    traits = [t for t, _, _, _ in g.seen]
    assert traits == ["00001401", "00001401,0000001d", "00001401,0000001d,00000e01,00000d02", None]
    for t, v, mode, keys in g.seen:
        assert isinstance(v, int) and mode == 0o600
        assert keys - {"sac_push_traits"} == set(SETTINGS)
    assert "sac_push_traits" not in g.seen[3][3]


def test_refusal_stops_and_rolls_back(layout):
    g = FakeGuard(layout, respond=lambda tr, v, age: ("complete", ("0x0000000b", "0x0020") if tr == "00001401,0000001d" else OK))
    seen = []
    r = g.push(progress=lambda s: seen.append([x["state"] for x in s]))
    assert states(r) == ["accepted", "refused", "skipped", "skipped"]
    assert "0x0000000b:0x0020" in r["stages"][1]["detail"]
    assert r["accepted"] == "setup_complete" and r["live_after"] is True
    assert not layout.gateway_settings_file.exists()
    assert seen[-1] == states(r) and len(seen) >= 3


def test_part_two_timeout_is_no_reply(layout):
    g = FakeGuard(layout, respond=lambda tr, v, age: ("timeout", OK))
    r = g.push()
    assert states(r) == ["no_reply", "skipped", "skipped", "skipped"]
    assert r["stages"][0]["detail"] == "No answer from the Guard"
    assert r["accepted"] is None


def test_silent_gateway_is_no_reply_at_deadline(layout):
    g = FakeGuard(layout, respond=lambda tr, v, age: None)
    r = g.push()
    assert states(r)[0] == "no_reply"
    assert g.t - T0 >= sp.ACK_WAIT_S


def test_stale_ack_from_older_version_is_ignored(layout):
    g = FakeGuard(layout, respond=lambda tr, v, age: ("stale", OK) if tr == "00001401" else ("complete", OK))
    r = g.push()
    # "stale" reports complete + success for version-1: never accepted.
    assert states(r)[0] == "no_reply" and r["accepted"] is None


def test_incomplete_ack_is_not_accepted(layout):
    g = FakeGuard(layout, respond=lambda tr, v, age: ("partial", OK))
    assert states(g.push())[0] == "no_reply"


def test_lost_subscription(layout):
    g = FakeGuard(layout, respond=lambda tr, v, age: None, live=lambda t: t < 1 or t > 25 + 1 + 5)
    r = g.push()
    assert states(r) == ["lost_subscription", "skipped", "skipped", "skipped"]
    assert r["stages"][0]["detail"] == "The Guard dropped its connection"
    assert r["live_after"] is True
    assert not layout.gateway_settings_file.exists()


def test_never_recovers(layout, monkeypatch):
    monkeypatch.setattr(sp, "RECOVER_WAIT_S", 40)
    g = FakeGuard(layout, respond=lambda tr, v, age: None, live=lambda t: t < 1)
    r = g.push()
    assert r["live_after"] is False


def test_not_live_at_start_writes_nothing(layout):
    g = FakeGuard(layout, live=lambda t: False)
    r = g.push()
    assert states(r) == ["not_live", "skipped", "skipped", "skipped"]
    assert r["stages"][0]["detail"] == "The Guard is not connected"
    assert g.seen == [] and not layout.gateway_settings_file.exists()
    assert r["accepted"] is None and r["live_after"] is None
    assert load_result(layout)["stages"][0]["state"] == "not_live"


def test_no_settings_skips_everything(layout):
    g = FakeGuard(layout)
    r = g.push(settings={})
    assert states(r) == ["skipped"] * 4 and r["accepted"] is None
    assert r["stages"][0]["detail"] == "No settings saved yet"
    assert g.seen == []


def test_version_is_never_reused_within_a_run(layout):
    g = FakeGuard(layout)
    g.sleep = lambda s: None  # time never advances: versions must still climb
    g.t = float(T0)
    r = SettingsPush(layout, read_settings=lambda: dict(SETTINGS), read_state=g.read_state,
                     clock=g.clock, sleep=g.sleep).run()
    assert states(r) == ["accepted"] * 4
    versions = [v for _, v, _, _ in g.seen]
    assert versions == [T0 + i for i in range(4)]


def test_result_file_written_without_secrets(layout):
    g = FakeGuard(layout, respond=lambda tr, v, age: ("complete", ("0x0000000b", "0x0020")))
    g.push()
    text = layout.push_result_file.read_text()
    assert "s3cr3tfabric" not in text and "424242" not in text
    data = load_result(layout)
    assert isinstance(data["finished_at"], int) and data["stages"][0]["state"] == "refused"
    assert stat.S_IMODE(os.stat(layout.push_result_file).st_mode) == 0o600


def test_load_result_missing_or_corrupt(layout):
    assert load_result(layout) == {}
    layout.sac_dir.mkdir(parents=True)
    layout.push_result_file.write_text("{nope")
    assert load_result(layout) == {}


def test_remove_gateway_file(layout):
    assert sp.remove_gateway_file(layout) is False
    sp.write_gateway_file(layout, {"a": 1}, None, 5)
    assert json.loads(layout.gateway_settings_file.read_text()) == {"a": 1, "version": 5}
    assert sp.remove_gateway_file(layout) is True
