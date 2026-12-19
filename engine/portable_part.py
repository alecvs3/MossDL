"""Portable `.mossdlpart` unfinished download bundle export & import.

Packages a stopped download's `.part` file, ranges journal, and sanitized
metadata (explicitly stripping cookies/auth headers/secrets) with a SHA-256
integrity manifest so users can resume an unfinished download on another PC.
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

BUNDLE_FORMAT = "mossdl-part"
BUNDLE_VERSION = 1
_STRIPPED_META_KEYS = {"cookies", "cookie", "authorization", "headers", "password", "token", "secrets"}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def export_unfinished_bundle(
    part_path: Path,
    journal_path: Path,
    metadata: dict[str, Any],
    bundle_path: Path,
) -> Path:
    """Write a portable `.mossdlpart` archive with SHA-256 integrity checks."""
    if not part_path.is_file():
        raise FileNotFoundError(f"partial file not found: {part_path}")
    if not journal_path.is_file():
        raise FileNotFoundError(f"range journal not found: {journal_path}")
    safe_meta = {k: v for k, v in (metadata or {}).items() if k.lower() not in _STRIPPED_META_KEYS}
    manifest = {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "part_sha256": _sha256_file(part_path),
        "journal_sha256": _sha256_file(journal_path),
        "metadata": safe_meta,
    }
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        zf.write(journal_path, "ranges.json")
        zf.write(part_path, "payload.part")
    return bundle_path


def import_unfinished_bundle(bundle_path: Path, dest_dir: Path, filename: str) -> dict[str, Any]:
    """Validate and extract a `.mossdlpart` bundle into ``dest_dir``."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    leaf = Path(filename).name
    if not leaf or leaf in {".", ".."}:
        raise ValueError("invalid destination filename")
    part_out = dest_dir / f"{leaf}.part"
    journal_out = dest_dir / f"{leaf}.part.ranges.json"

    with zipfile.ZipFile(bundle_path, "r") as zf:
        names = set(zf.namelist())
        if not {"manifest.json", "ranges.json", "payload.part"}.issubset(names):
            raise ValueError("invalid .mossdlpart bundle: missing required entries")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        if manifest.get("format") != BUNDLE_FORMAT:
            raise ValueError("not a valid .mossdlpart bundle")
        with zf.open("payload.part") as src, part_out.open("wb") as dst:
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                dst.write(chunk)
        journal_out.write_bytes(zf.read("ranges.json"))

    if _sha256_file(part_out) != manifest.get("part_sha256"):
        part_out.unlink(missing_ok=True)
        journal_out.unlink(missing_ok=True)
        raise ValueError(".mossdlpart payload checksum mismatch")
    if _sha256_file(journal_out) != manifest.get("journal_sha256"):
        part_out.unlink(missing_ok=True)
        journal_out.unlink(missing_ok=True)
        raise ValueError(".mossdlpart journal checksum mismatch")
    return {
        "part_path": str(part_out),
        "journal_path": str(journal_out),
        "metadata": manifest.get("metadata") or {},
    }
