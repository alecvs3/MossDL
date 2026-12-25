"""Non-invasive external Disk & Process Nemesis for MossDL Gauntlet.

Borrows from:
- Jepsen nemesis/file.clj: snapshot-file-chunks / restore-file-chunks rollback & deterministic 1-bit flip
- TigerBeetle vopr.zig / storage.zig: crash-during-active-write bias & deterministic corruption
- SQLite walcrash3.test: mid-operation state snapshots
"""

from __future__ import annotations

import hashlib
import shutil
import time
from pathlib import Path
from typing import Any

from tests.gauntlet.adv_server import WireLogger


def wait_for_active_part(dest_dir: Path, *, min_bytes: int = 16384, timeout: float = 10.0) -> Path | None:
    """Wait until a `.part` file exists and reaches `min_bytes` (active-write crash bias)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for p in dest_dir.rglob("*.part"):
            try:
                if p.is_file() and p.stat().st_size >= min_bytes:
                    return p
            except OSError:
                pass
        time.sleep(0.03)
    return None


def corrupt_part_deterministic_bit(part_path: Path, wire: WireLogger | None = None) -> int:
    """Flip 1 deterministic bit seeded from the file's prefix (TigerBeetle storage.zig pattern)."""
    data = bytearray(part_path.read_bytes())
    if len(data) < 16:
        return -1
    digest = hashlib.sha256(bytes(data[:16])).digest()
    offset = int.from_bytes(digest[:4], "little") % len(data)
    bit = 1 << (digest[4] % 8)
    data[offset] ^= bit
    part_path.write_bytes(bytes(data))
    if wire:
        wire.emit(
            f"Nemesis flipped 1 bit in {part_path.name} at offset {offset}",
            level="WARN",
            tier="nemesis",
            subsystem="gauntlet:nemesis",
            context={"injected_fault": True, "path": part_path.name, "offset": offset},
        )
    return offset


def snapshot_part_chunk(part_path: Path, offset: int = 0, length: int = 4096) -> bytes:
    """Snapshot a byte range from a `.part` file for later rollback (Jepsen file.clj)."""
    with part_path.open("rb") as fh:
        fh.seek(offset)
        return fh.read(length)


def restore_part_chunk(part_path: Path, chunk: bytes, offset: int = 0, wire: WireLogger | None = None) -> None:
    """Rollback a `.part` byte range to older valid bytes (torn/lost write simulation)."""
    with part_path.open("r+b") as fh:
        fh.seek(offset)
        fh.write(chunk)
        fh.flush()
    if wire:
        wire.emit(
            f"Nemesis rolled back {len(chunk)}B in {part_path.name} at offset {offset}",
            level="WARN",
            tier="nemesis",
            subsystem="gauntlet:nemesis",
            context={"injected_fault": True, "path": part_path.name, "offset": offset, "length": len(chunk)},
        )


def snapshot_sqlite_and_parts(data_dir: Path, dest_dir: Path, snapshot_dir: Path) -> None:
    """Clone DB (+ -wal/-shm) and `.part`/sidecar files (SQLite walcrash3.test pattern)."""
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    db_out = snapshot_dir / "engine"
    dl_out = snapshot_dir / "downloads"
    db_out.mkdir(exist_ok=True)
    dl_out.mkdir(exist_ok=True)
    for item in data_dir.glob("*.sqlite3*"):
        if item.is_file():
            shutil.copy2(item, db_out / item.name)
    for item in dest_dir.rglob("*"):
        if item.is_file():
            rel = item.relative_to(dest_dir)
            target = dl_out / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
