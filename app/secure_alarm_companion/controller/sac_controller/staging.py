"""Generate the service PKI and stage it per role (port of upstream stage_files()).

Upstream's stage_files() also copies the binary into each role directory for its
per-container mounts; one container does not need that, so it is not ported.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

from .paths import Layout
from .provisioning import fsync_dir

ENDPOINTS = {
    "directory": "18b4300200000001",
    "tunnel": "18b4300200000011",
    "router": "18b4300200000012",
    "pairing": "18b4300200000010",
    "wdm": "18b4300200000003",
    "timesync": "18b4300200000005",
}
ROLE_CERT_SOURCE = {"directory": "directory", "pairing": "pairing", "gateway": "tunnel"}
GATEWAY_CERT_ROLES = ("tunnel", "router", "pairing", "wdm", "timesync")

Runner = Callable[[Sequence[str], Optional[Mapping[str, str]]], None]


class StagingError(RuntimeError):
    pass


def subprocess_runner(argv: Sequence[str], env: Optional[Mapping[str, str]], *,
                      timeout: float = 120) -> None:
    full_env = {**os.environ, **env} if env else None
    try:
        proc = subprocess.run(list(argv), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, env=full_env, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise StagingError(f"{Path(argv[0]).name} timed out after {timeout:g}s") from None
    if proc.returncode != 0:
        raise StagingError(f"{Path(argv[1] if len(argv) > 1 else argv[0]).name} failed "
                           f"({proc.returncode}): {proc.stdout.strip()[-2000:]}")


def generate_pki(layout: Layout, advertise_host: str, *, pki_script: Path, weave_tool: str,
                 run: Runner) -> None:
    run([sys.executable, str(pki_script),
         "--identity-dir", str(layout.identity_dir),
         "--owner-config", str(layout.owner_root / "service-config.weave"),
         "--weave-tool", weave_tool,
         "--directory-host", advertise_host, "--directory-port", "11095"], None)


def _copy(src: Path, dst: Path, mode: int) -> None:
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.unlink(missing_ok=True)  # a stale file would keep its old mode
    shutil.copyfile(src, tmp)
    os.chmod(tmp, mode)
    fd = os.open(tmp, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, dst)
    fsync_dir(dst.parent)


def _plan(layout: Layout) -> list[tuple[Path, Path, int]]:
    ident = layout.identity_dir
    items = [(ident / "service-config.weave", layout.owner_root / "service-config.weave", 0o644)]
    for role, src in ROLE_CERT_SOURCE.items():
        rd = layout.role_dir(role)
        items.append((ident / f"{src}.weave", rd / "cert.weave", 0o644))
        items.append((ident / f"{src}.key.weave", rd / "key.weave", 0o600))
    for name in GATEWAY_CERT_ROLES:
        ep = ENDPOINTS[name]
        items.append((ident / f"{name}.weave", layout.certs_dir / f"{ep}.weave", 0o644))
        items.append((ident / f"{name}.key.weave", layout.certs_dir / f"{ep}.key.weave", 0o600))
    return items


def staged_files(layout: Layout) -> list[Path]:
    return [dst for _, dst, _ in _plan(layout)] + [layout.accounts_db]


def is_staged(layout: Layout) -> bool:
    return all(p.exists() for p in staged_files(layout))


def stage(layout: Layout, *, enrollment_dir: Path, run: Runner) -> None:
    if not (layout.identity_dir / "service-config.weave").exists():
        raise StagingError("The service identity has not been generated.")
    dirs = [layout.owner_root, layout.accounts_dir, layout.state_dir, layout.certs_dir,
            *(layout.role_dir(r) for r in ROLE_CERT_SOURCE)]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    for src, dst, mode in _plan(layout):
        _copy(src, dst, mode)
    if not layout.accounts_db.exists():
        run([sys.executable, str(enrollment_dir / "enrollment.py"),
             "--database", str(layout.accounts_db), "init"],
            {"PYTHONPATH": str(enrollment_dir)})
    os.chmod(layout.accounts_db, 0o600)
