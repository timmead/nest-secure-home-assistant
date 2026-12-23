"""Upstream's /etc/nest-secure-resurrection.env, kept in the /data volume.

guard_enroll.py and detect_enroll.py read the Guard's identity from this file
(_load_default_env) when they are imported. The image symlinks the /etc path to
Layout.nsr_env_file, so every upstream subprocess (our enrolment child, and the
Detect pairing that /api/v1/detects/pair starts) sees the provisioned IDs
without a restart. Nothing in it is secret.
"""
from __future__ import annotations

import os
import tempfile
import threading
from typing import Optional

from .paths import Layout
from .provisioning import Provisioning, fsync_dir

ACCOUNT_ID = "my-home"  # upstream's default NSR_ACCOUNT_ID
_write_lock = threading.Lock()  # the refresh loop and Enrolment.start both write


def render(record: Provisioning, guard_ip: Optional[str] = None) -> str:
    lines = [
        f"NSR_GUARD_NODE_ID={record.guard_node_id}",
        f"NSR_FABRIC_ID={record.fabric_id}",
        f"NSR_DIRECTORY_IP={record.advertise_host}",
        f"NSR_ACCOUNT_ID={ACCOUNT_ID}",
    ]
    if guard_ip:
        lines.append(f"NSR_GUARD_IP={guard_ip}")
    return "\n".join(lines) + "\n"


def write(layout: Layout, record: Provisioning, guard_ip: Optional[str] = None) -> bool:
    """Atomically write the file if its content differs. Returns True if it changed."""
    text = render(record, guard_ip)
    path = layout.nsr_env_file
    with _write_lock:
        try:
            if path.read_text(encoding="utf-8") == text:
                return False
        except FileNotFoundError:
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".nsr.env.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o644)  # mkstemp creates 0600
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise
        fsync_dir(path.parent)
        return True
