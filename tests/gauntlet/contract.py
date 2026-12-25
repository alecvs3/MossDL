"""World contract, ground-truth byte/tree oracles, and ExpectedErrors matching."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from tests.chaos.helpers import assert_zero_orphans

_HTML_PREFIX_RE = re.compile(rb"^\s*(?:<!doctype\s+html|<html\b|<head\b|<body\b|<script\b)", re.I)


class TriState(str, Enum):
    """Jepsen-style tri-state validity lattice (FAIL > UNKNOWN > PASS)."""

    PASS = "pass"
    UNKNOWN = "unknown"
    FAIL = "fail"


_STATE_PRIORITY = {TriState.PASS: 0, TriState.UNKNOWN: 1, TriState.FAIL: 2}


def merge_tristate(*states: TriState) -> TriState:
    best = TriState.PASS
    for st in states:
        if _STATE_PRIORITY[st] > _STATE_PRIORITY[best]:
            best = st
    return best


class SkipScenario(Exception):
    """SQLancer IgnoreMeException analog: unsatisfiable precondition (always logged)."""


@dataclass
class ExpectedErrors:
    """SQLancer-style cause-chain substring + regex matcher for expected error classes."""

    substrings: list[str] = field(default_factory=list)
    patterns: list[str] = field(default_factory=list)

    def matches(self, text_or_exc: str | BaseException | None) -> bool:
        if text_or_exc is None:
            return False
        candidates: list[str] = []
        if isinstance(text_or_exc, BaseException):
            cur: BaseException | None = text_or_exc
            seen: set[int] = set()
            while cur is not None and id(cur) not in seen:
                seen.add(id(cur))
                candidates.append(f"{type(cur).__name__}: {cur}")
                cur = cur.__cause__ or cur.__context__
        else:
            candidates.append(str(text_or_exc))
        for msg in candidates:
            low = msg.lower()
            if any(sub.lower() in low for sub in self.substrings):
                return True
            if any(re.search(pat, msg, re.I) for pat in self.patterns):
                return True
        return False


@dataclass
class WorldManifest:
    world_id: str
    title: str
    entry_url: str
    direct_download: dict[str, Any]
    expected_files: dict[str, dict[str, Any]]
    auto_extract: bool = False
    expected_outcome: str = "complete"
    expected_error_patterns: list[str] = field(default_factory=list)
    notes: str = ""
    optional_chaos: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "WorldManifest":
        return cls(
            world_id=str(raw["world_id"]),
            title=str(raw.get("title") or raw["world_id"]),
            entry_url=str(raw["entry_url"]),
            direct_download=dict(raw["direct_download"]),
            expected_files=dict(raw["expected_files"]),
            auto_extract=bool(raw.get("auto_extract", False)),
            expected_outcome=str(raw.get("expected_outcome") or "complete"),
            expected_error_patterns=list(raw.get("expected_error_patterns") or []),
            notes=str(raw.get("notes") or ""),
            optional_chaos=dict(raw.get("optional_chaos") or {}),
        )


def sha256_file(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            total += len(chunk)
            h.update(chunk)
    return total, h.hexdigest()


def verify_expected_tree(
    dest_dir: Path,
    expected_files: dict[str, dict[str, Any]],
    *,
    auto_extract: bool = False,
) -> list[str]:
    """Verify exact byte size + SHA-256 of expected files, zero orphans, and no HTML-as-binary."""
    issues: list[str] = []
    try:
        assert_zero_orphans(dest_dir)
    except AssertionError as exc:
        issues.append(f"orphan_artifact: {exc}")

    disk_files = [p for p in dest_dir.rglob("*") if p.is_file()]
    if not disk_files:
        issues.append("missing_output: destination directory has no files")
        return issues

    # Build lookup by relative POSIX path and by suffix/basename for nested extract roots.
    by_rel: dict[str, Path] = {p.relative_to(dest_dir).as_posix(): p for p in disk_files}
    by_norm: dict[str, list[Path]] = {}
    for rel, path in by_rel.items():
        by_norm.setdefault(rel.lower(), []).append(path)
        by_norm.setdefault(path.name.lower(), []).append(path)

    for exp_rel, spec in expected_files.items():
        exp_size = int(spec["size"])
        exp_sha = str(spec["sha256"]).lower()
        target = by_rel.get(exp_rel)
        if target is None:
            # Allow one top-level extraction wrapper directory when auto_extract=True.
            suffix_matches = [p for rel, p in by_rel.items() if rel.lower().endswith("/" + exp_rel.lower())]
            if suffix_matches:
                target = suffix_matches[0]
            elif not auto_extract and len(by_rel) == 1:
                # Single-file download may have been renamed by Content-Disposition; still check bytes!
                only_path = next(iter(by_rel.values()))
                target = only_path
        if target is None:
            issues.append(f"missing_file: expected {exp_rel!r}, found {sorted(by_rel.keys())[:10]}")
            continue

        head = target.read_bytes()[:256]
        if not exp_rel.lower().endswith((".html", ".htm", ".xml", ".svg")) and _HTML_PREFIX_RE.match(head):
            issues.append(f"html_as_binary: {target.name!r} starts with HTML markup")
            continue

        actual_size, actual_sha = sha256_file(target)
        if actual_size != exp_size:
            issues.append(f"size_mismatch: {exp_rel} expected={exp_size} actual={actual_size} ({target.name})")
        elif actual_sha != exp_sha:
            issues.append(f"sha256_mismatch: {exp_rel} expected={exp_sha[:12]} actual={actual_sha[:12]} ({target.name})")

    return issues
