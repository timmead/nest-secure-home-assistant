"""Our patches against upstream sources apply and do what they claim."""
import hashlib
import re
import shutil
import sqlite3
import subprocess
import time

import pytest

from tests.app.conftest import ROOT, UPSTREAM_SERVER

PATCH = ROOT / "app/secure_alarm_companion/patches/0002-sqlite-3.37-unixepoch.patch"
SOURCE = UPSTREAM_SERVER / "patches/GuardEnrollment.cpp"
SCHEMA = """CREATE TABLE enrollment (
    node TEXT PRIMARY KEY NOT NULL, fabric TEXT NOT NULL, service TEXT NOT NULL,
    account TEXT NOT NULL, digest BLOB NOT NULL CHECK(length(digest)=32),
    expires_at INTEGER NOT NULL, bound_at INTEGER)"""
NODE, FABRIC, SERVICE, ACCOUNT = "18b43000004052c7", "0d4f87e913021285", "18b4300100000001", "my-home"
TOKEN = b"a" * 64


@pytest.fixture
def patched(tmp_path):
    if not SOURCE.is_file():
        pytest.skip("upstream not fetched")
    target = tmp_path / "openweave-src/src/test-apps/GuardEnrollment.cpp"
    target.parent.mkdir(parents=True)
    shutil.copy(SOURCE, target)
    subprocess.run(["git", "apply", "--unsafe-paths", "--directory=.", str(PATCH)],
                   cwd=tmp_path, check=True, capture_output=True)
    return target.read_text()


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


def test_patch_removes_unixepoch(patched):
    assert "unixepoch" in SOURCE.read_text()  # the upstream bug this patch exists for
    assert "unixepoch" not in patched


def test_bind_sql_binds_an_unexpired_token(patched):
    now = int(time.time())
    changed, bound_at = run_bind(bind_sql(patched), expires_at=now + 600)
    assert changed == 1 and abs(bound_at - now) <= 2


def test_bind_sql_refuses_an_expired_token(patched):
    changed, bound_at = run_bind(bind_sql(patched), expires_at=int(time.time()) - 1)
    assert changed == 0 and bound_at is None


def test_bind_sql_retry_keeps_the_first_timestamp(patched):
    changed, bound_at = run_bind(bind_sql(patched), expires_at=0, bound_at=1700000000)
    assert changed == 1 and bound_at == 1700000000


PATCH_0003 = ROOT / "app/secure_alarm_companion/patches/0003-direct-access-token-connect.patch"
UPSTREAM_ENROLLMENT = UPSTREAM_SERVER / "enrollment"


def test_upstream_calls_the_direct_access_token_connect_that_0003_adds():
    """guard_alarm.py (fabric secret) calls a method upstream's openweave patch
    never defines; patch 0003 adds it, applied after upstream's patch."""
    if not (UPSTREAM_ENROLLMENT / "guard_alarm.py").is_file():
        pytest.skip("upstream not fetched")
    upstream_patch = (UPSTREAM_SERVER / "patches/openweave-core.patch").read_text()
    assert "ConnectDirectWithAccessToken" in (UPSTREAM_ENROLLMENT / "guard_alarm.py").read_text()
    assert "def ConnectDirectWithAccessToken" not in upstream_patch
    ours = PATCH_0003.read_text()
    assert "+    def ConnectDirectWithAccessToken(self, deviceId, deviceAddr, accessToken):" in ours
    assert "+WEAVE_ERROR nl_Weave_DeviceManager_ConnectDirect_AccessToken(" in ours
    # Never falls back to an unauthenticated session.
    assert "!mUseAccessToken || accessToken == NULL || accessTokenLen == 0" in ours
    dockerfile = (ROOT / "app/secure_alarm_companion/Dockerfile").read_text()
    assert (dockerfile.index("openweave-core.patch")
            < dockerfile.index("0003-direct-access-token-connect.patch")
            < dockerfile.index("./bootstrap"))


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
            < dockerfile.index("0002-sqlite-3.37-unixepoch.patch")
            < dockerfile.index("0004-safe-settings-push.patch")
            < dockerfile.index("/build/openweave-src/configure"))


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
