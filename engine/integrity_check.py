"""Verification helpers for `.sfv` (CRC-32) and `.sha256`/`.sha1`/`.md5` sidecars.

Returns structured pass/fail/missing results so MossDL can retry only corrupted
parts or trigger lazy `.par2` recovery downloads instead of re-fetching everything.
"""

from __future__ import annotations

import hashlib
import re
import zlib
from pathlib import Path

_HASH_LINE_RE = re.compile(r"^\s*([0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\s+\*?(.+?)\s*$")
_SFV_LINE_RE = re.compile(r"^(.+?)\s+([0-9a-fA-F]{8})\s*$")
_CHUNK_BYTES = 1024 * 1024
_ALGOS = {32: "md5", 40: "sha1", 64: "sha256"}


def _crc32_file(path: Path) -> str:
    crc = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_BYTES), b""):
            crc = zlib.crc32(chunk, crc)
    return f"{crc & 0xFFFFFFFF:08x}"


def _digest_file(path: Path, algorithm: str) -> str:
    hasher = hashlib.new(algorithm)
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_BYTES), b""):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def _safe_child(base_dir: Path, rel_name: str) -> Path | None:
    cleaned = rel_name.replace("\\", "/").lstrip("/")
    if not cleaned or ".." in Path(cleaned).parts:
        return None
    candidate = (base_dir / cleaned).resolve(strict=False)
    root = base_dir.resolve(strict=False)
    if candidate != root and root not in candidate.parents:
        return None
    return candidate


def verify_sidecar(sidecar_path: str | Path, base_dir: str | Path | None = None) -> dict[str, object]:
    """Verify files listed in an `.sfv`, `.sha256`, `.sha256sum`, `.sha1`, or `.md5` sidecar."""
    sidecar = Path(sidecar_path)
    root = Path(base_dir) if base_dir is not None else sidecar.parent
    is_sfv = sidecar.suffix.lower() == ".sfv"
    passed: list[str] = []
    failed: list[dict[str, str]] = []
    missing: list[str] = []

    for raw_line in sidecar.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith((";", "#")):
            continue
        if is_sfv:
            match = _SFV_LINE_RE.match(line)
            if not match:
                continue
            rel_name, expected = match.group(1).strip(), match.group(2).lower()
            algo = "crc32"
        else:
            match = _HASH_LINE_RE.match(line)
            if not match:
                continue
            expected, rel_name = match.group(1).lower(), match.group(2).strip()
            algo = _ALGOS[len(expected)]
        target = _safe_child(root, rel_name)
        if target is None or not target.is_file():
            missing.append(rel_name)
            continue
        actual = _crc32_file(target) if algo == "crc32" else _digest_file(target, algo)
        if actual == expected:
            passed.append(rel_name)
        else:
            failed.append({"file": rel_name, "algorithm": algo, "expected": expected, "actual": actual})

    return {
        "sidecar": str(sidecar),
        "ok": not failed and not missing,
        "passed": passed,
        "failed": failed,
        "missing": missing,
        "needs_repair": bool(failed or missing),
    }
