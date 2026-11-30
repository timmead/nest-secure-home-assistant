"""Create the data directories and the API token. Run by init-sac as user sac."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

from .paths import Layout
from .provisioning import fsync_dir


def read_token(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip()


def ensure_token(path: Path) -> str:
    """Same format and rules as upstream ensure_api_token(): keep >= 32 chars, else 64 hex."""
    if path.exists():
        existing = read_token(path)
        if len(existing) >= 32:
            os.chmod(path, 0o600)
            return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(32)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)  # a stale file would keep its old mode
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    fsync_dir(path.parent)
    return token


def init_data(layout: Layout) -> None:
    for d in (layout.root, layout.sac_dir, layout.owner_root, layout.accounts_dir, layout.state_dir):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    ensure_token(layout.token_file)


def main() -> int:
    init_data(Layout.from_env())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
