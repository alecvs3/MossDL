"""Unified V6.1 Multi-Modal Trainer for Explore Context Ranking (M1 + M2).

Combines TWO real, strictly domain-disjoint Explore worlds so pure-Rust M1
(Context-GBDT v2) and M2 (Set-Attention Listwise Ranker) generalize to BOTH:
  1. Live browser multi-hop trajectories (V5 shards: buttons, routes, bbox).
  2. Full-HTML / recorded static Explore pages (hard50 + nodesc run through
     the real production DomCleaner + ElementScorer with real page_title,
     full URLs, filename_hint, dom_region, and zero bbox).

Strictly excludes:
  - split5["test"] and ai_train_notice.json (already skipped by load_cases)
  - ranking_gate/kept, release_open, own_open (never reads hidden folders)
  - V6 cal, val, and test_unseen root domains (zero domain leakage)

Applies Host Dropout (p=0.35), Base-Score Dropout (p=0.50), and BBox Dropout
(p=0.35) during training so neither M1 nor M2 blindly copies legacy base_score
or known-hoster flags when encountering unfamiliar sites/hosts.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import importlib.util
PYLIB = ROOT / ".data_factory" / "v5" / "pylib"
if PYLIB.exists() and importlib.util.find_spec("xgboost") is None and str(PYLIB) not in sys.path:
    sys.path.insert(0, str(PYLIB))

import numpy as np
import torch
import xgboost as xgb

from benchmark.explore_corpus import ranking_gate as gate
from benchmark.explore_corpus.v6_train_eval import (
    BASE_SCORE_IDXS,
    SetAttentionRanker,
    evaluate_scores,
    export_xgb_to_mossdl_json,
    fit_meta_and_platt,
    predict_m2,
    train_m2_set_ranker,
)
from benchmark.explore_corpus.v6_eval_m3 import export_m2_to_rust_json
from engine.dom_cleaner import CleanedElement
from engine.element_scorer import ElementScorer
from engine.explore_features import FEATURE_NAMES, extract_page_features
from engine.explore_features_v2 import V2_FEATURE_NAMES, extract_v2_features

V6_DIR = ROOT / ".data_factory" / "v6"
RUST_DIR = ROOT / "src-tauri" / "crates" / "transfer-core" / "src" / "transfer_core"
ALL_FEATURE_NAMES = list(FEATURE_NAMES) + list(V2_FEATURE_NAMES)
HOST_IDXS = (FEATURE_NAMES.index("is_known_hoster"),)
BBOX_IDXS = (4, 14)  # area_ratio_to_median, above_fold


def _root_domain(url: str) -> str:
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower().strip(".")
    except Exception:
        host = ""
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def _domain_bucket(domain: str) -> str:
    h = int(hashlib.sha256(f"v62:{domain}".encode("utf-8")).hexdigest()[:8], 16) % 100
    if h < 66:
        return "train"
    if h < 76:
        return "val"
    if h < 85:
        return "cal"
    return "test_html"


def _load_open_eval_domains() -> set[str]:
    """Exclude release_open, own_open, and kept domains from HTML training."""
    blocked: set[str] = set()
    for folder in ("release_open", "own_open", "kept"):
        d = gate.OUT / folder
        if not d.exists():
            continue
        for f in d.glob("*/case.json"):
            try:
                c = json.loads(f.read_text(encoding="utf-8"))
                u = c.get("url") or ""
                if u:
                    blocked.add(_root_domain(u))
            except Exception:
                pass
    return blocked


def _build_html_hops(blocked_domains: set[str]) -> list[dict[str, Any]]:
    """Build real full-HTML / recorded Explore pages with exact DomCleaner + ElementScorer features."""
    cache_path = V6_DIR / "v61_html_hops_cache.npz"
    meta_path = V6_DIR / "v61_html_hops_meta.json"
    if cache_path.exists() and meta_path.exists():
        print(f"[v6.1] Loading cached HTML pages from {cache_path}")
        npz = np.load(cache_path)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        X_all, y_all = npz["X"], npz["y"]
        out = []
        for m in meta:
            s, e = m["start"], m["end"]
            m2 = dict(m)
            m2["X"] = X_all[s:e]
            m2["y"] = y_all[s:e].astype(np.float32)
            out.append(m2)
        return out

    from engine import explore_orchestrator as explore

    cases, _, _ = gate.load_cases()
    # Deduplicate by (root_domain, url) so one site doesn't repeat 9 times across folders
    seen_url: set[str] = set()
    rows_X: list[np.ndarray] = []
    rows_y: list[np.ndarray] = []
    meta_list: list[dict[str, Any]] = []
    offset = 0
    skipped_blocked = skipped_no_pos = 0

    for case in cases:
        cid = case["id"]
        if cid.startswith("kept/"):
            continue
        if "html" in case:
            url = case["url"]
            dom = _root_domain(url)
            if not dom or dom in blocked_domains or url in seen_url:
                skipped_blocked += 1
                continue
            seen_url.add(url)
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
            except Exception:
                continue
            url = page.get("url") or ""
            dom = _root_domain(url)
            if not dom or dom in blocked_domains or url in seen_url:
                skipped_blocked += 1
                continue
            seen_url.add(url)
            rec = gate._Recorded(page)
            raw_elems = list(rec.elements)
            page_title = rec.page_title or ""

        if len(raw_elems) < 2 or len(raw_elems) > 400:
            continue

        # Run real ElementScorer.score_element (pre-structural base_score!) so features match serve time
        scored = [ElementScorer.score_element(el, url) for el in raw_elems]
        cands: list[dict[str, Any]] = []
        y_list: list[int] = []
        pat = case.get("right") or ""
        for raw, item in zip(raw_elems, scored):
            addr = item.target_url or f"button:{item.text}"
            is_pos = 1 if gate._matches(pat, addr) else 0
            y_list.append(is_pos)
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

        n_pos = sum(y_list)
        if n_pos == 0 or n_pos == len(y_list):
            skipped_no_pos += 1
            continue

        ctx = {
            "page_title": page_title,
            "source_url": url,
            "viewport_height": 900.0,
            "page_has_real_downloads": None,
        }
        f0 = extract_page_features(cands, ctx)
        f2 = extract_v2_features(cands, source_url=url, page_title=page_title)
        X = np.hstack([np.asarray(f0, dtype=np.float32), np.asarray(f2, dtype=np.float32)])
        y = np.asarray(y_list, dtype=np.int64)
        rows_X.append(X)
        rows_y.append(y)
        n = len(y)
        is_col = n_pos >= 2
        slice_name = "collection" if is_col else "single_file"
        meta_list.append({
            "hop_id": f"html::{cid}",
            "split": _domain_bucket(dom),
            "root_domain": dom,
            "slice": slice_name,
            "positive_role": "payload",
            "is_collection": is_col,
            "n_cands": n,
            "n_pos": n_pos,
            "start": offset,
            "end": offset + n,
        })
        offset += n

    print(f"[v6.1] Built {len(meta_list)} deduplicated real HTML pages ({offset} cands; skipped_blocked={skipped_blocked}, no_pos={skipped_no_pos})")
    X_all = np.vstack(rows_X)
    y_all = np.concatenate(rows_y)
    np.savez_compressed(cache_path, X=X_all, y=y_all)
    meta_path.write_text(json.dumps(meta_list), encoding="utf-8")
    out = []
    for m in meta_list:
        s, e = m["start"], m["end"]
        m2 = dict(m)
        m2["X"] = X_all[s:e]
        m2["y"] = y_all[s:e]
        out.append(m2)
    return out


def _augment_dropout(hops: list[dict[str, Any]], seed: int = 42) -> list[dict[str, Any]]:
    """Create regularized training view with Host, Base-Score, and BBox dropout."""
    rng = np.random.default_rng(seed)
    out = []
    for h in hops:
        # Original view
        out.append(h)
        # Regularized dropout view: drops base_score (p=0.65), hoster (p=0.50), bbox (p=0.45)
        X2 = h["X"].copy()
        if rng.random() < 0.65:
            X2[:, BASE_SCORE_IDXS] = 0.0
        if rng.random() < 0.50:
            X2[:, HOST_IDXS] = 0.0
        if rng.random() < 0.45:
            X2[:, 4] = 1.0  # area_ratio_to_median = 1.0 (static HTML default)
            X2[:, 14] = 0.0  # above_fold = 0.0
        out.append({**h, "X": X2})
    return out


def _apply_stress(hops: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    if mode == "normal":
        return hops
    out = []
    for h in hops:
        X = h["X"].copy()
        if mode == "host_blind":
            X[:, HOST_IDXS] = 0.0
        elif mode == "base_blind":
            X[:, BASE_SCORE_IDXS] = 0.0
        out.append({**h, "X": X})
    return out


def _round_obj(x: Any, ndigits: int = 5) -> Any:
    if isinstance(x, float):
        return round(x, ndigits)
    if isinstance(x, list):
        return [_round_obj(v, ndigits) for v in x]
    if isinstance(x, dict):
        return {k: _round_obj(v, ndigits) for k, v in x.items()}
    return x


def main() -> None:
    t0 = time.perf_counter()
    # 1. Load V5 trajectory hops (already cached)
    v5_npz = np.load(V6_DIR / "v6_features_cache.npz")
    v5_meta = json.loads((V6_DIR / "v6_features_meta.json").read_text(encoding="utf-8"))
    X_v5, y_v5 = v5_npz["X"], v5_npz["y"]
    v5_hops = []
    for m in v5_meta:
        s, e = m["start"], m["end"]
        v5_hops.append({**m, "X": X_v5[s:e], "y": y_v5[s:e]})

    v5_train = [h for h in v5_hops if h["split"] == "train"]
    v5_cal = [h for h in v5_hops if h["split"] == "cal"]
    v5_val = [h for h in v5_hops if h["split"] == "val"]
    v5_test = [h for h in v5_hops if h["split"] == "test_unseen"]

    # Block ALL V5 cal/val/test_unseen domains + open eval domains from HTML pages
    blocked = _load_open_eval_domains()
    for h in v5_cal + v5_val + v5_test:
        dom = h.get("root_domain") or h.get("domain") or ""
        if dom:
            blocked.add(dom)

    html_hops = _build_html_hops(blocked)
    v5_train_doms = {h.get("root_domain") or h.get("domain") or "" for h in v5_train}
    for h in html_hops:
        if "slice_type" not in h:
            h["slice_type"] = h.get("slice", "single_file")
        dom = h["root_domain"]
        # Re-assign strictly disjoint 4-way split (train/val/cal/test_html)
        h["split"] = "train" if dom in v5_train_doms else _domain_bucket(dom)
    html_train = [h for h in html_hops if h["split"] == "train"]
    html_val = [h for h in html_hops if h["split"] == "val"]
    html_cal = [h for h in html_hops if h["split"] == "cal"]
    html_test = [h for h in html_hops if h["split"] == "test_html"]

    print(
        f"[v6.2] Splits | V5: train={len(v5_train)} val={len(v5_val)} cal={len(v5_cal)} test={len(v5_test)}"
        f" | HTML: train={len(html_train)} val={len(html_val)} cal={len(html_cal)} test={len(html_test)}",
        flush=True,
    )

    # Assert strict 4-way zero domain leakage across train, val, cal, and test
    split_doms = {
        "train": {h.get("root_domain") or h.get("domain") or "" for h in v5_train + html_train} - {""},
        "val": {h.get("root_domain") or h.get("domain") or "" for h in v5_val + html_val} - {""},
        "cal": {h.get("root_domain") or h.get("domain") or "" for h in v5_cal + html_cal} - {""},
        "test": {h.get("root_domain") or h.get("domain") or "" for h in v5_test + html_test} - {""},
    }
    for a, b in [("train", "val"), ("train", "cal"), ("train", "test"), ("val", "cal"), ("val", "test"), ("cal", "test")]:
        ov = split_doms[a] & split_doms[b]
        assert not ov, f"Domain leakage between {a} and {b}: {list(ov)[:5]}"

    # Combine training sets with balanced dropout augmentation
    train_aug = _augment_dropout(v5_train + html_train, seed=42)
    val_all = v5_val + html_val
    cal_all = v5_cal + html_cal

    # 2. Train M1 (Context-GBDT v2, 54 features, pairwise ranking with dropout)
    print(f"[v6.1] Training M1 (Context-GBDT v2, 54 feats) on {len(train_aug)} augmented pages...")
    X_tr = np.vstack([h["X"] for h in train_aug])
    y_tr = np.concatenate([h["y"] for h in train_aug])
    g_tr = [len(h["y"]) for h in train_aug]
    w_tr = [1.0 / max(1, h["n_pos"]) for h in train_aug]

    X_va = np.vstack([h["X"] for h in val_all])
    y_va = np.concatenate([h["y"] for h in val_all])
    g_va = [len(h["y"]) for h in val_all]

    dtr = xgb.DMatrix(X_tr, label=y_tr, feature_names=ALL_FEATURE_NAMES)
    dtr.set_group(g_tr)
    dtr.set_weight(w_tr)
    dva = xgb.DMatrix(X_va, label=y_va, feature_names=ALL_FEATURE_NAMES)
    dva.set_group(g_va)

    m1 = xgb.train(
        {
            "objective": "rank:pairwise",
            "eval_metric": "ndcg@10",
            "tree_method": "hist",
            "max_depth": 4,
            "eta": 0.05,
            "subsample": 0.8,
            "colsample_bytree": 0.75,
            "min_child_weight": 5.0,
            "reg_lambda": 4.0,
            "reg_alpha": 0.5,
            "seed": 42,
            "nthread": 8,
        },
        dtr,
        num_boost_round=150,
        verbose_eval=False,
    )
    best_nt = 140
    best_vn = -1.0
    for nt in (100, 120, 140, 150):
        X_va_f = X_va.astype(np.float32, copy=False)
        p_va = m1.inplace_predict(X_va_f, iteration_range=(0, nt))
        va_slices, off = [], 0
        for h in val_all:
            n = len(h["y"])
            va_slices.append(p_va[off : off + n])
            off += n
        vn = evaluate_scores(val_all, va_slices)["ndcg10"]
        if vn > best_vn:
            best_vn, best_nt = vn, nt
    print(f"[v6.2] M1 selected {best_nt} trees on strict val_all (val_ndcg@10={best_vn:.2f}%)", flush=True)

    def pred_m1(hops: list[dict[str, Any]]) -> list[np.ndarray]:
        """Single stacked inplace_predict call + slice by page offsets (zero per-page DMatrix overhead)."""
        if not hops:
            return []
        X_cat = np.vstack([h["X"] for h in hops]).astype(np.float32, copy=False)
        preds_all = m1.inplace_predict(X_cat, iteration_range=(0, best_nt))
        out = []
        off = 0
        for h in hops:
            n = len(h["y"])
            out.append(preds_all[off : off + n].astype(np.float32, copy=False))
            off += n
        return out

    # 3. Train M2 (Set-Attention 40K params, 54 features) using capped-N length-bucketed batches
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    if device.type == "cpu":
        torch.set_num_threads(min(4, max(1, torch.get_num_threads())))
    m2_pages = v5_train + html_train
    MAX_TRAIN_N = 256  # cap huge pages (up to 2,070 cands) during training to avoid O(N^2) blowup
    print(
        f"[v6.2] Training M2 (batched, max_n={MAX_TRAIN_N}, device={device.type}, threads={torch.get_num_threads()}, 54 feats)"
        f" on {len(m2_pages)} pages x up to 24 epochs...",
        flush=True,
    )
    t_m2 = time.perf_counter()
    torch.manual_seed(42)
    rng = np.random.default_rng(42)
    tr_concat = np.vstack([h["X"] for h in m2_pages])
    mean = tr_concat.mean(axis=0).astype(np.float32)
    std = np.where(tr_concat.std(axis=0) < 1e-5, 1.0, tr_concat.std(axis=0)).astype(np.float32)

    # Pre-convert per-page arrays and precompute pos/neg indices once
    pre_X = [h["X"].astype(np.float32, copy=False) for h in m2_pages]
    pre_y = [h["y"].astype(np.float32, copy=False) for h in m2_pages]
    pre_pos = [np.where(y > 0.5)[0] for y in pre_y]
    pre_neg = [np.where(y <= 0.5)[0] for y in pre_y]
    pre_eff_len = [min(len(y), max(MAX_TRAIN_N, len(p) + 1)) for y, p in zip(pre_y, pre_pos)]
    pre_role_cls = [1 if h.get("positive_role") == "payload" else 2 for h in m2_pages]
    pre_is_col = [h.get("slice_type") == "collection" for h in m2_pages]
    sorted_by_len = np.argsort(pre_eff_len)

    @torch.inference_mode()
    def pred_m2_batched(hops: list[dict[str, Any]]) -> list[np.ndarray]:
        """Length-bucketed batched M2 inference (eliminates per-page Python/PyTorch overhead)."""
        if not hops:
            return []
        m2_net.eval()
        out: list[np.ndarray] = [np.empty(0, dtype=np.float32)] * len(hops)
        order = np.argsort([len(h["y"]) for h in hops])
        cur: list[int] = []
        batches: list[list[int]] = []
        for idx_val in order:
            hi = int(idx_val)
            n = len(hops[hi]["y"])
            max_b = 32 if n <= 128 else (16 if n <= 256 else (4 if n <= 512 else 1))
            if cur and (len(cur) >= max_b or len(hops[cur[0]]["y"]) * 1.6 < n):
                batches.append(cur)
                cur = []
            cur.append(hi)
            if len(cur) >= max_b:
                batches.append(cur)
                cur = []
        if cur:
            batches.append(cur)

        for idxs in batches:
            B = len(idxs)
            lens = [len(hops[i]["y"]) for i in idxs]
            max_n = max(lens)
            x_pad = np.zeros((B, max_n, 54), dtype=np.float32)
            pad_mask = np.ones((B, max_n), dtype=bool)
            for row_i, hi in enumerate(idxs):
                n = lens[row_i]
                X = hops[hi]["X"].astype(np.float32, copy=False)
                x_pad[row_i, :n] = np.clip((X - mean) / std, -5.0, 5.0)
                pad_mask[row_i, :n] = False
            xt = torch.from_numpy(x_pad).to(device)
            mt = torch.from_numpy(pad_mask).to(device)
            if B == 1:
                rank_b, role_b, col_b = m2_net(xt)
                role_pos = torch.maximum(role_b[:, 1], role_b[:, 2]) - role_b[:, 0]
                comb = (rank_b + 0.25 * role_pos + 0.10 * col_b).cpu().numpy().astype(np.float32)
                out[idxs[0]] = comb
            else:
                rank_b, role_b, col_b = m2_net(xt, key_padding_mask=mt)
                role_pos = torch.maximum(role_b[:, :, 1], role_b[:, :, 2]) - role_b[:, :, 0]
                comb_b = (rank_b + 0.25 * role_pos + 0.10 * col_b).cpu().numpy().astype(np.float32)
                for row_i, hi in enumerate(idxs):
                    out[hi] = comb_b[row_i, : lens[row_i]].copy()
        return out

    m2_net = SetAttentionRanker(in_dim=54, d_model=48, n_heads=4).to(device)
    opt = torch.optim.AdamW(m2_net.parameters(), lr=4.0e-3, weight_decay=1e-2)
    best_ndcg = -1.0
    best_state = None
    no_improve_checks = 0
    # Build tight length-bucketed mini-batches using capped lengths (all pages <= 256 -> fast B=32/16)
    base_batches: list[list[int]] = []
    cur_batch: list[int] = []
    for idx_val in sorted_by_len:
        pi = int(idx_val)
        n = pre_eff_len[pi]
        max_b = 32 if n <= 128 else 16
        if cur_batch and (len(cur_batch) >= max_b or pre_eff_len[cur_batch[0]] * 1.5 < n):
            base_batches.append(cur_batch)
            cur_batch = []
        cur_batch.append(pi)
        if len(cur_batch) >= max_b:
            base_batches.append(cur_batch)
            cur_batch = []
    if cur_batch:
        base_batches.append(cur_batch)

    for ep in range(24):
        m2_net.train()
        b_order = rng.permutation(len(base_batches))
        for bi in b_order:
            idxs = base_batches[int(bi)]
            B = len(idxs)
            sampled_X: list[np.ndarray] = []
            sampled_y: list[np.ndarray] = []
            lens: list[int] = []
            for page_i in idxs:
                p_idx = int(page_i)
                X_full = pre_X[p_idx]
                y_full = pre_y[p_idx]
                if len(y_full) > MAX_TRAIN_N and len(pre_pos[p_idx]) > 0 and len(pre_neg[p_idx]) > 0:
                    pos_i = pre_pos[p_idx]
                    neg_i = pre_neg[p_idx]
                    n_keep_neg = max(1, MAX_TRAIN_N - len(pos_i))
                    if len(neg_i) > n_keep_neg:
                        keep_neg = rng.choice(neg_i, size=n_keep_neg, replace=False)
                        keep = np.sort(np.concatenate([pos_i, keep_neg]))
                        X = X_full[keep].copy()
                        y_sub = y_full[keep]
                    else:
                        X = X_full.copy()
                        y_sub = y_full
                else:
                    X = X_full.copy()
                    y_sub = y_full
                if rng.random() < 0.55:
                    X[:, BASE_SCORE_IDXS] = 0.0
                if rng.random() < 0.45:
                    X[:, HOST_IDXS] = 0.0
                if rng.random() < 0.40:
                    X[:, 4] = 1.0
                    X[:, 14] = 0.0
                sampled_X.append(np.clip((X - mean) / std, -5.0, 5.0))
                sampled_y.append(y_sub)
                lens.append(len(y_sub))

            max_n = max(lens)
            x_pad = np.zeros((B, max_n, 54), dtype=np.float32)
            pad_mask = np.ones((B, max_n), dtype=bool)  # True = padded/ignored
            for row_i in range(B):
                n = lens[row_i]
                x_pad[row_i, :n] = sampled_X[row_i]
                pad_mask[row_i, :n] = False

            opt.zero_grad(set_to_none=True)
            rank_b, role_b, col_b = m2_net(
                torch.from_numpy(x_pad).to(device),
                key_padding_mask=torch.from_numpy(pad_mask).to(device),
            )

            batch_loss = torch.tensor(0.0, device=device)
            valid_pages = 0
            for row_i, page_i in enumerate(idxs):
                p_idx = int(page_i)
                n = lens[row_i]
                yt = torch.from_numpy(sampled_y[row_i]).to(device)
                pos_idx = torch.where(yt > 0.5)[0]
                neg_idx = torch.where(yt < 0.5)[0]
                if len(pos_idx) == 0 or len(neg_idx) == 0:
                    continue
                r = rank_b[row_i, :n]
                role = role_b[row_i, :n]
                col = col_b[row_i, :n]
                diff = r[pos_idx].unsqueeze(1) - r[neg_idx].unsqueeze(0)
                loss_rank = torch.nn.functional.softplus(-diff).mean()
                role_tgt = torch.zeros(n, dtype=torch.long, device=device)
                role_tgt[pos_idx] = pre_role_cls[p_idx]
                loss_role = torch.nn.functional.cross_entropy(role, role_tgt)
                col_tgt = yt if pre_is_col[p_idx] else torch.zeros_like(yt)
                loss_col = torch.nn.functional.binary_cross_entropy_with_logits(col, col_tgt)
                batch_loss = batch_loss + (loss_rank + 0.30 * loss_role + 0.15 * loss_col)
                valid_pages += 1

            if valid_pages > 0:
                (batch_loss / valid_pages).backward()
                torch.nn.utils.clip_grad_norm_(m2_net.parameters(), 2.0)
                opt.step()

        # Validate every 2 epochs (plus epoch 1 and final epoch) with early stopping
        if ep == 0 or (ep + 1) % 2 == 0 or ep == 23:
            val_preds = pred_m2_batched(val_all)
            val_ndcg = evaluate_scores(val_all, val_preds)["ndcg10"]
            if val_ndcg > best_ndcg:
                best_ndcg = val_ndcg
                best_state = {k: v.detach().cpu().clone() for k, v in m2_net.state_dict().items()}
                no_improve_checks = 0
            else:
                no_improve_checks += 1
            if (ep + 1) % 6 == 0 or ep == 0:
                print(
                    f"  [M2] epoch {ep+1:2d}/24 val_ndcg@10={val_ndcg:.2f}% (best={best_ndcg:.2f}%, {time.perf_counter()-t_m2:.1f}s)",
                    flush=True,
                )
            if ep >= 9 and no_improve_checks >= 4:
                print(f"  [M2] early stop at epoch {ep+1}/24 (best={best_ndcg:.2f}%, {time.perf_counter()-t_m2:.1f}s)", flush=True)
                break
    if best_state is not None:
        m2_net.load_state_dict(best_state)
    m2_net.to(device)
    torch.save({"state_dict": {k: v.cpu() for k, v in m2_net.state_dict().items()}, "mean": mean, "std": std}, V6_DIR / "m2_set_ranker_v61.pt")

    # 4. Calibrate MetaCombiner on strictly held-out `cal_all` (balanced per-page Platt)
    m1_cal = pred_m1(cal_all)
    m2_cal = pred_m2_batched(cal_all)
    cal_raw = fit_meta_and_platt(cal_all, m1_cal, m2_cal)
    alpha_m1 = cal_raw["alpha_m1"]
    from scipy.optimize import minimize
    z_list, y_list, w_list = [], [], []
    for h, s1, s2 in zip(cal_all, m1_cal, m2_cal):
        z = alpha_m1 * s1 + (1.0 - alpha_m1) * s2
        y = h["y"].astype(np.float64)
        n_pos = max(1.0, float((y > 0.5).sum()))
        n_neg = max(1.0, float((y < 0.5).sum()))
        z_list.append(z); y_list.append(y); w_list.append(np.where(y > 0.5, 0.5 / n_pos, 0.5 / n_neg))
    z_c, y_c, w_c = np.concatenate(z_list), np.concatenate(y_list), np.concatenate(w_list)
    res_bal = minimize(
        lambda p: float(np.sum(w_c * (np.logaddexp(0.0, np.clip(p[0] * z_c + p[1], -30.0, 30.0)) - y_c * np.clip(p[0] * z_c + p[1], -30.0, 30.0))) / np.sum(w_c)) + 1e-4 * (p[0] ** 2 + p[1] ** 2),
        x0=np.array([1.0, 1.0]),
        method="BFGS",
    )
    cal_cfg = {"alpha_m1": alpha_m1, "platt_a": round(float(res_bal.x[0]), 5), "platt_b": round(float(res_bal.x[1]), 5)}
    print(f"[v6.1] Calibrated balanced MetaCombiner on cal_all ({len(cal_all)} pages): {cal_cfg} (raw_platt={cal_raw})", flush=True)

    # 5. Evaluate across BOTH test suites & ALL 3 stress tests
    report: dict[str, Any] = {"cal": cal_cfg, "m1_trees": int(best_nt)}
    for suite_name, suite_hops in [("v5_test_unseen", v5_test), ("html_test_unseen", html_test)]:
        report[suite_name] = {}
        # Legacy base_score baseline
        leg = [h["X"][:, 0] for h in suite_hops]
        report[suite_name]["legacy_rules"] = evaluate_scores(suite_hops, leg)
        for stress in ("normal", "host_blind", "base_blind"):
            sh = _apply_stress(suite_hops, stress)
            p1 = pred_m1(sh)
            p2 = pred_m2_batched(sh)
            comb = [cal_cfg["alpha_m1"] * a + (1.0 - cal_cfg["alpha_m1"]) * b for a, b in zip(p1, p2)]
            probs = [1.0 / (1.0 + np.exp(-np.clip(cal_cfg["platt_a"] * z + cal_cfg["platt_b"], -30.0, 30.0))) for z in comb]
            if stress == "normal":
                report[suite_name]["m1_normal"] = evaluate_scores(sh, p1)
                report[suite_name]["m2_normal"] = evaluate_scores(sh, p2)
            report[suite_name][f"m1_m2_{stress}"] = evaluate_scores(sh, comb, probs_list=probs if stress == "normal" else None)

    (V6_DIR / "v61_unified_scoreboard.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    # 6. Export compact pure-Rust JSON models directly to transfer-core
    m1_tmp = V6_DIR / "m1_context_gbdt_v61.json"
    export_xgb_to_mossdl_json(m1[:best_nt], ALL_FEATURE_NAMES, m1_tmp)
    m1_art = json.loads(m1_tmp.read_text(encoding="utf-8"))
    m1_art["version"] = 2
    p1_out = RUST_DIR / "explore_m1_v2_model.json"
    p1_out.write_text(json.dumps(_round_obj(m1_art, 5), separators=(",", ":")), encoding="utf-8")

    m2_tmp = V6_DIR / "m2_set_ranker_v61.json"
    export_m2_to_rust_json(m2_net, mean, std, ALL_FEATURE_NAMES, m2_tmp)
    m2_art = json.loads(m2_tmp.read_text(encoding="utf-8"))
    m2_art["meta_combiner"] = _round_obj(cal_cfg, 5)
    p2_out = RUST_DIR / "explore_m2_set_model.json"
    p2_out.write_text(json.dumps(_round_obj(m2_art, 5), separators=(",", ":")), encoding="utf-8")

    print(f"\n[v6.1] Exported Rust models in {time.perf_counter() - t0:.1f}s:")
    print(f"  {p1_out.name}: {p1_out.stat().st_size:,} bytes")
    print(f"  {p2_out.name}: {p2_out.stat().st_size:,} bytes")
    print("\n=== V6.1 UNIFIED SCOREBOARD ===")
    for suite in ("v5_test_unseen", "html_test_unseen"):
        print(f"\n--- {suite} ---")
        for k, v in report[suite].items():
            ece = f" ECE={v['ece']:.4f}" if v.get("ece") is not None else ""
            print(f"  {k:20s}: Top1={v['top1']:5.2f}%  NDCG@10={v['ndcg10']:5.2f}%  ColRec={v['collection_recall']:5.2f}%{ece}")


if __name__ == "__main__":
    main()
