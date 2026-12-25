"""Selective single-file extraction from remote archives over HTTP Range requests.

Reuses ``engine/remote_zip.py`` (coalesced ranges + CRC-32 verification + route-aware HTTP).
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable, Optional

from .remote_zip import RangeNotSupportedError, extract_remote_zip_filtered


def _normalize_entry(path: str) -> str:
    return path.replace("\\", "/").lstrip("/")


def extract_selected_remote_zip(
    url: str,
    target_dir: str | Path,
    selected_paths: Iterable[str],
    *,
    progress_callback: Optional[Callable[[int, str], None]] = None,
    timeout: float = 45.0,
) -> dict[str, int]:
    """Download and extract only ``selected_paths`` from a remote ZIP archive.

    Raises ``RangeNotSupportedError`` if the origin refuses byte-range requests.
    """
    wanted = {_normalize_entry(p) for p in selected_paths if str(p or "").strip()}
    if not wanted:
        raise ValueError("No archive entries selected for extraction")

    def _should_skip(member: str) -> bool:
        return _normalize_entry(member) not in wanted

    return extract_remote_zip_filtered(
        url,
        Path(target_dir),
        _should_skip,
        progress_callback=progress_callback,
        timeout=timeout,
    )


__all__ = ["RangeNotSupportedError", "extract_selected_remote_zip"]
