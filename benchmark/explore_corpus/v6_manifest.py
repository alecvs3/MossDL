"""Immutable Explore V6.3 Benchmark Manifest, Trajectory-Isolated Splitting & 3-State Supervision.

Fixes two verified data bugs before any V6.3 modeling:
  1. Trajectory & eTLD+1 leakage: partitions V5 and HTML observations by Union-Find
     connected components over (record_id, partition_entity) so ZERO trajectories and
     ZERO non-GitHub eTLD+1 domains (or GitHub owners) ever span two splits, and ZERO
     external eval domains (release_open, own_open, kept, corpus.json held-out) enter train.
  2. 3-state supervision (y in {1, 0, -1}) with sibling-masked PU weighting:
     distinguishes verified positives (1), verified decoys (0), and unlabeled/unknown (-1),
     and marks unknown candidates that share sibling/template/filename structure with a
     verified positive so unexplored mirrors/episodes are never punished as negatives.

Usage:
    python -m benchmark.explore_corpus.v6_manifest            # build & lock write-once
    python -m benchmark.explore_corpus.v6_manifest --verify   # verify frozen manifest
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.parse
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Sequence

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmark.explore_corpus import ranking_gate as gate

V6_DIR = ROOT / ".data_factory" / "v6"
UNIFIED_JSONL = V6_DIR / "v6_unified_hops.jsonl"
MANIFEST_PATH = V6_DIR / "v6_manifest.json"
CORPUS_JSON = ROOT / "benchmark" / "explore_corpus" / "corpus.json"
MANIFEST_VERSION = "v6.3.0"

# Multi-label public suffixes so eTLD+1 never collapses unrelated *.co.uk / *.github.io sites
_TWO_LEVEL_SUFFIXES: frozenset[str] = frozenset({
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "net.uk",
    "com.au", "net.au", "org.au", "edu.au", "gov.au",
    "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp",
    "com.br", "net.br", "org.br", "gov.br",
    "com.cn", "net.cn", "org.cn", "com.tw", "com.hk", "com.sg",
    "com.mx", "com.tr", "com.ar", "com.pl", "com.ua", "com.vn",
    "co.nz", "co.kr", "co.in", "co.za", "co.id", "co.il", "co.th",
    "github.io", "gitlab.io", "pages.dev", "netlify.app", "vercel.app",
    "sourceforge.net", "itch.io", "blogspot.com", "wordpress.com", "firebaseapp.com",
})

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
_DIGIT_RUN_RE = re.compile(r"\d+")
_GENERIC_STOP = frozenset({
    "the", "and", "for", "with", "from", "free", "download", "file", "link",
    "mirror", "http", "https", "www", "com", "net", "org", "html", "htm", "php",
})


def etld_plus_one(url_or_host: str) -> str:
    """Extract normalized eTLD+1 (registrable domain) from a URL or hostname."""
    raw = str(url_or_host or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        try:
            host = (urllib.parse.urlsplit(raw).hostname or "").lower().strip(".")
        except ValueError:
            host = ""
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].strip(".")
    if not host:
        return ""
    if host.startswith("www.") and host.count(".") >= 2:
        host = host[4:]
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    tail2 = f"{parts[-2]}.{parts[-1]}"
    if tail2 in _TWO_LEVEL_SUFFIXES and len(parts) >= 3:
        return f"{parts[-3]}.{tail2}"
    return tail2


def partition_entity(url_or_host: str) -> str:
    """Return the split-isolation entity key.

    Uses `github.com/<owner>` for GitHub URLs so 47 unrelated open-source projects
    hosting releases on GitHub don't collapse into one mega-component, while keeping
    every org/repo isolated and every non-GitHub eTLD+1 strictly disjoint.
    """
    raw = str(url_or_host or "").strip()
    dom = etld_plus_one(raw)
    if dom == "github.com" and "://" in raw:
        try:
            segs = [s.lower() for s in urllib.parse.urlsplit(raw).path.split("/") if s]
            if segs:
                return f"github.com/{segs[0]}"
        except ValueError:
            pass
    return dom


def _load_external_eval_entities() -> set[str]:
    """Load all entities from release_open, own_open, kept, and held-out corpus.json."""
    blocked: set[str] = set()
    for folder in ("release_open", "own_open", "kept"):
        d = gate.OUT / folder
        if not d.is_dir():
            continue
        for f in d.glob("*/case.json"):
            try:
                c = json.loads(f.read_text(encoding="utf-8"))
                u = c.get("url") or ""
                if u:
                    blocked.add(partition_entity(u))
                    ent_dom = etld_plus_one(u)
                    if ent_dom and ent_dom != "github.com":
                        blocked.add(ent_dom)
            except Exception:
                pass
    if CORPUS_JSON.is_file():
        try:
            data = json.loads(CORPUS_JSON.read_text(encoding="utf-8", errors="ignore"))
            for site in data.get("sites") or []:
                sp = str(site.get("split") or "").lower()
                if sp in {"val", "frozen", "test", "held_out"}:
                    u = site.get("url") or site.get("domain") or site.get("host") or ""
                    if u:
                        blocked.add(partition_entity(u))
                        ent_dom = etld_plus_one(u)
                        if ent_dom and ent_dom != "github.com":
                            blocked.add(ent_dom)
        except Exception:
            pass
    return blocked - {""}


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        p = self.parent.setdefault(x, x)
        while p != self.parent[p]:
            self.parent[p] = self.parent[self.parent[p]]
            p = self.parent[p]
        self.parent[x] = p
        return p

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def _stable_bucket(key: str, *, held_out: bool = False) -> str:
    h = int(hashlib.sha256(f"{MANIFEST_VERSION}:{key}".encode("utf-8")).hexdigest()[:8], 16) % 100
    if held_out:
        return "val" if h < 45 else "test"
    if h < 62:
        return "train"
    if h < 72:
        return "cal"
    if h < 85:
        return "val"
    return "test"


def _cand_template_sig(c: dict[str, Any]) -> str:
    txt = str(c.get("text") or c.get("filename_hint") or "").strip().lower()
    host = str(c.get("href_host") or c.get("host") or "").strip().lower()
    region = str(c.get("dom_region") or "").strip().lower()
    if not txt:
        return ""
    norm = _DIGIT_RUN_RE.sub("#", txt)
    norm = re.sub(r"\s+", " ", norm)[:80]
    return f"{region}|{host}|{norm}"


def _cand_tokens(c: dict[str, Any]) -> set[str]:
    blob = " ".join([
        str(c.get("text") or ""),
        str(c.get("filename_hint") or ""),
        str(c.get("href_path_shape") or ""),
    ]).lower()
    return {t for t in _TOKEN_RE.findall(blob) if t not in _GENERIC_STOP}


def compute_3state_supervision(
    candidates: Sequence[dict[str, Any]],
    positive_indices: Sequence[int],
    decoy_indices: Sequence[int],
    *,
    exhaustive_negatives: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute 3-state supervision array and sibling-unknown mask.

    Returns:
      - `state`: int8 array of length N:
          1  = verified positive
          0  = verified negative / decoy
         -1  = unlabeled / unknown
      - `sibling_unknown_mask`: bool array of length N:
          True when `state == -1` AND the candidate shares template signature or strong
          token similarity (Jaccard >= 0.50) with any verified positive (e.g., unexplored
          mirror or sibling episode). These should ALWAYS be masked (weight 0.0) in negative loss.
    """
    n = len(candidates)
    state = np.full(n, 0 if exhaustive_negatives else -1, dtype=np.int8)
    for di in decoy_indices:
        if 0 <= di < n:
            state[di] = 0
    pos_set: list[int] = []
    for pi in positive_indices:
        if 0 <= pi < n:
            state[pi] = 1
            pos_set.append(pi)

    sib_mask = np.zeros(n, dtype=bool)
    if exhaustive_negatives or not pos_set:
        return state, sib_mask

    pos_sigs = {_cand_template_sig(candidates[i]) for i in pos_set} - {""}
    pos_toks = [_cand_tokens(candidates[i]) for i in pos_set]
    pos_toks = [t for t in pos_toks if len(t) >= 2]

    for idx in range(n):
        if state[idx] != -1:
            continue
        sig = _cand_template_sig(candidates[idx])
        if sig and sig in pos_sigs:
            sib_mask[idx] = True
            continue
        if pos_toks:
            ct = _cand_tokens(candidates[idx])
            if len(ct) >= 2:
                for pt in pos_toks:
                    inter = len(ct & pt)
                    if inter >= 2 and (inter / max(1, len(ct | pt))) >= 0.50:
                        sib_mask[idx] = True
                        break
    return state, sib_mask


def _collect_html_case_entries(blocked_external: set[str]) -> list[dict[str, Any]]:
    """Collect deduplicated HTML/recorded case metadata (including target platform) for manifest."""
    cases, _, _ = gate.load_cases()
    seen_url: set[str] = set()
    entries: list[dict[str, Any]] = []
    for case in cases:
        cid = case["id"]
        if cid.startswith("kept/"):
            continue
        if "html" in case:
            url = str(case.get("url") or "")
            platform = "mac" if case.get("mac") else str(case.get("platform") or "windows")
        else:
            try:
                page = json.loads(Path(case["recorded"]).read_text(encoding="utf-8"))
            except Exception:
                continue
            url = str(page.get("url") or "")
            platform = str(case.get("platform") or ("mac" if case.get("mac") else "windows"))
        ent = partition_entity(url)
        dom = etld_plus_one(url)
        if not ent or not url or url in seen_url:
            continue
        if ent in blocked_external or (dom and dom != "github.com" and dom in blocked_external):
            continue
        seen_url.add(url)
        entries.append({
            "hop_id": f"html::{cid}",
            "case_id": cid,
            "url": url,
            "entity": ent,
            "etld1": dom,
            "platform": platform,
        })
    return entries


def build_manifest(*, write: bool = True, force_new_version: bool = False) -> dict[str, Any]:
    """Build and optionally lock `.data_factory/v6/v6_manifest.json`."""
    if write and MANIFEST_PATH.is_file() and not force_new_version:
        raise FileExistsError(
            f"Frozen manifest already exists at {MANIFEST_PATH}. "
            "Pass --force-new-version only when intentionally creating a new benchmark version."
        )

    blocked_ext = _load_external_eval_entities()
    uf = _UnionFind()

    # 1. Load V5 browser hops
    v5_rows: list[dict[str, Any]] = []
    if UNIFIED_JSONL.is_file():
        for ln in UNIFIED_JSONL.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                v5_rows.append(json.loads(ln))

    v5_entries: list[dict[str, Any]] = []
    for idx, r in enumerate(v5_rows):
        rec_id = str(r.get("record_id") or f"rec_{idx}")
        url = str(r.get("page_url") or "")
        ent = partition_entity(url or str(r.get("domain") or ""))
        dom = etld_plus_one(url or str(r.get("domain") or ""))
        if not ent:
            continue
        hop_id = f"v5::{rec_id}::h{int(r.get('hop_index') or 0)}::i{idx}"
        uf.union(f"rec:{rec_id}", f"ent:{ent}")
        v5_entries.append({
            "hop_id": hop_id,
            "row_index": idx,
            "record_id": rec_id,
            "hop_index": int(r.get("hop_index") or 0),
            "entity": ent,
            "etld1": dom,
            "n_cands": len(r.get("candidates") or []),
            "n_pos": len(r.get("positive_indices") or []),
            "n_decoy": len(r.get("decoy_indices") or []),
            "held_out_ext": (ent in blocked_ext) or (dom != "github.com" and dom in blocked_ext),
        })

    # 2. Load HTML/recorded cases
    html_entries = _collect_html_case_entries(blocked_ext)
    for h in html_entries:
        uf.find(f"ent:{h['entity']}")

    # 3. Assign splits atomically per connected component
    comp_has_held_out: dict[str, bool] = defaultdict(bool)
    comp_entities: dict[str, set[str]] = defaultdict(set)
    for e in v5_entries:
        c = uf.find(f"rec:{e['record_id']}")
        comp_entities[c].add(e["entity"])
        if e["held_out_ext"]:
            comp_has_held_out[c] = True
    for h in html_entries:
        c = uf.find(f"ent:{h['entity']}")
        comp_entities[c].add(h["entity"])

    comp_split: dict[str, str] = {}
    for c, ents in sorted(comp_entities.items()):
        canon = "|".join(sorted(ents))
        comp_split[c] = _stable_bucket(canon, held_out=comp_has_held_out[c])

    v5_splits: dict[str, str] = {}
    entity_splits: dict[str, str] = {}
    record_splits: dict[str, str] = {}
    for e in v5_entries:
        c = uf.find(f"rec:{e['record_id']}")
        sp = comp_split[c]
        v5_splits[e["hop_id"]] = "test_v5" if sp == "test" else sp
        entity_splits[e["entity"]] = sp
        record_splits[e["record_id"]] = sp

    html_splits: dict[str, str] = {}
    html_platforms: dict[str, str] = {}
    for h in html_entries:
        c = uf.find(f"ent:{h['entity']}")
        sp = comp_split[c]
        html_splits[h["hop_id"]] = "test_html" if sp == "test" else sp
        html_platforms[h["hop_id"]] = h["platform"]
        entity_splits[h["entity"]] = sp

    payload_body = {
        "version": MANIFEST_VERSION,
        "external_blocked_entities": sorted(blocked_ext),
        "entity_splits": dict(sorted(entity_splits.items())),
        "record_splits": dict(sorted(record_splits.items())),
        "v5_hops": [
            {
                "hop_id": e["hop_id"],
                "row_index": e["row_index"],
                "record_id": e["record_id"],
                "hop_index": e["hop_index"],
                "entity": e["entity"],
                "etld1": e["etld1"],
                "n_cands": e["n_cands"],
                "n_pos": e["n_pos"],
                "n_decoy": e["n_decoy"],
                "split": v5_splits[e["hop_id"]],
            }
            for e in v5_entries
        ],
        "html_cases": [
            {
                "hop_id": h["hop_id"],
                "case_id": h["case_id"],
                "url": h["url"],
                "entity": h["entity"],
                "etld1": h["etld1"],
                "platform": h["platform"],
                "split": html_splits[h["hop_id"]],
            }
            for h in html_entries
        ],
    }
    canonical_bytes = json.dumps(payload_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    fingerprint = hashlib.sha256(canonical_bytes).hexdigest()
    manifest = {"fingerprint": fingerprint, **payload_body}

    verify_manifest(manifest)
    if write:
        V6_DIR.mkdir(parents=True, exist_ok=True)
        MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def load_manifest() -> dict[str, Any]:
    if not MANIFEST_PATH.is_file():
        return build_manifest(write=True, force_new_version=False)
    m = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    verify_manifest(m)
    return m


def verify_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Strictly verify zero trajectory leaks, zero entity leaks, zero external leaks, and SHA-256."""
    body = {k: v for k, v in manifest.items() if k != "fingerprint"}
    expected_fp = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert manifest.get("fingerprint") == expected_fp, (
        f"Manifest fingerprint mismatch: {manifest.get('fingerprint')} != {expected_fp}"
    )

    def _norm_sp(sp: str) -> str:
        return "test" if sp in {"test_v5", "test_html", "test"} else sp

    rec_to_splits: dict[str, set[str]] = defaultdict(set)
    ent_to_splits: dict[str, set[str]] = defaultdict(set)
    v5_counts: Counter[str] = Counter()
    html_counts: Counter[str] = Counter()

    for h in manifest["v5_hops"]:
        sp = _norm_sp(h["split"])
        rec_to_splits[h["record_id"]].add(sp)
        ent_to_splits[h["entity"]].add(sp)
        v5_counts[h["split"]] += 1

    for h in manifest["html_cases"]:
        sp = _norm_sp(h["split"])
        ent_to_splits[h["entity"]].add(sp)
        html_counts[h["split"]] += 1

    rec_leaks = {k: sorted(v) for k, v in rec_to_splits.items() if len(v) > 1}
    ent_leaks = {k: sorted(v) for k, v in ent_to_splits.items() if len(v) > 1}
    assert not rec_leaks, f"Trajectory leakage across splits: {list(rec_leaks.items())[:5]}"
    assert not ent_leaks, f"Entity leakage across splits: {list(ent_leaks.items())[:5]}"

    ext_blocked = set(manifest.get("external_blocked_entities") or [])
    train_ents = {e for e, sps in ent_to_splits.items() if "train" in sps}
    ext_leaks = train_ents & ext_blocked
    assert not ext_leaks, f"External eval entity leaked into train: {sorted(ext_leaks)[:5]}"

    return {
        "fingerprint": expected_fp[:16],
        "v5_counts": dict(sorted(v5_counts.items())),
        "html_counts": dict(sorted(html_counts.items())),
        "unique_records": len(rec_to_splits),
        "unique_entities": len(ent_to_splits),
        "trajectory_leaks": 0,
        "entity_leaks": 0,
        "external_train_leaks": 0,
    }


def paired_domain_bootstrap(
    hops: Sequence[dict[str, Any]],
    scores_a: Sequence[np.ndarray],
    scores_b: Sequence[np.ndarray],
    *,
    n_boot: int = 1000,
    seed: int = 42,
) -> dict[str, dict[str, float]]:
    """Domain-clustered paired bootstrap 95% CI for (B - A) on Top-1, NDCG@10, and ColRec."""
    from benchmark.explore_corpus.v6_train_eval import _ndcg_at_k

    by_ent: dict[str, list[tuple[float, float, float, float, float | None, float | None]]] = defaultdict(list)
    for h, sa, sb in zip(hops, scores_a, scores_b):
        y = h["y"]
        if y.sum() <= 0:
            continue
        ent = str(h.get("entity") or h.get("root_domain") or h.get("domain") or "unknown")
        t1_a = float(y[int(np.argmax(sa))] > 0.5)
        t1_b = float(y[int(np.argmax(sb))] > 0.5)
        nd_a = _ndcg_at_k(y, sa, k=10)
        nd_b = _ndcg_at_k(y, sb, k=10)
        cr_a = cr_b = None
        if int(y.sum()) >= 2:
            k_pos = int(y.sum())
            cr_a = float(y[np.argsort(-sa, kind="mergesort")[:k_pos]].sum() / k_pos)
            cr_b = float(y[np.argsort(-sb, kind="mergesort")[:k_pos]].sum() / k_pos)
        by_ent[ent].append((t1_a, t1_b, nd_a, nd_b, cr_a, cr_b))

    groups = list(by_ent.values())
    if not groups:
        return {}
    rng = np.random.default_rng(seed)
    n_g = len(groups)
    d_t1, d_nd, d_cr = [], [], []
    for _ in range(n_boot):
        draw = rng.integers(0, n_g, size=n_g)
        t1a_s = t1b_s = nda_s = ndb_s = cnt = 0.0
        cra_s = crb_s = ccnt = 0.0
        for gi in draw:
            for t1a, t1b, nda, ndb, cra, crb in groups[int(gi)]:
                t1a_s += t1a
                t1b_s += t1b
                nda_s += nda
                ndb_s += ndb
                cnt += 1.0
                if cra is not None and crb is not None:
                    cra_s += cra
                    crb_s += crb
                    ccnt += 1.0
        if cnt > 0:
            d_t1.append((t1b_s - t1a_s) / cnt * 100.0)
            d_nd.append((ndb_s - nda_s) / cnt * 100.0)
        if ccnt > 0:
            d_cr.append((crb_s - cra_s) / ccnt * 100.0)

    def _summarize(arr: list[float]) -> dict[str, float]:
        if not arr:
            return {"delta": 0.0, "ci_lo": 0.0, "ci_hi": 0.0}
        a = np.asarray(arr, dtype=np.float64)
        return {
            "delta": round(float(np.mean(a)), 2),
            "ci_lo": round(float(np.percentile(a, 2.5)), 2),
            "ci_hi": round(float(np.percentile(a, 97.5)), 2),
        }

    return {
        "top1": _summarize(d_t1),
        "ndcg10": _summarize(d_nd),
        "collection_recall": _summarize(d_cr),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build or verify frozen Explore V6.3 manifest.")
    parser.add_argument("--verify", action="store_true", help="Verify existing manifest without modifying it.")
    parser.add_argument("--force-new-version", action="store_true", help="Overwrite existing manifest.")
    args = parser.parse_args()

    if args.verify:
        m = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        summary = verify_manifest(m)
        print("[v6_manifest] VERIFIED:", json.dumps(summary, indent=2))
        return

    m = build_manifest(write=True, force_new_version=args.force_new_version)
    summary = verify_manifest(m)
    print(f"[v6_manifest] FROZEN to {MANIFEST_PATH}:")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
