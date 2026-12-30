"""One download's claim on its drive: checked before it starts, and again when its size becomes known."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from .errors import NeedsUser
from .file_ownership import files_to_delete


def allocated_bytes(path: Path) -> int:
    """What a file takes up on its drive. Partial files can be sparse, so this can be less than their length."""
    try:
        if os.name != "nt":
            return path.stat().st_blocks * 512
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCompressedFileSizeW.restype = wintypes.DWORD
        high = wintypes.DWORD()
        low = kernel.GetCompressedFileSizeW(str(path), ctypes.byref(high))
        if low == 0xFFFFFFFF and ctypes.get_last_error():
            return 0
        return (high.value << 32) + low
    except OSError:
        return 0


class DiskRoom:
    def __init__(self, ledger: Any, task: Any, root: Path, margin: int) -> None:
        """Measures now: once the transfer runs, its own partial file can already take up the whole size."""
        self._ledger, self._task_id, self._root, self._margin = ledger, task.id, root, int(margin)
        self._done = int(task.completed_bytes or 0)
        partials = [path for path in files_to_delete(task, {}, include_final=False) if path.name.endswith(".part") and path.is_file()]
        held = sum(allocated_bytes(path) for path in partials)
        self._free = int(shutil.disk_usage(root).free)
        self._own = max(0, held - self._done)
        self._size: int | None = None

    def check(self, size: int) -> None:
        """Reserves room for ``size`` bytes, or raises ``NeedsUser``. An unknown size (0) reserves nothing."""
        if size == self._size:
            return
        self._size = size
        remaining = max(0, size - self._done)
        free = self._free + self._own
        allowed, reserved = self._ledger.reserve(self._task_id, self._root, free, remaining, self._margin)
        if allowed:
            return
        needed = remaining + reserved + self._margin
        raise NeedsUser(
            f"not enough free space for task: need {needed} bytes ({free} free, {reserved} reserved by active downloads)",
            action="disk_space",
            challenge={
                "kind": "disk_space",
                "destination": str(self._root),
                "free_bytes": free,
                "required_bytes": remaining,
                "reserved_bytes": int(reserved),
                "margin_bytes": self._margin,
                "needed_bytes": needed,
                "shortfall_bytes": max(0, needed - free),
            },
        )
