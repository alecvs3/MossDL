"""Pre-download multi-part archive completeness and parity classification.

Reuses ``MultiPartDetector.detect`` from ``engine/archive_joiner.py`` so filename
parsing stays in one place. Intended to run on link sets before downloading starts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote, urlsplit

from .archive_joiner import MultiPartDetector

_PAR2_VOL_RE = re.compile(r"\.vol\d+\+\d+\.par2$", re.IGNORECASE)
_CHECKSUM_EXTS = (".sfv", ".sha256", ".sha256sum", ".sha1", ".md5")


def _filename_from_item(item: str) -> str:
    text = str(item or "").strip()
    if "://" in text:
        path = unquote(urlsplit(text).path)
        return Path(path).name or text
    return Path(text).name


@dataclass
class PackageCheck:
    key: str
    base_name: str
    format_type: str
    present_parts: list[int] = field(default_factory=list)
    missing_parts: list[int] = field(default_factory=list)
    duplicate_parts: list[int] = field(default_factory=list)
    complete: bool = True

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "base_name": self.base_name,
            "format_type": self.format_type,
            "present_parts": self.present_parts,
            "missing_parts": self.missing_parts,
            "duplicate_parts": self.duplicate_parts,
            "complete": self.complete,
        }


def classify_parity_and_checksums(items: Iterable[str]) -> dict[str, list[str]]:
    """Separate parity recovery volumes (lazy-hold) from index and checksum sidecars."""
    par2_index: list[str] = []
    par2_recovery: list[str] = []
    checksums: list[str] = []
    for raw in items:
        name = _filename_from_item(raw)
        low = name.lower()
        if _PAR2_VOL_RE.search(low):
            par2_recovery.append(raw)
        elif low.endswith(".par2"):
            par2_index.append(raw)
        elif low.endswith(_CHECKSUM_EXTS):
            checksums.append(raw)
    return {
        "par2_index": par2_index,
        "par2_recovery": par2_recovery,
        "checksums": checksums,
    }


def check_multipart_links(items: Iterable[str]) -> dict[str, object]:
    """Inspect a candidate list of filenames or URLs for missing/duplicate archive parts."""
    raw_list = [str(x) for x in items if str(x or "").strip()]
    groups: dict[tuple[str, str], list[int]] = {}
    for raw in raw_list:
        name = _filename_from_item(raw)
        info = MultiPartDetector.detect(name)
        if not info:
            continue
        key = (info.base_name.lower(), info.format_type)
        groups.setdefault(key, []).append(info.part_number)

    packages: list[PackageCheck] = []
    has_missing = False
    for (base_low, fmt), numbers in sorted(groups.items()):
        counts: dict[int, int] = {}
        for num in numbers:
            counts[num] = counts.get(num, 0) + 1
        present = sorted(counts)
        duplicates = sorted(num for num, c in counts.items() if c > 1)
        start = 1 if fmt != "numbered_rar" else 2
        if fmt == "split_binary" and 0 in present:
            start = 0
        expected_end = present[-1] if present else 0
        missing = [n for n in range(start, expected_end + 1) if n not in counts]
        complete = not missing
        if not complete:
            has_missing = True
        packages.append(
            PackageCheck(
                key=f"{fmt}:{base_low}",
                base_name=base_low,
                format_type=fmt,
                present_parts=present,
                missing_parts=missing,
                duplicate_parts=duplicates,
                complete=complete,
            )
        )

    sidecars = classify_parity_and_checksums(raw_list)
    return {
        "packages": [p.as_dict() for p in packages],
        "has_missing_parts": has_missing,
        "par2_index": sidecars["par2_index"],
        "par2_recovery": sidecars["par2_recovery"],
        "checksums": sidecars["checksums"],
    }
