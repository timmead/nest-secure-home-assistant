"""The Guard's own log files (syslog, clientdebug) as one zip for the app page.

The Guard uploads them over BDX and the gateway stores each as
state/bdx/<seq>-<name>.bin. Nothing here reads or changes their contents; the
zip holds the newest MAX_FILES regular files, by modification time, plus the
gateway's tunnel log files (state/sac-tunnel.log and .1) when present.
"""
from __future__ import annotations

import io
import stat
import zipfile

from .paths import Layout

MAX_FILES = 20


def newest(layout: Layout, limit: int = MAX_FILES) -> list:
    try:
        entries = list(layout.bdx_dir.iterdir())
    except OSError:
        return []
    files = []
    for p in entries:
        try:
            st = p.lstat()  # never follow a symlink out of the directory
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and p.suffix == ".bin":
            files.append((st.st_mtime, p.name, p))
    files.sort(reverse=True)
    return [p for _, _, p in files[:limit]]


def tunnel_logs(layout: Layout) -> list:
    """The gateway's connection log and its one rotation, when regular files."""
    found = []
    for p in (layout.tunnel_log, layout.tunnel_log.with_name(layout.tunnel_log.name + ".1")):
        try:
            if stat.S_ISREG(p.lstat().st_mode):  # never follow a symlink
                found.append(p)
        except OSError:
            continue
    return found


def build_zip(layout: Layout, limit: int = MAX_FILES) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in [*newest(layout, limit), *tunnel_logs(layout)]:
            try:
                data = p.read_bytes()
            except OSError:
                continue
            zf.writestr(p.name, data)
    return buf.getvalue()
