"""The provisioning record: which Guard and fabric this app serves."""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .paths import Layout

_HEX = re.compile(r"[0-9a-fA-F]{1,16}")


def normalise_id(value: str) -> str:
    """Upstream's rule (enrollment.py identifier()): nonzero hex, up to 16 digits."""
    v = value.strip()
    if v[:2].lower() == "0x":
        v = v[2:]
    if not _HEX.fullmatch(v) or int(v, 16) == 0:
        raise ValueError(f"expected a nonzero hexadecimal ID of up to 16 digits, got {value!r}")
    return f"{int(v, 16):016x}"


@dataclass(frozen=True)
class Provisioning:
    guard_node_id: str
    fabric_id: str
    advertise_host: str


def write_private_json(path: Path, data: dict) -> None:
    """Atomically write JSON readable only by the owner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def load(layout: Layout) -> Provisioning | None:
    try:
        raw = json.loads(layout.provisioning_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return Provisioning(
        guard_node_id=normalise_id(raw["guard_node_id"]),
        fabric_id=normalise_id(raw["fabric_id"]),
        advertise_host=str(raw["advertise_host"]),
    )


def save(layout: Layout, record: Provisioning) -> None:
    write_private_json(layout.provisioning_file, asdict(record))


def mark_enrolled(layout: Layout) -> None:
    write_private_json(layout.enrolled_file,
                       {"enrolled_at": datetime.now(timezone.utc).isoformat()})
