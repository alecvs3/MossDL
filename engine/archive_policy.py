"""Cross-drive extraction destination and drive-aware direct-unpack policy."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable


def is_network_path(path: str | Path) -> bool:
    """True for UNC network shares on Windows (`\\\\server\\share`) or common mount indicators."""
    raw = str(path or "").strip()
    if not raw:
        return False
    if raw.startswith("\\\\") or raw.startswith("//"):
        return True
    return False


def _drive_key(path: str | Path) -> str:
    """Normalized physical-volume key for quick same-drive comparisons."""
    resolved = Path(path).resolve(strict=False)
    if os.name == "nt":
        drive = os.path.splitdrive(str(resolved))[0]
        if drive:
            return drive.upper()
    probe = resolved
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return f"dev:{os.stat(probe).st_dev}"
    except OSError:
        return str(resolved.anchor or resolved)


def same_drive(source_path: str | Path, target_path: str | Path) -> bool:
    """Return True when both paths appear to reside on the same physical volume."""
    return _drive_key(source_path) == _drive_key(target_path)


def unique_extract_dir(candidate: Path) -> Path:
    """Return `candidate` if it does not exist or is empty; otherwise pick a fresh sibling name.

    Avoids forcing `archive-worker` `promote()` off its 1 ms atomic directory rename
    and into the slow byte-by-byte `files_equal` + `remove_dir_all` merge path (which
    triggers multi-minute Windows Defender scans on re-downloaded game archives).
    """
    try:
        if not candidate.exists():
            return candidate
        if candidate.is_dir() and not any(candidate.iterdir()):
            return candidate
    except OSError:
        return candidate
    parent = candidate.parent
    stem = candidate.name
    for idx in range(2, 100):
        alt = (parent / f"{stem} ({idx})").resolve(strict=False)
        try:
            if not alt.exists() or (alt.is_dir() and not any(alt.iterdir())):
                return alt
        except OSError:
            return alt
    return candidate


def resolve_extract_output_dir(
    source_dir: Path,
    base_name: str,
    *,
    extract_root: str,
    subfolder_enabled: bool,
    already_in_folder: Callable[[Path, str], bool],
    folder_name_fn: Callable[[str], str],
) -> Path:
    """Compute the final extraction directory, honoring a separate `extractPath` root."""
    root = Path(extract_root).expanduser() if str(extract_root or "").strip() else source_dir
    use_root = root.resolve(strict=False)
    if subfolder_enabled and (root != source_dir or not already_in_folder(source_dir, base_name)):
        return (use_root / folder_name_fn(base_name)).resolve(strict=False)
    return use_root


def direct_unpack_decision(
    mode: str,
    source_dir: str | Path,
    output_dir: str | Path,
    *,
    is_hdd: bool = False,
    is_network: bool | None = None,
) -> tuple[bool, str]:
    """Decide whether volume-gated direct unpack should run while downloading.

    Returns ``(enabled, reason)`` so callers always log the disqualifying condition.
    """
    normalized = str(mode or "auto").strip().lower()
    if normalized == "never":
        return False, "disabled_by_setting"
    if normalized == "always":
        return True, "forced_by_setting"
    network = is_network if is_network is not None else (is_network_path(source_dir) or is_network_path(output_dir))
    if network:
        return False, "network_share"
    cross = not same_drive(source_dir, output_dir)
    if cross:
        return True, "cross_drive"
    if is_hdd:
        return False, "same_hdd"
    return True, "same_ssd"
