from __future__ import annotations

import os
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

from .telemetry import telemetry_bus

# A sleeping disk or an unreachable share gets this long to answer the write test.
WRITE_TEST_SECONDS = 2.0


def validate_directory(value: str | os.PathLike[str], base: str | Path,
                       create: bool = False) -> dict[str, Any]:
    """Validate a user-selected destination without rebasing absolute paths.

    Relative values are application-local conveniences. Drive, UNC, POSIX,
    removable, and mounted paths remain absolute and are never moved below the
    application directory.
    """
    raw = os.fspath(value).strip()
    if not raw:
        return {"valid": False, "error": "directory is empty"}
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = Path(base).expanduser() / candidate
    candidate = candidate.resolve(strict=False)
    try:
        if candidate.exists() and not candidate.is_dir():
            return {"valid": False, "path": str(candidate), "error": "path is not a directory"}
        if not candidate.exists():
            if not create:
                parent = candidate.parent
                if not parent.exists():
                    return {"valid": False, "path": str(candidate), "error": "directory and parent do not exist"}
            else:
                candidate.mkdir(parents=True, exist_ok=True)
        if not os.access(candidate, os.W_OK):
            return {"valid": False, "path": str(candidate), "error": "directory is not writable"}
        free = shutil.disk_usage(candidate).free
        return {"valid": True, "path": str(candidate), "free_bytes": free}
    except (OSError, ValueError) as exc:
        return {"valid": False, "path": str(candidate), "error": str(exc)}


def _try_saving(directory: str) -> None:
    """Create and remove one small file; raises OSError when that is refused."""
    path = os.path.join(directory, f".mossdl-{uuid.uuid4().hex}.tmp")
    # O_TEMPORARY has Windows remove the file on close, even if the engine dies here.
    handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_TEMPORARY", 0), 0o600)
    try:
        try:
            os.write(handle, b"MossDL")
        finally:
            os.close(handle)
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass  # already gone: O_TEMPORARY removed it


def validate_save_directory(value: str | os.PathLike[str], base: str | Path,
                            create: bool = False) -> dict[str, Any]:
    """validate_directory for a folder being picked, plus a real write.

    os.access misses Windows permissions, so C:\\Program Files passes it. A folder
    that does not answer in time counts as usable, so a slow share cannot hang the
    window. Not for saved folders: those are read often and must not be written to.
    """
    result = validate_directory(value, base, create=create)
    if not result["valid"]:
        return result
    refusals: list[OSError] = []

    def attempt() -> None:
        try:
            _try_saving(result["path"])
        except OSError as exc:
            refusals.append(exc)

    worker = threading.Thread(target=attempt, name="folder-write-test", daemon=True)
    worker.start()
    worker.join(WRITE_TEST_SECONDS)
    if refusals:
        return {"valid": False, "path": result["path"], "error": f"directory is not writable: {refusals[0]}"}
    if worker.is_alive():
        telemetry_bus.record(level="WARN", subsystem="paths:write_test",
                             message="Folder accepted without a write test: it did not answer in time",
                             context={"timeout_seconds": WRITE_TEST_SECONDS})
    return result


def effective_directory(value: str | None, base: str | Path, create: bool = True) -> str:
    result = validate_directory(value or "downloads", base, create=create)
    if not result.get("valid"):
        raise ValueError(result.get("error", "invalid directory"))
    return str(result["path"])
