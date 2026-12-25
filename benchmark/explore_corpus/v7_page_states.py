"""Explore V7 Tier S Dataset Builder: 68-Feature (F0-F6 + S1/S2 + C1) + Clean Page-State & Negative-Only Pages.

Strictly obeys `.data_factory/v6/v6_manifest.json` (zero trajectory, entity, or external leakage)
and builds two aligned datasets:
  1. Positive / ranked pages (`v5_hops` + `html_hops`) with 68 features (`F0` 36 + `V2` 32 including
     Track #9 `C1` container/card contrast features) + explicit `page_state` label.
  2. Clean non-positive pages (`negative_pages`) with **freshly recomputed 68-feature vectors**
     (fixing V6.3's stale precomputed-zscore caveat!), from two strictly audited sources:
       a) Real V5 gate / waiting hops (`captcha_gate`, `login_gate`, `countdown_wait`, `verification_gate`
          — explicitly excluding noisy `click_error` / `stopped` timeouts!), assigned to the exact
          split of their `partition_entity` (or deterministic bucket if new).
       b) Genuine empty/nav/chrome-only pages synthesized by filtering real HTML pages down to
          strictly non-payload navigation/article/chrome links AND recomputing all 68 page-relative
          features from scratch (tagged `source="recomputed_empty_html"` so real-gate and empty-page
          metrics are reported separately!).
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import importlib.util
PYLIB = ROOT / ".data_factory" / "v5" / "pylib"
if PYLIB.exists() and importlib.util.find_spec("xgboost") is None and str(PYLIB) not in sys.path:
    sys.path.insert(0, str(PYLIB))

import numpy as np

from benchmark.explore_corpus import ranking_gate as gate
from benchmark.explore_corpus.v6_manifest import (
    UNIFIED_JSONL,
    V6_DIR,
    compute_3state_supervision,
    etld_plus_one,
    load_manifest,
    partition_entity,
)
from benchmark.explore_corpus.v6_train_eval import _cand_to_f0_dict
from benchmark.explore_corpus.v7_models import PAGE_STATE_TO_IDX
from engine.element_scorer import ElementScorer
from engine.explore_features import FEATURE_NAMES, ExploreFeaturePageContext, extract_page_features
from engine.explore_features_v2 import V2_FEATURE_NAMES, extract_v2_features

ALL_68_NAMES: list[str] = list(FEATURE_NAMES) + list(V2_FEATURE_NAMES)
V5_ROOT = ROOT / ".data_factory" / "v5"
_GATE_OUTCOMES = frozenset({
    "captcha_gate", "login_gate", "verification_gate", "countdown_wait", "monetized_ad_gate",
})
_NON_PAYLOAD_KINDS = frozenset({"other", "pictures", "checksums", "subtitles", "documents"})


def _mine_real_v5_gate_pages(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Mine genuine V5 gate/waiting hops (never click_error/stopped) with strict manifest split isolation."""
    ent_splits: dict[str, str] = manifest.get("entity_splits") or {}
    ext_blocked: set[str] = set(manifest.get("external_blocked_entities") or [])
    seen: set[tuple[str, int, int]] = set()
    pages: list[dict[str, Any]] = []

    if not V5_ROOT.is_dir():
        return pages

    for p in sorted(V5_ROOT.rglob("*.jsonl")):
        if "lm" in p.parts:
            continue
        for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not ln.strip():
                continue
            try:
                r = json.loads(ln)
            except Exception:
                continue
            if not isinstance(r, dict) or not isinstance(r.get("hops"), list):
                continue
            for h in r["hops"]:
                if not isinstance(h, dict):
                    continue
                out = str(h.get("outcome") or "").lower().strip()
                if out not in _GATE_OUTCOMES:
                    continue
                cands = h.get("candidates")
                if not isinstance(cands, list) or len(cands) < 2 or len(cands) > 400:
                    continue
                url = str(h.get("page_url_redacted") or r.get("start_url_redacted") or "")
                ent = partition_entity(url)
                dom = etld_plus_one(url)
                if not ent:
                    continue
                key = (ent, int(h.get("hop_index") or 0), len(cands))
                if key in seen:
                    continue
                seen.add(key)
                if ent in ent_splits:
                    sp = ent_splits[ent]
                elif ent in ext_blocked or (dom != "github.com" and dom in ext_blocked):
                    sp = "test"
                else:
                    hv = int(hashlib.sha256(f"v7gate:{ent}".encode()).hexdigest()[:8], 16) % 100
                    sp = "train" if hv < 62 else ("cal" if hv < 72 else ("val" if hv < 85 else "test"))
                pages.append({
                    "hop_id": f"v7gate::{ent}::h{key[1]}::n{key[2]}",
                    "url": url,
                    "entity": ent,
                    "root_domain": dom,
                    "split": "test_v5" if sp == "test" else sp,
                    "page_state": "verification_gate",
                    "source": f"real_v5_{out}",
                    "candidates": cands,
                })
    return pages


def load_or_build_v7_cache() -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Load or build 68-feature V7 cache returning (manifest, v5_hops, html_hops, neg_pages)."""
    manifest = load_manifest()
    fp = manifest["fingerprint"]
    cache_npz = V6_DIR / f"v7_tier_s_cache_{fp[:12]}.npz"
    cache_meta = V6_DIR / f"v7_tier_s_cache_{fp[:12]}.json"

    if cache_npz.is_file() and cache_meta.is_file():
        npz = np.load(cache_npz)
        meta = json.loads(cache_meta.read_text(encoding="utf-8"))
        X_all, y_all, st_all, sib_all = npz["X"], npz["y"], npz["state"], npz["sib_mask"]
        v5_hops, html_hops, neg_pages = [], [], []
        for m in meta:
            s, e = m["start"], m["end"]
            row = {**m, "X": X_all[s:e], "y": y_all[s:e], "state": st_all[s:e], "sib_mask": sib_all[s:e]}
            mod = m["modality"]
            if mod == "v5":
                v5_hops.append(row)
            elif mod == "html":
                html_hops.append(row)
            else:
                neg_pages.append(row)
        return manifest, v5_hops, html_hops, neg_pages

    print(f"[v7] Building 68-feature Tier S cache (F0-F6 + S1/S2 + C1 + Page-States) for manifest {fp[:12]}...", flush=True)
    t0 = time.perf_counter()
    from engine import explore_orchestrator as explore

    xs, ys, sts, sibs, metas = [], [], [], [], []
    offset = 0

    # 1. V5 browser hops (answerable = 1)
    raw_v5 = [json.loads(ln) for ln in UNIFIED_JSONL.read_text(encoding="utf-8").splitlines() if ln.strip()]
    for mh in manifest["v5_hops"]:
        r = raw_v5[mh["row_index"]]
        cands = r["candidates"]
        page_url = str(r.get("page_url") or "")
        page_title = str(r.get("page_title") or "")
        f0_in = [_cand_to_f0_dict(c, page_url) for c in cands]
        f0 = extract_page_features(f0_in, ExploreFeaturePageContext(page_title=page_title, source_url=page_url))
        f2 = extract_v2_features(f0_in, page_title=page_title, source_url=page_url, target_os="windows", target_arch="x86_64")
        X = np.nan_to_num(
            np.hstack([np.asarray(f0, dtype=np.float32), np.asarray(f2, dtype=np.float32)]),
            nan=0.0, posinf=3.0, neginf=-3.0,
        )
        n = len(cands)
        state, sib_mask = compute_3state_supervision(
            cands, r.get("positive_indices") or [], r.get("decoy_indices") or [], exhaustive_negatives=False
        )
        y = (state == 1).astype(np.float32)
        n_pos = int(y.sum())
        if n_pos == 0 or n_pos == n:
            continue
        is_col = n_pos >= 2
        pos_role = str(r.get("positive_role") or "payload")
        slice_type = "collection" if is_col else str(r.get("slice_type") or "single_file")
        pstate = "collection" if is_col else ("intermediate_nav" if pos_role == "route_control" else "direct_downloads")
        xs.append(X); ys.append(y); sts.append(state); sibs.append(sib_mask)
        metas.append({
            "modality": "v5",
            "hop_id": mh["hop_id"],
            "record_id": mh["record_id"],
            "hop_index": int(mh["hop_index"]),
            "entity": mh["entity"],
            "root_domain": mh["etld1"],
            "split": mh["split"],
            "slice_type": slice_type,
            "positive_role": pos_role,
            "answerable": 1,
            "page_state": pstate,
            "page_state_idx": PAGE_STATE_TO_IDX[pstate],
            "n_pos": n_pos,
            "n_decoy": int((state == 0).sum()),
            "n_sib_masked": int(sib_mask.sum()),
            "start": offset,
            "end": offset + n,
        })
        offset += n

    # 2. HTML / recorded cases (answerable = 1) + freshly recomputed genuine chrome/nav-only negative pages (answerable = 0)
    cases_by_id = {c["id"]: c for c in gate.load_cases()[0]}
    for mh in manifest["html_cases"]:
        case = cases_by_id.get(mh["case_id"])
        if case is None:
            continue
        if "html" in case:
            url = mh["url"]
            try:
                html = Path(case["html"]).read_text(encoding="utf-8", errors="ignore")
                cleaner = explore._parse_html(html, url)
                raw_elems = list(cleaner.elements)
                page_title = cleaner.page_title or ""
            except Exception:
                continue
        else:
            try:
                page = json.loads(Path(case["recorded"]).read_text(encoding="utf-8"))
                rec = gate._Recorded(page)
                url = page.get("url") or mh["url"]
                raw_elems = list(rec.elements)
                page_title = rec.page_title or ""
            except Exception:
                continue
        if len(raw_elems) < 2 or len(raw_elems) > 400:
            continue

        scored = [ElementScorer.score_element(el, url) for el in raw_elems]
        cands, pos_idxs = [], []
        pat = case.get("right") or ""
        for idx_c, (raw, item) in enumerate(zip(raw_elems, scored)):
            addr = item.target_url or f"button:{item.text}"
            if gate._matches(pat, addr):
                pos_idxs.append(idx_c)
            cands.append({
                "id": item.id,
                "url": item.target_url,
                "text": item.text,
                "host": item.host,
                "filename_hint": item.filename_hint,
                "file_kind": item.file_kind,
                "tag": item.tag,
                "method": item.method,
                "dom_region": getattr(raw, "dom_region", "") or item.dom_region or "",
                "section_heading": getattr(raw, "section_heading", "") or "",
                "element_classes": list(getattr(raw, "element_classes", None) or []),
                "spoiler_depth": int(getattr(raw, "spoiler_depth", 0) or 0),
                "base_score": float(item.score),
                "is_image": bool(getattr(raw, "is_image", False)),
                "is_known_hoster": ElementScorer.is_storage_host(item.host),
                "is_shortlink": bool(item.is_shortlink),
                "size_hint": item.size_hint,
                "is_visible": True,
            })

        n = len(cands)
        n_pos = len(pos_idxs)
        if n_pos == 0 or n_pos == n:
            continue
        plat_key = str(mh.get("platform") or "windows")
        target_os, target_arch = gate.PLATFORMS.get(plat_key, gate.WINDOWS)
        f0 = extract_page_features(cands, {"page_title": page_title, "source_url": url, "viewport_height": 900.0, "page_has_real_downloads": None})
        f2 = extract_v2_features(cands, page_title=page_title, source_url=url, target_os=target_os, target_arch=target_arch)
        X = np.nan_to_num(
            np.hstack([np.asarray(f0, dtype=np.float32), np.asarray(f2, dtype=np.float32)]),
            nan=0.0, posinf=3.0, neginf=-3.0,
        )
        state, sib_mask = compute_3state_supervision(cands, pos_idxs, [], exhaustive_negatives=True)
        y = (state == 1).astype(np.float32)
        pstate = "collection" if n_pos >= 2 else "direct_downloads"
        xs.append(X); ys.append(y); sts.append(state); sibs.append(sib_mask)
        metas.append({
            "modality": "html",
            "hop_id": mh["hop_id"],
            "record_id": mh["hop_id"],
            "hop_index": 0,
            "entity": mh["entity"],
            "root_domain": mh["etld1"],
            "split": mh["split"],
            "platform": plat_key,
            "slice_type": "collection" if n_pos >= 2 else "single_file",
            "positive_role": "payload",
            "answerable": 1,
            "page_state": pstate,
            "page_state_idx": PAGE_STATE_TO_IDX[pstate],
            "n_pos": n_pos,
            "n_decoy": int((state == 0).sum()),
            "n_sib_masked": 0,
            "start": offset,
            "end": offset + n,
        })
        offset += n

        # Clean negative-only page (strictly non-payload chrome/article/doc/image links only,
        # with ALL 68 features freshly recomputed from scratch -> true empty-page distribution!)
        pos_set = set(pos_idxs)
        empty_cands = [
            c for ci, c in enumerate(cands)
            if ci not in pos_set
            and not c["is_known_hoster"]
            and not c["is_shortlink"]
            and c["file_kind"] in _NON_PAYLOAD_KINDS
            and c["base_score"] < 60.0
        ]
        if len(empty_cands) >= 5:
            ef0 = extract_page_features(empty_cands, {"page_title": page_title, "source_url": url, "viewport_height": 900.0, "page_has_real_downloads": False})
            ef2 = extract_v2_features(empty_cands, page_title=page_title, source_url=url, target_os=target_os, target_arch=target_arch)
            eX = np.nan_to_num(
                np.hstack([np.asarray(ef0, dtype=np.float32), np.asarray(ef2, dtype=np.float32)]),
                nan=0.0, posinf=3.0, neginf=-3.0,
            )
            en = len(empty_cands)
            xs.append(eX)
            ys.append(np.zeros(en, dtype=np.float32))
            sts.append(np.zeros(en, dtype=np.int8))
            sibs.append(np.zeros(en, dtype=bool))
            metas.append({
                "modality": "neg_empty",
                "hop_id": f"empty::{mh['hop_id']}",
                "record_id": f"empty::{mh['hop_id']}",
                "hop_index": 0,
                "entity": mh["entity"],
                "root_domain": mh["etld1"],
                "split": mh["split"],
                "slice_type": "empty",
                "positive_role": "none",
                "answerable": 0,
                "page_state": "no_useful_candidate",
                "page_state_idx": PAGE_STATE_TO_IDX["no_useful_candidate"],
                "n_pos": 0,
                "n_decoy": en,
                "n_sib_masked": 0,
                "start": offset,
                "end": offset + en,
            })
            offset += en

    # 3. Real V5 gate/waiting pages (answerable = 0, page_state = verification_gate)
    gate_pages = _mine_real_v5_gate_pages(manifest)
    for gp in gate_pages:
        f0_in = [_cand_to_f0_dict(c, gp["url"]) for c in gp["candidates"]]
        gf0 = extract_page_features(f0_in, ExploreFeaturePageContext(page_title="", source_url=gp["url"]))
        gf2 = extract_v2_features(f0_in, page_title="", source_url=gp["url"], target_os="windows", target_arch="x86_64")
        gX = np.nan_to_num(
            np.hstack([np.asarray(gf0, dtype=np.float32), np.asarray(gf2, dtype=np.float32)]),
            nan=0.0, posinf=3.0, neginf=-3.0,
        )
        gn = len(f0_in)
        xs.append(gX)
        ys.append(np.zeros(gn, dtype=np.float32))
        sts.append(np.zeros(gn, dtype=np.int8))
        sibs.append(np.zeros(gn, dtype=bool))
        metas.append({
            "modality": "neg_gate",
            "hop_id": gp["hop_id"],
            "record_id": gp["hop_id"],
            "hop_index": 0,
            "entity": gp["entity"],
            "root_domain": gp["root_domain"],
            "split": gp["split"],
            "slice_type": "gate",
            "positive_role": "none",
            "answerable": 0,
            "page_state": "verification_gate",
            "page_state_idx": PAGE_STATE_TO_IDX["verification_gate"],
            "n_pos": 0,
            "n_decoy": gn,
            "n_sib_masked": 0,
            "start": offset,
            "end": offset + gn,
        })
        offset += gn

    X_all = np.vstack(xs)
    y_all = np.concatenate(ys)
    st_all = np.concatenate(sts)
    sib_all = np.concatenate(sibs)
    np.savez_compressed(cache_npz, X=X_all, y=y_all, state=st_all, sib_mask=sib_all)
    cache_meta.write_text(json.dumps(metas), encoding="utf-8")
    mod_cnt = Counter(m["modality"] for m in metas)
    st_cnt = Counter(m["page_state"] for m in metas)
    print(f"[v7] Cached {len(metas)} pages ({offset:,} cands, 68 feats) in {time.perf_counter()-t0:.1f}s", flush=True)
    print(f"  Modalities : {dict(mod_cnt)}", flush=True)
    print(f"  Page states: {dict(st_cnt)}", flush=True)
    return load_or_build_v7_cache()


if __name__ == "__main__":
    load_or_build_v7_cache()
