import os
import stat
import sys

import pytest

from sac_controller import staging
from sac_controller.staging import ENDPOINTS, StagingError, generate_pki, is_staged, stage, staged_files


def fake_identity(layout):
    """What create_owner_pki_v2.py leaves in the identity directory."""
    ident = layout.identity_dir
    ident.mkdir(parents=True, exist_ok=True)
    (ident / "service-config.weave").write_bytes(b"\xd5sc")
    for name in ENDPOINTS:
        (ident / f"{name}.weave").write_bytes(b"\xd5cert-" + name.encode())
        (ident / f"{name}.key.weave").write_bytes(b"\xd5key-" + name.encode())


class Recorder:
    def __init__(self, layout=None):
        self.calls = []
        self.layout = layout

    def __call__(self, argv, env=None):
        self.calls.append((list(argv), dict(env or {})))
        if self.layout is not None and "init" in argv:
            self.layout.accounts_db.parent.mkdir(parents=True, exist_ok=True)
            self.layout.accounts_db.write_bytes(b"SQLite format 3\x00")


def test_endpoints_match_upstream():
    from tests.app.conftest import load_upstream
    pki = load_upstream("owner-service/create_owner_pki_v2.py", "upstream_pki")
    deploy = load_upstream("owner-service/deploy_owner_service_v2.py", "upstream_deploy")
    assert ENDPOINTS == pki.ENDPOINTS == deploy.ENDPOINTS


def test_generate_pki_invokes_upstream_script(layout, tmp_path):
    run = Recorder()
    generate_pki(layout, "192.168.1.20", pki_script=tmp_path / "pki.py", weave_tool="/w", run=run)
    (argv, _), = run.calls
    assert argv == [sys.executable, str(tmp_path / "pki.py"),
                    "--identity-dir", str(layout.identity_dir),
                    "--owner-config", str(layout.owner_root / "service-config.weave"),
                    "--weave-tool", "/w",
                    "--directory-host", "192.168.1.20", "--directory-port", "11095"]


def test_subprocess_runner_times_out():
    from sac_controller.staging import subprocess_runner

    with pytest.raises(StagingError, match="timed out after 0.5s"):
        subprocess_runner([sys.executable, "-c", "import time; time.sleep(30)"], None, timeout=0.5)


def test_stage_requires_identity(layout, tmp_path):
    with pytest.raises(StagingError):
        stage(layout, enrollment_dir=tmp_path, run=Recorder(layout))


def test_stage_mirrors_upstream_stage_files(layout, tmp_path):
    fake_identity(layout)
    run = Recorder(layout)
    assert not is_staged(layout)
    stage(layout, enrollment_dir=tmp_path / "enr", run=run)
    assert is_staged(layout)

    (argv, env), = run.calls
    assert argv == [sys.executable, str(tmp_path / "enr/enrollment.py"),
                    "--database", str(layout.accounts_db), "init"]
    assert env == {"PYTHONPATH": str(tmp_path / "enr")}

    gw = layout.role_dir("gateway")
    assert (gw / "cert.weave").read_bytes() == b"\xd5cert-tunnel"
    assert (layout.role_dir("directory") / "key.weave").read_bytes() == b"\xd5key-directory"
    assert (layout.certs_dir / "18b4300200000003.weave").read_bytes() == b"\xd5cert-wdm"
    assert (layout.owner_root / "service-config.weave").read_bytes() == b"\xd5sc"
    for p in staged_files(layout):
        mode = stat.S_IMODE(os.stat(p).st_mode)
        assert mode == (0o600 if p.name.endswith("key.weave") or p.suffix == ".sqlite" else 0o644), p


def test_stage_is_idempotent_and_keeps_db(layout, tmp_path):
    fake_identity(layout)
    run = Recorder(layout)
    stage(layout, enrollment_dir=tmp_path, run=run)
    stage(layout, enrollment_dir=tmp_path, run=run)
    assert len(run.calls) == 1


def test_subprocess_runner_raises_with_output(tmp_path):
    with pytest.raises(StagingError, match="boom"):
        staging.subprocess_runner([sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"], None)
    staging.subprocess_runner([sys.executable, "-c", "pass"], {"X": "1"})


def test_copy_replaces_stale_tmp_and_applies_mode(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.write_bytes(b"key")
    stale = tmp_path / "dst.tmp"
    stale.write_bytes(b"old")
    os.chmod(stale, 0o666)
    staging._copy(src, dst, 0o600)
    assert dst.read_bytes() == b"key" and stat.S_IMODE(os.stat(dst).st_mode) == 0o600
    assert not stale.exists()
