"""Explore V6.3 Frozen-Manifest Ablation Runner (Phases 0, 2 & 3).

Strictly consumes `.data_factory/v6/v6_manifest.json` (zero trajectory/domain/external leakage)
and evaluates with 3-state supervision (y in {1, 0, -1}) + sibling-masked PU weighting and
domain-clustered 95% paired bootstrap CIs across 3 seeds.

Experiments:
  --exp pu      : Phase 0 supervision integrity (w_pu in {1.0, 0.35, 0.15, 0.05, 0.0} + sibling mask)
  --exp feat    : Phase 2 additive features (S0 54 -> +F6 60 -> +S1/S2 64 -> +rank:ndcg)
  --exp isab    : Phase 3 unconfounded 2x2 ISAB ablation (Full/ISAB x 256/All, M in {8, 16, 32})
  --exp all     : Run all three sequentially
"""
from __future__ import annotations

import argparse
import json
import sys
import time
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
import torch
import xgboost as xgb

from benchmark.explore_corpus import ranking_gate as gate
from benchmark.explore_corpus.v6_isab import ISABSetRanker, export_isab_to_rust_json
from benchmark.explore_corpus.v6_manifest import (
    UNIFIED_JSONL,
    V6_DIR,
    compute_3state_supervision,
    load_manifest,
    paired_domain_bootstrap,
)
from benchmark.explore_corpus.v6_train_eval import (
    BASE_SCORE_IDXS,
    SetAttentionRanker,
    _cand_to_f0_dict,
    evaluate_scores,
)
from engine.element_scorer import ElementScorer
from engine.explore_features import FEATURE_NAMES, ExploreFeaturePageContext, extract_page_features
from engine.explore_features_v2 import V2_FEATURE_NAMES, extract_v2_features

ALL_64_NAMES: list[str] = list(FEATURE_NAMES) + list(V2_FEATURE_NAMES)
HOST_IDXS = (FEATURE_NAMES.index("is_known_hoster"),)
SEEDS = (42, 1337, 2026)

IDX_S0_54 = tuple(range(54))
IDX_F6_60 = tuple(range(60))
IDX_ALL_64 = tuple(range(64))


def _load_or_build_v63_cache() -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    manifest = load_manifest()
    fp = manifest["fingerprint"]
    cache_npz = V6_DIR / f"v63b_cache_{fp[:12]}.npz"
    cache_meta = V6_DIR / f"v63b_cache_{fp[:12]}.json"

    if cache_npz.is_file() and cache_meta.is_file():
        npz = np.load(cache_npz)
        meta = json.loads(cache_meta.read_text(encoding="utf-8"))
        X_all, y_all, st_all, sib_all = npz["X"], npz["y"], npz["state"], npz["sib_mask"]
        v5_hops, html_hops = [], []
        for m in meta:
            s, e = m["start"], m["end"]
            row = {
                **m,
                "X": X_all[s:e],
                "y": y_all[s:e],
                "state": st_all[s:e],
                "sib_mask": sib_all[s:e],
            }
            if m["modality"] == "v5":
                v5_hops.append(row)
            else:
                html_hops.append(row)
        return manifest, v5_hops, html_hops

    print(f"[v6.3] Building 64-feature cache for frozen manifest {fp[:12]}...", flush=True)
    t0 = time.perf_counter()
    xs, ys, sts, sibs, metas = [], [], [], [], []
    offset = 0

    # 1. V5 browser hops
    raw_v5 = [json.loads(ln) for ln in UNIFIED_JSONL.read_text(encoding="utf-8").splitlines() if ln.strip()]
    for mh in manifest["v5_hops"]:
        r = raw_v5[mh["row_index"]]
        cands = r["candidates"]
        page_url = str(r.get("page_url") or "")
        page_title = str(r.get("page_title") or "")
        f0_in = [_cand_to_f0_dict(c, page_url) for c in cands]
        f0 = extract_page_features(f0_in, ExploreFeaturePageContext(page_title=page_title, source_url=page_url))
        f2 = extract_v2_features(f0_in, page_title=page_title, source_url=page_url, target_os="windows")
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
        slice_type = "collection" if is_col else str(r.get("slice_type") or "single_file")
        xs.append(X); ys.append(y); sts.append(state); sibs.append(sib_mask)
        metas.append({
            "modality": "v5",
            "hop_id": mh["hop_id"],
            "record_id": mh["record_id"],
            "entity": mh["entity"],
            "root_domain": mh["etld1"],
            "split": mh["split"],
            "slice_type": slice_type,
            "positive_role": str(r.get("positive_role") or "payload"),
            "n_pos": n_pos,
            "n_decoy": int((state == 0).sum()),
            "n_sib_masked": int(sib_mask.sum()),
            "start": offset,
            "end": offset + n,
        })
        offset += n

    # 2. HTML / recorded cases (with exact per-case target platform!)
    from engine import explore_orchestrator as explore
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
        xs.append(X); ys.append(y); sts.append(state); sibs.append(sib_mask)
        metas.append({
            "modality": "html",
            "hop_id": mh["hop_id"],
            "record_id": mh["hop_id"],
            "entity": mh["entity"],
            "root_domain": mh["etld1"],
            "split": mh["split"],
            "platform": target_os,
            "slice_type": "collection" if n_pos >= 2 else "single_file",
            "positive_role": "payload",
            "n_pos": n_pos,
            "n_decoy": int((state == 0).sum()),
            "n_sib_masked": 0,
            "start": offset,
            "end": offset + n,
        })
        offset += n

    X_all = np.vstack(xs)
    y_all = np.concatenate(ys)
    st_all = np.concatenate(sts)
    sib_all = np.concatenate(sibs)
    np.savez_compressed(cache_npz, X=X_all, y=y_all, state=st_all, sib_mask=sib_all)
    cache_meta.write_text(json.dumps(metas), encoding="utf-8")
    print(f"[v6.3] Cached {len(metas)} pages ({offset:,} cands, 64 feats) in {time.perf_counter()-t0:.1f}s", flush=True)
    return _load_or_build_v63_cache()


def _train_m1(
    train_hops: list[dict[str, Any]],
    val_hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    *,
    objective: str = "rank:pairwise",
    w_pu: float = 0.15,
    mask_siblings: bool = True,
    seed: int = 42,
) -> tuple[xgb.Booster, int]:
    """Train M1 GBDT with dropout augmentation and 3-state sibling-masked PU sample filtering."""
    rng = np.random.default_rng(seed)
    tr_xs, tr_ys, tr_gs, tr_ws = [], [], [], []
    for h in train_hops:
        X_full = h["X"][:, feat_idxs]
        y_full = h["y"]
        st = h["state"]
        sib = h["sib_mask"]
        is_v5 = h["modality"] == "v5"

        # Filter candidates according to 3-state supervision policy
        keep = np.ones(len(y_full), dtype=bool)
        if is_v5:
            if mask_siblings:
                keep &= ~sib
            if w_pu <= 0.0:
                keep &= (st >= 0)  # only verified pos (1) and verified decoy (0)
        if keep.sum() < 2:
            continue
        yk = y_full[keep]
        if yk.sum() <= 0 or yk.sum() >= len(yk):
            continue

        # For XGBoost group weight: give full weight to exhaustive/decoy pages, scaled PU weight to unknown-only V5 pages
        has_verified_neg = bool((st[keep] == 0).any())
        page_w = 1.0 if (not is_v5 or has_verified_neg or w_pu >= 1.0) else max(0.05, w_pu)
        page_w = page_w / max(1.0, float(yk.sum()))

        # Original + dropout view
        for aug in (False, True):
            X_cur = X_full[keep].copy()
            if aug:
                if rng.random() < 0.65:
                    X_cur[:, BASE_SCORE_IDXS] = 0.0
                if rng.random() < 0.50:
                    X_cur[:, HOST_IDXS] = 0.0
                if rng.random() < 0.45:
                    X_cur[:, 4] = 1.0
                    X_cur[:, 14] = 0.0
            tr_xs.append(X_cur)
            tr_ys.append(yk)
            tr_gs.append(len(yk))
            tr_ws.append(page_w)

    dtr = xgb.DMatrix(np.vstack(tr_xs), label=np.concatenate(tr_ys))
    dtr.set_group(tr_gs)
    dtr.set_weight(tr_ws)

    params = {
        "objective": objective,
        "eval_metric": "ndcg@10",
        "tree_method": "hist",
        "max_depth": 4,
        "eta": 0.05,
        "subsample": 0.8,
        "colsample_bytree": 0.75,
        "min_child_weight": 5.0,
        "reg_lambda": 4.0,
        "reg_alpha": 0.5,
        "seed": seed,
        "nthread": 8,
    }
    m1 = xgb.train(params, dtr, num_boost_round=160, verbose_eval=False)

    X_va = np.vstack([h["X"][:, feat_idxs] for h in val_hops]).astype(np.float32, copy=False)
    best_nt, best_vn = 140, -1.0
    for nt in (100, 120, 140, 160):
        p = m1.inplace_predict(X_va, iteration_range=(0, nt))
        slices, off = [], 0
        for h in val_hops:
            n = len(h["y"])
            slices.append(p[off : off + n])
            off += n
        vn = evaluate_scores(val_hops, slices)["ndcg10"]
        if vn > best_vn:
            best_vn, best_nt = vn, nt
    return m1, best_nt


def _pred_m1(m1: xgb.Booster, best_nt: int, hops: list[dict[str, Any]], feat_idxs: tuple[int, ...]) -> list[np.ndarray]:
    if not hops:
        return []
    X_cat = np.vstack([h["X"][:, feat_idxs] for h in hops]).astype(np.float32, copy=False)
    preds = m1.inplace_predict(X_cat, iteration_range=(0, best_nt))
    out, off = [], 0
    for h in hops:
        n = len(h["y"])
        out.append(preds[off : off + n].astype(np.float32, copy=False))
        off += n
    return out


def _build_gpu_batches(
    hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    mean: np.ndarray,
    std: np.ndarray,
    *,
    arch: str,
    device: torch.device,
    include_targets: bool = True,
) -> list[dict[str, Any]]:
    """Pre-pack length-bucketed padded batches directly onto `device` (zero per-epoch CPU->GPU copy)."""
    in_dim = len(feat_idxs)
    lens_all = [len(h["y"]) for h in hops]
    order = np.argsort(lens_all)
    batches_idx: list[list[int]] = []
    cur: list[int] = []
    for iv in order:
        hi = int(iv)
        n = lens_all[hi]
        if arch == "isab":
            max_b = 48 if n <= 160 else (24 if n <= 400 else (8 if n <= 900 else 4))
        else:
            max_b = 32 if n <= 128 else (16 if n <= 256 else (4 if n <= 512 else 1))
        if cur and (len(cur) >= max_b or lens_all[cur[0]] * 1.5 < n):
            batches_idx.append(cur)
            cur = []
        cur.append(hi)
        if len(cur) >= max_b:
            batches_idx.append(cur)
            cur = []
    if cur:
        batches_idx.append(cur)

    packed: list[dict[str, Any]] = []
    for idxs in batches_idx:
        B = len(idxs)
        lens = [lens_all[i] for i in idxs]
        max_n = max(lens)
        x_pad = np.zeros((B, max_n, in_dim), dtype=np.float32)
        pad_mask = np.ones((B, max_n), dtype=bool)
        for ri, hi in enumerate(idxs):
            n = lens[ri]
            X = hops[hi]["X"][:, feat_idxs].astype(np.float32, copy=False)
            x_pad[ri, :n] = np.clip((X - mean) / std, -5.0, 5.0)
            pad_mask[ri, :n] = False
        item: dict[str, Any] = {
            "idxs": idxs,
            "lens": lens,
            "x_norm": torch.from_numpy(x_pad).to(device, non_blocking=True),
            "pad_mask": torch.from_numpy(pad_mask).to(device, non_blocking=True),
        }
        if include_targets:
            pos_m = np.zeros((B, max_n), dtype=bool)
            vneg_m = np.zeros((B, max_n), dtype=bool)
            uneg_m = np.zeros((B, max_n), dtype=bool)
            sup_m = np.zeros((B, max_n), dtype=bool)
            role_t = np.zeros((B, max_n), dtype=np.int64)
            col_t = np.zeros((B, max_n), dtype=np.float32)
            for ri, hi in enumerate(idxs):
                n = lens[ri]
                h = hops[hi]
                st = h["state"]
                sib = h["sib_mask"]
                pm = st == 1
                pos_m[ri, :n] = pm
                vneg_m[ri, :n] = st == 0
                uneg_m[ri, :n] = (st == -1) & (~sib)
                sup_m[ri, :n] = ~sib
                r_cls = 1 if h.get("positive_role") == "payload" else 2
                role_t[ri, :n] = np.where(pm, r_cls, 0)
                if h.get("slice_type") == "collection":
                    col_t[ri, :n] = h["y"]
            item.update({
                "pos_m": torch.from_numpy(pos_m).to(device, non_blocking=True),
                "vneg_m": torch.from_numpy(vneg_m).to(device, non_blocking=True),
                "uneg_m": torch.from_numpy(uneg_m).to(device, non_blocking=True),
                "sup_m": torch.from_numpy(sup_m).to(device, non_blocking=True),
                "role_t": torch.from_numpy(role_t).to(device, non_blocking=True),
                "col_t": torch.from_numpy(col_t).to(device, non_blocking=True),
            })
        packed.append(item)
    return packed


def _vectorized_pu_batch_loss(
    rank_b: torch.Tensor,
    role_b: torch.Tensor,
    col_b: torch.Tensor,
    pos_m: torch.Tensor,
    vneg_m: torch.Tensor,
    uneg_m: torch.Tensor,
    sup_m: torch.Tensor,
    role_t: torch.Tensor,
    col_t: torch.Tensor,
    *,
    w_pu: float,
) -> torch.Tensor | None:
    """100% vectorized GPU-friendly 3-state sibling-masked PU pairwise + role + col loss."""
    rank_f = rank_b.float()
    B, N = rank_f.shape
    # Pairwise softplus loss: for huge N > 512, compute per-row on GPU to keep peak VRAM tiny
    if N <= 512:
        diff = rank_f.unsqueeze(2) - rank_f.unsqueeze(1)  # (B, N, N)
        sp = torch.nn.functional.softplus(-diff)
        vp = pos_m.unsqueeze(2) & vneg_m.unsqueeze(1)
        up = pos_m.unsqueeze(2) & uneg_m.unsqueeze(1)
        vp_cnt = vp.sum(dim=(1, 2)).float()
        up_cnt = up.sum(dim=(1, 2)).float()
        vp_loss = (sp * vp).sum(dim=(1, 2)) / vp_cnt.clamp_min(1.0)
        up_loss = (sp * up).sum(dim=(1, 2)) / up_cnt.clamp_min(1.0)
        has_v = vp_cnt > 0
        has_u = (up_cnt > 0) & (w_pu > 0.0)
        eff_wu = torch.where(has_v, torch.full_like(vp_cnt, w_pu), torch.full_like(vp_cnt, max(0.25, w_pu)))
        w_v = has_v.float()
        w_u = has_u.float() * eff_wu
        valid_b = (w_v + w_u) > 0
        if not valid_b.any():
            return None
        loss_rank = ((w_v * vp_loss + w_u * up_loss)[valid_b] / (w_v + w_u)[valid_b]).mean()
    else:
        losses = []
        for ri in range(B):
            p_i = torch.where(pos_m[ri])[0]
            vn_i = torch.where(vneg_m[ri])[0]
            un_i = torch.where(uneg_m[ri])[0]
            if len(p_i) == 0 or (len(vn_i) == 0 and len(un_i) == 0):
                continue
            r = rank_f[ri]
            parts, wsum = [], 0.0
            if len(vn_i) > 0:
                parts.append(torch.nn.functional.softplus(-(r[p_i].unsqueeze(1) - r[vn_i].unsqueeze(0))).mean())
                wsum += 1.0
            if len(un_i) > 0 and w_pu > 0.0:
                ew = w_pu if len(vn_i) > 0 else max(0.25, w_pu)
                parts.append(ew * torch.nn.functional.softplus(-(r[p_i].unsqueeze(1) - r[un_i].unsqueeze(0))).mean())
                wsum += ew
            if parts:
                losses.append(sum(parts) / max(1e-6, wsum))
        if not losses:
            return None
        loss_rank = torch.stack(losses).mean()

    if not sup_m.any():
        return loss_rank
    loss_role = torch.nn.functional.cross_entropy(role_b.float()[sup_m], role_t[sup_m])
    loss_col = torch.nn.functional.binary_cross_entropy_with_logits(col_b.float()[sup_m], col_t[sup_m])
    return loss_rank + 0.30 * loss_role + 0.15 * loss_col


def _train_m2_variant(
    train_hops: list[dict[str, Any]],
    val_hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    *,
    arch: str = "isab",
    m_inducing: int = 16,
    max_train_n: int | None = None,
    w_pu: float = 0.15,
    seed: int = 42,
    epochs: int = 20,
) -> tuple[torch.nn.Module, np.ndarray, np.ndarray, float]:
    """Train Full-Attention or ISAB M2 with GPU-resident tensors and vectorized 3-state PU loss."""
    t0 = time.perf_counter()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_bf16 = device.type == "cuda" and torch.cuda.is_bf16_supported()
    if device.type == "cpu":
        torch.set_num_threads(min(4, max(1, torch.get_num_threads())))
    torch.manual_seed(seed)
    if device.type == "cuda":
        torch.cuda.manual_seed_all(seed)
    rng = np.random.default_rng(seed)

    in_dim = len(feat_idxs)
    tr_concat = np.vstack([h["X"][:, feat_idxs] for h in train_hops])
    mean = tr_concat.mean(axis=0).astype(np.float32)
    std = np.where(tr_concat.std(axis=0) < 1e-5, 1.0, tr_concat.std(axis=0)).astype(np.float32)

    # Precomputed normalized zero-dropout replacement values on `device`
    zero_norm_t = torch.from_numpy(np.clip((0.0 - mean) / std, -5.0, 5.0)).to(device)
    one_norm_4 = float(np.clip((1.0 - mean[4]) / std[4], -5.0, 5.0))
    base_idx_t = torch.tensor(BASE_SCORE_IDXS, dtype=torch.long, device=device)
    host_idx_t = torch.tensor(HOST_IDXS, dtype=torch.long, device=device)

    if arch == "isab":
        net: torch.nn.Module = ISABSetRanker(in_dim=in_dim, d_model=48, n_heads=4, m_inducing=m_inducing).to(device)
    else:
        net = SetAttentionRanker(in_dim=in_dim, d_model=48, n_heads=4).to(device)

    opt = torch.optim.AdamW(net.parameters(), lr=4.0e-3, weight_decay=1e-2)
    val_batches = _build_gpu_batches(val_hops, feat_idxs, mean, std, arch=arch, device=device, include_targets=False)

    # Fast path: preload entire dataset onto VRAM once when max_train_n is None (uncapped ISAB / Full_All)
    preloaded_batches: list[dict[str, Any]] | None = None
    if max_train_n is None:
        preloaded_batches = _build_gpu_batches(train_hops, feat_idxs, mean, std, arch=arch, device=device, include_targets=True)
    else:
        pre_X = [h["X"][:, feat_idxs].astype(np.float32, copy=False) for h in train_hops]
        pre_y = [h["y"].astype(np.float32, copy=False) for h in train_hops]
        pre_st = [h["state"] for h in train_hops]
        pre_sib = [h["sib_mask"] for h in train_hops]
        pre_pos = [np.where(y > 0.5)[0] for y in pre_y]
        pre_neg = [np.where(y <= 0.5)[0] for y in pre_y]
        pre_role_cls = [1 if h.get("positive_role") == "payload" else 2 for h in train_hops]
        pre_is_col = [h.get("slice_type") == "collection" for h in train_hops]
        eff_lens = [min(len(y), max(max_train_n, len(p) + 1)) for y, p in zip(pre_y, pre_pos)]
        sorted_idx = np.argsort(eff_lens)
        sub_batches: list[list[int]] = []
        cur_b: list[int] = []
        for iv in sorted_idx:
            pi = int(iv)
            n = eff_lens[pi]
            max_b = 32 if n <= 128 else 16
            if cur_b and (len(cur_b) >= max_b or eff_lens[cur_b[0]] * 1.5 < n):
                sub_batches.append(cur_b)
                cur_b = []
            cur_b.append(pi)
            if len(cur_b) >= max_b:
                sub_batches.append(cur_b)
                cur_b = []
        if cur_b:
            sub_batches.append(cur_b)

    best_ndcg = -1.0
    best_state = None
    no_imp = 0

    for ep in range(epochs):
        net.train()
        if preloaded_batches is not None:
            for bi in rng.permutation(len(preloaded_batches)):
                bt = preloaded_batches[int(bi)]
                x_in = bt["x_norm"].clone()
                B = x_in.shape[0]
                # Vectorized GPU-resident feature dropout (zero CPU roundtrips)
                d_base = torch.rand(B, device=device) < 0.55
                if d_base.any():
                    x_in[d_base, :, :4] = zero_norm_t[:4]
                d_host = torch.rand(B, device=device) < 0.45
                if d_host.any():
                    x_in[d_host, :, HOST_IDXS[0]] = zero_norm_t[HOST_IDXS[0]]
                d_bbox = torch.rand(B, device=device) < 0.40
                if d_bbox.any():
                    x_in[d_bbox, :, 4] = one_norm_4
                    x_in[d_bbox, :, 14] = zero_norm_t[14]

                opt.zero_grad(set_to_none=True)
                with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=use_bf16):
                    rank_b, role_b, col_b = net(x_in, key_padding_mask=bt["pad_mask"])
                loss = _vectorized_pu_batch_loss(
                    rank_b, role_b, col_b,
                    bt["pos_m"], bt["vneg_m"], bt["uneg_m"], bt["sup_m"], bt["role_t"], bt["col_t"],
                    w_pu=w_pu,
                )
                if loss is not None:
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(net.parameters(), 2.0)
                    opt.step()
        else:
            for bi in rng.permutation(len(sub_batches)):
                idxs = sub_batches[int(bi)]
                B = len(idxs)
                s_X, s_y, s_st, s_sib, lens = [], [], [], [], []
                for pi in idxs:
                    Xf = pre_X[pi]; yf = pre_y[pi]; stf = pre_st[pi]; sibf = pre_sib[pi]
                    if len(yf) > max_train_n and len(pre_pos[pi]) > 0 and len(pre_neg[pi]) > 0:
                        n_kn = max(1, max_train_n - len(pre_pos[pi]))
                        if len(pre_neg[pi]) > n_kn:
                            kn = rng.choice(pre_neg[pi], size=n_kn, replace=False)
                            keep = np.sort(np.concatenate([pre_pos[pi], kn]))
                            X = Xf[keep].copy(); ys = yf[keep]; sts = stf[keep]; sibs = sibf[keep]
                        else:
                            X = Xf.copy(); ys = yf; sts = stf; sibs = sibf
                    else:
                        X = Xf.copy(); ys = yf; sts = stf; sibs = sibf
                    if rng.random() < 0.55:
                        X[:, BASE_SCORE_IDXS] = 0.0
                    if rng.random() < 0.45:
                        X[:, HOST_IDXS] = 0.0
                    if rng.random() < 0.40:
                        X[:, 4] = 1.0
                        X[:, 14] = 0.0
                    s_X.append(np.clip((X - mean) / std, -5.0, 5.0))
                    s_y.append(ys); s_st.append(sts); s_sib.append(sibs); lens.append(len(ys))

                max_n = max(lens)
                x_pad = np.zeros((B, max_n, in_dim), dtype=np.float32)
                pad_mask = np.ones((B, max_n), dtype=bool)
                pos_m = np.zeros((B, max_n), dtype=bool)
                vneg_m = np.zeros((B, max_n), dtype=bool)
                uneg_m = np.zeros((B, max_n), dtype=bool)
                sup_m = np.zeros((B, max_n), dtype=bool)
                role_t = np.zeros((B, max_n), dtype=np.int64)
                col_t = np.zeros((B, max_n), dtype=np.float32)
                for ri, pi in enumerate(idxs):
                    n = lens[ri]
                    x_pad[ri, :n] = s_X[ri]
                    pad_mask[ri, :n] = False
                    pm = s_st[ri] == 1
                    pos_m[ri, :n] = pm
                    vneg_m[ri, :n] = s_st[ri] == 0
                    uneg_m[ri, :n] = (s_st[ri] == -1) & (~s_sib[ri])
                    sup_m[ri, :n] = ~s_sib[ri]
                    role_t[ri, :n] = np.where(pm, pre_role_cls[pi], 0)
                    if pre_is_col[pi]:
                        col_t[ri, :n] = s_y[ri]

                opt.zero_grad(set_to_none=True)
                with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=use_bf16):
                    rank_b, role_b, col_b = net(
                        torch.from_numpy(x_pad).to(device),
                        key_padding_mask=torch.from_numpy(pad_mask).to(device),
                    )
                loss = _vectorized_pu_batch_loss(
                    rank_b, role_b, col_b,
                    torch.from_numpy(pos_m).to(device),
                    torch.from_numpy(vneg_m).to(device),
                    torch.from_numpy(uneg_m).to(device),
                    torch.from_numpy(sup_m).to(device),
                    torch.from_numpy(role_t).to(device),
                    torch.from_numpy(col_t).to(device),
                    w_pu=w_pu,
                )
                if loss is not None:
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(net.parameters(), 2.0)
                    opt.step()

        if ep == 0 or (ep + 1) % 2 == 0 or ep == epochs - 1:
            vp = _pred_m2_packed(net, val_batches, len(val_hops), use_bf16=use_bf16)
            vn = evaluate_scores(val_hops, vp)["ndcg10"]
            if vn > best_ndcg:
                best_ndcg = vn
                best_state = {k: v.detach().cpu().clone() for k, v in net.state_dict().items()}
                no_imp = 0
            else:
                no_imp += 1
            if ep >= 9 and no_imp >= 4:
                break

    if best_state is not None:
        net.load_state_dict(best_state)
    net.to(device).eval()
    if device.type == "cuda":
        torch.cuda.synchronize()
    return net, mean, std, time.perf_counter() - t0


@torch.inference_mode()
def _pred_m2_packed(
    net: torch.nn.Module,
    packed_batches: list[dict[str, Any]],
    n_hops: int,
    *,
    use_bf16: bool = False,
) -> list[np.ndarray]:
    net.eval()
    out = [np.empty(0, dtype=np.float32)] * n_hops
    for bt in packed_batches:
        idxs = bt["idxs"]
        lens = bt["lens"]
        B = len(idxs)
        with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=use_bf16):
            if B == 1:
                r, ro, c = net(bt["x_norm"])
            else:
                r, ro, c = net(bt["x_norm"], key_padding_mask=bt["pad_mask"])
        if B == 1:
            comb = (r.float() + 0.25 * (torch.maximum(ro[:, 1].float(), ro[:, 2].float()) - ro[:, 0].float()) + 0.10 * c.float()).cpu().numpy().astype(np.float32)
            out[idxs[0]] = comb
        else:
            comb_b = (r.float() + 0.25 * (torch.maximum(ro[:, :, 1].float(), ro[:, :, 2].float()) - ro[:, :, 0].float()) + 0.10 * c.float()).cpu().numpy().astype(np.float32)
            for ri, hi in enumerate(idxs):
                out[hi] = comb_b[ri, : lens[ri]].copy()
    return out


@torch.inference_mode()
def _pred_m2(
    net: torch.nn.Module,
    hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    mean: np.ndarray,
    std: np.ndarray,
    *,
    arch: str = "isab",
    device: torch.device | None = None,
) -> list[np.ndarray]:
    if not hops:
        return []
    dev = device or next(net.parameters()).device
    use_bf16 = dev.type == "cuda" and torch.cuda.is_bf16_supported()
    packed = _build_gpu_batches(hops, feat_idxs, mean, std, arch=arch, device=dev, include_targets=False)
    return _pred_m2_packed(net, packed, len(hops), use_bf16=use_bf16)


def _avg_scores(score_runs: list[list[np.ndarray]]) -> list[np.ndarray]:
    return [np.mean([run[i] for run in score_runs], axis=0).astype(np.float32) for i in range(len(score_runs[0]))]


def _fmt_ci(ci: dict[str, dict[str, float]], key: str) -> str:
    d = ci.get(key)
    if not d:
        return ""
    return f" (Δ={d['delta']:+.2f} [{d['ci_lo']:+.2f},{d['ci_hi']:+.2f}])"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--exp", choices=("pu", "feat", "isab", "all"), default="all")
    args = parser.parse_args()

    manifest, v5_hops, html_hops = _load_or_build_v63_cache()
    v5_tr = [h for h in v5_hops if h["split"] == "train"]
    v5_va = [h for h in v5_hops if h["split"] == "val"]
    v5_ca = [h for h in v5_hops if h["split"] == "cal"]
    v5_te = [h for h in v5_hops if h["split"] == "test_v5"]

    h_tr = [h for h in html_hops if h["split"] == "train"]
    h_va = [h for h in html_hops if h["split"] == "val"]
    h_ca = [h for h in html_hops if h["split"] == "cal"]
    h_te = [h for h in html_hops if h["split"] == "test_html"]

    tr_all = v5_tr + h_tr
    va_all = v5_va + h_va
    ca_all = v5_ca + h_ca

    print(
        f"[v6.3] Frozen manifest {manifest['fingerprint'][:12]} | "
        f"V5: tr={len(v5_tr)} va={len(v5_va)} ca={len(v5_ca)} te={len(v5_te)} | "
        f"HTML: tr={len(h_tr)} va={len(h_va)} ca={len(h_ca)} te={len(h_te)}",
        flush=True,
    )
    report_path = V6_DIR / "v63_ablation_report.json"
    report: dict[str, Any] = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
    report["manifest_fingerprint"] = manifest["fingerprint"]

    # --- Experiment 1: Phase 0 PU & Sibling-Mask Supervision Integrity ---
    if args.exp in ("pu", "all"):
        print("\n=== PHASE 0: SUPERVISION INTEGRITY (3-STATE + SIBLING-MASKED PU, 3 SEEDS, M1 54-FEAT) ===", flush=True)
        pu_res: dict[str, Any] = {}
        base_v5_sc = base_h_sc = None
        for label, w_pu, mask_sib in [
            ("legacy_all_neg (w=1.0, no_mask)", 1.0, False),
            ("sib_masked (w=1.0, mask_sib)", 1.0, True),
            ("sib_masked_pu (w=0.35)", 0.35, True),
            ("sib_masked_pu (w=0.15)", 0.15, True),
            ("verified_decoys_only (w=0.0)", 0.0, True),
        ]:
            v5_runs, h_runs = [], []
            for sd in SEEDS:
                m1, nt = _train_m1(tr_all, va_all, IDX_S0_54, w_pu=w_pu, mask_siblings=mask_sib, seed=sd)
                v5_runs.append(_pred_m1(m1, nt, v5_te, IDX_S0_54))
                h_runs.append(_pred_m1(m1, nt, h_te, IDX_S0_54))
            v5_avg, h_avg = _avg_scores(v5_runs), _avg_scores(h_runs)
            ev_v5 = evaluate_scores(v5_te, v5_avg)
            ev_h = evaluate_scores(h_te, h_avg)
            ci_v5 = paired_domain_bootstrap(v5_te, base_v5_sc, v5_avg) if base_v5_sc is not None else {}
            ci_h = paired_domain_bootstrap(h_te, base_h_sc, h_avg) if base_h_sc is not None else {}
            if base_v5_sc is None:
                base_v5_sc, base_h_sc = v5_avg, h_avg
            pu_res[label] = {"v5": ev_v5, "html": ev_h, "ci_v5": ci_v5, "ci_html": ci_h}
            print(
                f"  {label:32s} | V5 Top1={ev_v5['top1']:5.2f}% NDCG={ev_v5['ndcg10']:5.2f}% ColRec={ev_v5['collection_recall']:5.2f}%{_fmt_ci(ci_v5, 'ndcg10')}"
                f" | HTML Top1={ev_h['top1']:5.2f}% NDCG={ev_h['ndcg10']:5.2f}% ColRec={ev_h['collection_recall']:5.2f}%{_fmt_ci(ci_h, 'ndcg10')}",
                flush=True,
            )
        report["phase0_pu"] = pu_res

    # --- Experiment 2: Phase 2 Additive F6 + Corpus-IDF S1/S2 + rank:ndcg ---
    if args.exp in ("feat", "all"):
        print("\n=== PHASE 2: ADDITIVE FEATURES (F6 + CORPUS-IDF S1/S2) & GBDT OBJECTIVE (3 SEEDS) ===", flush=True)
        feat_res: dict[str, Any] = {}
        s0_v5_sc = s0_h_sc = None
        for label, f_idxs, obj in [
            ("S0: F0-F5 (54) pairwise", IDX_S0_54, "rank:pairwise"),
            ("S1: +F6 (60) pairwise", IDX_F6_60, "rank:pairwise"),
            ("S2: +F6+S1/S2 (64) pairwise", IDX_ALL_64, "rank:pairwise"),
            ("S2b: +F6+S1/S2 (64) rank:ndcg", IDX_ALL_64, "rank:ndcg"),
        ]:
            v5_runs, h_runs = [], []
            for sd in SEEDS:
                m1, nt = _train_m1(tr_all, va_all, f_idxs, objective=obj, w_pu=0.35, mask_siblings=True, seed=sd)
                v5_runs.append(_pred_m1(m1, nt, v5_te, f_idxs))
                h_runs.append(_pred_m1(m1, nt, h_te, f_idxs))
            v5_avg, h_avg = _avg_scores(v5_runs), _avg_scores(h_runs)
            ev_v5 = evaluate_scores(v5_te, v5_avg)
            ev_h = evaluate_scores(h_te, h_avg)
            ci_v5 = paired_domain_bootstrap(v5_te, s0_v5_sc, v5_avg) if s0_v5_sc is not None else {}
            ci_h = paired_domain_bootstrap(h_te, s0_h_sc, h_avg) if s0_h_sc is not None else {}
            if s0_v5_sc is None:
                s0_v5_sc, s0_h_sc = v5_avg, h_avg
            feat_res[label] = {"v5": ev_v5, "html": ev_h, "ci_v5": ci_v5, "ci_html": ci_h}
            print(
                f"  {label:32s} | V5 Top1={ev_v5['top1']:5.2f}% NDCG={ev_v5['ndcg10']:5.2f}% ColRec={ev_v5['collection_recall']:5.2f}%{_fmt_ci(ci_v5, 'ndcg10')}"
                f" | HTML Top1={ev_h['top1']:5.2f}% NDCG={ev_h['ndcg10']:5.2f}% ColRec={ev_h['collection_recall']:5.2f}%{_fmt_ci(ci_h, 'ndcg10')}",
                flush=True,
            )
        report["phase2_features"] = feat_res

    # --- Experiment 3: Phase 3 Unconfounded 2x2 ISAB Ablation ---
    if args.exp in ("isab", "all"):
        print("\n=== PHASE 3: UNCONFOUNDED 2x2 ISAB ABLATION (64 FEATS, 3-STATE PU, 2 SEEDS) ===", flush=True)
        isab_seeds = (42, 1337)
        # Train reference M1 (64 feats, winning Phase 0 sibling-masked supervision)
        m1_v5_runs, m1_h_runs, m1_ca_runs = [], [], []
        for sd in isab_seeds:
            m1, nt = _train_m1(tr_all, va_all, IDX_ALL_64, objective="rank:ndcg", w_pu=1.0, mask_siblings=True, seed=sd)
            m1_v5_runs.append(_pred_m1(m1, nt, v5_te, IDX_ALL_64))
            m1_h_runs.append(_pred_m1(m1, nt, h_te, IDX_ALL_64))
            m1_ca_runs.append(_pred_m1(m1, nt, ca_all, IDX_ALL_64))
        m1_v5 = _avg_scores(m1_v5_runs)
        m1_h = _avg_scores(m1_h_runs)
        m1_ca = _avg_scores(m1_ca_runs)

        isab_res: dict[str, Any] = {
            "M1_alone_64": {"v5": evaluate_scores(v5_te, m1_v5), "html": evaluate_scores(h_te, m1_h)}
        }
        print(
            f"  {'M1_alone_64 (ndcg)':26s} | V5 Top1={isab_res['M1_alone_64']['v5']['top1']:5.2f}% NDCG={isab_res['M1_alone_64']['v5']['ndcg10']:5.2f}% Col={isab_res['M1_alone_64']['v5']['collection_recall']:5.2f}%"
            f" | HTML Top1={isab_res['M1_alone_64']['html']['top1']:5.2f}% NDCG={isab_res['M1_alone_64']['html']['ndcg10']:5.2f}% Col={isab_res['M1_alone_64']['html']['collection_recall']:5.2f}%",
            flush=True,
        )

        # Clean 2x2: Full/ISAB x 256/All + M in {8, 16, 32}
        variants = [
            ("Full_Attn (max_n=256)", "full", 0, 256),
            ("ISAB_M16 (max_n=256)", "isab", 16, 256),
            ("Full_Attn (All)", "full", 0, None),
            ("ISAB_M8 (All)", "isab", 8, None),
            ("ISAB_M16 (All)", "isab", 16, None),
            ("ISAB_M32 (All)", "isab", 32, None),
        ]
        m2_scores_by_label: dict[str, tuple[list[np.ndarray], list[np.ndarray]]] = {}
        for label, arch, m_ind, max_n in variants:
            v5_runs, h_runs, ca_runs, dts = [], [], [], []
            for sd in isab_seeds:
                net, mean, std, dt = _train_m2_variant(
                    tr_all, va_all, IDX_ALL_64, arch=arch, m_inducing=max(1, m_ind), max_train_n=max_n, w_pu=1.0, seed=sd, epochs=16
                )
                dts.append(dt)
                v5_runs.append(_pred_m2(net, v5_te, IDX_ALL_64, mean, std, arch=arch))
                h_runs.append(_pred_m2(net, h_te, IDX_ALL_64, mean, std, arch=arch))
                ca_runs.append(_pred_m2(net, ca_all, IDX_ALL_64, mean, std, arch=arch))
                if label == "ISAB_M16 (All)" and sd == isab_seeds[0]:
                    export_isab_to_rust_json(net, mean, std, ALL_64_NAMES, V6_DIR / "m2_isab16_v63_parity.json")
            m2_v5 = _avg_scores(v5_runs)
            m2_h = _avg_scores(h_runs)
            m2_ca = _avg_scores(ca_runs)
            m2_scores_by_label[label] = (m2_v5, m2_h)

            # Pick blend alpha on cal_all
            best_a, best_cn = 0.7, -1.0
            for a in np.linspace(0.0, 1.0, 21):
                nd = evaluate_scores(ca_all, [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_ca, m2_ca)])["ndcg10"]
                if nd > best_cn:
                    best_cn, best_a = nd, float(a)
            ens_v5 = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_v5, m2_v5)]
            ens_h = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_h, m2_h)]

            ev_m2_v5, ev_m2_h = evaluate_scores(v5_te, m2_v5), evaluate_scores(h_te, m2_h)
            ev_en_v5, ev_en_h = evaluate_scores(v5_te, ens_v5), evaluate_scores(h_te, ens_h)
            isab_res[label] = {
                "train_s_avg": round(float(np.mean(dts)), 1),
                "alpha_m1": round(best_a, 2),
                "m2_v5": ev_m2_v5,
                "m2_html": ev_m2_h,
                "ens_v5": ev_en_v5,
                "ens_html": ev_en_h,
            }
            print(
                f"  {label:26s} ({np.mean(dts):5.1f}s) | M2 V5={ev_m2_v5['top1']:5.2f}/{ev_m2_v5['ndcg10']:5.2f}% HTML={ev_m2_h['top1']:5.2f}/{ev_m2_h['ndcg10']:5.2f}%"
                f" | M1+M2(a={best_a:.2f}) V5={ev_en_v5['top1']:5.2f}/{ev_en_v5['ndcg10']:5.2f}% Col={ev_en_v5['collection_recall']:5.2f}% HTML={ev_en_h['top1']:5.2f}/{ev_en_h['ndcg10']:5.2f}%",
                flush=True,
            )

        # Formal non-inferiority paired CIs: every ISAB variant vs Full_Attn (All)
        ref_v5, ref_h = m2_scores_by_label["Full_Attn (All)"]
        print("\n  --- Non-Inferiority Paired 95% CIs (M2 variant - Full_Attn All) ---", flush=True)
        for label in ("ISAB_M16 (max_n=256)", "ISAB_M8 (All)", "ISAB_M16 (All)", "ISAB_M32 (All)"):
            sv5, sh = m2_scores_by_label[label]
            ci_v5 = paired_domain_bootstrap(v5_te, ref_v5, sv5)
            ci_h = paired_domain_bootstrap(h_te, ref_h, sh)
            isab_res[label]["ci_vs_full_all_v5"] = ci_v5
            isab_res[label]["ci_vs_full_all_html"] = ci_h
            print(f"    {label:24s} | V5 NDCG{_fmt_ci(ci_v5, 'ndcg10')} | HTML NDCG{_fmt_ci(ci_h, 'ndcg10')}", flush=True)
        report["phase3_isab"] = isab_res

    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n[v6.3] Saved report -> {report_path}", flush=True)


if __name__ == "__main__":
    main()
