"""Our patches against upstream sources apply and do what they claim."""
import hashlib
import re
import shutil
import sqlite3
import subprocess
import time

import pytest

from tests.app.conftest import ROOT, UPSTREAM_SERVER

SOURCE = UPSTREAM_SERVER / "patches/GuardEnrollment.cpp"
SCHEMA = """CREATE TABLE enrollment (
    node TEXT PRIMARY KEY NOT NULL, fabric TEXT NOT NULL, service TEXT NOT NULL,
    account TEXT NOT NULL, digest BLOB NOT NULL CHECK(length(digest)=32),
    expires_at INTEGER NOT NULL, bound_at INTEGER)"""
NODE, FABRIC, SERVICE, ACCOUNT = "18b43000004052c7", "0d4f87e913021285", "18b4300100000001", "my-home"
TOKEN = b"a" * 64


@pytest.fixture
def source():
    """Upstream's own GuardEnrollment.cpp, which now carries the SQLite 3.37 fix
    our dropped patch 0002 used to add."""
    if not SOURCE.is_file():
        pytest.skip("upstream not fetched")
    return SOURCE.read_text()


def bind_sql(source: str) -> str:
    """The C string literal assigned to `sql` in Bind, joined."""
    block = re.search(r"const char \*sql =\s*((?:\"[^\"]*\"\s*)+);", source).group(1)
    return "".join(re.findall(r"\"([^\"]*)\"", block))


def run_bind(sql: str, *, expires_at: int, bound_at=None) -> tuple[int, object]:
    db = sqlite3.connect(":memory:")
    db.execute(SCHEMA)
    digest = hashlib.sha256(TOKEN).digest()
    db.execute("INSERT INTO enrollment VALUES (?,?,?,?,?,?,?)",
               (NODE, FABRIC, SERVICE, ACCOUNT, digest, expires_at, bound_at))
    changed = db.execute(sql, (NODE, FABRIC, SERVICE, ACCOUNT, digest)).rowcount
    return changed, db.execute("SELECT bound_at FROM enrollment").fetchone()[0]


def test_upstream_bind_sql_has_no_unixepoch(source):
    assert "unixepoch()" not in bind_sql(source)


def test_bind_sql_binds_an_unexpired_token(source):
    now = int(time.time())
    changed, bound_at = run_bind(bind_sql(source), expires_at=now + 600)
    assert changed == 1 and abs(bound_at - now) <= 2


def test_bind_sql_refuses_an_expired_token(source):
    changed, bound_at = run_bind(bind_sql(source), expires_at=int(time.time()) - 1)
    assert changed == 0 and bound_at is None


def test_bind_sql_retry_keeps_the_first_timestamp(source):
    changed, bound_at = run_bind(bind_sql(source), expires_at=0, bound_at=1700000000)
    assert changed == 1 and bound_at == 1700000000


UPSTREAM_ENROLLMENT = UPSTREAM_SERVER / "enrollment"
PATCHES = ROOT / "app/secure_alarm_companion/patches"
DOCKERFILE = ROOT / "app/secure_alarm_companion/Dockerfile"


def test_upstream_openweave_patch_adds_direct_access_token_connect():
    """guard_alarm.py (fabric secret) calls ConnectDirectWithAccessToken, which
    upstream's openweave patch now adds itself (our dropped patch 0003 did)."""
    if not (UPSTREAM_ENROLLMENT / "guard_alarm.py").is_file():
        pytest.skip("upstream not fetched")
    upstream_patch = (UPSTREAM_SERVER / "patches/openweave-core.patch").read_text()
    assert "ConnectDirectWithAccessToken" in upstream_patch
    assert "nl_Weave_DeviceManager_ConnectDirect_AccessToken" in upstream_patch
    assert "ConnectDirectWithAccessToken" in (UPSTREAM_ENROLLMENT / "guard_alarm.py").read_text()


def test_dropped_patches_are_gone():
    assert not (PATCHES / "0002-sqlite-3.37-unixepoch.patch").exists()
    assert not (PATCHES / "0003-direct-access-token-connect.patch").exists()
    dockerfile = DOCKERFILE.read_text()
    for gone in ("0002-sqlite", "0003-direct", "WeaveTLV.py"):
        assert gone not in dockerfile, gone


PATCH_0001 = ROOT / "app/secure_alarm_companion/patches/0001-listen-address.patch"
PATCH_0004 = ROOT / "app/secure_alarm_companion/patches/0004-safe-settings-push.patch"
OWNER_SOURCE = UPSTREAM_SERVER / "owner-service/wyse_owner_service_v2.cpp"


@pytest.fixture
def owner_patched(tmp_path):
    """The gateway source after 0001 then 0004, applied the way the Dockerfile
    does from /build (0001 also touches openweave-src/, absent here)."""
    if not OWNER_SOURCE.is_file():
        pytest.skip("upstream not fetched")
    target = tmp_path / "owner-service/wyse_owner_service_v2.cpp"
    target.parent.mkdir(parents=True)
    shutil.copy(OWNER_SOURCE, target)
    subprocess.run(["git", "apply", "--include=owner-service/*", str(PATCH_0001)],
                   cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "apply", str(PATCH_0004)],
                   cwd=tmp_path, check=True, capture_output=True)
    return target.read_text()


def test_0004_applies_after_0001(owner_patched):
    assert "WYSE_LISTEN_PORT" in owner_patched  # 0001 is still there


def test_0004_content(owner_patched):
    assert "sac_push_traits" in owner_patched
    # Storing a passcode keeps the real Guard busy for more than 5 s; its answer
    # arrived after upstream's 5 s timeout had closed the exchange.
    assert "pushEc->ResponseTimeout = 30000U;" in owner_patched
    assert "-timeout" in owner_patched
    # The new settings_push keys, as escaped in the fprintf format strings.
    for key in ("phase", "complete", "traits"):
        assert f'\\"{key}\\": ' in owner_patched, key
    # The Guard inbound SubscribeRequest no longer sends a settings notify first.
    assert "BuildServiceSettingsNotification(notifBuf, subId, gLiveState.guardNodeId" not in owner_patched
    assert "BuildServiceSettingsNotification(notifBuf, subId, gLiveState.guardNodeId" in OWNER_SOURCE.read_text()


def test_0004_gates_every_guard_trait_write(owner_patched):
    """Every trait write in BuildServiceSettingsNotification is behind the allowlist."""
    body = owner_patched.split("static WEAVE_ERROR BuildServiceSettingsNotification(", 1)[1]
    body = body.split("\nstatic ", 1)[0]
    writes = re.findall(r"(?:BeginServiceDataElement|WriteEmptyDictServiceTrait|WriteApplicationKeysTrait"
                        r"|WriteDetectLocatedSettingsTrait)\(writer, (0x[0-9a-f]+U|guardNodeId|\*peerIt)", body)
    assert writes
    gates = set(re.findall(r"PushTraitAllowed\(cfg, (0x[0-9a-f]+U)\)", body))
    for m in re.finditer(r"BeginServiceDataElement\(writer, (0x[0-9a-f]+U)", body):
        assert m.group(1) in gates, m.group(1)
    for m in re.finditer(r"WriteEmptyDictServiceTrait\(writer, (0x[0-9a-f]+U)", body):
        assert m.group(1) in gates, m.group(1)
    assert {"0x0000001dU", "0x235a2103U"} <= gates  # app keys, Detect located settings


def test_0004_applied_in_dockerfile():
    dockerfile = (ROOT / "app/secure_alarm_companion/Dockerfile").read_text()
    assert "0004-safe-settings-push.patch" in dockerfile
    assert (dockerfile.index("0001-listen-address.patch")
            < dockerfile.index("0004-safe-settings-push.patch")
            < dockerfile.index("/build/openweave-src/configure"))


def test_0004_never_notifies_before_subscribe_response(owner_patched):
    src = owner_patched
    assert "settings initial notify sent" not in src
    assert "HandleWdmInboundSubNotifyAck" not in src


def test_0004_push_walks_all_parts(owner_patched):
    src = owner_patched
    ack = src[src.index("static void HandleWdmSettingsPushAck"):]
    ack = ack[:ack.index("\n}\n")]
    assert "GetServiceSettingsPartCount(" in ack     # N parts, not 2
    assert "pushEc->ResponseTimeout = 30000U;" in src
    assert '"update-p%d"' in src and '"update-p%d-timeout"' in src


HARNESS = r"""
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <set>
#include <string>
struct GuardSettingsConfig {
    std::string pushTraitsSpec;
    bool pushTraitsRestricted = false;
    std::set<uint32_t> pushTraits;
};
%s
int main(int argc, char **argv)
{
    GuardSettingsConfig cfg;
    if (argc > 1)
        ParsePushTraits(argv[1], cfg);
    printf("%%d %%d %%d|%%s\n", PushTraitAllowed(cfg, 0x235a0304U), PushTraitAllowed(cfg, 0x00001103U),
           PushTraitAllowed(cfg, 0x0000001dU), PushTraitsForState(cfg).c_str());
    return 0;
}
"""


@pytest.fixture
def allowlist(owner_patched, tmp_path):
    """Compile the patch's own allowlist functions and return a runner."""
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("no C++ compiler")
    start = owner_patched.index("static void ParsePushTraits(")
    end = owner_patched.index("static bool LoadGuardSettings(")
    src = tmp_path / "allow.cpp"
    src.write_text(HARNESS % owner_patched[start:end])
    exe = tmp_path / "allow"
    subprocess.run([compiler, "-std=c++11", "-o", str(exe), str(src)], check=True, capture_output=True)

    def run(*spec):
        return subprocess.run([str(exe), *spec], check=True, capture_output=True, text=True).stdout.strip()
    return run


def test_0004_allowlist_absent_or_blank_allows_all(allowlist):
    assert allowlist() == "1 1 1|"
    assert allowlist("") == "1 1 1|"
    assert allowlist("  ") == "1 1 1|"


def test_0004_allowlist_allows_only_listed_traits(allowlist):
    assert allowlist("0x235a0304, 1103") == "1 1 0|0x235a0304, 1103"
    assert allowlist("0x0000001D") == "0 0 1|0x0000001D"


def test_0004_allowlist_ignores_malformed_entries(allowlist):
    assert allowlist("zz,0x235a0304,0x123456789,-1") == "1 0 0|??,0x235a0304,0x123456789,?1"


def test_0004_allowlist_all_malformed_fails_closed(allowlist):
    assert allowlist("nope") == "0 0 0|???e"  # shown sanitised
    assert allowlist(",") == "0 0 0|,"


PATCH_0005 = ROOT / "app/secure_alarm_companion/patches/0005-tunnel-keepalive.patch"
TUNNEL_SOURCE = UPSTREAM_SERVER / "patches/MockTunnelServer.cpp"


@pytest.fixture
def gateway_0005(tmp_path):
    """MockTunnelServer.cpp and the gateway source after 0001, 0004 and 0005,
    applied from a /build-like tree the way the Dockerfile does."""
    if not (OWNER_SOURCE.is_file() and TUNNEL_SOURCE.is_file()):
        pytest.skip("upstream not fetched")
    owner = tmp_path / "owner-service/wyse_owner_service_v2.cpp"
    tunnel = tmp_path / "openweave-src/src/test-apps/MockTunnelServer.cpp"
    owner.parent.mkdir(parents=True)
    tunnel.parent.mkdir(parents=True)
    shutil.copy(OWNER_SOURCE, owner)
    shutil.copy(TUNNEL_SOURCE, tunnel)
    for args in (["--include=owner-service/*", str(PATCH_0001)], [str(PATCH_0004)], [str(PATCH_0005)]):
        subprocess.run(["git", "apply", *args], cwd=tmp_path, check=True, capture_output=True)
    return tunnel.read_text(), owner.read_text()


def test_upstream_tunnel_keepalive_is_20s():
    # guards the meaning of the next test
    if not TUNNEL_SOURCE.is_file():
        pytest.skip("upstream not fetched")
    assert "kTunnelKeepAliveIntervalSec = 20;" in TUNNEL_SOURCE.read_text()


def test_0005_keepalive_idle_outlasts_guard_liveness(gateway_0005):
    tunnel, _ = gateway_0005
    assert "kTunnelKeepAliveIntervalSec = 300;" in tunnel
    assert "kTunnelKeepAliveIntervalSec = 20;" not in tunnel


def test_0005_keeps_upstream_protections(gateway_0005):
    tunnel, _ = gateway_0005
    assert "SetIdleTimeout(kPreTunnelIdleTimeoutMs)" in tunnel
    assert "SetIdleTimeout(0)" in tunnel
    assert '"replaced-by-tunopen"' in tunnel
    assert '"too-many-connections-no-route"' in tunnel


def test_0005_logs_tunnel_events_with_time(gateway_0005):
    tunnel, _ = gateway_0005
    for event in ("conn-received", "conn-closed", "tun-open", "route-install",
                  "evict", "no-route", "send-failed", "cmd-timeout"):
        assert event in tunnel, event
    assert "[sac-tunnel]" in tunnel and "gmtime_r" in tunnel
    assert "SAC_TUNNEL_LOG" in tunnel and "TCP_INFO" in tunnel
    assert "liveness_timeout=" in tunnel


def test_0005_logs_tcp_state_on_command_timeout(gateway_0005):
    _, owner = gateway_0005
    body = owner.split("static void HandleGuardCommandTimeout(", 1)[1].split("\n}", 1)[0]
    assert "SacTunnelLogCommandTimeout(" in body


def test_0005_applied_in_dockerfile():
    d = DOCKERFILE.read_text()
    assert (d.index("0004-safe-settings-push.patch")
            < d.index("0005-tunnel-keepalive.patch")
            < d.index("/build/openweave-src/configure"))


PATCH_0006 = ROOT / "app/secure_alarm_companion/patches/0006-guard-address.patch"


@pytest.fixture
def gateway_0006(tmp_path):
    """The build tree after 0001, 0004, 0005 and 0006, applied as the Dockerfile does."""
    if not (OWNER_SOURCE.is_file() and TUNNEL_SOURCE.is_file()):
        pytest.skip("upstream not fetched")
    owner = tmp_path / "owner-service/wyse_owner_service_v2.cpp"
    tunnel = tmp_path / "openweave-src/src/test-apps/MockTunnelServer.cpp"
    owner.parent.mkdir(parents=True)
    tunnel.parent.mkdir(parents=True)
    shutil.copy(OWNER_SOURCE, owner)
    shutil.copy(TUNNEL_SOURCE, tunnel)
    for args in (["--include=owner-service/*", str(PATCH_0001)], [str(PATCH_0004)],
                 [str(PATCH_0005)], [str(PATCH_0006)]):
        subprocess.run(["git", "apply", *args], cwd=tmp_path, check=True, capture_output=True)
    return tmp_path


def test_0006_tun_open_logs_addr(gateway_0006):
    src = (gateway_0006 / "openweave-src/src/test-apps/MockTunnelServer.cpp").read_text()
    assert 'tun-open con=%p node=0x%016" PRIx64 " addr=%s' in src


def test_0006_records_guard_addr_atomically(gateway_0006):
    src = (gateway_0006 / "openweave-src/src/test-apps/MockTunnelServer.cpp").read_text()
    assert 'getenv("SAC_GUARD_ADDR_FILE")' in src
    assert "fchmod" in src and "0600" in src and "rename(" in src
    assert '\\"node_id\\":\\"%016" PRIx64 "\\"' in src
    assert '\\"lan_addr\\"' in src and '\\"at_utc\\"' in src
    assert "guard-addr-write-failed" in src


def test_0006_applied_after_0005_in_dockerfile():
    text = DOCKERFILE.read_text()
    assert text.index("0005-tunnel-keepalive.patch") < text.index("0006-guard-address.patch")


def test_0006_guards_null_connection_on_tun_open(gateway_0006):
    src = (gateway_0006 / "openweave-src/src/test-apps/MockTunnelServer.cpp").read_text()
    assert "if (ec->Con != NULL)\n                        ec->Con->PeerAddr.ToString(guardAddrStr" in src
    assert 'strcpy(guardAddrStr, "?")' in src
    assert "if (ec->Con != NULL)\n                        SacRecordGuardAddr(" in src
