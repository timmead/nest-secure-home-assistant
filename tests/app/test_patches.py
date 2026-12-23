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
