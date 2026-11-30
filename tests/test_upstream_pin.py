import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_lock() -> dict[str, str]:
    out = {}
    for line in (ROOT / "upstream.lock").read_text().splitlines():
        if line and not line.startswith("#"):
            key, value = line.split("=", 1)
            out[key] = value
    return out


def test_lock_has_full_commit_hashes():
    lock = read_lock()
    assert lock["UPSTREAM_REPO"].startswith("https://github.com/")
    assert re.fullmatch(r"[0-9a-f]{40}", lock["UPSTREAM_COMMIT"])
    assert re.fullmatch(r"[0-9a-f]{40}", lock["OPENWEAVE_COMMIT"])
    for key in ("NLASSERT_COMMIT", "NLFAULTINJECTION_COMMIT", "NLIO_COMMIT", "NLUNIT_TEST_COMMIT"):
        assert re.fullmatch(r"[0-9a-f]{40}", lock[key]), key


def test_fetched_upstream_matches_lock():
    head = subprocess.run(
        ["git", "-C", str(ROOT / ".upstream"), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    assert head == read_lock()["UPSTREAM_COMMIT"]
    assert (ROOT / ".upstream/server/owner-service/wyse_guard_api.py").is_file()
