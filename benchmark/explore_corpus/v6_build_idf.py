"""Build frozen train-only corpus IDF table for Explore V6.3 S1/S2 features.

Strictly reads ONLY the `train` split of `.data_factory/v6/v6_manifest.json`
(zero val/cal/test leakage) and exports a compact JSON lookup table to
`src-tauri/crates/transfer-core/src/transfer_core/explore_corpus_idf.json`
shared as single source of truth by both Python and Rust.

Usage:
    python -m benchmark.explore_corpus.v6_build_idf
"""
from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmark.explore_corpus import ranking_gate as gate
from benchmark.explore_corpus.v6_manifest import UNIFIED_JSONL, load_manifest
from engine import explore_orchestrator as explore
from engine.explore_features_v2 import _tokens

OUT_PATH = ROOT / "src-tauri" / "crates" / "transfer-core" / "src" / "transfer_core" / "explore_corpus_idf.json"


def build_train_corpus_idf(*, max_tokens: int = 1500) -> dict:
    manifest = load_manifest()
    fp = manifest["fingerprint"]

    # 1. V5 train hops
    v5_train_rows = {h["row_index"] for h in manifest["v5_hops"] if h["split"] == "train"}
    df: Counter[str] = Counter()
    n_docs = 0

    if UNIFIED_JSONL.is_file():
        for idx, ln in enumerate(UNIFIED_JSONL.read_text(encoding="utf-8").splitlines()):
            if not ln.strip() or idx not in v5_train_rows:
                continue
            r = json.loads(ln)
            doc_toks: set[str] = set()
            doc_toks.update(_tokens(str(r.get("page_url") or "")))
            doc_toks.update(_tokens(str(r.get("page_title") or "")))
            for c in r.get("candidates") or []:
                doc_toks.update(_tokens(str(c.get("text") or "")))
                doc_toks.update(_tokens(str(c.get("filename_hint") or "")))
            if doc_toks:
                n_docs += 1
                for t in doc_toks:
                    df[t] += 1

    # 2. HTML train cases
    html_train_ids = {h["case_id"] for h in manifest["html_cases"] if h["split"] == "train"}
    cases, _, _ = gate.load_cases()
    for case in cases:
        if case["id"] not in html_train_ids:
            continue
        doc_toks = set()
        if "html" in case:
            try:
                html = Path(case["html"]).read_text(encoding="utf-8", errors="ignore")
                cleaner = explore._parse_html(html, case["url"])
                doc_toks.update(_tokens(cleaner.page_title or ""))
                doc_toks.update(_tokens(case["url"]))
                for el in cleaner.elements[:200]:
                    doc_toks.update(_tokens(el.text or ""))
                    doc_toks.update(_tokens(getattr(el, "section_heading", "") or ""))
            except Exception:
                continue
        else:
            try:
                page = json.loads(Path(case["recorded"]).read_text(encoding="utf-8"))
                rec = gate._Recorded(page)
                doc_toks.update(_tokens(rec.page_title or ""))
                doc_toks.update(_tokens(page.get("url") or ""))
                for el in rec.elements[:200]:
                    doc_toks.update(_tokens(el.text or ""))
                    doc_toks.update(_tokens(getattr(el, "section_heading", "") or ""))
            except Exception:
                continue
        if doc_toks:
            n_docs += 1
            for t in doc_toks:
                df[t] += 1

    n_docs = max(1, n_docs)
    # Smoothed IDF: log((N + 1) / (df + 1)) + 1.0, normalized to [0.1, 1.0] by max_idf
    max_idf = math.log((n_docs + 1.0) / 2.0) + 1.0
    default_idf = 1.0  # unseen/rare domain-specific entity token gets full weight 1.0

    # Keep tokens appearing in >= 3 training docs (descending df) so common boilerplate gets downweighted
    common = [(tok, cnt) for tok, cnt in df.most_common() if cnt >= 3][:max_tokens]
    idf_map: dict[str, float] = {}
    for tok, cnt in common:
        raw = math.log((n_docs + 1.0) / (cnt + 1.0)) + 1.0
        idf_map[tok] = round(max(0.10, min(1.0, raw / max_idf)), 4)

    payload = {
        "version": 1,
        "manifest_fingerprint": fp,
        "n_docs": n_docs,
        "default_idf": default_idf,
        "idf": idf_map,
    }
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(f"[v6_build_idf] Built train-only IDF from {n_docs} docs -> {len(idf_map)} tokens ({OUT_PATH.stat().st_size:,} bytes)")
    print("  Lowest-IDF boilerplate:", list(idf_map.items())[:12])
    return payload


if __name__ == "__main__":
    build_train_corpus_idf()
