"""Which files on disk a task created, so nothing else is ever replaced or deleted.

Records live in the ``task_files`` table. ``created`` is false for a file that was
already there and was accepted as the finished download: it still belongs to the user.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Callable

from .archive_joiner import MultiPartDetector
from .errors import NeedsUser

STAGING_DIR = ".mossdl-staging"
# Only names MossDL writes itself. Browsers own .crdownload, and .tmp/.meta/.partial are anyone's.
PARTIAL_SUFFIXES = (".part", ".part.ranges.json", ".part.ranges.json.tmp", ".ranges.json", ".ranges.json.tmp")


def path_key(path: object) -> str:
    """Comparable form of a path. The final component is never followed if it is a link."""
    text = os.path.abspath(str(path))
    return os.path.normcase(os.path.join(os.path.realpath(os.path.dirname(text)), os.path.basename(text)))


def inside(root: object, relative: str) -> Path | None:
    """Join ``relative`` under ``root``, or None when it names the root or leaves it."""
    base = os.path.abspath(str(root))
    joined = os.path.abspath(os.path.join(base, relative))
    prefix = os.path.normcase(base.rstrip("\\/") + os.sep)
    return Path(joined) if os.path.normcase(joined).startswith(prefix) else None


def item_target(root: Path, item: Any) -> Path | None:
    """Final path of a resolved item; ``relative_path`` may be a folder or the whole path."""
    hls = (item.metadata or {}).get("media_hls")
    name = str((hls.get("output_name") if isinstance(hls, dict) else "") or item.display_name or "")
    relative = item.relative_path or name
    if item.relative_path and name and Path(item.relative_path).name != name:
        relative = str(Path(item.relative_path) / name)
    return root / relative if relative else None


def _set_item_name(item: Any, name: str) -> None:
    old = item.display_name
    if item.relative_path and (not old or Path(item.relative_path).name == old):
        item.relative_path = str(Path(item.relative_path).with_name(name))
    item.display_name = name
    hls = (item.metadata or {}).get("media_hls")
    if isinstance(hls, dict) and hls.get("output_name"):
        item.metadata = {**item.metadata, "media_hls": {**hls, "output_name": name}}


def free_path(path: Path, usable: Callable[[Path], bool] = lambda _path: True) -> Path:
    """``path`` or the first ``name (n)`` beside it that does not exist and is usable."""
    candidate, counter = path, 1
    while os.path.lexists(candidate) or not usable(candidate):
        candidate = path.with_name(f"{path.stem} ({counter}){path.suffix}")
        counter += 1
    return candidate


def file_digest(path: Path) -> str:
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def claim_targets(task: Any, root: Path, owned: set[str], claim: Callable[[Path], str | None]) -> list[Path]:
    """Give every item a path this task may write. Returns existing files accepted as finished."""
    adopted: list[Path] = []
    for item in task.resolved:
        target = item_target(root, item)
        if target is None:
            continue
        owner = claim(target)
        foreign = os.path.lexists(target) and path_key(target) not in owned
        if owner is None:
            if not foreign or task.duplicate_strategy == "overwrite" or STAGING_DIR in target.parts:
                continue
            if (task.duplicate_strategy == "skip" and item.size and target.is_file()
                    and target.stat().st_size == item.size):
                adopted.append(target)
                continue
        elif task.duplicate_strategy != "rename":
            raise NeedsUser(
                f"another active download is already writing to {target.name}",
                action="destination_conflict",
                challenge={"kind": "destination_conflict", "destination": str(target), "conflicting_task_id": owner},
            )
        if MultiPartDetector.detect(target.name):
            # A renamed volume would no longer be found by its archive.
            if owner is not None:
                raise NeedsUser(
                    f"another active download is already writing to {target.name}",
                    action="destination_conflict",
                    challenge={"kind": "destination_conflict", "destination": str(target), "conflicting_task_id": owner},
                )
            raise NeedsUser(
                f"{target.name} already exists and is not part of this download; move or rename it, then resume",
                action="destination_conflict",
                challenge={"kind": "destination_conflict", "destination": str(target)},
            )
        renamed = free_path(target, lambda path: claim(path) is None)
        if task.display_name == item.display_name:
            task.display_name = renamed.name
        _set_item_name(item, renamed.name)
    return adopted


def files_to_delete(task: Any, records: dict[str, bool], *, include_final: bool) -> set[Path]:
    """Files that deleting ``task`` may remove: its partials, plus finished files it created."""
    root = Path(task.destination).expanduser()
    names: set[str] = set()
    for item in task.resolved or []:
        if item.relative_path:
            names.add(item.relative_path)
        if item.relative_path and item.display_name:
            names.add(str(Path(item.relative_path) / item.display_name))
        if item.display_name:
            names.add(item.display_name)
    if task.display_name:
        names.add(task.display_name)
    bases = [root] + ([Path(task.folder_path).expanduser()] if task.folder_path else [])
    finals = {path for base in bases for name in names if (path := inside(base, name)) is not None}
    # Older tasks may store the file itself, not its folder, as the destination.
    if not root.is_dir() and (root.is_file() or root.name == task.display_name):
        finals.add(root)
    targets = {path.with_name(path.name + suffix) for path in finals for suffix in PARTIAL_SUFFIXES}
    if include_final:
        if records:
            targets.update(Path(path) for path, created in records.items() if created)
        elif task.state == "completed":
            # Finished before ownership was recorded, or by the native direct path, which never replaces files.
            targets.update(finals)
    return targets
