"""Explore V7 Tier A Trainer & Comprehensive Measurement Suite (RTX 4060 GPU-Accelerated).

Builds on V7 Tier S (`v7_train_tier_s.py`, 68 feats + Answerability/Page-State) and
implements, trains, and measures ALL 6 Tier A tracks on frozen `v6_manifest.json`:
  - Track #13 : Smoothed Cross-Page Boilerplate Recurrence B_hat(u, d) (feature #68)
  - Track #5  : Persistent & Evolving Multi-Hop Goal State G_t with drift rejection (features #69-70)
  - Track #11 : 6-Class Goal-Conditioned Document Role Taxonomy (payload, route_control,
                supporting_help, decoration_media, nav_auth_promo, other_unknown)
  - Track #2  : Multi-Factor Utility Decomposition (Relevance R_i, Action Utility A_i,
                Deliverability D_i -> Expected Utility U(a_i))
  - Track #1  : Pairwise Relationship Modeling & Submodular Set Selection (mirrors, members,
                multipart completeness, duplicates)
  - Track #14 : Budgeted Value-of-Information (VOI) 1-Hop Lookahead simulation + guardrail audit

Usage:
    python scripts/ml_python.py -u -m benchmark.explore_corpus.v7_train_tier_a
"""
from __future__ import annotations

import importlib.util
import json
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
from sklearn.metrics import f1_score, roc_auc_score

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
from benchmark.explore_corpus.v7_models import DOC_ROLE_6_TO_IDX, DOC_ROLES_6, PAGE_STATES, V7TierAModel
from benchmark.explore_corpus.v7_page_states import ALL_68_NAMES, load_or_build_v7_cache
from engine.explore_boilerplate import BoilerplateTracker
from engine.explore_goal import EvolvingGoalState
from engine.explore_set_select import select_submodular_set
from engine.explore_voi import is_safe_http_peek_target, plan_voi_lookahead, propagate_peek_observation

ALL_71_NAMES = ALL_68_NAMES + [
    "boilerplate_recurrence_bhat",  # Track #13
    "goal_gt_token_overlap",        # Track #5
    "goal_gt_overlap_zscore",       # Track #5
]
IDX_71 = tuple(range(71))
SEEDS = (42, 1337, 2026)

# Feature index constants in our 68-feature matrix (F0=0..35, V2=36..67)
_IDX_IS_IMAGE = 22
_IDX_IS_AD = 26
_IDX_HAS_IMAGE_EXT = 36 + 2
_IDX_IS_THEME_ASSET = 36 + 15
_IDX_IN_NEG_SECTION = 36 + 16
_IDX_IS_SOURCE = 36 + 20
_IDX_IS_PREREQ = 36 + 21
_IDX_IS_TRANS = 36 + 22
_IDX_HEAD_INTENT = 36 + 26
_IDX_DOM_REGION_NAV = 15  # is_nav_or_footer in F0


def _derive_6class_roles(h: dict[str, Any]) -> np.ndarray:
    """Derive 6-class document role supervision from verified labels + objective DOM evidence."""
    X = h["X"]
    st = h["state"]
    n = len(st)
    roles = np.full(n, DOC_ROLE_6_TO_IDX["other_unknown"], dtype=np.int64)
    pos_role = str(h.get("positive_role") or "payload")

    for i in range(n):
        if st[i] == 1:
            roles[i] = DOC_ROLE_6_TO_IDX["route_control" if pos_role == "route_control" else "payload"]
            continue
        is_media = (X[i, _IDX_IS_IMAGE] > 0.5) or (X[i, _IDX_HAS_IMAGE_EXT] > 0.5) or (X[i, _IDX_IS_THEME_ASSET] > 0.5)
        is_help = (X[i, _IDX_IN_NEG_SECTION] > 0.5) or (X[i, _IDX_HEAD_INTENT] < -0.5) or (X[i, _IDX_IS_SOURCE] > 0.5) or (X[i, _IDX_IS_PREREQ] > 0.5) or (X[i, _IDX_IS_TRANS] > 0.5)
        is_nav_ad = (X[i, _IDX_IS_AD] > 0.5) or (X[i, _IDX_DOM_REGION_NAV] > 0.5)
        if is_media:
            roles[i] = DOC_ROLE_6_TO_IDX["decoration_media"]
        elif is_help:
            roles[i] = DOC_ROLE_6_TO_IDX["supporting_help"]
        elif is_nav_ad:
            roles[i] = DOC_ROLE_6_TO_IDX["nav_auth_promo"]
        elif st[i] == 0:
            roles[i] = DOC_ROLE_6_TO_IDX["nav_auth_promo"]
    return roles


def _zscore(vals: list[float]) -> np.ndarray:
    arr = np.asarray(vals, dtype=np.float32)
    if len(arr) <= 1:
        return np.zeros_like(arr)
    s = float(arr.std())
    if s < 1e-6:
        return np.zeros_like(arr)
    return np.clip((arr - float(arr.mean())) / s, -3.0, 3.0).astype(np.float32)


def _augment_tier_a_features(
    manifest: dict[str, Any],
    v5_hops: list[dict[str, Any]],
    html_hops: list[dict[str, Any]],
    neg_pages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Compute Track #13 (Boilerplate B_hat) and Track #5 (Evolving Goal G_t) features (71 feats total)."""
    # 1. Load raw candidate dicts for V5 hops & HTML cases so BoilerplateTracker & EvolvingGoalState see real text/URLs
    raw_v5 = [json.loads(ln) for ln in UNIFIED_JSONL.read_text(encoding="utf-8").splitlines() if ln.strip()]
    v5_row_by_hid = {mh["hop_id"]: raw_v5[mh["row_index"]] for mh in manifest["v5_hops"]}

    cases_by_id = {c["id"]: c for c in gate.load_cases()[0]}
    html_case_by_hid = {mh["hop_id"]: (mh, cases_by_id.get(mh["case_id"])) for mh in manifest["html_cases"]}

    # Track #13: Fit BoilerplateTracker per split (never mixing train & test observations; exclude current page)
    bp_by_split: dict[str, BoilerplateTracker] = defaultdict(lambda: BoilerplateTracker(alpha=0.5, beta=2.0))
    cand_cache: dict[str, tuple[str, str, list[dict[str, Any]]]] = {}

    from engine import explore_orchestrator as explore
    from engine.element_scorer import ElementScorer

    for h in v5_hops:
        r = v5_row_by_hid.get(h["hop_id"])
        if r is None:
            continue
        url = str(r.get("page_url") or "")
        title = str(r.get("page_title") or "")
        cands = r.get("candidates") or []
        cand_cache[h["hop_id"]] = (url, title, cands)
        sp_key = "test" if str(h["split"]).startswith("test") else h["split"]
        bp_by_split[sp_key].observe_page(url, cands)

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
                for el in cleaner.elements[: len(h["y"])]:
                    cands_raw.append({"url": el.target_url, "text": el.text, "host": ElementScorer.extract_host(el.target_url), "dom_region": el.dom_region, "section_heading": el.section_heading, "tag": el.tag, "method": el.method})
            except Exception:
                pass
        else:
            try:
                page = json.loads(Path(case["recorded"]).read_text(encoding="utf-8"))
                rec = gate._Recorded(page)
                url = page.get("url") or url
                title = rec.page_title or ""
                for el in rec.elements[: len(h["y"])]:
                    cands_raw.append({"url": el.target_url, "text": el.text, "host": ElementScorer.extract_host(el.target_url), "dom_region": el.dom_region, "section_heading": el.section_heading, "tag": el.tag, "method": el.method})
            except Exception:
                pass
        if len(cands_raw) == len(h["y"]):
            cand_cache[h["hop_id"]] = (url, title, cands_raw)
            sp_key = "test" if str(h["split"]).startswith("test") else h["split"]
            bp_by_split[sp_key].observe_page(url, cands_raw)

    # Track #5: Build EvolvingGoalState G_t per trajectory (record_id) ordered by hop_index
    by_rec: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for h in v5_hops:
        by_rec[str(h["record_id"])].append(h)

    gt_overlap_by_hid: dict[str, list[float]] = {}
    g0_overlap_by_hid: dict[str, list[float]] = {}
    goal_stats = {"trajectories": 0, "hops_accepted": 0, "hops_rejected_drift": 0}

    for rec_id, hops_seq in by_rec.items():
        hops_seq.sort(key=lambda x: int(x.get("hop_index") or 0))
        if not hops_seq:
            continue
        goal_stats["trajectories"] += 1
        h0_info = cand_cache.get(hops_seq[0]["hop_id"])
        u0, t0 = (h0_info[0], h0_info[1]) if h0_info else ("", "")
        g_state = EvolvingGoalState.from_hop0(u0, page_title=t0)
        g0_only = EvolvingGoalState.from_hop0(u0, page_title=t0)

        for idx_step, h in enumerate(hops_seq):
            info = cand_cache.get(h["hop_id"])
            if info is None:
                gt_overlap_by_hid[h["hop_id"]] = [0.0] * len(h["y"])
                g0_overlap_by_hid[h["hop_id"]] = [0.0] * len(h["y"])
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

            ov_gt = [g_state.token_overlap(f"{c.get('text') or ''} {c.get('filename_hint') or ''} {c.get('href_path_shape') or ''}") for c in cands_t]
            ov_g0 = [g0_only.token_overlap(f"{c.get('text') or ''} {c.get('filename_hint') or ''} {c.get('href_path_shape') or ''}") for c in cands_t]
            gt_overlap_by_hid[h["hop_id"]] = ov_gt
            g0_overlap_by_hid[h["hop_id"]] = ov_g0

        goal_stats["hops_accepted"] += g_state.hops_accepted
        goal_stats["hops_rejected_drift"] += g_state.hops_rejected_drift

    # Audit Track #13 boilerplate separation on multi-page domains (n >= 2)
    bp_neg_scores, bp_pos_scores, bp_multipage_count = [], [], 0

    def _enrich_list(hops_l: list[dict[str, Any]], *, modality: str) -> list[dict[str, Any]]:
        nonlocal bp_multipage_count
        out = []
        for h in hops_l:
            n = len(h["y"])
            info = cand_cache.get(h["hop_id"])
            sp_key = "test" if str(h["split"]).startswith("test") else h["split"]
            if info is not None:
                url_t, title_t, cands_t = info
                bp = bp_by_split[sp_key].score_page(url_t, cands_t, exclude_current_page=True)
                if any(v > 0.0 for v in bp):
                    bp_multipage_count += 1
                    for bv, yv in zip(bp, h["y"]):
                        if yv > 0.5:
                            bp_pos_scores.append(bv)
                        else:
                            bp_neg_scores.append(bv)
            else:
                bp = [0.0] * n

            if modality == "v5":
                gt_ov = gt_overlap_by_hid.get(h["hop_id"], [0.0] * n)
                g0_ov = g0_overlap_by_hid.get(h["hop_id"], [0.0] * n)
            elif info is not None:
                g_h = EvolvingGoalState.from_hop0(info[0], page_title=info[1])
                gt_ov = [g_h.token_overlap(f"{c.get('text') or ''} {c.get('section_heading') or ''}") for c in info[2]]
                g0_ov = gt_ov
            else:
                gt_ov = [0.0] * n
                g0_ov = [0.0] * n

            extra = np.stack([
                np.asarray(bp, dtype=np.float32),
                np.asarray(gt_ov, dtype=np.float32),
                _zscore(gt_ov),
            ], axis=1)
            row = {
                **h,
                "X": np.hstack([h["X"], extra]).astype(np.float32),
                "role6": _derive_6class_roles(h),
                "raw_cands": info[2] if info is not None else [],
                "g0_ov": np.asarray(g0_ov, dtype=np.float32),
                "gt_ov": np.asarray(gt_ov, dtype=np.float32),
            }
            out.append(row)
        return out

    v5_a = _enrich_list(v5_hops, modality="v5")
    html_a = _enrich_list(html_hops, modality="html")
    neg_a = _enrich_list(neg_pages, modality="neg")

    # Compute G_t vs G_0 direct signal gain on multi-hop (hop >= 1) V5 test hops
    mh_test_g0_pos, mh_test_gt_pos = [], []
    for h in v5_a:
        if h["split"] == "test_v5" and int(h.get("hop_index") or 0) >= 1:
            pm = h["y"] > 0.5
            if pm.any():
                mh_test_g0_pos.append(float(h["g0_ov"][pm].mean()))
                mh_test_gt_pos.append(float(h["gt_ov"][pm].mean()))

    aux_stats = {
        "track13_boilerplate": {
            "multipage_pages_scored": bp_multipage_count,
            "mean_bhat_on_negatives": round(float(np.mean(bp_neg_scores)), 4) if bp_neg_scores else 0.0,
            "mean_bhat_on_positives": round(float(np.mean(bp_pos_scores)), 4) if bp_pos_scores else 0.0,
            "neg_to_pos_bhat_ratio": round(
                float(np.mean(bp_neg_scores)) / max(1e-4, float(np.mean(bp_pos_scores))), 2
            ) if (bp_neg_scores and bp_pos_scores) else 0.0,
        },
        "track5_evolving_goal": {
            **goal_stats,
            "test_multihop_mean_pos_overlap_g0": round(float(np.mean(mh_test_g0_pos)), 4) if mh_test_g0_pos else 0.0,
            "test_multihop_mean_pos_overlap_gt": round(float(np.mean(mh_test_gt_pos)), 4) if mh_test_gt_pos else 0.0,
        },
    }
    return v5_a, html_a, neg_a, aux_stats


def _pack_tier_a_batches(
    hops: list[dict[str, Any]],
    mean: np.ndarray,
    std: np.ndarray,
    device: torch.device,
) -> list[dict[str, Any]]:
    in_dim = len(IDX_71)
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
        role6_t = np.zeros((B, max_n), dtype=np.int64)
        col_t = np.zeros((B, max_n), dtype=np.float32)
        rel_t = np.zeros((B, max_n), dtype=np.float32)
        act_t = np.zeros((B, max_n), dtype=np.float32)
        deliv_t = np.zeros((B, max_n), dtype=np.float32)
        ans_t = np.zeros(B, dtype=np.float32)
        pstate_t = np.zeros(B, dtype=np.int64)

        for ri, hi in enumerate(idxs):
            n = lens[ri]
            h = hops[hi]
            X = h["X"][:, IDX_71].astype(np.float32, copy=False)
            x_pad[ri, :n] = np.clip((X - mean) / std, -5.0, 5.0)
            pad_mask[ri, :n] = False
            st = h["state"]
            sib = h["sib_mask"]
            pm = st == 1
            pos_m[ri, :n] = pm
            vneg_m[ri, :n] = st == 0
            uneg_m[ri, :n] = (st == -1) & (~sib)
            sup_m[ri, :n] = ~sib
            pos_role = str(h.get("positive_role") or "payload")
            r_cls = 1 if pos_role == "payload" else (2 if pos_role == "route_control" else 0)
            role_t[ri, :n] = np.where(pm, r_cls, 0)
            role6_t[ri, :n] = h["role6"]
            if h.get("slice_type") == "collection":
                col_t[ri, :n] = h["y"]

            # Track #2 supervised targets:
            #   Relevance R_i      : 1 for positives + high-title-match supporting items
            #   Action Utility A_i : 1 for all positives (both payload and route_control)
            #   Deliverability D_i : 1 for final payload positives (0.25 for route_control, 0 for negatives)
            rel_t[ri, :n] = np.where(pm, 1.0, 0.0)
            act_t[ri, :n] = np.where(pm, 1.0, 0.0)
            deliv_t[ri, :n] = np.where(pm, 1.0 if pos_role == "payload" else 0.25, 0.0)
            ans_t[ri] = float(h.get("answerable", 1))
            pstate_t[ri] = int(h.get("page_state_idx", 0))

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
            "role6_t": torch.from_numpy(role6_t).to(device, non_blocking=True),
            "col_t": torch.from_numpy(col_t).to(device, non_blocking=True),
            "rel_t": torch.from_numpy(rel_t).to(device, non_blocking=True),
            "act_t": torch.from_numpy(act_t).to(device, non_blocking=True),
            "deliv_t": torch.from_numpy(deliv_t).to(device, non_blocking=True),
            "ans_t": torch.from_numpy(ans_t).to(device, non_blocking=True),
            "pstate_t": torch.from_numpy(pstate_t).to(device, non_blocking=True),
        })
    return packed


@torch.inference_mode()
def _predict_tier_a(
    net: V7TierAModel,
    hops: list[dict[str, Any]],
    mean: np.ndarray,
    std: np.ndarray,
    device: torch.device,
) -> dict[str, Any]:
    net.eval()
    use_bf16 = device.type == "cuda" and torch.cuda.is_bf16_supported()
    packed = _pack_tier_a_batches(hops, mean, std, device)
    n = len(hops)
    rank_scores: list[np.ndarray] = [np.empty(0, dtype=np.float32)] * n
    util_scores: list[np.ndarray] = [np.empty(0, dtype=np.float32)] * n
    role6_preds: list[np.ndarray] = [np.empty(0, dtype=np.int64)] * n
    ans_probs = np.zeros(n, dtype=np.float32)
    ps_logits = np.zeros((n, len(PAGE_STATES)), dtype=np.float32)

    for bt in packed:
        idxs = bt["idxs"]
        lens = bt["lens"]
        B = len(idxs)
        with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=use_bf16):
            out = net(bt["x_norm"], key_padding_mask=bt["pad_mask"] if B > 1 else None)
        if B == 1:
            r = out["rank"].float()
            ro = out["role"].float()
            c = out["col"].float()
            rel = torch.sigmoid(out["relevance"].float())
            act = torch.sigmoid(out["action_util"].float())
            deliv = torch.sigmoid(out["deliverability"].float())
            r6 = out["role6"].float()
            comb = (r + 0.25 * (torch.maximum(ro[:, 1], ro[:, 2]) - ro[:, 0]) + 0.10 * c).cpu().numpy().astype(np.float32)
            # Expected Utility U(a_i): rewards high R_i & A_i, gives slight preference to directly deliverable payloads, penalizes nav/ad/media risk
            risk = torch.softmax(r6, dim=-1)[:, DOC_ROLE_6_TO_IDX["nav_auth_promo"]] + 0.5 * torch.softmax(r6, dim=-1)[:, DOC_ROLE_6_TO_IDX["decoration_media"]]
            u = (0.45 * rel + 0.40 * act + 0.20 * deliv - 0.15 * risk).cpu().numpy().astype(np.float32)
            rank_scores[idxs[0]] = comb
            util_scores[idxs[0]] = u
            role6_preds[idxs[0]] = torch.argmax(r6, dim=-1).cpu().numpy().astype(np.int64)
            ans_probs[idxs[0]] = float(torch.sigmoid(out["answerable"].float()).item())
            ps_logits[idxs[0]] = out["page_state"].float().cpu().numpy()
        else:
            r = out["rank"].float()
            ro = out["role"].float()
            c = out["col"].float()
            rel = torch.sigmoid(out["relevance"].float())
            act = torch.sigmoid(out["action_util"].float())
            deliv = torch.sigmoid(out["deliverability"].float())
            r6 = out["role6"].float()
            comb_b = (r + 0.25 * (torch.maximum(ro[:, :, 1], ro[:, :, 2]) - ro[:, :, 0]) + 0.10 * c).cpu().numpy().astype(np.float32)
            p_r6 = torch.softmax(r6, dim=-1)
            risk_b = p_r6[:, :, DOC_ROLE_6_TO_IDX["nav_auth_promo"]] + 0.5 * p_r6[:, :, DOC_ROLE_6_TO_IDX["decoration_media"]]
            u_b = (0.45 * rel + 0.40 * act + 0.20 * deliv - 0.15 * risk_b).cpu().numpy().astype(np.float32)
            r6_p_b = torch.argmax(r6, dim=-1).cpu().numpy().astype(np.int64)
            ans_b = torch.sigmoid(out["answerable"].float()).cpu().numpy()
            ps_b = out["page_state"].float().cpu().numpy()
            for ri, hi in enumerate(idxs):
                L = lens[ri]
                rank_scores[hi] = comb_b[ri, :L].copy()
                util_scores[hi] = u_b[ri, :L].copy()
                role6_preds[hi] = r6_p_b[ri, :L].copy()
                ans_probs[hi] = float(ans_b[ri])
                ps_logits[hi] = ps_b[ri]

    return {
        "scores": rank_scores,
        "utilities": util_scores,
        "role6_preds": role6_preds,
        "ans_probs": ans_probs,
        "ps_logits": ps_logits,
    }


def _train_tier_a_model(
    train_pages: list[dict[str, Any]],
    val_pos: list[dict[str, Any]],
    val_all: list[dict[str, Any]],
    *,
    seed: int = 42,
    epochs: int = 24,
) -> tuple[V7TierAModel, np.ndarray, np.ndarray, float]:
    t0 = time.perf_counter()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_bf16 = device.type == "cuda" and torch.cuda.is_bf16_supported()
    torch.manual_seed(seed)
    if device.type == "cuda":
        torch.cuda.manual_seed_all(seed)
    rng = np.random.default_rng(seed)

    tr_concat = np.vstack([h["X"][:, IDX_71] for h in train_pages])
    mean = tr_concat.mean(axis=0).astype(np.float32)
    std = np.where(tr_concat.std(axis=0) < 1e-5, 1.0, tr_concat.std(axis=0)).astype(np.float32)
    zero_norm_t = torch.from_numpy(np.clip((0.0 - mean) / std, -5.0, 5.0)).to(device)
    one_norm_4 = float(np.clip((1.0 - mean[4]) / std[4], -5.0, 5.0))

    ps_counts = Counter(int(h["page_state_idx"]) for h in train_pages)
    ps_w = torch.tensor(
        [len(train_pages) / (len(PAGE_STATES) * max(1, ps_counts.get(i, 1))) for i in range(len(PAGE_STATES))],
        dtype=torch.float32, device=device,
    ).clamp(0.5, 4.0)

    r6_all = np.concatenate([h["role6"] for h in train_pages])
    r6_counts = Counter(int(v) for v in r6_all)
    r6_w = torch.tensor(
        [len(r6_all) / (len(DOC_ROLES_6) * max(1, r6_counts.get(i, 1))) for i in range(len(DOC_ROLES_6))],
        dtype=torch.float32, device=device,
    ).clamp(0.5, 5.0)

    net = V7TierAModel(in_dim=len(IDX_71), d_model=48, n_heads=4, m_inducing=16).to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=4.0e-3, weight_decay=1e-2)
    tr_batches = _pack_tier_a_batches(train_pages, mean, std, device)

    best_obj = -1.0
    best_state = None
    no_imp = 0

    for ep in range(epochs):
        net.train()
        for bi in rng.permutation(len(tr_batches)):
            bt = tr_batches[int(bi)]
            x_in = bt["x_norm"].clone()
            B = x_in.shape[0]
            d_base = torch.rand(B, device=device) < 0.45
            if d_base.any():
                x_in[d_base, :, :4] = zero_norm_t[:4]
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
            role6_b = out["role6"].unsqueeze(0) if B == 1 else out["role6"]
            rel_b = out["relevance"].unsqueeze(0) if B == 1 else out["relevance"]
            act_b = out["action_util"].unsqueeze(0) if B == 1 else out["action_util"]
            deliv_b = out["deliverability"].unsqueeze(0) if B == 1 else out["deliverability"]
            ans_b = out["answerable"].view(B).float()
            ps_b = out["page_state"].view(B, len(PAGE_STATES)).float()

            cand_loss = _vectorized_pu_batch_loss(
                rank_b, role_b, col_b,
                bt["pos_m"], bt["vneg_m"], bt["uneg_m"], bt["sup_m"], bt["role_t"], bt["col_t"],
                w_pu=1.0,
            )
            sup = bt["sup_m"]
            loss_r6 = F.cross_entropy(role6_b.float()[sup], bt["role6_t"][sup], weight=r6_w) if sup.any() else torch.tensor(0.0, device=device)
            loss_rel = F.binary_cross_entropy_with_logits(rel_b.float()[sup], bt["rel_t"][sup]) if sup.any() else torch.tensor(0.0, device=device)
            loss_act = F.binary_cross_entropy_with_logits(act_b.float()[sup], bt["act_t"][sup]) if sup.any() else torch.tensor(0.0, device=device)
            loss_deliv = F.binary_cross_entropy_with_logits(deliv_b.float()[sup], bt["deliv_t"][sup]) if sup.any() else torch.tensor(0.0, device=device)
            loss_ans = F.binary_cross_entropy_with_logits(ans_b, bt["ans_t"])
            loss_ps = F.cross_entropy(ps_b, bt["pstate_t"], weight=ps_w)

            total = (
                (cand_loss if cand_loss is not None else torch.tensor(0.0, device=device))
                + 0.35 * loss_r6
                + 0.25 * (loss_rel + loss_act + loss_deliv)
                + 0.50 * loss_ans
                + 0.35 * loss_ps
            )
            total.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 2.0)
            opt.step()

        if ep == 0 or (ep + 1) % 2 == 0 or ep == epochs - 1:
            vp_pos = _predict_tier_a(net, val_pos, mean, std, device)
            vp_all = _predict_tier_a(net, val_all, mean, std, device)
            nd = evaluate_scores(val_pos, vp_pos["scores"])["ndcg10"]
            auroc = roc_auc_score([h["answerable"] for h in val_all], vp_all["ans_probs"]) * 100.0
            obj = 0.70 * nd + 0.30 * auroc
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


def main() -> None:
    t0 = time.perf_counter()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    manifest, v5_base, html_base, neg_base = load_or_build_v7_cache()
    v5_hops, html_hops, neg_pages, aux_stats = _augment_tier_a_features(manifest, v5_base, html_base, neg_base)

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

    print(f"\n[V7 Tier A] Device={device} | 71 features (68 Tier S + Track #13 B_hat + Track #5 Evolving G_t)", flush=True)
    print(f"  Track #13 Boilerplate B_hat : {aux_stats['track13_boilerplate']}", flush=True)
    print(f"  Track #5  Evolving Goal G_t : {aux_stats['track5_evolving_goal']}", flush=True)

    # 1. Train M1 (71 feats) + V7TierAModel (3 seeds GPU)
    m1_v5_r, m1_h_r, m1_ca_r = [], [], []
    m2_v5_r, m2_h_r, m2_ca_r = [], [], []
    u_v5_r, u_h_r = [], []
    ans_te_r, ps_te_r, dts = [], [], []
    role6_true_all, role6_pred_all = [], []
    ans_v5_r, ans_h_r = [], []

    for sd in SEEDS:
        b71, nt71 = _train_m1(tr_pos, va_pos, IDX_71, objective="rank:pairwise", w_pu=1.0, mask_siblings=True, seed=sd)
        m1_v5_r.append(_pred_m1(b71, nt71, v5_te, IDX_71))
        m1_h_r.append(_pred_m1(b71, nt71, h_te, IDX_71))
        m1_ca_r.append(_pred_m1(b71, nt71, ca_pos, IDX_71))

        net, mean, std, dt = _train_tier_a_model(tr_full, va_pos, va_full, seed=sd, epochs=24)
        dts.append(dt)
        pv5 = _predict_tier_a(net, v5_te, mean, std, device)
        ph = _predict_tier_a(net, h_te, mean, std, device)
        pca = _predict_tier_a(net, ca_pos, mean, std, device)
        pte = _predict_tier_a(net, te_full, mean, std, device)

        m2_v5_r.append(pv5["scores"]); m2_h_r.append(ph["scores"]); m2_ca_r.append(pca["scores"])
        u_v5_r.append(pv5["utilities"]); u_h_r.append(ph["utilities"])
        ans_v5_r.append(pv5["ans_probs"]); ans_h_r.append(ph["ans_probs"])
        ans_te_r.append(pte["ans_probs"]); ps_te_r.append(pte["ps_logits"])
        if sd == SEEDS[0]:
            for h_item, r6_p in zip(v5_te + h_te, pv5["role6_preds"] + ph["role6_preds"]):
                role6_true_all.append(h_item["role6"])
                role6_pred_all.append(r6_p)

    m1_v5, m1_h, m1_ca = _avg_scores(m1_v5_r), _avg_scores(m1_h_r), _avg_scores(m1_ca_r)
    m2_v5, m2_h, m2_ca = _avg_scores(m2_v5_r), _avg_scores(m2_h_r), _avg_scores(m2_ca_r)
    u_v5, u_h = _avg_scores(u_v5_r), _avg_scores(u_h_r)
    ans_v5, ans_h = np.mean(ans_v5_r, axis=0), np.mean(ans_h_r, axis=0)
    ans_te = np.mean(ans_te_r, axis=0)
    ps_pred = np.argmax(np.mean(ps_te_r, axis=0), axis=1)

    best_a, best_cn = 0.70, -1.0
    for a in np.linspace(0.55, 0.85, 7):
        nd = evaluate_scores(ca_pos, [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_ca, m2_ca)])["ndcg10"]
        if nd > best_cn:
            best_cn, best_a = nd, float(a)

    ens_v5 = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_v5, m2_v5)]
    ens_h = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_h, m2_h)]
    # Utility-augmented ensemble (Track #2)
    ens_u_v5 = [s + 1.0 * u for s, u in zip(ens_v5, u_v5)]
    ens_u_h = [s + 1.0 * u for s, u in zip(ens_h, u_h)]

    ev_v5 = evaluate_scores(v5_te, ens_v5)
    ev_h = evaluate_scores(h_te, ens_h)
    ev_u_v5 = evaluate_scores(v5_te, ens_u_v5)
    ev_u_h = evaluate_scores(h_te, ens_u_h)
    pr_h = _pr_at_matched_recall(h_te, ens_u_h)
    pr_v5 = _pr_at_matched_recall(v5_te, ens_u_v5)
    journey_a = evaluate_journeys(v5_te, ens_u_v5)

    # Track #11: 6-Class Document Role Taxonomy metrics
    y_r6 = np.concatenate(role6_true_all)
    p_r6 = np.concatenate(role6_pred_all)
    r6_acc = round(float(np.mean(y_r6 == p_r6)) * 100.0, 2)
    r6_macro_f1 = round(float(f1_score(y_r6, p_r6, average="macro", zero_division=0)) * 100.0, 2)
    per_role_f1 = {
        name: round(float(f1_score(y_r6 == idx, p_r6 == idx, zero_division=0)) * 100.0, 2)
        for idx, name in enumerate(DOC_ROLES_6)
    }

    ans_auroc = round(float(roc_auc_score([h["answerable"] for h in te_full], ans_te)) * 100.0, 2)
    ps_acc = round(float(np.mean(ps_pred == np.array([h["page_state_idx"] for h in te_full]))) * 100.0, 2)

    # Track #1: Submodular Set Selection evaluation on multi-positive HTML test pages
    submod_dups_collapsed = submod_mirrors_collapsed = submod_mp_completed = 0
    raw_top_k_recall, submod_recall, submod_unique_recall = [], [], []
    raw_sel_counts, submod_sel_counts = [], []
    for h, u_sc in zip(h_te, u_h):
        cands_r = h.get("raw_cands") or []
        if len(cands_r) != len(h["y"]) or int(h["y"].sum()) < 2:
            continue
        k_pos = int(h["y"].sum())
        # Raw top-24 above 0.25 vs Submodular set selection
        raw_idxs = [i for i in np.argsort(-u_sc) if float(u_sc[i]) >= 0.25][:24]
        if not raw_idxs:
            raw_idxs = [int(np.argmax(u_sc))]
        sel = select_submodular_set(cands_r, u_sc.tolist(), max_items=24, redundancy_lambda=0.12, min_prob=0.25)
        raw_top_k_recall.append(float(h["y"][raw_idxs].sum() / k_pos))
        submod_recall.append(float(h["y"][list(sel.selected_indices)].sum() / k_pos) if sel.selected_indices else 0.0)
        # Unique positive artifact coverage (unique normalized URLs among positives)
        from engine.explore_set_select import _norm_url
        pos_urls = {_norm_url(str(cands_r[i].get("url") or "")) for i in np.where(h["y"] > 0.5)[0]}
        sel_pos_urls = {_norm_url(str(cands_r[i].get("url") or "")) for i in sel.selected_indices if h["y"][i] > 0.5}
        submod_unique_recall.append(len(sel_pos_urls) / max(1, len(pos_urls)))
        raw_sel_counts.append(len(raw_idxs))
        submod_sel_counts.append(len(sel.selected_indices))
        submod_dups_collapsed += sel.duplicates_collapsed
        submod_mirrors_collapsed += sel.mirrors_collapsed
        submod_mp_completed += sel.multipart_groups_completed

    track1_stats = {
        "n_multi_positive_html_pages": len(raw_top_k_recall),
        "raw_mean_items_shown": round(float(np.mean(raw_sel_counts)), 2) if raw_sel_counts else 0.0,
        "submod_mean_items_shown": round(float(np.mean(submod_sel_counts)), 2) if submod_sel_counts else 0.0,
        "clutter_reduction_pct": round((1.0 - float(np.mean(submod_sel_counts)) / max(1e-6, float(np.mean(raw_sel_counts)))) * 100.0, 1) if raw_sel_counts else 0.0,
        "raw_recall_pct": round(float(np.mean(raw_top_k_recall)) * 100.0, 2) if raw_top_k_recall else 0.0,
        "submod_recall_pct": round(float(np.mean(submod_recall)) * 100.0, 2) if submod_recall else 0.0,
        "submod_unique_url_recall_pct": round(float(np.mean(submod_unique_recall)) * 100.0, 2) if submod_unique_recall else 0.0,
        "duplicates_collapsed": submod_dups_collapsed,
        "mirrors_collapsed": submod_mirrors_collapsed,
        "multipart_groups_completed": submod_mp_completed,
    }

    # Track #14: Budgeted VOI 1-Hop Lookahead simulation on unseen test_v5 + test_html
    voi_triggered = voi_guardrail_violations = 0
    voi_before_t1, voi_after_t1 = [], []
    for h, u_sc, p_ans in zip(v5_te + h_te, u_v5 + u_h, np.concatenate([ans_v5, ans_h])):
        cands_r = h.get("raw_cands") or []
        if len(cands_r) != len(h["y"]):
            continue
        dec = plan_voi_lookahead(cands_r, u_sc.tolist(), page_answerable_prob=float(p_ans), page_state=h["page_state"])
        t1_before = float(h["y"][int(np.argmax(u_sc))] > 0.5)
        voi_before_t1.append(t1_before)
        if dec.should_peek and dec.representative_index is not None:
            voi_triggered += 1
            safe_ok, _ = is_safe_http_peek_target(cands_r[dec.representative_index])
            if not safe_ok:
                voi_guardrail_violations += 1
            obs_ok = bool(h["y"][dec.representative_index] > 0.5)
            post_u = propagate_peek_observation(u_sc.tolist(), dec, observed_file_or_route=obs_ok)
            voi_after_t1.append(float(h["y"][int(np.argmax(post_u))] > 0.5))
        else:
            voi_after_t1.append(t1_before)

    track14_stats = {
        "pages_evaluated": len(voi_before_t1),
        "peeks_triggered": voi_triggered,
        "peek_rate_pct": round(voi_triggered / max(1, len(voi_before_t1)) * 100.0, 1),
        "guardrail_violations": voi_guardrail_violations,
        "top1_before_voi_pct": round(float(np.mean(voi_before_t1)) * 100.0, 2) if voi_before_t1 else 0.0,
        "top1_after_1hop_voi_pct": round(float(np.mean(voi_after_t1)) * 100.0, 2) if voi_after_t1 else 0.0,
    }

    print(f"\n=== TIER A SUMMARY ({np.mean(dts):.1f}s/seed GPU, total {time.perf_counter()-t0:.1f}s) ===", flush=True)
    print(f"  Track #11 (6-Class Role)   : Acc={r6_acc:.2f}% Macro-F1={r6_macro_f1:.2f}% | Per-role={per_role_f1}", flush=True)
    print(f"  Track #3  (Abstention)     : Answerability AUROC={ans_auroc:.2f}% | 5-Class Page-State Acc={ps_acc:.2f}%", flush=True)
    print(f"  Track #2  (Utility Ens)    : HTML Top1={ev_u_h['top1']:.2f}% NDCG={ev_u_h['ndcg10']:.2f}% Col={ev_u_h['collection_recall']:.2f}% PR-AUC={pr_h['pr_auc']:.2f}% (@R70 Prec={pr_h['matched_recall']['R70']['prec']:.1f}%, FP/pg={pr_h['matched_recall']['R70']['fp_per_page']:.2f})", flush=True)
    print(f"                             : V5   Top1={ev_u_v5['top1']:.2f}% NDCG={ev_u_v5['ndcg10']:.2f}% Col={ev_u_v5['collection_recall']:.2f}% PR-AUC={pr_v5['pr_auc']:.2f}%", flush=True)
    print(f"  Track #8  (Journeys V5)    : Journey Top-1={journey_a['journey_success_top1']:.2f}% Top-3={journey_a['journey_success_top3']:.2f}% | Multi-Hop Top-1={journey_a['multi_hop_success_top1']:.2f}% | Route-Hop Top-1={journey_a['route_hop_top1']:.2f}% | Payload-Hop Top-1={journey_a['payload_hop_top1']:.2f}% | Excess Clicks={journey_a['mean_excess_clicks']:.2f}", flush=True)
    print(f"  Track #1  (Submodular Set) : {track1_stats}", flush=True)
    print(f"  Track #14 (Budgeted VOI)   : {track14_stats}", flush=True)

    report = {
        "manifest_fingerprint": manifest["fingerprint"],
        "device": str(device),
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "avg_m2_train_s": round(float(np.mean(dts)), 1),
        "alpha_m1": round(best_a, 3),
        **aux_stats,
        "track11_6class_roles": {"accuracy": r6_acc, "macro_f1": r6_macro_f1, "per_role_f1": per_role_f1},
        "track3_abstention": {"answerable_auroc": ans_auroc, "page_state_acc": ps_acc},
        "tier_a_rank_ensemble": {"v5": ev_v5, "html": ev_h},
        "tier_a_utility_ensemble": {"v5": ev_u_v5, "html": ev_u_h, "pr_v5": pr_v5, "pr_html": pr_h},
        "track8_journey_eval": journey_a,
        "track1_submodular_set": track1_stats,
        "track14_voi_lookahead": track14_stats,
    }
    out_p = V6_DIR / "v7_tier_a_report.json"
    out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n[V7 Tier A] Saved report -> {out_p}", flush=True)


if __name__ == "__main__":
    main()
