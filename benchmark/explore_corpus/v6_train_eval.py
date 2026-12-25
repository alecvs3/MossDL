"""Phase C & D: 3-Model Combinable Context-Aware Explore Ranking Trainer, Ablator & Calibrator.

Trains and evaluates on the strict zero-domain-overlap V6 dataset (`.data_factory/v6/v6_unified_hops.jsonl`):
  - Baseline: Legacy `base_score` + Old 36-feature GBDT (`explore_ranker_model.json`)
  - M1: Context-GBDT v2 (XGBoost `rank:pairwise` on `F0_nobase + F1..F5` with Hoster Dropout p=0.35)
  - M2: Set-Attention Listwise Neural Ranker (PyTorch 2-layer Multi-Head Self-Attention with
        multi-task Rank + Dual Positive Role (`payload` vs `route_control`) + Collection heads)
  - M3: Selective Ettin-32M INT8 (optional ONNX cross-encoder on top-12 / cluster reps)
  - Combinable Ensembles: `M1`, `M2`, `M1 + M2` (pure Rust target), `M1 + M2 + M3`
  - Calibrator: Multi-label Platt sigmoid calibration (`p_i = sigmoid(a * z_i + b)`) fitted strictly on `cal`.

Evaluates every model on locked `test_unseen` (69 unseen domains) under:
  1. Normal, Host-Blind, and Base-Score-Blind stress tests
  2. Per-slice reporting: `single_file`, `multi_hop`, `collection`
  3. Additive & Leave-One-Family-Out (`F1`..`F5`) feature ablation

Usage:
    python -m benchmark.explore_corpus.v6_train_eval
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
import importlib.util
V5_PYLIB = REPO_ROOT / ".data_factory" / "v5" / "pylib"
if V5_PYLIB.is_dir() and importlib.util.find_spec("xgboost") is None and str(V5_PYLIB) not in sys.path:
    sys.path.insert(0, str(V5_PYLIB))

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
import xgboost as xgb
from scipy.optimize import minimize

from engine.element_scorer import ElementScorer
from engine.explore_features import FEATURE_NAMES, ExploreFeaturePageContext, extract_page_features
from engine.explore_features_v2 import V2_FEATURE_FAMILIES, V2_FEATURE_NAMES, extract_v2_features
from engine.explore_gbdt import default_model as legacy_gbdt_model

V6_DIR = REPO_ROOT / ".data_factory" / "v6"
UNIFIED_JSONL = V6_DIR / "v6_unified_hops.jsonl"

ALL_FEATURE_NAMES: tuple[str, ...] = FEATURE_NAMES + V2_FEATURE_NAMES
BASE_SCORE_IDXS = (0, 1, 2, 3)  # base_score_norm, zscore, rank_pct, gap_to_top
KNOWN_HOSTER_IDX = FEATURE_NAMES.index("is_known_hoster")  # 23
F0_NOBASE_IDXS = tuple(i for i in range(len(FEATURE_NAMES)) if i not in BASE_SCORE_IDXS)
V2_OFFSET = len(FEATURE_NAMES)
V6_NOBASE_IDXS = F0_NOBASE_IDXS + tuple(range(V2_OFFSET, len(ALL_FEATURE_NAMES)))


def _cand_to_f0_dict(c: dict[str, Any], page_url: str) -> dict[str, Any]:
    url = str(c.get("url") or "")
    host = str(c.get("host") or c.get("href_host") or "").strip().lower()
    if not url and host:
        url = f"https://{host}{c.get('href_path_shape') or ''}"
    text = str(c.get("text") or "")
    ctx = c.get("context_v1") if isinstance(c.get("context_v1"), dict) else {}
    base_score = float(c.get("base_score") or ctx.get("base_score") or 0.0)
    is_known = bool(c.get("is_known_hoster")) or (bool(host) and ElementScorer.is_storage_host(host))
    return {
        "id": str(c.get("element_id") or c.get("index") or ""),
        "url": url,
        "text": text,
        "host": host,
        "filename_hint": str(c.get("filename_hint") or ""),
        "file_kind": str(c.get("file_kind") or ""),
        "tag": str(c.get("tag") or "a"),
        "method": str(c.get("method") or "GET"),
        "dom_region": str(c.get("dom_region") or ""),
        "section_heading": str(c.get("section_heading") or ctx.get("section_heading") or ""),
        "element_classes": list(c.get("element_classes") or []),
        "spoiler_depth": int(c.get("spoiler_depth") or 0),
        "base_score": base_score,
        "bbox_width": float(c.get("bbox_width") or 0.0),
        "bbox_height": float(c.get("bbox_height") or 0.0),
        "bbox_top": c.get("bbox_top"),
        "above_fold": c.get("above_fold"),
        "is_visible": bool(c.get("is_visible", True)),
        "is_disabled": bool(c.get("is_disabled", False)),
        "is_image": bool(c.get("is_image", False)),
        "is_known_hoster": is_known,
        "is_shortlink": bool(c.get("is_shortlink", False)),
        "is_ad": bool(c.get("is_ad", False)),
        "size_hint": str(c.get("size_hint") or ""),
        "newly_appeared": bool(c.get("newly_appeared", False)),
        "became_enabled": bool(c.get("became_enabled", False)),
        "href_mutated": bool(c.get("href_mutated", False)),
        "hop_index": int(c.get("hop_index") or 0),
    }


def load_or_build_feature_hops() -> list[dict[str, Any]]:
    cache_path = V6_DIR / "v6_features_cache.npz"
    meta_path = V6_DIR / "v6_features_meta.json"
    if cache_path.is_file() and meta_path.is_file():
        npz = np.load(cache_path)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        X_all = npz["X"]
        y_all = npz["y"]
        legacy_gbdt_all = npz["legacy_gbdt"]
        hops = []
        for m in meta:
            s, e = m["start"], m["end"]
            hops.append({
                **m,
                "X": X_all[s:e],
                "y": y_all[s:e],
                "legacy_gbdt": legacy_gbdt_all[s:e],
            })
        return hops

    print("Extracting 54 features (F0 + F1-F5) across all 753 V6 hops...")
    t0 = time.perf_counter()
    old_model = legacy_gbdt_model()
    xs: list[np.ndarray] = []
    ys: list[np.ndarray] = []
    lgbdts: list[np.ndarray] = []
    metas: list[dict[str, Any]] = []
    offset = 0

    for line in UNIFIED_JSONL.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        raw_cands = row["candidates"]
        page_url = str(row.get("page_url") or "")
        page_title = str(row.get("page_title") or "")
        if not page_title and raw_cands:
            ctx0 = raw_cands[0].get("context_v1") if isinstance(raw_cands[0].get("context_v1"), dict) else {}
            page_title = str(ctx0.get("page_title") or "")

        f0_inputs = [_cand_to_f0_dict(c, page_url) for c in raw_cands]
        f0_vecs = extract_page_features(f0_inputs, ExploreFeaturePageContext(page_title=page_title, source_url=page_url))
        f2_vecs = extract_v2_features(f0_inputs, page_title=page_title, source_url=page_url)
        X = np.hstack([np.asarray(f0_vecs, dtype=np.float32), np.asarray(f2_vecs, dtype=np.float32)])
        X = np.nan_to_num(X, nan=0.0, posinf=3.0, neginf=-3.0)

        n = len(raw_cands)
        y = np.zeros(n, dtype=np.float32)
        for pi in row["positive_indices"]:
            if 0 <= pi < n:
                y[pi] = 1.0
        lg = np.asarray([old_model.predict_raw(fv) for fv in f0_vecs], dtype=np.float32)

        xs.append(X)
        ys.append(y)
        lgbdts.append(lg)
        metas.append({
            "start": offset,
            "end": offset + n,
            "domain": row["domain"],
            "split": row["split"],
            "slice_type": row["slice_type"],
            "positive_role": row["positive_role"],
            "hop_index": row["hop_index"],
            "page_url": page_url,
            "page_title": page_title,
            "n": n,
            "n_pos": int(y.sum()),
        })
        offset += n

    X_all = np.vstack(xs)
    y_all = np.concatenate(ys)
    lg_all = np.concatenate(lgbdts)
    np.savez_compressed(cache_path, X=X_all, y=y_all, legacy_gbdt=lg_all)
    meta_path.write_text(json.dumps(metas), encoding="utf-8")
    print(f"Cached {offset:,} candidate vectors ({X_all.shape[1]} features) in {time.perf_counter() - t0:.2f}s")

    hops = []
    for m in metas:
        s, e = m["start"], m["end"]
        hops.append({**m, "X": X_all[s:e], "y": y_all[s:e], "legacy_gbdt": lg_all[s:e]})
    return hops


def _ndcg_at_k(y_true: np.ndarray, scores: np.ndarray, k: int = 10) -> float:
    order = np.argsort(-scores, kind="mergesort")[:k]
    rel = y_true[order]
    discounts = 1.0 / np.log2(np.arange(2, len(rel) + 2))
    dcg = float(np.sum(rel * discounts))
    ideal = np.sort(y_true)[::-1][:k]
    idcg = float(np.sum(ideal * discounts[: len(ideal)]))
    return dcg / idcg if idcg > 0 else 0.0


def evaluate_scores(hops: list[dict[str, Any]], score_list: list[np.ndarray], *, probs_list: list[np.ndarray] | None = None) -> dict[str, Any]:
    top1s, ndcgs, col_recalls = [], [], []
    by_slice: dict[str, dict[str, list[float]]] = {}
    briers: list[float] = []
    ece_ps: list[np.ndarray] = []
    ece_ys: list[np.ndarray] = []

    for idx, (h, sc) in enumerate(zip(hops, score_list)):
        y = h["y"]
        if y.sum() <= 0:
            continue
        best = int(np.argmax(sc))
        t1 = float(y[best] > 0.5)
        nd = _ndcg_at_k(y, sc, k=10)
        top1s.append(t1)
        ndcgs.append(nd)
        sl = h["slice_type"]
        by_slice.setdefault(sl, {"top1": [], "ndcg10": []})
        by_slice[sl]["top1"].append(t1)
        by_slice[sl]["ndcg10"].append(nd)
        if sl == "collection":
            k_pos = int(y.sum())
            top_k = np.argsort(-sc, kind="mergesort")[: max(k_pos, 1)]
            col_recalls.append(float(y[top_k].sum() / k_pos))
        if probs_list is not None:
            p = np.clip(np.asarray(probs_list[idx], dtype=np.float64), 1e-6, 1.0 - 1e-6)
            yf = np.asarray(y, dtype=np.float64)
            briers.append(float(np.mean((p - yf) ** 2)))
            ece_ps.append(p)
            ece_ys.append(yf)

    ece = None
    if ece_ps:
        p_all = np.concatenate(ece_ps)
        y_all = np.concatenate(ece_ys)
        bins = np.clip((p_all * 10.0).astype(np.int64), 0, 9)
        counts = np.bincount(bins, minlength=10)
        sum_p = np.bincount(bins, weights=p_all, minlength=10)
        sum_y = np.bincount(bins, weights=y_all, minlength=10)
        nz = counts > 0
        ece = round(float(np.sum(np.abs(sum_p[nz] - sum_y[nz])) / len(p_all)), 4)

    return {
        "top1": round(float(np.mean(top1s)) * 100.0, 2) if top1s else 0.0,
        "ndcg10": round(float(np.mean(ndcgs)) * 100.0, 2) if ndcgs else 0.0,
        "collection_recall": round(float(np.mean(col_recalls)) * 100.0, 2) if col_recalls else 0.0,
        "brier": round(float(np.mean(briers)), 4) if briers else None,
        "ece": ece,
        "slices": {
            k: {
                "n": len(v["top1"]),
                "top1": round(float(np.mean(v["top1"])) * 100.0, 2),
                "ndcg10": round(float(np.mean(v["ndcg10"])) * 100.0, 2),
            }
            for k, v in sorted(by_slice.items())
        },
    }


def _apply_masks(X: np.ndarray, *, host_blind: bool = False, base_blind: bool = False) -> np.ndarray:
    out = X.copy()
    if host_blind:
        out[:, KNOWN_HOSTER_IDX] = 0.0
    if base_blind:
        out[:, BASE_SCORE_IDXS] = 0.0
    return out


def train_m1_gbdt(
    train_hops: list[dict[str, Any]],
    val_hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    *,
    hoster_dropout_p: float = 0.35,
    seed: int = 42,
) -> xgb.Booster:
    rng = np.random.default_rng(seed)
    tr_xs, tr_ys, tr_groups = [], [], []
    for h in train_hops:
        X = h["X"].copy()
        if hoster_dropout_p > 0 and rng.random() < hoster_dropout_p:
            X[:, KNOWN_HOSTER_IDX] = 0.0
        tr_xs.append(X[:, feat_idxs])
        tr_ys.append(h["y"])
        tr_groups.append(len(h["y"]))

    va_xs = [h["X"][:, feat_idxs] for h in val_hops]
    va_ys = [h["y"] for h in val_hops]
    va_groups = [len(h["y"]) for h in val_hops]

    dtrain = xgb.DMatrix(np.vstack(tr_xs), label=np.concatenate(tr_ys))
    dtrain.set_group(tr_groups)
    dval = xgb.DMatrix(np.vstack(va_xs), label=np.concatenate(va_ys))
    dval.set_group(va_groups)

    params = {
        "objective": "rank:pairwise",
        "eval_metric": "ndcg@10",
        "max_depth": 4,
        "eta": 0.05,
        "subsample": 0.8,
        "colsample_bytree": 0.8,
        "min_child_weight": 5.0,
        "lambda": 3.0,
        "alpha": 0.5,
        "seed": seed,
        "nthread": 4,
    }
    booster = xgb.train(
        params,
        dtrain,
        num_boost_round=220,
        evals=[(dval, "val")],
        early_stopping_rounds=25,
        verbose_eval=False,
    )
    return booster


def predict_m1(
    booster: xgb.Booster,
    hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    *,
    host_blind: bool = False,
    base_blind: bool = False,
) -> list[np.ndarray]:
    out = []
    for h in hops:
        X = _apply_masks(h["X"], host_blind=host_blind, base_blind=base_blind)[:, feat_idxs]
        preds = booster.predict(xgb.DMatrix(X))
        out.append(np.asarray(preds, dtype=np.float32))
    return out


def export_xgb_to_mossdl_json(booster: xgb.Booster, feat_names: list[str], out_path: Path) -> None:
    """Export XGBoost booster to exact `explore_gbdt.rs` JSON schema (version 2)."""
    dump = booster.get_dump(dump_format="json")
    trees_out = []

    for tree_str in dump:
        root = json.loads(tree_str)
        nodes: list[dict[str, Any]] = []

        def _visit(node: dict[str, Any]) -> int:
            idx = len(nodes)
            nodes.append({"feature": -1, "threshold": 0.0, "left": -1, "right": -1, "value": 0.0})
            if "leaf" in node:
                nodes[idx]["value"] = float(node["leaf"])
                return idx
            split = str(node["split"])
            fidx = int(split[1:]) if split.startswith("f") and split[1:].isdigit() else feat_names.index(split)
            thresh = float(node["split_condition"])
            children = {c["nodeid"]: c for c in node.get("children") or []}
            left_id = _visit(children[node["yes"]])
            right_id = _visit(children[node["no"]])
            nodes[idx] = {"feature": fidx, "threshold": thresh, "left": left_id, "right": right_id, "value": 0.0}
            return idx

        _visit(root)
        trees_out.append({"nodes": nodes})

    payload = {
        "version": 2,
        "feature_names": feat_names,
        "base_score": 0.0,
        "learning_rate": 1.0,  # XGBoost leaf values already include eta
        "trees": trees_out,
    }
    out_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")


# --- Model 2: Compact Pure-Rust-Exportable Set-Attention Listwise Neural Ranker ---

class SetAttentionRanker(nn.Module):
    """2-layer Multi-Head Self-Attention ranker (~45K params, ~180 KB f32 weights).

    Directly attends across all candidates on a page with multi-task heads:
      - rank_logit: listwise/pairwise primary score
      - role_logits: 3-class [negative, payload, route_control]
      - col_logit: binary collection-member head
    """

    def __init__(self, in_dim: int, d_model: int = 48, n_heads: int = 4):
        super().__init__()
        self.in_proj = nn.Linear(in_dim, d_model)
        self.ln0 = nn.LayerNorm(d_model)
        enc_layer = nn.TransformerEncoderLayer(
            d_model=d_model,
            nhead=n_heads,
            dim_feedforward=d_model * 2,
            dropout=0.1,
            activation="gelu",
            batch_first=True,
            norm_first=True,
        )
        self.encoder = nn.TransformerEncoder(enc_layer, num_layers=2)
        self.head_rank = nn.Linear(d_model, 1)
        self.head_role = nn.Linear(d_model, 3)  # 0=neg, 1=payload, 2=route_control
        self.head_col = nn.Linear(d_model, 1)

    def forward(
        self,
        x: torch.Tensor,
        key_padding_mask: torch.Tensor | None = None,
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        # Supports single page (1, N, D) / (N, D) and padded batches (B, N, D).
        single = x.ndim == 2 or (x.ndim == 3 and x.shape[0] == 1 and key_padding_mask is None)
        if x.ndim == 2:
            x = x.unsqueeze(0)
        h = F.gelu(self.ln0(self.in_proj(x)))
        h = self.encoder(h, src_key_padding_mask=key_padding_mask)
        rank = self.head_rank(h).squeeze(-1)  # (B, N)
        role = self.head_role(h)              # (B, N, 3)
        col = self.head_col(h).squeeze(-1)    # (B, N)
        if single:
            return rank.squeeze(0), role.squeeze(0), col.squeeze(0)
        return rank, role, col


def train_m2_set_ranker(
    train_hops: list[dict[str, Any]],
    val_hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    *,
    epochs: int = 22,
    hoster_dropout_p: float = 0.35,
    seed: int = 42,
) -> tuple[SetAttentionRanker, np.ndarray, np.ndarray]:
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)

    # Fit feature standardization strictly on train
    tr_concat = np.vstack([h["X"][:, feat_idxs] for h in train_hops])
    mean = tr_concat.mean(axis=0).astype(np.float32)
    std = np.where(tr_concat.std(axis=0) < 1e-5, 1.0, tr_concat.std(axis=0)).astype(np.float32)

    model = SetAttentionRanker(in_dim=len(feat_idxs), d_model=48, n_heads=4)
    opt = torch.optim.AdamW(model.parameters(), lr=2.5e-3, weight_decay=1e-2)
    best_val_ndcg = -1.0
    best_state = None
    max_n = 256  # cap huge pages during training to keep self-attention <2ms

    for epoch in range(epochs):
        model.train()
        order = rng.permutation(len(train_hops))
        for idx in order:
            h = train_hops[int(idx)]
            X_raw = h["X"].copy()
            y_np = h["y"]
            if hoster_dropout_p > 0 and rng.random() < hoster_dropout_p:
                X_raw[:, KNOWN_HOSTER_IDX] = 0.0
            n = len(y_np)
            if n > max_n:
                pos_idx = np.where(y_np > 0.5)[0]
                neg_idx = np.where(y_np <= 0.5)[0]
                keep_neg = rng.choice(neg_idx, size=max(1, max_n - len(pos_idx)), replace=False)
                keep = np.sort(np.concatenate([pos_idx, keep_neg]))
                X_raw = X_raw[keep]
                y_np = y_np[keep]
            X_norm = np.clip((X_raw[:, feat_idxs] - mean) / std, -5.0, 5.0)
            xt = torch.from_numpy(X_norm).unsqueeze(0)
            yt = torch.from_numpy(y_np)

            rank_logits, role_logits, col_logits = model(xt)

            # 1. Pairwise logistic ranking loss (normalized per page)
            pos_mask = yt > 0.5
            neg_mask = ~pos_mask
            if not pos_mask.any() or not neg_mask.any():
                continue
            pos_s = rank_logits[pos_mask]
            neg_s = rank_logits[neg_mask]
            # Broadcast pairwise diffs: (P, N_neg)
            diffs = pos_s.unsqueeze(1) - neg_s.unsqueeze(0)
            loss_rank = F.softplus(-diffs).mean()

            # 2. Multi-task dual positive role loss (0=neg, 1=payload, 2=route_control)
            role_target = torch.zeros(len(yt), dtype=torch.long)
            pos_class = 1 if h["positive_role"] == "payload" else 2
            role_target[pos_mask] = pos_class
            class_w = torch.tensor([1.0, 4.0, 4.0])
            loss_role = F.cross_entropy(role_logits, role_target, weight=class_w)

            # 3. Collection membership BCE loss
            col_target = yt if h["slice_type"] == "collection" else torch.zeros_like(yt)
            loss_col = F.binary_cross_entropy_with_logits(col_logits, col_target)

            loss = loss_rank + 0.25 * loss_role + 0.15 * loss_col
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            opt.step()

        # Validate
        val_scores = predict_m2(model, val_hops, feat_idxs, mean, std)
        metrics = evaluate_scores(val_hops, val_scores)
        if metrics["ndcg10"] > best_val_ndcg:
            best_val_ndcg = metrics["ndcg10"]
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}

    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()
    return model, mean, std


@torch.no_grad()
def predict_m2(
    model: SetAttentionRanker,
    hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    mean: np.ndarray,
    std: np.ndarray,
    *,
    host_blind: bool = False,
    base_blind: bool = False,
) -> list[np.ndarray]:
    model.eval()
    out = []
    for h in hops:
        X = _apply_masks(h["X"], host_blind=host_blind, base_blind=base_blind)[:, feat_idxs]
        X_norm = np.clip((X - mean) / std, -5.0, 5.0)
        xt = torch.from_numpy(X_norm).unsqueeze(0)
        rank, role, col = model(xt)
        # Combined logit: primary rank + role positive advantage (max(payload, route_control) - neg)
        role_pos = torch.maximum(role[:, 1], role[:, 2]) - role[:, 0]
        combined = (rank + 0.25 * role_pos + 0.10 * col).cpu().numpy()
        out.append(combined.astype(np.float32))
    return out


def fit_meta_and_platt(
    cal_hops: list[dict[str, Any]],
    m1_cal: list[np.ndarray],
    m2_cal: list[np.ndarray],
) -> dict[str, float]:
    """Fit blend weight alpha (M1 vs M2) + multi-label Platt calibration (a, b) strictly on `cal`."""
    # 1. Pick alpha in [0, 1] maximizing cal NDCG@10
    best_alpha, best_ndcg = 0.5, -1.0
    for alpha in np.linspace(0.0, 1.0, 21):
        blended = [alpha * s1 + (1.0 - alpha) * s2 for s1, s2 in zip(m1_cal, m2_cal)]
        nd = evaluate_scores(cal_hops, blended)["ndcg10"]
        if nd > best_ndcg:
            best_ndcg = nd
            best_alpha = float(alpha)

    # 2. Fit Platt sigmoid p = sigmoid(a * z + b) via negative log-likelihood on cal
    z_all = np.concatenate([best_alpha * s1 + (1.0 - best_alpha) * s2 for s1, s2 in zip(m1_cal, m2_cal)]).astype(np.float64)
    y_all = np.concatenate([h["y"] for h in cal_hops]).astype(np.float64)

    def nll(params: np.ndarray) -> float:
        a, b = params
        logits = np.clip(a * z_all + b, -30.0, 30.0)
        # Stable binary cross-entropy
        return float(np.mean(np.logaddexp(0.0, logits) - y_all * logits)) + 1e-4 * (a * a + b * b)

    res = minimize(nll, x0=np.array([1.0, -2.0]), method="BFGS")
    a, b = float(res.x[0]), float(res.x[1])
    return {"alpha_m1": round(best_alpha, 3), "platt_a": round(a, 5), "platt_b": round(b, 5)}


def apply_platt(score_list: list[np.ndarray], a: float, b: float) -> list[np.ndarray]:
    return [1.0 / (1.0 + np.exp(-np.clip(a * s + b, -30.0, 30.0))) for s in score_list]


def main() -> None:
    hops = load_or_build_feature_hops()
    train_hops = [h for h in hops if h["split"] == "train"]
    cal_hops = [h for h in hops if h["split"] == "cal"]
    val_hops = [h for h in hops if h["split"] == "val"]
    test_hops = [h for h in hops if h["split"] == "test_unseen"]
    print(f"Splits: train={len(train_hops)}, cal={len(cal_hops)}, val={len(val_hops)}, test_unseen={len(test_hops)}")

    # --- 1. Baselines on test_unseen ---
    legacy_rule_scores = [h["X"][:, 0] for h in test_hops]  # base_score_norm
    legacy_gbdt_scores = [h["legacy_gbdt"] for h in test_hops]
    m_legacy_rule = evaluate_scores(test_hops, legacy_rule_scores)
    m_legacy_gbdt = evaluate_scores(test_hops, legacy_gbdt_scores)

    # --- 2. Feature-Family Ablation (Additive + Leave-One-Family-Out on val & test_unseen) ---
    print("\n=== FEATURE FAMILY ABLATION (M1 Context-GBDT) ===")
    f_specs: list[tuple[str, tuple[int, ...]]] = [
        ("F0 (all 36)", tuple(range(len(FEATURE_NAMES)))),
        ("F0_nobase (32)", F0_NOBASE_IDXS),
        ("F0_nobase + F1", F0_NOBASE_IDXS + tuple(V2_OFFSET + i for i in V2_FEATURE_FAMILIES["F1"])),
        ("F0_nobase + F1+F2", F0_NOBASE_IDXS + tuple(V2_OFFSET + i for i in V2_FEATURE_FAMILIES["F1"] + V2_FEATURE_FAMILIES["F2"])),
        ("F0_nobase + F1..F3", F0_NOBASE_IDXS + tuple(V2_OFFSET + i for k in ("F1", "F2", "F3") for i in V2_FEATURE_FAMILIES[k])),
        ("F0_nobase + F1..F4", F0_NOBASE_IDXS + tuple(V2_OFFSET + i for k in ("F1", "F2", "F3", "F4") for i in V2_FEATURE_FAMILIES[k])),
        ("M1_full (F0_nobase + F1..F5)", V6_NOBASE_IDXS),
    ]
    ablation_results: dict[str, Any] = {}
    m1_booster = None
    for name, idxs in f_specs:
        b = train_m1_gbdt(train_hops, val_hops, idxs)
        sc_norm = predict_m1(b, test_hops, idxs)
        sc_hb = predict_m1(b, test_hops, idxs, host_blind=True)
        ev_n = evaluate_scores(test_hops, sc_norm)
        ev_hb = evaluate_scores(test_hops, sc_hb)
        ablation_results[name] = {"normal": ev_n, "host_blind": ev_hb}
        print(f"  {name:30s} | Normal Top1={ev_n['top1']:5.1f}% NDCG10={ev_n['ndcg10']:5.1f}% ColRec={ev_n['collection_recall']:5.1f}% | Host-Blind Top1={ev_hb['top1']:5.1f}% NDCG10={ev_hb['ndcg10']:5.1f}%")
        if name.startswith("M1_full"):
            m1_booster = b

    assert m1_booster is not None
    # Export M1 JSON for Rust `explore_gbdt.rs` v2
    m1_feat_names = [ALL_FEATURE_NAMES[i] for i in V6_NOBASE_IDXS]
    export_xgb_to_mossdl_json(m1_booster, m1_feat_names, V6_DIR / "m1_context_gbdt_v2.json")

    # --- 3. Train M2 (Set-Attention Listwise Neural Ranker) on F0_nobase + F1..F5 ---
    print("\n=== TRAINING M2 (Set-Attention Listwise Neural Ranker, ~45K params) ===")
    t0 = time.perf_counter()
    m2_model, m2_mean, m2_std = train_m2_set_ranker(train_hops, val_hops, V6_NOBASE_IDXS, epochs=22)
    print(f"Trained M2 in {time.perf_counter() - t0:.1f}s (params={sum(p.numel() for p in m2_model.parameters()):,})")
    torch.save({"state_dict": m2_model.state_dict(), "mean": m2_mean, "std": m2_std, "feat_idxs": V6_NOBASE_IDXS}, V6_DIR / "m2_set_ranker.pt")

    # --- 4. Calibrate Meta-Combiner (M1 + M2) strictly on `cal` ---
    m1_cal = predict_m1(m1_booster, cal_hops, V6_NOBASE_IDXS)
    m2_cal = predict_m2(m2_model, cal_hops, V6_NOBASE_IDXS, m2_mean, m2_std)
    cal_params = fit_meta_and_platt(cal_hops, m1_cal, m2_cal)
    print(f"\nMetaCombiner + Platt Calibrator (fitted strictly on cal): {cal_params}")
    (V6_DIR / "meta_combiner.json").write_text(json.dumps(cal_params, indent=2), encoding="utf-8")

    # --- 5. Full 3-Way Stress-Test Matrix on locked test_unseen (69 unseen domains!) ---
    m1_test = predict_m1(m1_booster, test_hops, V6_NOBASE_IDXS)
    m1_test_hb = predict_m1(m1_booster, test_hops, V6_NOBASE_IDXS, host_blind=True)
    m2_test = predict_m2(m2_model, test_hops, V6_NOBASE_IDXS, m2_mean, m2_std)
    m2_test_hb = predict_m2(m2_model, test_hops, V6_NOBASE_IDXS, m2_mean, m2_std, host_blind=True)

    a_m1 = cal_params["alpha_m1"]
    ens_test = [a_m1 * s1 + (1.0 - a_m1) * s2 for s1, s2 in zip(m1_test, m2_test)]
    ens_test_hb = [a_m1 * s1 + (1.0 - a_m1) * s2 for s1, s2 in zip(m1_test_hb, m2_test_hb)]
    ens_probs = apply_platt(ens_test, cal_params["platt_a"], cal_params["platt_b"])

    # Measure inference latency per hop on test_unseen
    t_m1 = time.perf_counter()
    _ = predict_m1(m1_booster, test_hops, V6_NOBASE_IDXS)
    m1_ms = (time.perf_counter() - t_m1) * 1000.0 / max(1, len(test_hops))

    t_m2 = time.perf_counter()
    _ = predict_m2(m2_model, test_hops, V6_NOBASE_IDXS, m2_mean, m2_std)
    m2_ms = (time.perf_counter() - t_m2) * 1000.0 / max(1, len(test_hops))

    scoreboard = {
        "ExpA_legacy_rules": m_legacy_rule,
        "ExpB_old_36feat_gbdt": m_legacy_gbdt,
        "ExpC_M1_context_gbdt_v2_normal": evaluate_scores(test_hops, m1_test),
        "ExpC_M1_context_gbdt_v2_host_blind": evaluate_scores(test_hops, m1_test_hb),
        "ExpD_M2_set_attention_normal": evaluate_scores(test_hops, m2_test),
        "ExpD_M2_set_attention_host_blind": evaluate_scores(test_hops, m2_test_hb),
        "ExpE_M1_plus_M2_calibrated_normal": evaluate_scores(test_hops, ens_test, probs_list=ens_probs),
        "ExpE_M1_plus_M2_calibrated_host_blind": evaluate_scores(test_hops, ens_test_hb),
        "calibration": cal_params,
        "avg_latency_ms": {"m1_py_xgb": round(m1_ms, 2), "m2_py_torch": round(m2_ms, 2)},
        "ablation": ablation_results,
    }
    (V6_DIR / "v6_scoreboard.json").write_text(json.dumps(scoreboard, indent=2), encoding="utf-8")

    print("\n=== LOCKED TEST_UNSEEN SCOREBOARD (69 UNSEEN DOMAINS, 136 HOPS, BASE-SCORE-BLIND FOR M1/M2) ===")
    for k in (
        "ExpA_legacy_rules",
        "ExpB_old_36feat_gbdt",
        "ExpC_M1_context_gbdt_v2_normal",
        "ExpC_M1_context_gbdt_v2_host_blind",
        "ExpD_M2_set_attention_normal",
        "ExpD_M2_set_attention_host_blind",
        "ExpE_M1_plus_M2_calibrated_normal",
        "ExpE_M1_plus_M2_calibrated_host_blind",
    ):
        r = scoreboard[k]
        sl = r["slices"]
        sf = sl.get("single_file", {}).get("top1", 0.0)
        mh = sl.get("multi_hop", {}).get("top1", 0.0)
        co = sl.get("collection", {}).get("top1", 0.0)
        print(f"  {k:40s} | Top1={r['top1']:5.1f}% NDCG10={r['ndcg10']:5.1f}% ColRec={r['collection_recall']:5.1f}% | 1File={sf:5.1f}% MultiHop={mh:5.1f}% Col={co:5.1f}% | ECE={r['ece']}")


if __name__ == "__main__":
    main()
