"""Moves files to the Windows Recycle Bin, as the Rust side does (`control_plane/win_fs.rs`)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Iterable

AVAILABLE = os.name == "nt"

_FO_DELETE = 3
_SILENT, _NO_QUESTION, _ALLOW_UNDO, _NO_ERROR_WINDOW = 0x4, 0x10, 0x40, 0x400


def _shell_delete(paths: list[str]) -> int:
    """0 when the shell took the files. A drive without a Recycle Bin deletes them, as Explorer does."""
    import ctypes
    from ctypes import wintypes

    class FileOperation(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", ctypes.c_void_p),
            ("pTo", ctypes.c_void_p),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_void_p),
        ]

    # The list ends with an empty name; the buffer adds the last NUL itself.
    names = ctypes.create_unicode_buffer("\0".join(paths) + "\0")
    operation = FileOperation(
        wFunc=_FO_DELETE,
        pFrom=ctypes.addressof(names),
        fFlags=_SILENT | _NO_QUESTION | _ALLOW_UNDO | _NO_ERROR_WINDOW,
    )
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    return code or (-1 if operation.fAnyOperationsAborted else 0)


def recycle(paths: Iterable[Path], attempts: int = 5) -> list[Path]:
    """Moves the files that exist and returns those still there. They are never deleted instead."""
    left = [path for path in paths if path.is_file() or path.is_symlink()]
    for attempt in range(attempts):
        if not left:
            break
        if attempt:
            time.sleep(0.08 * attempt)  # another program may let go of the file
        for path in left:
            _shell_delete([os.path.abspath(path)])
        left = [path for path in left if path.is_file() or path.is_symlink()]
    return left
