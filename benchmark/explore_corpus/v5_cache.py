"""Build disposable NumPy feature matrices for completed V5 train shards."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import tempfile

import numpy as np

from engine import explore_features
from . import v5_dataset, v5_evidence, v5_hop_recorder, v5_teacher
from .split_audit import audit_snapshots
from .train_ranker import _reviewed_labels

WIDTH = explore_features.FEATURE_COUNT + 1 + len(v5_evidence.CONTEXT_KEYS)
DEFAULT_CACHE = Path(".data_factory/v5/features")


@dataclass
class FeatureShard:
    features: np.ndarray
    groups: list[dict]
    cache_hit: bool

    def reviewed(self, reviews: dict):
        """Return only explicitly reviewed comparisons. Positions refer to original row order."""
        for group in self.groups:
            digest = group["snapshot_sha256"]
            if digest not in reviews:
                continue  # absence of review is the expected state
            start, end = group["start"], group["end"]
            labels = _reviewed_labels(reviews[digest], digest, end - start)
            if 0 not in labels or 1 not in labels:
                raise ValueError("A ranking review requires at least one positive and one negative")
            keep = [i for i, label in enumerate(labels) if label is not None]
            yield group, self.features[start:end][keep], np.asarray([labels[i] for i in keep], dtype=np.int8)


def _key(data):
    digest = hashlib.sha256(data)
    for module in (explore_features, v5_dataset, v5_evidence, v5_hop_recorder, v5_teacher):
        digest.update(hashlib.sha256(Path(module.__file__).read_bytes()).digest())
    digest.update(b"v5-cache-1")
    return digest.hexdigest()


def _build(data, audit):
    groups, rows, identities = [], [], []
    seen = set()
    for number, line in enumerate(data.splitlines(), 1):
        if not line.strip():
            continue
        record = json.loads(line)
        by_hop = {}
        errors = v5_dataset.validate_record(record, train_only=True, audit=audit, feature_rows=by_hop)
        if errors:
            raise ValueError(f"Line {number}: {'; '.join(errors)}")
        rid = record["record_id"]
        if rid in seen:
            raise ValueError(f"Repeated record on line {number}")
        seen.add(rid)
        host = v5_hop_recorder.redact_url(record["start_url_redacted"])[1]
        site = record["site_id"].strip()
        identities.append((site, host))
        for position, features in by_hop.items():
            start = len(rows)
            rows.extend(features)
            # Bind a trusted review to this exact record and decision, never to an array offset alone.
            snapshot = hashlib.sha256(line + b"\0" + str(position).encode()).hexdigest()
            groups.append(dict(snapshot_sha256=snapshot, record_id=rid, site_id=site, host=host,
                               hop_index=record["hops"][position]["hop_index"], start=start, end=len(rows)))
    if not identities:
        raise ValueError("Empty capture shard")
    matrix = np.asarray(rows, dtype=np.float32).reshape(len(rows), WIDTH)
    if not np.isfinite(matrix).all():
        raise ValueError("Non-finite cached feature")
    return matrix, dict(groups=groups, identities=identities)


def load_shard(path, cache_dir=DEFAULT_CACHE, *, audit=None):
    """Only cache validated inputs. Recheck current split restrictions even on cache hits."""
    audit = audit_snapshots() if audit is None else audit
    data = Path(path).read_bytes()
    dest = Path(cache_dir) / (_key(data) + ".npz")
    if dest.exists():
        with np.load(dest, allow_pickle=False) as archive:
            meta = json.loads(archive["metadata"].item())
            matrix = archive["features"]
        for site, host in meta["identities"]:
            errors = v5_dataset.check_train_identity(site, host, audit)
            if errors:
                raise ValueError("; ".join(errors))
        if matrix.shape != (sum(g["end"] - g["start"] for g in meta["groups"]), WIDTH):
            raise ValueError(f"Invalid feature cache shape in {dest}")
        return FeatureShard(matrix, meta["groups"], True)

    matrix, meta = _build(data, audit)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        output = Path(tmp) / dest.name
        np.savez(output, features=matrix, metadata=json.dumps(meta).encode())
        output.replace(dest)
    return FeatureShard(matrix, meta["groups"], False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shards", type=Path, nargs="+")
    args = parser.parse_args()
    audit = audit_snapshots()
    for path in args.shards:
        shard = load_shard(path, audit=audit)
        print(path.name, "reused" if shard.cache_hit else "built", shard.features.shape,
              "decisions", len(shard.groups))


if __name__ == "__main__":
    main()
