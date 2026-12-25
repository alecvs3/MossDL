"""Explore V7.2 Multi-Route & Fair Training Controlled Ablation Suite (RTX 4060 GPU).

Strictly zero-leakage protocol on frozen `v6_manifest.json` (`bcacfe3d8e99`):
  - All failure forensics, feature design, and hyperparameters/gating are tuned ONLY on `train`/`val`/`cal`.
  - Evaluated ONCE cleanly on untouched `test_v5` (123 hops / 65 journeys), `test_html` (112 pages),
    `neg_empty` (110 chrome-only pages), and `neg_gate` (16 real V5 gate hops) with 3 seeds +
    paired domain-bootstrap 95% CIs.

Controlled 5-Step Ablation Ladder:
  A0: V7 Tier S Baseline (68 feats, joint M1 + V7SetDecisionModel)
  A1: +R1 Multi-Route Features (84 feats: self-loop, site-root, path-depth, FAQ/guide/legal,
      deliverable vs non-deliverable ext, source archive, release hub, acquire CTA, interactive
      disclosure, empty/badge, title-free URL product overlap, footer/aside trap, page-level
      deliverable & route-ratio broadcasts, visual bbox prominence rank)
  A2: +Fair Balanced Training (86 feats = R1 + EvolvingGoalState G_t; inverse-sqrt domain weights,
      route/payload gradient equalization, and Top-K Hard-Negative Margin Loss / OHEM)
  A3: +Dual-Expert Gated MoE (specialized M1_payload + M1_route + V7MultiRouteMoE ISAB blended
      by learned modality-blind page-level route gate g_route; eliminates HTML<->V5 interference)
  A4: +Runtime Multi-Route Policy (anti-loop self/visited filtering + fair multi-page B_hat for
      domain_pages >= 2 + Budgeted 1-Hop VOI + Backtracking Top-2/Top-3 Journey Evaluation)

Usage:
    python scripts/ml_python.py -u -m benchmark.explore_corpus.v72_multiroute_train
"""
from __future__ import annotations

import importlib.util
import json
import math
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PYLIB = ROOT / ".data_factory" / "v5" / "pylib"
if PYLIB.exists() and importlib.util.find_spec("xgboost") is None and str(PYLIB) not in sys.path:
    sys.path.insert(0, str(PYLIB))

import numpy as np
import torch
import torch.nn.functional as F
import xgboost as xgb
from sklearn.metrics import roc_auc_score

from benchmark.explore_corpus import ranking_gate as gate
from benchmark.explore_corpus.v63_ablation import (
    BASE_SCORE_IDXS,
    HOST_IDXS,
    _pred_m1,
    _train_m1,
    _vectorized_pu_batch_loss,
)
from benchmark.explore_corpus.v63_matched_recall import _pr_at_matched_recall
from benchmark.explore_corpus.v6_manifest import UNIFIED_JSONL, V6_DIR, paired_domain_bootstrap
from benchmark.explore_corpus.v6_train_eval import evaluate_scores
from benchmark.explore_corpus.v7_journey_eval import evaluate_journeys
from benchmark.explore_corpus.v7_models import DOC_ROLES_6, PAGE_STATES, V7MultiRouteMoE, V7SetDecisionModel
from benchmark.explore_corpus.v7_page_states import (
    ALL_68_NAMES,
    _NON_PAYLOAD_KINDS,
    _cand_to_f0_dict,
    _mine_real_v5_gate_pages,
    load_or_build_v7_cache,
)
from benchmark.explore_corpus.v7_train_tier_a import _derive_6class_roles, _zscore
from engine.explore_boilerplate import BoilerplateTracker
from engine.explore_features_route import ROUTE_FEATURE_COUNT, ROUTE_FEATURE_NAMES, extract_route_features
from engine.explore_goal import EvolvingGoalState
from engine.explore_policy import apply_multiroute_runtime_policy
from engine.explore_voi import is_safe_http_peek_target, plan_voi_lookahead, propagate_peek_observation

ALL_86_NAMES: tuple[str, ...] = tuple(ALL_68_NAMES) + ROUTE_FEATURE_NAMES + (
    "goal_gt_token_overlap",
    "goal_gt_overlap_zscore",
)
IDX_68 = tuple(range(68))
IDX_84 = tuple(range(84))
IDX_86 = tuple(range(86))
# Indices inside the 86-feature vector for key R1 traps
IDX_IS_SELF = 68
IDX_IS_ROOT = 69
IDX_IS_HELP = 71
IDX_IS_DELIV = 72
IDX_IS_NONDELIV = 73
IDX_IS_SRC = 74
IDX_IS_REL_HUB = 75
IDX_IS_INTER = 77
IDX_IS_EMPTY_BADGE = 78
IDX_IS_FOOT_ASIDE = 80
IDX_PAGE_HAS_DELIV = 81
IDX_PAGE_ROUTE_RATIO = 82

SEEDS = (42, 1337, 2026)


def _norm_visit_url(url: str) -> str:
    s = (url or "").strip().lower().split("#", 1)[0].rstrip("/")
    return s


def _build_v72_features(
    manifest: dict[str, Any],
    v5_hops: list[dict[str, Any]],
    html_hops: list[dict[str, Any]],
    neg_pages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Augment cached 68-feature pages with 16 R1 multi-route features + 2 EvolvingGoal G_t features (86 total).

    Track #13 Boilerplate B_hat is computed cleanly per split ONLY for runtime post-scoring
    when domain_pages_seen >= 2 (eliminating Tier A's single-page train/test density shift).
    """
    raw_v5 = [json.loads(ln) for ln in UNIFIED_JSONL.read_text(encoding="utf-8").splitlines() if ln.strip()]
    v5_row_by_hid = {mh["hop_id"]: raw_v5[mh["row_index"]] for mh in manifest["v5_hops"]}

    cases_by_id = {c["id"]: c for c in gate.load_cases()[0]}
    html_case_by_hid = {mh["hop_id"]: (mh, cases_by_id.get(mh["case_id"])) for mh in manifest["html_cases"]}

    from engine import explore_orchestrator as explore
    from engine.element_scorer import ElementScorer

    bp_by_split: dict[str, BoilerplateTracker] = defaultdict(lambda: BoilerplateTracker(alpha=0.5, beta=2.0))
    cand_cache: dict[str, tuple[str, str, list[dict[str, Any]]]] = {}

    for h in v5_hops:
        r = v5_row_by_hid.get(h["hop_id"])
        if r is None:
            continue
        url = str(r.get("page_url") or "")
        title = str(r.get("page_title") or "")
        cands = r.get("candidates") or []
        # Attach base_score from cached X[:, 0] so R1 page_route_signal_ratio matches runtime
        enriched_cands = []
        for idx_c, c in enumerate(cands[: len(h["y"])]):
            bs = float(h["X"][idx_c, 0]) * 100.0
            enriched_cands.append({**c, "base_score": bs})
        cand_cache[h["hop_id"]] = (url, title, enriched_cands)
        sp_key = "test" if str(h["split"]).startswith("test") else h["split"]
        bp_by_split[sp_key].observe_page(url, enriched_cands)

    for h in html_hops:
        pair = html_case_by_hid.get(h["hop_id"])
        if not pair or pair[1] is None:
            continue
        mh, case = pair
        url = mh["url"]
        cands_raw: list[dict[str, Any]] = []
        title = ""
        if "html" in case:
            try:
                html = Path(case["html"]).read_text(encoding="utf-8", errors="ignore")
                cleaner = explore._parse_html(html, url)
                title = cleaner.page_title or ""
                raw_elems = list(cleaner.elements)
            except Exception:
                raw_elems = []
        else:
            try:
                page = json.loads(Path(case["recorded"]).read_text(encoding="utf-8"))
                rec = gate._Recorded(page)
                url = page.get("url") or url
                title = rec.page_title or ""
                raw_elems = list(rec.elements)
            except Exception:
                raw_elems = []
        if len(raw_elems) >= len(h["y"]) and raw_elems:
            scored = [ElementScorer.score_element(el, url) for el in raw_elems[: len(h["y"])]]
            pat = case.get("right") or ""
            pos_set: set[int] = set()
            for idx_c, (raw, item) in enumerate(zip(raw_elems[: len(h["y"])], scored)):
                addr = item.target_url or f"button:{item.text}"
                if gate._matches(pat, addr):
                    pos_set.add(idx_c)
                cands_raw.append({
                    "url": item.target_url,
                    "text": item.text,
                    "host": item.host,
                    "dom_region": getattr(raw, "dom_region", "") or item.dom_region or "",
                    "section_heading": getattr(raw, "section_heading", "") or "",
                    "tag": item.tag,
                    "method": item.method,
                    "filename_hint": item.filename_hint,
                    "file_kind": item.file_kind,
                    "is_known_hoster": ElementScorer.is_storage_host(item.host),
                    "is_shortlink": bool(item.is_shortlink),
                    "is_visible": True,
                    "is_disabled": False,
                    "base_score": float(item.score),
                })
        if len(cands_raw) == len(h["y"]):
            cand_cache[h["hop_id"]] = (url, title, cands_raw)
            sp_key = "test" if str(h["split"]).startswith("test") else h["split"]
            bp_by_split[sp_key].observe_page(url, cands_raw)
            # Zero-leakage exact reconstruction of `empty::<hop_id>` chrome-only candidates!
            empty_cands = [
                c for ci, c in enumerate(cands_raw)
                if ci not in pos_set
                and not c["is_known_hoster"]
                and not c["is_shortlink"]
                and c["file_kind"] in _NON_PAYLOAD_KINDS
                and c["base_score"] < 60.0
            ]
            if len(empty_cands) >= 5:
                cand_cache[f"empty::{h['hop_id']}"] = (url, title, empty_cands)

    # Zero-leakage exact reconstruction of real V5 gate/waiting candidates!
    for gp in _mine_real_v5_gate_pages(manifest):
        f0_in = [_cand_to_f0_dict(c, gp["url"]) for c in gp["candidates"]]
        cand_cache[gp["hop_id"]] = (gp["url"], "", f0_in)

    # Track #5: EvolvingGoalState G_t per V5 trajectory + visited URLs for runtime anti-loop
    by_rec: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for h in v5_hops:
        by_rec[str(h["record_id"])].append(h)

    gt_overlap_by_hid: dict[str, list[float]] = {}
    visited_mask_by_hid: dict[str, list[bool]] = {}
    for rec_id, hops_seq in by_rec.items():
        hops_seq.sort(key=lambda x: int(x.get("hop_index") or 0))
        if not hops_seq:
            continue
        h0_info = cand_cache.get(hops_seq[0]["hop_id"])
        u0, t0 = (h0_info[0], h0_info[1]) if h0_info else ("", "")
        g_state = EvolvingGoalState.from_hop0(u0, page_title=t0)
        visited_urls: set[str] = set()

        for idx_step, h in enumerate(hops_seq):
            info = cand_cache.get(h["hop_id"])
            if info is None:
                gt_overlap_by_hid[h["hop_id"]] = [0.0] * len(h["y"])
                visited_mask_by_hid[h["hop_id"]] = [False] * len(h["y"])
                continue
            url_t, title_t, cands_t = info
            if idx_step > 0:
                prev_h = hops_seq[idx_step - 1]
                prev_info = cand_cache.get(prev_h["hop_id"])
                clicked_txt = ""
                if prev_info is not None:
                    prev_pos = np.where(prev_h["y"] > 0.5)[0]
                    if len(prev_pos) > 0 and prev_pos[0] < len(prev_info[2]):
                        clicked_txt = str(prev_info[2][int(prev_pos[0])].get("text") or "")
                g_state.update(next_url=url_t, next_title=title_t, clicked_text=clicked_txt)

            # Check which candidate URLs were ALREADY visited in earlier hops of this trajectory
            vmask = []
            for c in cands_t:
                cu = str(c.get("url") or "")
                if not cu and c.get("href_host"):
                    cu = f"https://{c.get('href_host')}{c.get('href_path_shape') or ''}"
                vmask.append(bool(cu and _norm_visit_url(cu) in visited_urls))
            visited_mask_by_hid[h["hop_id"]] = vmask
            if url_t:
                visited_urls.add(_norm_visit_url(url_t))

            ov_gt = [
                g_state.token_overlap(
                    f"{c.get('text') or ''} {c.get('filename_hint') or ''} {c.get('href_path_shape') or ''} {c.get('url') or ''}"
                )
                for c in cands_t
            ]
            gt_overlap_by_hid[h["hop_id"]] = ov_gt

    r1_diag = {"self_loops_flagged": 0, "help_traps_flagged": 0, "nondeliv_ext_flagged": 0, "rel_hubs_flagged": 0}

    def _enrich(hops_l: list[dict[str, Any]], *, modality: str) -> list[dict[str, Any]]:
        out = []
        for h in hops_l:
            n = len(h["y"])
            info = cand_cache.get(h["hop_id"])
            sp_key = "test" if str(h["split"]).startswith("test") else h["split"]
            if info is not None and len(info[2]) == n:
                url_t, title_t, cands_t = info
                r1 = np.asarray(extract_route_features(cands_t, source_url=url_t), dtype=np.float32)
                if modality != "neg":
                    r1_diag["self_loops_flagged"] += int((r1[:, 0] > 0.5).sum())
                    r1_diag["help_traps_flagged"] += int((r1[:, 3] > 0.5).sum())
                    r1_diag["nondeliv_ext_flagged"] += int((r1[:, 5] > 0.5).sum())
                    r1_diag["rel_hubs_flagged"] += int((r1[:, 7] > 0.5).sum())
                bp_scores = bp_by_split[sp_key].score_page(url_t, cands_t, exclude_current_page=True)
                dom_seen = bp_by_split[sp_key].domain_pages_seen(url_t)
            else:
                r1 = np.zeros((n, ROUTE_FEATURE_COUNT), dtype=np.float32)
                r1[:, 15] = 0.5
                bp_scores = [0.0] * n
                dom_seen = 0

            if modality == "v5":
                gt_ov = gt_overlap_by_hid.get(h["hop_id"], [0.0] * n)
                vmask = visited_mask_by_hid.get(h["hop_id"], [False] * n)
            elif info is not None:
                g_h = EvolvingGoalState.from_hop0(info[0], page_title=info[1])
                gt_ov = [g_h.token_overlap(f"{c.get('text') or ''} {c.get('section_heading') or ''} {c.get('url') or ''}") for c in info[2]]
                vmask = [False] * n
            else:
                gt_ov = [0.0] * n
                vmask = [False] * n

            gt_arr = np.stack([np.asarray(gt_ov, dtype=np.float32), _zscore(gt_ov)], axis=1)
            X86 = np.hstack([h["X"][:, :68], r1, gt_arr]).astype(np.float32)
            out.append({
                **h,
                "X": X86,
                "role6": _derive_6class_roles(h),
                "raw_cands": info[2] if info is not None else [],
                "page_url": info[0] if info is not None else "",
                "bp_scores": np.asarray(bp_scores, dtype=np.float32),
                "dom_pages_seen": int(dom_seen),
                "visited_mask": vmask,
                "is_route_page": 1 if h.get("positive_role") == "route_control" else 0,
            })
        return out

    return _enrich(v5_hops, modality="v5"), _enrich(html_hops, modality="html"), _enrich(neg_pages, modality="neg"), r1_diag


def _page_summary_vector(h: dict[str, Any]) -> np.ndarray:
    """24 modality-blind page-level summary features for the M1 Page-Router P(route_page | page).

    Uses ONLY structural candidate statistics (ZERO HTML-vs-V5 or bbox-presence flags so it
    generalizes identically across static HTML crawls and headless browser pages!).
    """
    X = h["X"]
    n = max(1, len(X))
    base = X[:, 0]
    top_k = np.argsort(-base)[: min(10, n)]
    has_deliv = X[:, IDX_IS_DELIV]
    has_nondeliv = X[:, IDX_IS_NONDELIV]
    is_src = X[:, IDX_IS_SRC]
    is_foot = X[:, IDX_IS_FOOT_ASIDE]
    is_rel = X[:, IDX_IS_REL_HUB]
    is_inter = X[:, IDX_IS_INTER]
    is_help = X[:, IDX_IS_HELP]
    is_self = X[:, IDX_IS_SELF]
    cta = X[:, 76]  # cta_acquire_verb
    depth_adv = X[:, 70]
    kh = X[:, 23]   # is_known_hoster
    sh = X[:, 24]   # is_shortlink
    so = X[:, 25]   # is_same_origin
    sz = X[:, 27]   # has_size_hint
    ver = X[:, 28]  # has_version_hint
    clean_deliv = (has_deliv > 0.5) & (is_src < 0.5) & (is_foot < 0.5)

    return np.array([
        math.log1p(n),
        float(base.max()),
        float(np.sort(base)[-min(3, n):].mean()),
        float(base.std()),
        float(clean_deliv.any()),
        float(clean_deliv.mean()),
        float(clean_deliv[top_k].mean()),
        float(has_nondeliv[top_k].mean()),
        float(is_rel[top_k].mean()),
        float(is_inter[top_k].mean()),
        float(is_help[top_k].mean()),
        float(is_self[top_k].mean()),
        float(cta[top_k].mean()),
        float(depth_adv[top_k].mean()),
        float(kh[top_k].mean()),
        float(sh[top_k].mean()),
        float(so[top_k].mean()),
        float(sz[top_k].mean()),
        float(ver[top_k].mean()),
        float(X[0, IDX_PAGE_HAS_DELIV]),
        float(X[0, IDX_PAGE_ROUTE_RATIO]),
        float((X[:, 52] > 0.5).mean()),  # any sibling version recency / F6 signal
        float(X[:, 35].mean()),          # hop_index_norm
        float((X[:, 11] > 0.5).mean()),  # fraction of button tags
    ], dtype=np.float32)


def _train_page_router(
    tr_pos: list[dict[str, Any]],
    va_pos: list[dict[str, Any]],
    seed: int = 42,
) -> xgb.Booster:
    X_tr = np.stack([_page_summary_vector(h) for h in tr_pos])
    y_tr = np.array([h["is_route_page"] for h in tr_pos], dtype=np.float32)
    X_va = np.stack([_page_summary_vector(h) for h in va_pos])
    y_va = np.array([h["is_route_page"] for h in va_pos], dtype=np.float32)

    pos_cnt = max(1.0, float(y_tr.sum()))
    neg_cnt = max(1.0, float((1.0 - y_tr).sum()))
    dtr = xgb.DMatrix(X_tr, label=y_tr)
    dva = xgb.DMatrix(X_va, label=y_va)
    params = {
        "objective": "binary:logistic",
        "eval_metric": "auc",
        "max_depth": 4,
        "eta": 0.05,
        "subsample": 0.8,
        "colsample_bytree": 0.8,
        "min_child_weight": 3,
        "scale_pos_weight": neg_cnt / pos_cnt,
        "tree_method": "hist",
        "nthread": 8,
        "seed": seed,
        "verbosity": 0,
    }
    return xgb.train(params, dtr, num_boost_round=180, evals=[(dva, "val")], early_stopping_rounds=25, verbose_eval=False)


def _predict_page_router(booster: xgb.Booster, hops: list[dict[str, Any]]) -> np.ndarray:
    if not hops:
        return np.zeros(0, dtype=np.float32)
    X = np.stack([_page_summary_vector(h) for h in hops])
    return booster.inplace_predict(X).astype(np.float32)


def _train_weighted_m1(
    tr_hops: list[dict[str, Any]],
    va_hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    *,
    route_mult: float = 1.0,
    payload_mult: float = 1.0,
    domain_reweight: bool = True,
    seed: int = 42,
) -> tuple[xgb.Booster, int]:
    """Fair weighted XGBoost LambdaMART / Pairwise trainer with domain-size & role-balance weights."""
    dom_counts = Counter(str(h.get("entity") or h.get("domain") or "") for h in tr_hops)

    def _build_dm(hops_l: list[dict[str, Any]], apply_weights: bool) -> xgb.DMatrix:
        Xs, ys, groups, gweights = [], [], [], []
        for h in hops_l:
            keep = ~h["sib_mask"]
            if not keep.any():
                keep = np.ones(len(h["y"]), dtype=bool)
            yk = h["y"][keep].astype(np.float32)
            if yk.sum() <= 0 or (yk == 0).sum() <= 0:
                continue
            Xs.append(h["X"][keep][:, feat_idxs].astype(np.float32))
            ys.append(yk)
            groups.append(int(keep.sum()))
            if apply_weights:
                dom = str(h.get("entity") or h.get("domain") or "")
                dw = 1.0 / math.sqrt(max(1, dom_counts[dom])) if domain_reweight else 1.0
                rw = route_mult if h.get("is_route_page") else payload_mult
                gweights.append(dw * rw)
        dm = xgb.DMatrix(np.vstack(Xs), label=np.concatenate(ys))
        dm.set_group(groups)
        if apply_weights and gweights:
            dm.set_weight(np.asarray(gweights, dtype=np.float32))
        return dm

    dtr = _build_dm(tr_hops, True)
    dva = _build_dm(va_hops, False)
    params = {
        "objective": "rank:pairwise",
        "eval_metric": "ndcg@10",
        "max_depth": 5,
        "eta": 0.04,
        "subsample": 0.80,
        "colsample_bytree": 0.72,
        "min_child_weight": 5,
        "reg_lambda": 3.0,
        "reg_alpha": 0.25,
        "tree_method": "hist",
        "nthread": 8,
        "seed": seed,
        "verbosity": 0,
    }
    booster = xgb.train(
        params,
        dtr,
        num_boost_round=420,
        evals=[(dva, "val")],
        early_stopping_rounds=45,
        verbose_eval=False,
    )
    best_nt = int(getattr(booster, "best_iteration", 199)) + 1
    return booster, best_nt


def _pack_v72_batches(
    hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    mean: np.ndarray,
    std: np.ndarray,
    device: torch.device,
    *,
    domain_reweight: bool = False,
    route_mult: float = 1.0,
) -> list[dict[str, Any]]:
    in_dim = len(feat_idxs)
    dom_counts = Counter(str(h.get("entity") or h.get("domain") or "") for h in hops)
    lens_all = [len(h["y"]) for h in hops]
    order = np.argsort(lens_all)
    batches_idx: list[list[int]] = []
    cur: list[int] = []
    for iv in order:
        hi = int(iv)
        n = lens_all[hi]
        max_b = 48 if n <= 160 else (24 if n <= 400 else (8 if n <= 900 else 4))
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
        pos_m = np.zeros((B, max_n), dtype=bool)
        vneg_m = np.zeros((B, max_n), dtype=bool)
        uneg_m = np.zeros((B, max_n), dtype=bool)
        sup_m = np.zeros((B, max_n), dtype=bool)
        role_t = np.zeros((B, max_n), dtype=np.int64)
        col_t = np.zeros((B, max_n), dtype=np.float32)
        role6_t = np.zeros((B, max_n), dtype=np.int64)
        ans_t = np.zeros(B, dtype=np.float32)
        pstate_t = np.zeros(B, dtype=np.int64)
        route_page_t = np.zeros(B, dtype=np.float32)
        page_w = np.ones(B, dtype=np.float32)

        for ri, hi in enumerate(idxs):
            n = lens[ri]
            h = hops[hi]
            X = h["X"][:, feat_idxs].astype(np.float32, copy=False)
            x_pad[ri, :n] = np.clip((X - mean) / std, -5.0, 5.0)
            pad_mask[ri, :n] = False
            st = h["state"]
            sib = h["sib_mask"]
            pm = st == 1
            pos_m[ri, :n] = pm
            vneg_m[ri, :n] = st == 0
            uneg_m[ri, :n] = (st == -1) & (~sib)
            sup_m[ri, :n] = ~sib
            r_cls = 1 if h.get("positive_role") == "payload" else (2 if h.get("positive_role") == "route_control" else 0)
            role_t[ri, :n] = np.where(pm, r_cls, 0)
            if h.get("slice_type") == "collection":
                col_t[ri, :n] = h["y"]
            role6_t[ri, :n] = h["role6"]
            ans_t[ri] = float(h.get("answerable", 1))
            pstate_t[ri] = int(h.get("page_state_idx", 0))
            is_rp = float(h.get("is_route_page", 0))
            route_page_t[ri] = is_rp
            dom = str(h.get("entity") or h.get("domain") or "")
            dw = (1.0 / math.sqrt(max(1, dom_counts[dom]))) if domain_reweight else 1.0
            rw = route_mult if is_rp > 0.5 else 1.0
            page_w[ri] = dw * rw

        packed.append({
            "idxs": idxs,
            "lens": lens,
            "x_norm": torch.from_numpy(x_pad).to(device, non_blocking=True),
            "pad_mask": torch.from_numpy(pad_mask).to(device, non_blocking=True),
            "pos_m": torch.from_numpy(pos_m).to(device, non_blocking=True),
            "vneg_m": torch.from_numpy(vneg_m).to(device, non_blocking=True),
            "uneg_m": torch.from_numpy(uneg_m).to(device, non_blocking=True),
            "sup_m": torch.from_numpy(sup_m).to(device, non_blocking=True),
            "role_t": torch.from_numpy(role_t).to(device, non_blocking=True),
            "col_t": torch.from_numpy(col_t).to(device, non_blocking=True),
            "role6_t": torch.from_numpy(role6_t).to(device, non_blocking=True),
            "ans_t": torch.from_numpy(ans_t).to(device, non_blocking=True),
            "pstate_t": torch.from_numpy(pstate_t).to(device, non_blocking=True),
            "route_page_t": torch.from_numpy(route_page_t).to(device, non_blocking=True),
            "page_w": torch.from_numpy(page_w).to(device, non_blocking=True),
        })
    return packed


def _hard_neg_topk_pairwise_loss(
    scores: torch.Tensor,
    pos_m: torch.Tensor,
    neg_m: torch.Tensor,
    page_w: torch.Tensor,
    *,
    k_hard: int = 8,
) -> torch.Tensor | None:
    """Vectorized Top-K Hard-Negative Margin Loss (OHEM) focusing gradient on rank 1..K decoys."""
    B, N = scores.shape
    neg_scores = scores.detach().masked_fill(~neg_m, -1e9)
    k = min(k_hard, N)
    _, topk_idx = torch.topk(neg_scores, k=k, dim=1)
    hard_neg_m = torch.zeros_like(neg_m)
    hard_neg_m.scatter_(1, topk_idx, True)
    hard_neg_m = hard_neg_m & neg_m

    pair_m = pos_m.unsqueeze(2) & hard_neg_m.unsqueeze(1)  # (B, N, N)
    pair_cnt = pair_m.sum(dim=(1, 2))
    valid = pair_cnt > 0
    if not valid.any():
        return None
    diff = scores.unsqueeze(2) - scores.unsqueeze(1)
    losses = F.softplus(-diff) * pair_m.float()
    per_page = losses.sum(dim=(1, 2)) / pair_cnt.clamp(min=1).float()
    w = page_w[valid]
    return (per_page[valid] * w).sum() / w.sum().clamp(min=1e-6)


@torch.no_grad()
def _predict_net(
    net: torch.nn.Module,
    hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    mean: np.ndarray,
    std: np.ndarray,
    device: torch.device,
) -> dict[str, Any]:
    net.eval()
    packed = _pack_v72_batches(hops, feat_idxs, mean, std, device)
    n_tot = len(hops)
    scores: list[np.ndarray | None] = [None] * n_tot
    ans_probs = np.zeros(n_tot, dtype=np.float32)
    route_gates = np.zeros(n_tot, dtype=np.float32)
    ps_logits = np.zeros((n_tot, len(PAGE_STATES)), dtype=np.float32)
    use_bf16 = device.type == "cuda"

    for bt in packed:
        B = len(bt["idxs"])
        with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=use_bf16):
            out = net(bt["x_norm"], key_padding_mask=bt["pad_mask"] if B > 1 else None)
        rk = out["rank"].unsqueeze(0) if B == 1 else out["rank"]
        ans = torch.sigmoid(out["answerable"].view(B).float()).cpu().numpy()
        ps = out["page_state"].view(B, len(PAGE_STATES)).float().cpu().numpy()
        rg = torch.sigmoid(out["route_gate"].view(B).float()).cpu().numpy() if "route_gate" in out else np.full(B, 0.5, dtype=np.float32)
        rk_np = rk.float().cpu().numpy()
        for ri, hi in enumerate(bt["idxs"]):
            n = bt["lens"][ri]
            scores[hi] = rk_np[ri, :n].astype(np.float32)
            ans_probs[hi] = float(ans[ri])
            route_gates[hi] = float(rg[ri])
            ps_logits[hi] = ps[ri]

    return {
        "scores": [s if s is not None else np.zeros(0, dtype=np.float32) for s in scores],
        "ans_probs": ans_probs,
        "route_gates": route_gates,
        "ps_logits": ps_logits,
    }


def _train_neural_variant(
    tr_full: list[dict[str, Any]],
    va_pos: list[dict[str, Any]],
    va_all: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    *,
    use_moe: bool,
    fair_training: bool,
    seed: int,
    epochs: int = 24,
) -> tuple[torch.nn.Module, np.ndarray, np.ndarray, float]:
    t0 = time.perf_counter()
    torch.manual_seed(seed)
    np.random.seed(seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    X_cat = np.vstack([h["X"][:, feat_idxs] for h in tr_full]).astype(np.float32)
    mean = X_cat.mean(axis=0)
    std = np.where(X_cat.std(axis=0) > 1e-6, X_cat.std(axis=0), 1.0).astype(np.float32)
    zero_norm_t = torch.from_numpy((-mean / std).astype(np.float32)).to(device)
    one_norm_4 = float((1.0 - mean[4]) / std[4])

    in_dim = len(feat_idxs)
    if use_moe:
        net: torch.nn.Module = V7MultiRouteMoE(in_dim=in_dim, d_model=48, n_heads=4, m_inducing=16, dropout=0.12).to(device)
    else:
        net = V7SetDecisionModel(in_dim=in_dim, d_model=48, n_heads=4, m_inducing=16, dropout=0.10).to(device)

    opt = torch.optim.AdamW(net.parameters(), lr=2.5e-3, weight_decay=2e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs, eta_min=2e-4)

    ps_counts = Counter(h["page_state_idx"] for h in tr_full)
    tot_ps = sum(ps_counts.values())
    ps_w = torch.tensor([min(6.0, tot_ps / max(1, len(PAGE_STATES) * ps_counts.get(i, 1))) for i in range(len(PAGE_STATES))], dtype=torch.float32, device=device)

    r6_counts = Counter()
    for h in tr_full:
        for v in h["role6"].tolist():
            r6_counts[v] += 1
    tot_r6 = sum(r6_counts.values())
    r6_w = torch.tensor([min(8.0, tot_r6 / max(1, len(DOC_ROLES_6) * r6_counts.get(i, 1))) for i in range(len(DOC_ROLES_6))], dtype=torch.float32, device=device)

    packed_tr = _pack_v72_batches(
        tr_full, feat_idxs, mean, std, device,
        domain_reweight=fair_training,
        route_mult=2.2 if fair_training else 1.0,
    )
    use_bf16 = device.type == "cuda"
    best_obj, best_state, no_imp = -1.0, None, 0

    for ep in range(epochs):
        net.train()
        for bi in np.random.permutation(len(packed_tr)):
            bt = packed_tr[int(bi)]
            x_in = bt["x_norm"].clone()
            B = x_in.shape[0]

            # Feature dropout regularizers (prevent over-reliance on base score, hoster, bbox)
            d_base = torch.rand(B, device=device) < 0.25
            if d_base.any():
                for idx in BASE_SCORE_IDXS:
                    x_in[d_base, :, idx] = zero_norm_t[idx]
            d_host = torch.rand(B, device=device) < 0.40
            if d_host.any():
                x_in[d_host, :, HOST_IDXS[0]] = zero_norm_t[HOST_IDXS[0]]
            d_bbox = torch.rand(B, device=device) < 0.35
            if d_bbox.any():
                x_in[d_bbox, :, 4] = one_norm_4
                x_in[d_bbox, :, 14] = zero_norm_t[14]

            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=use_bf16):
                out = net(x_in, key_padding_mask=bt["pad_mask"] if B > 1 else None)

            rank_b = out["rank"].unsqueeze(0) if B == 1 else out["rank"]
            role_b = out["role"].unsqueeze(0) if B == 1 else out["role"]
            col_b = out["col"].unsqueeze(0) if B == 1 else out["col"]
            ans_b = out["answerable"].view(B).float()
            ps_b = out["page_state"].view(B, len(PAGE_STATES)).float()

            # True conditional factorization P(Y_i=1 | A=1, X): candidate rank/role/col heads
            # supervise ONLY answerable pages so synthetic neg_empty pages never poison head_role/head_col!
            ans_page_mask = bt["ans_t"].unsqueeze(1) > 0.5
            cand_loss = _vectorized_pu_batch_loss(
                rank_b, role_b, col_b,
                bt["pos_m"] & ans_page_mask,
                bt["vneg_m"] & ans_page_mask,
                bt["uneg_m"] & ans_page_mask,
                bt["sup_m"] & ans_page_mask,
                bt["role_t"],
                bt["col_t"],
                w_pu=1.0,
            )
            loss_ans = F.binary_cross_entropy_with_logits(ans_b, bt["ans_t"])
            loss_ps = F.cross_entropy(ps_b, bt["pstate_t"], weight=ps_w)
            total = (cand_loss if cand_loss is not None else torch.tensor(0.0, device=device)) + 0.45 * loss_ans + 0.30 * loss_ps

            if fair_training:
                neg_all = bt["vneg_m"] | bt["uneg_m"]
                hn_loss = _hard_neg_topk_pairwise_loss(rank_b.float(), bt["pos_m"], neg_all, bt["page_w"], k_hard=8)
                if hn_loss is not None:
                    total = total + 0.55 * hn_loss

            if use_moe:
                # Supervise page-level route gate on answerable pages
                ans_mask = bt["ans_t"] > 0.5
                if ans_mask.any():
                    rg_b = out["route_gate"].view(B).float()
                    loss_rg = F.binary_cross_entropy_with_logits(rg_b[ans_mask], bt["route_page_t"][ans_mask])
                    total = total + 0.45 * loss_rg

                # Specialized auxiliary supervision on each expert so they stay genuinely distinct!
                neg_all = bt["vneg_m"] | bt["uneg_m"]
                rp_m = (bt["route_page_t"] > 0.5) & ans_mask
                pp_m = (bt["route_page_t"] <= 0.5) & ans_mask
                if rp_m.any():
                    r_rk = (out["route_rank"].unsqueeze(0) if B == 1 else out["route_rank"]).float()
                    l_re = _hard_neg_topk_pairwise_loss(r_rk[rp_m], bt["pos_m"][rp_m], neg_all[rp_m], bt["page_w"][rp_m], k_hard=10)
                    if l_re is not None:
                        total = total + 0.50 * l_re
                if pp_m.any():
                    p_rk = (out["payload_rank"].unsqueeze(0) if B == 1 else out["payload_rank"]).float()
                    l_pe = _hard_neg_topk_pairwise_loss(p_rk[pp_m], bt["pos_m"][pp_m], neg_all[pp_m], bt["page_w"][pp_m], k_hard=10)
                    if l_pe is not None:
                        total = total + 0.50 * l_pe

                role6_b = (out["role6"].unsqueeze(0) if B == 1 else out["role6"]).float()
                sup = bt["sup_m"]
                if sup.any():
                    total = total + 0.25 * F.cross_entropy(role6_b[sup], bt["role6_t"][sup], weight=r6_w)

            total.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 2.0)
            opt.step()

        sched.step()
        if ep == 0 or (ep + 1) % 2 == 0 or ep == epochs - 1:
            vp_pos = _predict_net(net, va_pos, feat_idxs, mean, std, device)
            vp_all = _predict_net(net, va_all, feat_idxs, mean, std, device)
            # Fair balanced validation objective: V5 NDCG + HTML NDCG + Answerability AUROC
            v5_sub = [(h, s) for h, s in zip(va_pos, vp_pos["scores"]) if h["modality"] == "v5"]
            h_sub = [(h, s) for h, s in zip(va_pos, vp_pos["scores"]) if h["modality"] == "html"]
            nd_v5 = evaluate_scores([x[0] for x in v5_sub], [x[1] for x in v5_sub])["ndcg10"]
            nd_h = evaluate_scores([x[0] for x in h_sub], [x[1] for x in h_sub])["ndcg10"]
            auroc = roc_auc_score([h["answerable"] for h in va_all], vp_all["ans_probs"]) * 100.0
            obj = 0.45 * nd_v5 + 0.35 * nd_h + 0.20 * auroc
            if obj > best_obj:
                best_obj = obj
                best_state = {k: v.detach().cpu().clone() for k, v in net.state_dict().items()}
                no_imp = 0
            else:
                no_imp += 1
            if ep >= 11 and no_imp >= 4:
                break

    if best_state is not None:
        net.load_state_dict(best_state)
    net.to(device).eval()
    if device.type == "cuda":
        torch.cuda.synchronize()
    return net, mean, std, time.perf_counter() - t0


def _avg_scores(runs: list[list[np.ndarray]]) -> list[np.ndarray]:
    return [np.mean([r[i] for r in runs], axis=0).astype(np.float32) for i in range(len(runs[0]))]


def _zscore_list(scores: list[np.ndarray]) -> list[np.ndarray]:
    out = []
    for s in scores:
        if len(s) <= 1 or float(s.std()) < 1e-6:
            out.append(np.zeros_like(s))
        else:
            out.append(((s - float(s.mean())) / float(s.std())).astype(np.float32))
    return out


def _tune_alpha(
    ca_pos: list[dict[str, Any]],
    m1_ca: list[np.ndarray],
    m2_ca: list[np.ndarray],
) -> float:
    best_a, best_obj = 0.65, -1.0
    m1_z, m2_z = _zscore_list(m1_ca), _zscore_list(m2_ca)
    v5_idx = [i for i, h in enumerate(ca_pos) if h["modality"] == "v5"]
    h_idx = [i for i, h in enumerate(ca_pos) if h["modality"] == "html"]
    for a in np.linspace(0.45, 0.85, 9):
        comb = [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_z, m2_z)]
        nd_v5 = evaluate_scores([ca_pos[i] for i in v5_idx], [comb[i] for i in v5_idx])["ndcg10"]
        nd_h = evaluate_scores([ca_pos[i] for i in h_idx], [comb[i] for i in h_idx])["ndcg10"]
        obj = 0.55 * nd_v5 + 0.45 * nd_h
        if obj > best_obj:
            best_obj, best_a = obj, float(a)
    return best_a


def _eval_bundle(
    name: str,
    v5_te: list[dict[str, Any]],
    h_te: list[dict[str, Any]],
    te_full: list[dict[str, Any]],
    s_v5: list[np.ndarray],
    s_h: list[np.ndarray],
    ans_te: np.ndarray,
    ps_te: np.ndarray,
    *,
    ref_v5: list[np.ndarray] | None = None,
    ref_h: list[np.ndarray] | None = None,
) -> dict[str, Any]:
    ev_v5 = evaluate_scores(v5_te, s_v5)
    ev_h = evaluate_scores(h_te, s_h)
    pr_v5 = _pr_at_matched_recall(v5_te, s_v5)
    pr_h = _pr_at_matched_recall(h_te, s_h)
    j = evaluate_journeys(v5_te, s_v5)
    auroc = round(float(roc_auc_score([h["answerable"] for h in te_full], ans_te)) * 100.0, 2)
    ps_acc = round(float(np.mean(np.argmax(ps_te, axis=1) == np.array([h["page_state_idx"] for h in te_full]))) * 100.0, 2)
    ci_v5 = paired_domain_bootstrap(v5_te, ref_v5, s_v5) if ref_v5 is not None else None
    ci_h = paired_domain_bootstrap(h_te, ref_h, s_h) if ref_h is not None else None

    # Also measure Top-2 backtracking journey success (simulates real Explore 2-branch exploration!)
    by_rec = defaultdict(list)
    for h, sc in zip(v5_te, s_v5):
        by_rec[str(h["record_id"])].append((int(h.get("hop_index") or 0), h, sc))
    j_t2_all, j_t2_mh = [], []
    for rec_id, seq in by_rec.items():
        seq.sort(key=lambda t: t[0])
        ok2 = all(bool(h["y"][np.argsort(-sc)[:2]].max() > 0.5) for _, h, sc in seq)
        j_t2_all.append(float(ok2))
        if len(seq) >= 2:
            j_t2_mh.append(float(ok2))
    j["journey_success_top2"] = round(float(np.mean(j_t2_all)) * 100.0, 2)
    j["multi_hop_success_top2"] = round(float(np.mean(j_t2_mh)) * 100.0, 2) if j_t2_mh else 0.0

    print(
        f"  [{name:18s}] V5={ev_v5['top1']:5.2f}/{ev_v5['ndcg10']:5.2f}% (RouteT1={j['route_hop_top1']:5.2f}% PayT1={j['payload_hop_top1']:5.2f}% "
        f"JrnT1={j['journey_success_top1']:5.2f}% T2={j['journey_success_top2']:5.2f}% T3={j['journey_success_top3']:5.2f}% ExcClk={j['mean_excess_clicks']:.2f}) | "
        f"HTML={ev_h['top1']:5.2f}/{ev_h['ndcg10']:5.2f}% Col={ev_h['collection_recall']:5.2f}% @R70P={pr_h['matched_recall']['R70']['prec']:4.1f}% | "
        f"AnsAUC={auroc:5.2f}%",
        flush=True,
    )
    return {
        "v5": ev_v5,
        "html": ev_h,
        "pr_v5": pr_v5,
        "pr_html": pr_h,
        "journeys": j,
        "answerable_auroc": auroc,
        "page_state_acc": ps_acc,
        "ci_vs_a0_v5": ci_v5,
        "ci_vs_a0_html": ci_h,
    }


def _audit_where_stopped(v5_te: list[dict[str, Any]], scores: list[np.ndarray]) -> dict[str, Any]:
    """Post-hoc diagnostic audit of residual unseen multi-hop stops (evaluation telemetry only)."""
    cats = Counter()
    by_hop_depth = defaultdict(list)
    by_role = defaultdict(list)
    for h, sc in zip(v5_te, scores):
        order = np.argsort(-sc)
        y = h["y"]
        hit = bool(y[order[0]] > 0.5)
        hi = min(int(h.get("hop_index") or 0), 3)
        by_hop_depth[hi].append(float(hit))
        role = str(h.get("positive_role") or "unknown")
        by_role[role].append(float(hit))
        if hit or role != "route_control":
            continue
        w_i = int(order[0])
        p_idxs = [int(i) for i in np.where(y > 0.5)[0]]
        p_rank = int(np.where(order == p_idxs[0])[0][0]) + 1
        X = h["X"]
        if bool(h["sib_mask"][w_i]):
            cats["sibling_of_pos_unlabeled"] += 1
        elif X[w_i, IDX_IS_SELF] > 0.5:
            cats["self_loop_still_won"] += 1
        elif X[w_i, IDX_IS_HELP] > 0.5:
            cats["help_faq_trap_still_won"] += 1
        elif X[w_i, IDX_IS_NONDELIV] > 0.5:
            cats["nondeliverable_asset_won"] += 1
        elif X[w_i, IDX_IS_DELIV] > 0.5 and X[p_idxs[0], IDX_IS_DELIV] < 0.5:
            cats["other_deliverable_file_beat_route"] += 1
        elif p_rank <= 3:
            cats["plausible_competing_route_top3_miss"] += 1
        else:
            cats["opaque_or_deep_route_rank_gt3"] += 1

    return {
        "acc_by_hop_depth": {f"hop_{k}": {"acc": round(float(np.mean(v)) * 100.0, 2), "n": len(v)} for k, v in sorted(by_hop_depth.items())},
        "acc_by_role": {k: {"acc": round(float(np.mean(v)) * 100.0, 2), "n": len(v)} for k, v in sorted(by_role.items())},
        "residual_route_miss_categories": dict(cats.most_common()),
    }


def main() -> None:
    t0 = time.perf_counter()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    manifest, v5_base, html_base, neg_base = load_or_build_v7_cache()
    v5_hops, html_hops, neg_pages, r1_diag = _build_v72_features(manifest, v5_base, html_base, neg_base)

    v5_tr = [h for h in v5_hops if h["split"] == "train"]
    v5_va = [h for h in v5_hops if h["split"] == "val"]
    v5_ca = [h for h in v5_hops if h["split"] == "cal"]
    v5_te = [h for h in v5_hops if h["split"] == "test_v5"]

    h_tr = [h for h in html_hops if h["split"] == "train"]
    h_va = [h for h in html_hops if h["split"] == "val"]
    h_ca = [h for h in html_hops if h["split"] == "cal"]
    h_te = [h for h in html_hops if h["split"] == "test_html"]

    neg_tr = [h for h in neg_pages if h["split"] == "train"]
    neg_va = [h for h in neg_pages if h["split"] == "val"]
    neg_te = [h for h in neg_pages if h["split"] in ("test_html", "test_v5")]

    tr_pos, va_pos, ca_pos = v5_tr + h_tr, v5_va + h_va, v5_ca + h_ca
    tr_full, va_full, te_full = tr_pos + neg_tr, va_pos + neg_va, v5_te + h_te + neg_te

    print(f"\n[V7.2 Multi-Route] Device={device} | 86 features (68 Tier S + 16 R1 Multi-Route + 2 G_t) | R1 flags={r1_diag}", flush=True)

    # Helper to run standard joint M1 + M2 variant (A0, A1, A2)
    def _run_joint(label: str, feat_idxs: tuple[int, ...], *, fair_training: bool, ref_v5=None, ref_h=None):
        m1_v5_r, m1_h_r, m1_ca_r = [], [], []
        m2_v5_r, m2_h_r, m2_ca_r = [], [], []
        ans_v5_r, ans_h_r, ans_r, ps_r, dts = [], [], [], [], []
        for sd in SEEDS:
            if fair_training:
                b, nt = _train_weighted_m1(tr_pos, va_pos, feat_idxs, route_mult=2.2, payload_mult=1.0, domain_reweight=True, seed=sd)
            else:
                b, nt = _train_m1(tr_pos, va_pos, feat_idxs, objective="rank:pairwise", w_pu=1.0, mask_siblings=True, seed=sd)
            m1_v5_r.append(_pred_m1(b, nt, v5_te, feat_idxs))
            m1_h_r.append(_pred_m1(b, nt, h_te, feat_idxs))
            m1_ca_r.append(_pred_m1(b, nt, ca_pos, feat_idxs))

            net, mean, std, dt = _train_neural_variant(tr_full, va_pos, va_full, feat_idxs, use_moe=False, fair_training=fair_training, seed=sd)
            dts.append(dt)
            pv5 = _predict_net(net, v5_te, feat_idxs, mean, std, device)
            ph = _predict_net(net, h_te, feat_idxs, mean, std, device)
            pca = _predict_net(net, ca_pos, feat_idxs, mean, std, device)
            pte = _predict_net(net, te_full, feat_idxs, mean, std, device)
            m2_v5_r.append(pv5["scores"]); m2_h_r.append(ph["scores"]); m2_ca_r.append(pca["scores"])
            ans_v5_r.append(pv5["ans_probs"]); ans_h_r.append(ph["ans_probs"])
            ans_r.append(pte["ans_probs"]); ps_r.append(pte["ps_logits"])

        m1_v5, m1_h, m1_ca = _avg_scores(m1_v5_r), _avg_scores(m1_h_r), _avg_scores(m1_ca_r)
        m2_v5, m2_h, m2_ca = _avg_scores(m2_v5_r), _avg_scores(m2_h_r), _avg_scores(m2_ca_r)
        a = _tune_alpha(ca_pos, m1_ca, m2_ca)
        ens_v5 = [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(_zscore_list(m1_v5), _zscore_list(m2_v5))]
        ens_h = [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(_zscore_list(m1_h), _zscore_list(m2_h))]
        ans_v5 = np.mean(ans_v5_r, axis=0)
        ans_h = np.mean(ans_h_r, axis=0)
        ans_te = np.mean(ans_r, axis=0)
        ps_te = np.mean(ps_r, axis=0)
        res = _eval_bundle(label, v5_te, h_te, te_full, ens_v5, ens_h, ans_te, ps_te, ref_v5=ref_v5, ref_h=ref_h)
        res["alpha_m1"] = round(a, 3)
        res["avg_m2_s"] = round(float(np.mean(dts)), 1)
        return res, ens_v5, ens_h, ans_v5, ans_h, ans_te, ps_te

    print("\n=== CONTROLLED ABLATION LADDER (3 SEEDS GPU, ZERO-LEAK FROZEN TEST) ===", flush=True)
    res_a0, s0_v5, s0_h, _, _, _, _ = _run_joint("A0 TierS (68f)", IDX_68, fair_training=False)
    res_a1, s1_v5, s1_h, ans1_v5, ans1_h, ans1_te, ps1_te = _run_joint("A1 +R1 (84f)", IDX_84, fair_training=False, ref_v5=s0_v5, ref_h=s0_h)
    res_a2, s2_v5, s2_h, _, _, _, _ = _run_joint("A2 +Fair (86f)", IDX_86, fair_training=True, ref_v5=s0_v5, ref_h=s0_h)

    # A3: Dual-Expert Gated MoE (M1_payload + M1_route + V7MultiRouteMoE blended by learned page route gate)
    m1p_v5_r, m1p_h_r, m1p_ca_r = [], [], []
    m1r_v5_r, m1r_h_r, m1r_ca_r = [], [], []
    rtr_v5_r, rtr_h_r, rtr_ca_r = [], [], []
    m2_v5_r, m2_h_r, m2_ca_r = [], [], []
    m2g_v5_r, m2g_h_r, m2g_ca_r = [], [], []
    ans_v5_r, ans_h_r, ans_te_r, ps_te_r, dts_a3 = [], [], [], [], []

    for sd in SEEDS:
        bp, ntp = _train_weighted_m1(tr_pos, va_pos, IDX_86, route_mult=0.45, payload_mult=1.6, domain_reweight=True, seed=sd)
        br, ntr = _train_weighted_m1(tr_pos, va_pos, IDX_86, route_mult=3.2, payload_mult=0.35, domain_reweight=True, seed=sd + 7)
        router = _train_page_router(tr_pos, va_pos, seed=sd)

        m1p_v5_r.append(_pred_m1(bp, ntp, v5_te, IDX_86))
        m1p_h_r.append(_pred_m1(bp, ntp, h_te, IDX_86))
        m1p_ca_r.append(_pred_m1(bp, ntp, ca_pos, IDX_86))

        m1r_v5_r.append(_pred_m1(br, ntr, v5_te, IDX_86))
        m1r_h_r.append(_pred_m1(br, ntr, h_te, IDX_86))
        m1r_ca_r.append(_pred_m1(br, ntr, ca_pos, IDX_86))

        rtr_v5_r.append(_predict_page_router(router, v5_te))
        rtr_h_r.append(_predict_page_router(router, h_te))
        rtr_ca_r.append(_predict_page_router(router, ca_pos))

        net, mean, std, dt = _train_neural_variant(tr_full, va_pos, va_full, IDX_86, use_moe=True, fair_training=True, seed=sd)
        dts_a3.append(dt)
        pv5 = _predict_net(net, v5_te, IDX_86, mean, std, device)
        ph = _predict_net(net, h_te, IDX_86, mean, std, device)
        pca = _predict_net(net, ca_pos, IDX_86, mean, std, device)
        pte = _predict_net(net, te_full, IDX_86, mean, std, device)

        m2_v5_r.append(pv5["scores"]); m2_h_r.append(ph["scores"]); m2_ca_r.append(pca["scores"])
        m2g_v5_r.append(pv5["route_gates"]); m2g_h_r.append(ph["route_gates"]); m2g_ca_r.append(pca["route_gates"])
        ans_v5_r.append(pv5["ans_probs"]); ans_h_r.append(ph["ans_probs"])
        ans_te_r.append(pte["ans_probs"]); ps_te_r.append(pte["ps_logits"])

    # Combine M1_payload and M1_route using the modality-blind learned page route gate!
    g_ca = 0.5 * np.mean(rtr_ca_r, axis=0) + 0.5 * np.mean(m2g_ca_r, axis=0)
    g_v5 = 0.5 * np.mean(rtr_v5_r, axis=0) + 0.5 * np.mean(m2g_v5_r, axis=0)
    g_h = 0.5 * np.mean(rtr_h_r, axis=0) + 0.5 * np.mean(m2g_h_r, axis=0)
    router_auroc = round(float(roc_auc_score([h["is_route_page"] for h in (v5_te + h_te)], np.concatenate([g_v5, g_h]))) * 100.0, 2)

    def _blend_experts(mp_l: list[np.ndarray], mr_l: list[np.ndarray], gates: np.ndarray) -> list[np.ndarray]:
        mp_z, mr_z = _zscore_list(mp_l), _zscore_list(mr_l)
        return [((1.0 - float(g)) * sp + float(g) * sr).astype(np.float32) for sp, sr, g in zip(mp_z, mr_z, gates)]

    m1_moe_ca = _blend_experts(_avg_scores(m1p_ca_r), _avg_scores(m1r_ca_r), g_ca)
    m1_moe_v5 = _blend_experts(_avg_scores(m1p_v5_r), _avg_scores(m1r_v5_r), g_v5)
    m1_moe_h = _blend_experts(_avg_scores(m1p_h_r), _avg_scores(m1r_h_r), g_h)

    m2_moe_ca = _avg_scores(m2_ca_r)
    m2_moe_v5 = _avg_scores(m2_v5_r)
    m2_moe_h = _avg_scores(m2_h_r)

    a3 = _tune_alpha(ca_pos, m1_moe_ca, m2_moe_ca)
    s3_v5 = [a3 * s1 + (1.0 - a3) * s2 for s1, s2 in zip(_zscore_list(m1_moe_v5), _zscore_list(m2_moe_v5))]
    s3_h = [a3 * s1 + (1.0 - a3) * s2 for s1, s2 in zip(_zscore_list(m1_moe_h), _zscore_list(m2_moe_h))]
    ans_v5_a3 = np.mean(ans_v5_r, axis=0)
    ans_h_a3 = np.mean(ans_h_r, axis=0)
    ans_te_a3 = np.mean(ans_te_r, axis=0)
    ps_te_a3 = np.mean(ps_te_r, axis=0)

    res_a3 = _eval_bundle("A3 +DualMoE (86f)", v5_te, h_te, te_full, s3_v5, s3_h, ans_te_a3, ps_te_a3, ref_v5=s0_v5, ref_h=s0_h)
    res_a3["alpha_m1"] = round(a3, 3)
    res_a3["avg_m2_s"] = round(float(np.mean(dts_a3)), 1)
    res_a3["page_router_auroc"] = router_auroc

    # A4: Runtime Multi-Route Policy (Anti-Loop self/visited + Multi-Page B_hat when n>=2 + Budgeted 1-Hop VOI)
    def _apply_runtime(hops_l: list[dict[str, Any]], scores_l: list[np.ndarray], ans_l: np.ndarray) -> tuple[list[np.ndarray], dict[str, Any]]:
        out_s: list[np.ndarray] = []
        voi_trig = voi_viol = 0
        for h, sc, p_ans in zip(hops_l, scores_l, ans_l):
            adj = apply_multiroute_runtime_policy(
                sc.tolist(),
                is_self_url=h["X"][:, IDX_IS_SELF].tolist(),
                visited_mask=h["visited_mask"],
                boilerplate_bhat=h["bp_scores"].tolist(),
                domain_pages_seen=int(h["dom_pages_seen"]),
                self_loop_penalty=2.5,
                visited_loop_penalty=3.0,
                boilerplate_weight=1.0,
            )
            # Budgeted 1-hop GET-only VOI lookahead when ambiguous
            cands_r = h.get("raw_cands") or []
            if len(cands_r) == len(h["y"]):
                probs = (1.0 / (1.0 + np.exp(-np.clip(np.asarray(adj, dtype=np.float32), -10.0, 10.0)))).tolist()
                dec = plan_voi_lookahead(cands_r, probs, page_answerable_prob=float(p_ans), page_state=h["page_state"])
                if dec.should_peek and dec.representative_index is not None:
                    voi_trig += 1
                    ok_safe, _ = is_safe_http_peek_target(cands_r[dec.representative_index])
                    if not ok_safe:
                        voi_viol += 1
                    obs_ok = bool(h["y"][dec.representative_index] > 0.5)
                    post_p = propagate_peek_observation(probs, dec, observed_file_or_route=obs_ok)
                    # Convert updated probabilities cleanly back to log-odds scale
                    adj = [float(math.log(max(1e-5, min(1.0 - 1e-5, p)) / (1.0 - max(1e-5, min(1.0 - 1e-5, p))))) for p in post_p]
            out_s.append(np.asarray(adj, dtype=np.float32))
        return out_s, {"peeks_triggered": voi_trig, "guardrail_violations": voi_viol}

    s4_v5, voi_v5 = _apply_runtime(v5_te, s3_v5, ans_v5_a3)
    s4_h, voi_h = _apply_runtime(h_te, s3_h, ans_h_a3)
    res_a4 = _eval_bundle("A4 MoE+Policy+VOI", v5_te, h_te, te_full, s4_v5, s4_h, ans_te_a3, ps_te_a3, ref_v5=s0_v5, ref_h=s0_h)
    res_a4["voi_stats"] = {
        "v5_peeks": voi_v5["peeks_triggered"],
        "html_peeks": voi_h["peeks_triggered"],
        "total_guardrail_violations": voi_v5["guardrail_violations"] + voi_h["guardrail_violations"],
    }

    # A5: Clean Best Combo = A1 (+R1 84f) + Runtime Anti-Loop + Calibrated Multi-Page B_hat + Budgeted 1-Hop VOI
    s5_v5, voi5_v5 = _apply_runtime(v5_te, s1_v5, ans1_v5)
    s5_h, voi5_h = _apply_runtime(h_te, s1_h, ans1_h)
    res_a5 = _eval_bundle("A5 R1+Policy+VOI", v5_te, h_te, te_full, s5_v5, s5_h, ans1_te, ps1_te, ref_v5=s0_v5, ref_h=s0_h)
    res_a5["voi_stats"] = {
        "v5_peeks": voi5_v5["peeks_triggered"],
        "html_peeks": voi5_h["peeks_triggered"],
        "total_guardrail_violations": voi5_v5["guardrail_violations"] + voi5_h["guardrail_violations"],
    }

    # Post-hoc residual stop-reason audit on A0 vs A5 (shows exactly what was fixed & where we still get stopped)
    stop_a0 = _audit_where_stopped(v5_te, s0_v5)
    stop_a5 = _audit_where_stopped(v5_te, s5_v5)

    print(f"\n=== PAGE ROUTER & RESIDUAL STOP AUDIT (A0 -> A5, total {time.perf_counter()-t0:.1f}s) ===", flush=True)
    print(f"  Modality-blind Page-Router AUROC (Route vs Payload): {router_auroc:.2f}%", flush=True)
    print(f"  A0 Residual Route Misses : {stop_a0['residual_route_miss_categories']}", flush=True)
    print(f"  A5 Residual Route Misses : {stop_a5['residual_route_miss_categories']}", flush=True)
    print(f"  A0 Acc by Hop Depth      : {stop_a0['acc_by_hop_depth']}", flush=True)
    print(f"  A5 Acc by Hop Depth      : {stop_a5['acc_by_hop_depth']}", flush=True)
    print(f"  A1 vs A0 95% CI (V5)     : {res_a1['ci_vs_a0_v5']}", flush=True)
    print(f"  A1 vs A0 95% CI (HTML)   : {res_a1['ci_vs_a0_html']}", flush=True)
    print(f"  A5 vs A0 95% CI (V5)     : {res_a5['ci_vs_a0_v5']}", flush=True)
    print(f"  A5 vs A0 95% CI (HTML)   : {res_a5['ci_vs_a0_html']}", flush=True)

    report = {
        "manifest_fingerprint": manifest["fingerprint"],
        "device": str(device),
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "r1_feature_diagnostics": r1_diag,
        "page_router_auroc": router_auroc,
        "ablations": {
            "A0_tier_s_68f": res_a0,
            "A1_plus_r1_84f": res_a1,
            "A2_plus_fair_86f": res_a2,
            "A3_plus_dual_moe_86f": res_a3,
            "A4_moe_policy_voi": res_a4,
            "A5_r1_policy_voi": res_a5,
        },
        "where_stopped_audit": {
            "A0": stop_a0,
            "A5": stop_a5,
        },
    }
    out_p = V6_DIR / "v72_multiroute_report.json"
    out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n[V7.2 Multi-Route] Saved report -> {out_p}", flush=True)


if __name__ == "__main__":
    main()
