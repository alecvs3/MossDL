"""Phase A: Unified, domain-disjoint Explore V6 dataset builder.

Reconciles all local V5 trajectory shards (`v5_master_96sites_labeled.jsonl`,
`batch01`..`batch11`, `phase3_*`, `hard16`, `pilot24`) into a single deduplicated,
zero-domain-overlap train / cal / val / test_unseen dataset under `.data_factory/v6/`,
tagged with page slice (`single_file` | `multi_hop` | `collection`) and dual positive
roles (`payload` vs `route_control`) while honoring frozen held-out splits.

Usage:
    python -m benchmark.explore_corpus.v6_dataset
"""
from __future__ import annotations

import hashlib
import json
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_FACTORY = REPO_ROOT / ".data_factory"
V5_ROOT = DATA_FACTORY / "v5"
V6_OUT_DIR = DATA_FACTORY / "v6"
CORPUS_JSON = REPO_ROOT / "benchmark" / "explore_corpus" / "corpus.json"


def _norm_host(url_or_host: str) -> str:
    raw = str(url_or_host or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        host = (urllib.parse.urlsplit(raw).hostname or "").lower()
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].lower()
    if host.startswith("www.") and host.count(".") >= 2:
        host = host[4:]
    return host


def _load_held_out_domains() -> set[str]:
    """Ensure frozen/val domains from corpus.json never leak into train."""
    held: set[str] = set()
    if not CORPUS_JSON.is_file():
        return held
    try:
        data = json.loads(CORPUS_JSON.read_text(encoding="utf-8", errors="ignore"))
        for site in data.get("sites") or []:
            split = str(site.get("split") or "").lower()
            if split in {"val", "frozen", "test", "held_out"}:
                h = _norm_host(site.get("url") or site.get("domain") or site.get("host") or "")
                if h:
                    held.add(h)
    except Exception:
        pass
    return held


def _assign_split(domain: str, held_out: set[str]) -> str:
    if domain in held_out:
        h = int(hashlib.sha256(f"held:{domain}".encode()).hexdigest()[:8], 16) % 100
        return "val" if h < 50 else "test_unseen"
    bucket = int(hashlib.sha256(f"v6:{domain}".encode()).hexdigest()[:8], 16) % 100
    if bucket < 60:
        return "train"
    if bucket < 70:
        return "cal"
    if bucket < 85:
        return "val"
    return "test_unseen"


def _iter_v5_sources() -> list[tuple[str, Path]]:
    sources: list[tuple[str, Path]] = []
    master = V5_ROOT / "v5_master_96sites_labeled.jsonl"
    if master.is_file():
        sources.append(("v5_master_96", master))
    if V5_ROOT.is_dir():
        for sub in sorted(V5_ROOT.iterdir()):
            if not sub.is_dir():
                continue
            if sub.name.startswith("batch") or sub.name.startswith("phase3_") or sub.name in {"hard16", "pilot24"}:
                for f in sorted(sub.glob("*.jsonl")):
                    sources.append((sub.name, f))
    return sources


def _extract_positive_indices(hop: dict[str, Any], total_hops: int, terminal_ok: bool) -> list[int]:
    labels = hop.get("labels") or {}
    pos: set[int] = set()
    ranks = labels.get("candidate_ranks") or {}
    if isinstance(ranks, dict):
        for k, v in ranks.items():
            try:
                if int(v) >= 1:
                    pos.add(int(k))
            except (TypeError, ValueError):
                pass
    for key in ("valid_indices", "positive_indices"):
        vals = labels.get(key) or []
        if isinstance(vals, list):
            for idx in vals:
                try:
                    pos.add(int(idx))
                except (TypeError, ValueError):
                    pass
    chosen = hop.get("chosen_index")
    outcome = str(hop.get("outcome") or "").lower()
    if chosen is not None and (
        outcome in {"download_captured", "verified_download", "file_response", "advanced", "clicked"}
        and (terminal_ok or outcome in {"download_captured", "verified_download", "file_response"})
    ):
        try:
            pos.add(int(chosen))
        except (TypeError, ValueError):
            pass
    cands = hop.get("candidates") or []
    return sorted(i for i in pos if 0 <= i < len(cands))


def _classify_slice(hop: dict[str, Any], total_hops: int, pos_indices: list[int]) -> tuple[str, str]:
    outcome = str(hop.get("outcome") or "").lower()
    hop_idx = int(hop.get("hop_index") or 0)
    is_final_payload = outcome in {"download_captured", "verified_download", "file_response"}
    role = "payload" if is_final_payload else "route_control"
    if len(pos_indices) >= 3:
        return "collection", role
    if total_hops >= 2 or hop_idx > 0 or not is_final_payload:
        return "multi_hop", role
    return "single_file", role


def build_v6_dataset(*, write_files: bool = True) -> dict[str, Any]:
    held_out = _load_held_out_domains()
    seen_hop_keys: set[tuple[str, int, str]] = set()
    rows: list[dict[str, Any]] = []

    split_counts: Counter[str] = Counter()
    slice_counts: Counter[str] = Counter()
    role_counts: Counter[str] = Counter()
    domain_by_split: dict[str, set[str]] = {"train": set(), "cal": set(), "val": set(), "test_unseen": set()}
    skipped_no_pos = 0
    skipped_dup = 0
    total_cands = 0

    for source_name, path in _iter_v5_sources():
        for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not raw_line.strip():
                continue
            try:
                rec = json.loads(raw_line)
            except Exception:
                continue
            hops = rec.get("hops") or []
            if not isinstance(hops, list) or not hops:
                continue
            term = rec.get("terminal") or {}
            term_state = str(term.get("state") or term.get("kind") or "").lower() if isinstance(term, dict) else ""
            terminal_ok = term_state in {"verified_download", "download_captured", "file_response", "reviewed_file_response"}
            start_domain = _norm_host(rec.get("start_url_redacted") or rec.get("site_id") or "")

            for h in hops:
                if not isinstance(h, dict):
                    continue
                cands = h.get("candidates") or []
                if not isinstance(cands, list) or len(cands) < 2:
                    continue
                page_url = str(h.get("page_url_redacted") or rec.get("start_url_redacted") or "")
                domain = _norm_host(page_url) or start_domain
                if not domain:
                    continue
                hop_idx = int(h.get("hop_index") or 0)
                digest = str(h.get("candidates_digest") or hashlib.sha1(json.dumps(cands[:8], sort_keys=True).encode()).hexdigest()[:16])
                dedupe_key = (domain, hop_idx, digest)
                if dedupe_key in seen_hop_keys:
                    skipped_dup += 1
                    continue

                pos_indices = _extract_positive_indices(h, len(hops), terminal_ok)
                if not pos_indices:
                    skipped_no_pos += 1
                    continue

                seen_hop_keys.add(dedupe_key)
                split = _assign_split(domain, held_out)
                slice_type, pos_role = _classify_slice(h, len(hops), pos_indices)
                labels = h.get("labels") or {}
                decoy_indices = sorted(
                    {int(i) for i in (labels.get("decoy_indices") or []) if isinstance(i, int) and 0 <= i < len(cands)}
                )

                rows.append({
                    "source": source_name,
                    "record_id": str(rec.get("record_id") or ""),
                    "domain": domain,
                    "split": split,
                    "slice_type": slice_type,
                    "positive_role": pos_role,
                    "hop_index": hop_idx,
                    "total_hops": len(hops),
                    "page_url": page_url,
                    "outcome": str(h.get("outcome") or ""),
                    "positive_indices": pos_indices,
                    "decoy_indices": decoy_indices,
                    "candidates": cands,
                })
                split_counts[split] += 1
                slice_counts[slice_type] += 1
                role_counts[pos_role] += 1
                domain_by_split[split].add(domain)
                total_cands += len(cands)

    # Assert strict zero domain overlap across splits!
    all_sets = list(domain_by_split.values())
    overlaps = 0
    for i in range(len(all_sets)):
        for j in range(i + 1, len(all_sets)):
            overlaps += len(all_sets[i] & all_sets[j])
    assert overlaps == 0, f"Domain leak detected across V6 splits: {overlaps}"

    summary = {
        "total_hops": len(rows),
        "total_candidates": total_cands,
        "unique_domains": sum(len(s) for s in domain_by_split.values()),
        "domain_overlaps": overlaps,
        "skipped_duplicates": skipped_dup,
        "skipped_no_positive": skipped_no_pos,
        "hops_by_split": dict(split_counts),
        "domains_by_split": {k: len(v) for k, v in domain_by_split.items()},
        "hops_by_slice": dict(slice_counts),
        "hops_by_role": dict(role_counts),
    }

    if write_files:
        V6_OUT_DIR.mkdir(parents=True, exist_ok=True)
        out_jsonl = V6_OUT_DIR / "v6_unified_hops.jsonl"
        with out_jsonl.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        (V6_OUT_DIR / "v6_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    return summary


if __name__ == "__main__":
    summary = build_v6_dataset(write_files=True)
    print(json.dumps(summary, indent=2))
