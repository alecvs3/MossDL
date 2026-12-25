"""Count retained candidates and independently reviewed positives, offline only."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .recorder import DEFAULT_SNAPSHOTS_DIR
from .split_audit import audit_snapshots
from .train_ranker import _read_review


def coverage(snapshots_dir: Path = DEFAULT_SNAPSHOTS_DIR) -> dict:
    audit = audit_snapshots(snapshots_dir)
    sizes = []
    positives = []
    reviewed = 0
    for path, record in audit.allowed_records.items():
        size = len(record["elements"])
        sizes.append(size)
        labels = _read_review(path, audit)
        if labels is not None:
            reviewed += 1
            known = [i for i, value in enumerate(labels) if value == 1]
            if known:
                positives.append(known)

    caps = {}
    total_known = sum(map(len, positives))
    for cap in (20, 80, 200, None):
        k = cap if cap is not None else max(sizes, default=0)
        hits = sum(indices[0] < k for indices in positives)
        retained = sum(i < k for indices in positives for i in indices)
        caps[str(cap or "all")] = {
            "rows_retained": sum(min(size, k) for size in sizes),
            "pages_truncated": sum(size > k for size in sizes),
            "pages_with_known_hit": hits,
            "known_hit_rate": hits / len(positives) if positives else None,
            "known_positive_recall": retained / total_known if total_known else None,
        }
    return {
        "split_audit": audit.summary(),
        "reviewed_pages": reviewed,
        "pages_with_known_positive": len(positives),
        "known_positives": total_known,
        "empty_pages": sizes.count(0),
        "caps": caps,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots-dir", type=Path, default=DEFAULT_SNAPSHOTS_DIR)
    args = parser.parse_args()
    try:
        result = coverage(args.snapshots_dir)
    except (OSError, ValueError, TypeError):
        parser.error("Cannot validate snapshot identities or reviews")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
