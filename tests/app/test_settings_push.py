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

    def __init__(self, layout, respond=None, live=lambda t: True, subscribed_at=lambda t: "s1"):
        self.layout, self.t = layout, float(T0)
        self.subscribed_at = subscribed_at  # seconds since start -> the subscription's start stamp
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
        state = {"counter_sub_confirmed": True, "subscribed_at_utc": self.subscribed_at(rel)}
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


N = len(sp.STAGES)
CORE = "00001401,0000001d,00000e01,00000d02"
OPTIONAL = ["time_zone", "arm_settings", "alarm_settings", "motion", "intrusion", "detects",
            "nest_tags", "security_030c", "location", "chimes"]


def test_all_stages_accepted(layout):
    g = FakeGuard(layout)
    r = g.push()
    assert states(r) == ["accepted"] * N
    assert [s["stage"] for s in r["stages"]] == ["setup_complete", "app_keys", "passcodes", *OPTIONAL]
    assert r["accepted"] == "passcodes" and r["complete"] is True and r["live_after"] is None
    assert not layout.gateway_settings_file.exists()
    versions = [v for _, v, _, _ in g.seen]
    assert versions == sorted(set(versions)) and len(versions) == N


def test_gateway_file_has_allowlist_and_version(layout):
    g = FakeGuard(layout)
    g.push()
    traits = [t for t, _, _, _ in g.seen]
    assert traits == ["00001401", "00001401,0000001d", CORE,
                      f"{CORE},00001103", f"{CORE},235a0304", f"{CORE},235a0302", f"{CORE},235a020b",
                      f"{CORE},235a0212", f"{CORE},00001301", f"{CORE},00000e0f",
                      f"{CORE},235a030c", f"{CORE},235a2103", f"{CORE},235a0250"]
    for t, v, mode, keys in g.seen:
        assert isinstance(v, int) and mode == 0o600
        assert keys == set(SETTINGS) | {"sac_push_traits"}  # never an unrestricted push


def test_refusal_stops_and_rolls_back(layout):
    g = FakeGuard(layout, respond=lambda tr, v, age: ("complete", ("0x0000000b", "0x0020") if tr == "00001401,0000001d" else OK))
    seen = []
    r = g.push(progress=lambda s: seen.append([x["state"] for x in s]))
    assert states(r) == ["accepted", "refused"] + ["skipped"] * (N - 2)
    assert "0x0000000b:0x0020" in r["stages"][1]["detail"]
    assert r["accepted"] == "setup_complete" and r["live_after"] is True and r["complete"] is False
    assert not layout.gateway_settings_file.exists()
    assert seen[-1] == states(r) and len(seen) >= 3


def test_part_two_timeout_is_no_reply(layout):
    g = FakeGuard(layout, respond=lambda tr, v, age: ("timeout", OK))
    r = g.push()
    assert states(r) == ["no_reply"] + ["skipped"] * (N - 1)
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
    assert states(r) == ["lost_subscription"] + ["skipped"] * (N - 1)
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
    assert states(r) == ["not_live"] + ["skipped"] * (N - 1)
    assert r["stages"][0]["detail"] == "The Guard is not connected"
    assert g.seen == [] and not layout.gateway_settings_file.exists()
    assert r["accepted"] is None and r["live_after"] is None
    assert load_result(layout)["stages"][0]["state"] == "not_live"


def test_waiting_for_the_guard_is_shown(layout):
    seen = []
    g = FakeGuard(layout, live=lambda t: False)
    g.push(progress=seen.append)
    assert any(s[0]["detail"] == "Waiting for the Guard to connect (up to 5 minutes)" for s in seen)


def test_ack_wait_covers_multi_part_stages():
    # The gateway waits up to 30 s per part; location and chimes span
    # 1 + ceil(detects/4) parts.
    assert sp.ACK_WAIT_S >= 150


def test_no_settings_skips_everything(layout):
    g = FakeGuard(layout)
    r = g.push(settings={})
    assert states(r) == ["skipped"] * N and r["accepted"] is None
    assert r["stages"][0]["detail"] == "No settings saved yet"
    assert g.seen == []


def test_version_is_never_reused_within_a_run(layout):
    g = FakeGuard(layout)
    g.sleep = lambda s: None  # time never advances: versions must still climb
    g.t = float(T0)
    r = SettingsPush(layout, read_settings=lambda: dict(SETTINGS), read_state=g.read_state,
                     clock=g.clock, sleep=g.sleep).run()
    assert states(r) == ["accepted"] * N
    versions = [v for _, v, _, _ in g.seen]
    assert versions == [T0 + i for i in range(N)]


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


def test_gateway_file_key_order_puts_our_keys_first(layout):
    sp.write_gateway_file(layout, {"users": [{"version": 9}], "version": 1, "sac_push_traits": "x"}, "00001401", 5)
    text = layout.gateway_settings_file.read_text()
    assert text.index('"version"') < text.index('"users"')
    assert text.index('"sac_push_traits"') < text.index('"users"')
    assert text.count('"sac_push_traits"') == 1
    assert json.loads(text)["version"] == 5


def test_write_gateway_file_without_traits_has_version_first(layout):
    sp.write_gateway_file(layout, {"users": [], "version": 1}, None, 7)
    text = layout.gateway_settings_file.read_text()
    assert text.index('"version"') < text.index('"users"') and "sac_push_traits" not in text


def test_safe_cleanup_swallows_errors(layout, monkeypatch, caplog):
    def boom(layout):
        raise PermissionError("secret path")
    monkeypatch.setattr(sp, "remove_gateway_file", boom)
    assert sp.safe_cleanup(layout, lambda: False) is False
    assert "PermissionError" in caplog.text and "secret path" not in caplog.text


def test_cleanup_rechecks_push_running_under_the_lock(layout):
    layout.sac_dir.mkdir(parents=True, exist_ok=True)
    layout.gateway_settings_file.write_text("{}")
    answers = iter([False, True])
    assert sp.cleanup_gateway_file(layout, lambda: next(answers)) is False
    assert layout.gateway_settings_file.exists()


def test_clear_gateway_leftovers(layout):
    sp.clear_gateway_leftovers(layout)  # nothing there: no error
    layout.sac_dir.mkdir(parents=True, exist_ok=True)
    layout.gateway_settings_file.write_text("{}")
    stale = layout.sac_dir / ".gateway-settings.json.abc123"
    stale.write_text("{}")
    other = layout.sac_dir / "keep.json"
    other.write_text("{}")
    sp.clear_gateway_leftovers(layout)
    assert not layout.gateway_settings_file.exists() and not stale.exists() and other.exists()


def test_gateway_file_removed_when_the_write_raises(layout, monkeypatch):
    g = FakeGuard(layout)
    real = sp.write_gateway_file

    def boom(*a, **k):
        real(*a, **k)  # the file lands, then the step blows up
        raise RuntimeError("disk")
    monkeypatch.setattr(sp, "write_gateway_file", boom)
    with pytest.raises(RuntimeError):
        g.push()
    assert not layout.gateway_settings_file.exists()


def test_gateway_file_removed_when_the_verdict_wait_raises(layout, monkeypatch):
    g = FakeGuard(layout)

    def boom(self, version, subscribed_at=None):
        raise RuntimeError("wait")
    monkeypatch.setattr(SettingsPush, "_await_verdict", boom)
    with pytest.raises(RuntimeError):
        g.push()
    assert not layout.gateway_settings_file.exists()


def test_fchmod_failure_does_not_leak_the_fd(layout, monkeypatch):
    def boom(fd, mode):
        raise OSError("no")
    monkeypatch.setattr(os, "fchmod", boom)
    before = len(os.listdir("/dev/fd"))
    with pytest.raises(OSError):
        sp.write_gateway_file(layout, {"a": 1}, None, 1)
    assert len(os.listdir("/dev/fd")) == before
    assert not layout.gateway_settings_file.exists()
    assert list(layout.sac_dir.glob(".gateway-settings.json.*")) == []


def test_is_live_since_requires_newer_notify_or_keepalive():
    now = T0
    st = {"counter_sub_confirmed": True, "last_notify_utc": iso(now - 50),
          "subscribed_at_utc": iso(now - 5)}
    assert is_live(st, now) is True
    assert is_live(st, now, since=now - 10) is False
    st["last_keepalive_utc"] = iso(now - 2)
    assert is_live(st, now, since=now - 10) is True


def _rollback_guard(layout, monkeypatch, keepalive_after):
    """Confirmed subscription whose newest traffic predates the rollback."""
    monkeypatch.setattr(sp, "RECOVER_WAIT_S", 40)
    g = FakeGuard(layout, respond=lambda tr, v, age: ("complete", ("0x0000000b", "0x0020")))
    base = g.read_state
    mark = {}

    def read_state():
        st = base()
        if "t" in mark:  # after the rollback began
            st["last_notify_utc"] = iso(mark["t"] - 30)
            if keepalive_after is not None and g.t >= mark["t"] + keepalive_after:
                st["last_keepalive_utc"] = iso(g.t)
        return st
    g.read_state = read_state
    real = sp.remove_gateway_file

    def remove(layout):
        mark.setdefault("t", g.t)
        return real(layout)
    monkeypatch.setattr(sp, "remove_gateway_file", remove)
    return g


def test_live_after_rollback_needs_fresh_traffic(layout, monkeypatch):
    g = _rollback_guard(layout, monkeypatch, keepalive_after=None)
    assert g.push()["live_after"] is False


def test_live_after_rollback_true_when_a_newer_keepalive_arrives(layout, monkeypatch):
    g = _rollback_guard(layout, monkeypatch, keepalive_after=10)
    assert g.push()["live_after"] is True


def test_optional_refusal_is_skipped_and_the_rest_still_sent(layout):
    g = FakeGuard(layout, respond=lambda tr, v, age: (
        "complete", ("0x0000000b", "0x0020") if tr.endswith("235a0304") else OK))
    r = g.push()
    assert r["stages"][4] == {"stage": "arm_settings", "state": "refused",
                              "detail": "Guard answered 0x0000000b:0x0020"}
    assert states(r) == ["accepted"] * 4 + ["refused"] + ["accepted"] * (N - 5)
    assert r["accepted"] == "passcodes" and r["complete"] is False and r["live_after"] is True
    assert not layout.gateway_settings_file.exists()


def test_guard_restarting_its_subscription_is_reported(layout):
    # The real Guard re-subscribed instead of answering; the gateway then times out.
    started = {}

    def respond(tr, v, age):
        if tr.endswith("00001103"):
            started.setdefault("t", g.t)
            return ("timeout", ("0xffffffff", "0xffff")) if age >= 30 else None
        return ("complete", OK)

    g = FakeGuard(layout, respond=respond,
                  subscribed_at=lambda t: "s2" if "t" in started and g.t > started["t"] else "s1")
    r = g.push()
    assert r["stages"][3] == {"stage": "time_zone", "state": "resubscribed",
                              "detail": "The Guard restarted its connection instead of answering"}
    assert states(r)[4:] == ["accepted"] * (N - 4)


def test_optional_failure_without_recovery_stops(layout, monkeypatch):
    monkeypatch.setattr(sp, "RECOVER_WAIT_S", 40)
    down = {}

    def respond(tr, v, age):
        if tr.endswith("00001103"):
            down.setdefault("t", g.t - T0)
            return None
        return ("complete", OK)

    g = FakeGuard(layout, respond=respond, live=lambda t: "t" not in down or t <= down["t"])
    r = g.push()
    assert states(r) == ["accepted"] * 3 + ["lost_subscription"] + ["skipped"] * (N - 4)
    assert r["live_after"] is False and r["complete"] is False


def test_every_trait_the_gateway_gates_is_in_some_stage():
    import re
    from pathlib import Path
    patch = (Path(__file__).resolve().parents[2]
             / "app/secure_alarm_companion/patches/0004-safe-settings-push.patch").read_text()
    gated = {m.lower() for m in re.findall(r"PushTraitAllowed\(cfg, 0x([0-9a-fA-F]{8})U\)", patch)}
    staged = {t for _, traits in sp.STAGES for t in traits.split(",")}
    assert len(gated) >= 14 and gated <= staged | set(sp.NEVER_SENT), sorted(gated - staged)
    assert not staged & set(sp.NEVER_SENT)  # the Google Assistant setting is never sent
