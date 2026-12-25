"""Offline identity firewall for the ranker. Never modify the source corpus.

A connected component may only supply training examples if all its assignments
are train. Root grouping uses the factory's conservative suffix heuristic, not
a full public suffix list. Only explicit template and lineage links can be checked.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from scripts.data_factory.store import extract_root_domain, normalize_host
from .loader import DEFAULT_CORPUS_PATH, VALID_SPLITS
from .recorder import DEFAULT_SNAPSHOTS_DIR

DEFAULT_CATALOGS = (DEFAULT_CORPUS_PATH, DEFAULT_CORPUS_PATH.with_name("live_convoluted.json"))


@dataclass
class SplitAudit:
    allowed_records: dict[Path, dict] = field(default_factory=dict, repr=False)
    allowed_digests: dict[Path, str] = field(default_factory=dict, repr=False)
    blocked_train_ids: set[str] = field(default_factory=set, repr=False)
    blocked_roots: set[str] = field(default_factory=set, repr=False)
    snapshot_count: int = 0
    invalid_snapshots: int = 0
    held_out_snapshots: int = 0
    conflicting_components: int = 0
    validation_conflicts: int = 0
    frozen_conflicts: int = 0

    @property
    def allowed_paths(self) -> set[Path]:
        return set(self.allowed_records)

    def summary(self) -> dict[str, int]:
        return {
            "snapshots": self.snapshot_count,
            "invalid_snapshots": self.invalid_snapshots,
            "held_out_snapshots": self.held_out_snapshots,
            "eligible_train_snapshots": len(self.allowed_records),
            "blocked_train_snapshots": self.snapshot_count - self.held_out_snapshots
            - len(self.allowed_records) - self.invalid_snapshots,
            "blocked_catalog_train_ids": len(self.blocked_train_ids),
            "conflicting_components": self.conflicting_components,
            "train_snapshots_overlapping_val": self.validation_conflicts,
            "train_snapshots_overlapping_frozen": self.frozen_conflicts,
        }


@dataclass
class _Entry:
    site_id: str
    domain: str
    split: str
    path: Path | None
    data: dict
    digest: str

    def keys(self):
        yield ("id", self.site_id)
        yield ("root", extract_root_domain(self.domain))
        for key in ("template_cluster", "trajectory_id", "augmentation_parent"):
            value = self.data.get(key)
            if value:
                yield ("id" if key == "augmentation_parent" else key, value.strip())


def _host(raw: str) -> str:
    if not isinstance(raw, str) or "://" in raw:
        raise ValueError("invalid domain")
    host = normalize_host(raw.encode("idna").decode("ascii"))
    if "." not in host or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host):
        raise ValueError("invalid domain")
    return host


def _entry(data: dict, path: Path | None = None, digest: str = "") -> _Entry:
    if not isinstance(data, dict):
        raise ValueError("invalid record")
    site_id = data.get("site_id" if path else "id")
    split = data.get("split")
    if not isinstance(site_id, str) or not site_id.strip() or split not in VALID_SPLITS:
        raise ValueError("invalid identity")
    domain = _host(data.get("domain"))
    if not isinstance(data.get("url"), str):
        raise ValueError("missing URL")
    url = urlsplit(data["url"])
    if url.scheme not in ("http", "https") or not ("." + _host(url.hostname)).endswith("." + domain):
        raise ValueError("inconsistent origin")
    if path and (not isinstance(data.get("elements"), list)
                 or not all(isinstance(el, dict) for el in data["elements"])):
        raise ValueError("invalid candidate list")
    for key in ("template_cluster", "trajectory_id", "augmentation_parent"):
        value = data.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError("invalid lineage key")
    return _Entry(site_id.strip(), domain, split, path, data, digest)


def audit_snapshots(
    snapshots_dir: Path = DEFAULT_SNAPSHOTS_DIR, *, catalogs: tuple[Path, ...] = DEFAULT_CATALOGS,
) -> SplitAudit:
    """Read snapshots once so admission, digest and training use identical bytes."""
    result = SplitAudit()
    entries = []
    for catalog in catalogs:
        try:
            sites = json.loads(catalog.read_bytes())["sites"]
            if not isinstance(sites, list) or not sites:
                raise ValueError("empty catalog")
            entries.extend(_entry(row) for row in sites)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise ValueError("catalog identity validation failed") from exc

    for path in sorted(snapshots_dir.glob("*.explore.json")):
        result.snapshot_count += 1
        try:
            raw = path.read_bytes()
            item = _entry(json.loads(raw), path, hashlib.sha256(raw).hexdigest())
        except (ValueError, TypeError):
            result.invalid_snapshots += 1
        else:
            entries.append(item)
            result.held_out_snapshots += int(item.split != "train")

    # Bipartite graph. A reused ID can connect otherwise unrelated domains.
    by_key = defaultdict(list)
    domains = defaultdict(set)
    for i, item in enumerate(entries):
        domains[item.site_id].add(item.domain)
        for key in item.keys():
            by_key[key].append(i)

    seen = set()
    for start in range(len(entries)):
        if start in seen:
            continue
        stack = [start]
        component = []
        while stack:
            i = stack.pop()
            if i not in seen:
                seen.add(i)
                item = entries[i]
                component.append(item)
                for key in item.keys():
                    stack.extend(by_key.pop(key, ()))
        splits = {item.split for item in component}
        conflict = len(splits) > 1 or any(len(domains[item.site_id]) > 1 for item in component)
        if any(item.data.get("augmentation_parent") and
               item.data["augmentation_parent"].strip() not in domains for item in component):
            conflict = True
        if conflict or splits != {"train"}:
            result.blocked_roots.update(extract_root_domain(item.domain) for item in component)
        result.conflicting_components += int(conflict)
        for item in component:
            if item.split == "train":
                if item.path is None:
                    if conflict:
                        result.blocked_train_ids.add(item.site_id)
                elif conflict:
                    result.validation_conflicts += int("val" in splits)
                    result.frozen_conflicts += int("frozen_holdout" in splits)
                else:
                    result.allowed_records[item.path] = item.data
                    result.allowed_digests[item.path] = item.digest
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots-dir", type=Path, default=DEFAULT_SNAPSHOTS_DIR)
    parser.add_argument("--strict", action="store_true", help="Exit 1 on conflicts or invalid snapshots")
    args = parser.parse_args()
    try:
        result = audit_snapshots(args.snapshots_dir)
    except (ValueError, OSError):
        parser.error("unable to read the split registry or snapshot inputs")
    print(json.dumps(result.summary(), sort_keys=True))
    return int(args.strict and bool(result.conflicting_components or result.invalid_snapshots))


if __name__ == "__main__":
    raise SystemExit(main())
