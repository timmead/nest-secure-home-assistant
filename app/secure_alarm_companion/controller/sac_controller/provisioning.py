"""The provisioning record: which Guard and fabric this app serves."""
from __future__ import annotations

import ipaddress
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


class CorruptRecord(ValueError):
    """provisioning.json exists but is empty, torn or invalid."""


def fsync_dir(path: Path) -> None:
    """Make a rename or create in this directory durable."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Provisioning:
    guard_node_id: str
    fabric_id: str
    advertise_host: str


def write_private_json(path: Path, data: dict, *, ensure_ascii: bool = True) -> None:
    """Atomically write JSON readable only by the owner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)  # a stale file would keep its old mode
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=ensure_ascii)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    fsync_dir(path.parent)


def load(layout: Layout) -> Provisioning | None:
    try:
        raw = json.loads(layout.provisioning_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError as err:  # invalid JSON or invalid UTF-8
        raise CorruptRecord(f"not valid JSON: {err}") from None
    try:
        return Provisioning(
            guard_node_id=normalise_id(raw["guard_node_id"]),
            fabric_id=normalise_id(raw["fabric_id"]),
            advertise_host=str(raw["advertise_host"]),
        )
    except (KeyError, TypeError, AttributeError) as err:
        raise CorruptRecord(f"missing or malformed field {err}") from None
    except ValueError as err:
        raise CorruptRecord(str(err)) from None


def save(layout: Layout, record: Provisioning) -> None:
    write_private_json(layout.provisioning_file, asdict(record))


def mark_enrolled(layout: Layout) -> None:
    write_private_json(layout.enrolled_file,
                       {"enrolled_at": datetime.now(timezone.utc).isoformat()})


_SOURCES = ("enrol", "tunnel")


def save_guard_ip(layout: Layout, ip: str, source: str = "enrol") -> None:
    if source not in _SOURCES:
        raise ValueError(f"guard address source must be one of {_SOURCES}, got {source!r}")
    write_private_json(layout.guard_file, {"guard_ip": ip, "source": source})


def load_guard_ip(layout: Layout) -> str | None:
    """The Guard's LAN address from the last enrolment attempt, or None."""
    try:
        raw = json.loads(layout.guard_file.read_text(encoding="utf-8"))
        return str(ipaddress.IPv4Address(raw["guard_ip"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def load_guard_source(layout: Layout) -> str | None:
    """Where the stored Guard address came from: "enrol" or "tunnel"; None if none stored."""
    if load_guard_ip(layout) is None:
        return None
    try:
        raw = json.loads(layout.guard_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    source = raw.get("source") if isinstance(raw, dict) else None
    return source if source in _SOURCES else "enrol"
