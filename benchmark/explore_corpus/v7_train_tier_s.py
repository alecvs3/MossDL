"""Explore V7 Tier S Trainer & Measurement Suite (RTX 4060 GPU-Accelerated).

Trains and measures all V7 Tier S tracks on the frozen `v6_manifest.json` (`bcacfe3d8e99`):
  - Track #9  : 68 features (F0-F6 + S1/S2 + C1 anchor-vs-context variation contrast) vs 64-feat V6.3
  - Track #3  : V7SetDecisionModel (ISAB M=16 + Page-Level Answerability P(A=1|X) + 5-class Page-State)
  - Track #10 & #12 : Factored confidence P(Y_i=1|X) = P(A=1|X) * P(Y_i=1|A=1,X) + explicit
                Visibility / Recommendation / Automation decision policy
  - Track #8  : Complete multi-hop Journey Evaluation on unseen `test_v5` trajectories

Usage:
    python scripts/ml_python.py -u -m benchmark.explore_corpus.v7_train_tier_s
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from collections import Counter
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

from benchmark.explore_corpus.v63_ablation import (
    BASE_SCORE_IDXS,
    HOST_IDXS,
    _pred_m1,
    _train_m1,
    _vectorized_pu_batch_loss,
)
from benchmark.explore_corpus.v63_matched_recall import _calibrate_for_target_recall, _pr_at_matched_recall
from benchmark.explore_corpus.v6_manifest import V6_DIR, paired_domain_bootstrap
from benchmark.explore_corpus.v6_train_eval import evaluate_scores
from benchmark.explore_corpus.v7_journey_eval import evaluate_journeys
from benchmark.explore_corpus.v7_models import PAGE_STATES, V7SetDecisionModel, export_v7_to_rust_json
from benchmark.explore_corpus.v7_page_states import ALL_68_NAMES, load_or_build_v7_cache
from engine.explore_policy import evaluate_page_policy

IDX_64 = tuple(range(64))
IDX_68 = tuple(range(68))
SEEDS = (42, 1337, 2026)


def _pack_v7_batches(
    hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    mean: np.ndarray,
    std: np.ndarray,
    device: torch.device,
) -> list[dict[str, Any]]:
    in_dim = len(feat_idxs)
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
        ans_t = np.zeros(B, dtype=np.float32)
        pstate_t = np.zeros(B, dtype=np.int64)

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
            "col_t": torch.from_numpy(col_t).to(device, non_blocking=True),
            "ans_t": torch.from_numpy(ans_t).to(device, non_blocking=True),
            "pstate_t": torch.from_numpy(pstate_t).to(device, non_blocking=True),
        })
    return packed


@torch.inference_mode()
def _predict_v7(
    net: V7SetDecisionModel,
    hops: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    mean: np.ndarray,
    std: np.ndarray,
    device: torch.device,
) -> dict[str, Any]:
    net.eval()
    use_bf16 = device.type == "cuda" and torch.cuda.is_bf16_supported()
    packed = _pack_v7_batches(hops, feat_idxs, mean, std, device)
    n = len(hops)
    cand_scores: list[np.ndarray] = [np.empty(0, dtype=np.float32)] * n
    ans_probs = np.zeros(n, dtype=np.float32)
    pstate_preds = np.zeros(n, dtype=np.int64)
    pstate_logits_all = np.zeros((n, len(PAGE_STATES)), dtype=np.float32)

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
            comb = (r + 0.25 * (torch.maximum(ro[:, 1], ro[:, 2]) - ro[:, 0]) + 0.10 * c).cpu().numpy().astype(np.float32)
            cand_scores[idxs[0]] = comb
            ans_probs[idxs[0]] = float(torch.sigmoid(out["answerable"].float()).item())
            ps_l = out["page_state"].float().cpu().numpy()
            pstate_logits_all[idxs[0]] = ps_l
            pstate_preds[idxs[0]] = int(np.argmax(ps_l))
        else:
            r = out["rank"].float()
            ro = out["role"].float()
            c = out["col"].float()
            comb_b = (r + 0.25 * (torch.maximum(ro[:, :, 1], ro[:, :, 2]) - ro[:, :, 0]) + 0.10 * c).cpu().numpy().astype(np.float32)
            ans_b = torch.sigmoid(out["answerable"].float()).cpu().numpy()
            ps_b = out["page_state"].float().cpu().numpy()
            for ri, hi in enumerate(idxs):
                cand_scores[hi] = comb_b[ri, : lens[ri]].copy()
                ans_probs[hi] = float(ans_b[ri])
                pstate_logits_all[hi] = ps_b[ri]
                pstate_preds[hi] = int(np.argmax(ps_b[ri]))

    return {
        "scores": cand_scores,
        "ans_probs": ans_probs,
        "pstate_preds": pstate_preds,
        "pstate_logits": pstate_logits_all,
    }


def train_v7_tier_s_model(
    train_pages: list[dict[str, Any]],
    val_pos: list[dict[str, Any]],
    val_all: list[dict[str, Any]],
    feat_idxs: tuple[int, ...],
    *,
    seed: int = 42,
    epochs: int = 24,
) -> tuple[V7SetDecisionModel, np.ndarray, np.ndarray, float]:
    t0 = time.perf_counter()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_bf16 = device.type == "cuda" and torch.cuda.is_bf16_supported()
    torch.manual_seed(seed)
    if device.type == "cuda":
        torch.cuda.manual_seed_all(seed)
    rng = np.random.default_rng(seed)

    in_dim = len(feat_idxs)
    tr_concat = np.vstack([h["X"][:, feat_idxs] for h in train_pages])
    mean = tr_concat.mean(axis=0).astype(np.float32)
    std = np.where(tr_concat.std(axis=0) < 1e-5, 1.0, tr_concat.std(axis=0)).astype(np.float32)

    zero_norm_t = torch.from_numpy(np.clip((0.0 - mean) / std, -5.0, 5.0)).to(device)
    one_norm_4 = float(np.clip((1.0 - mean[4]) / std[4], -5.0, 5.0))

    # Inverse-frequency class weights for 5-class page state
    ps_counts = Counter(int(h["page_state_idx"]) for h in train_pages)
    ps_w = torch.tensor(
        [len(train_pages) / (len(PAGE_STATES) * max(1, ps_counts.get(i, 1))) for i in range(len(PAGE_STATES))],
        dtype=torch.float32,
        device=device,
    ).clamp(0.5, 4.0)

    net = V7SetDecisionModel(in_dim=in_dim, d_model=48, n_heads=4, m_inducing=16).to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=4.0e-3, weight_decay=1e-2)
    tr_batches = _pack_v7_batches(train_pages, feat_idxs, mean, std, device)

    best_obj = -1.0
    best_state = None
    no_imp = 0

    for ep in range(epochs):
        net.train()
        for bi in rng.permutation(len(tr_batches)):
            bt = tr_batches[int(bi)]
            x_in = bt["x_norm"].clone()
            B = x_in.shape[0]
            # Feature dropout (keep base_score & hoster dropout so abstention doesn't rely on known-host list)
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
            ans_b = out["answerable"].view(B).float()
            ps_b = out["page_state"].view(B, len(PAGE_STATES)).float()

            # 1. Candidate ranking + role + collection loss (on answerable pages)
            cand_loss = _vectorized_pu_batch_loss(
                rank_b, role_b, col_b,
                bt["pos_m"], bt["vneg_m"], bt["uneg_m"], bt["sup_m"], bt["role_t"], bt["col_t"],
                w_pu=1.0,
            )
            # 2. Page-level answerability BCE loss (Track #3)
            loss_ans = F.binary_cross_entropy_with_logits(ans_b, bt["ans_t"])
            # 3. 5-class page-state CE loss (Track #3)
            loss_ps = F.cross_entropy(ps_b, bt["pstate_t"], weight=ps_w)

            total = (cand_loss if cand_loss is not None else torch.tensor(0.0, device=device)) + 0.50 * loss_ans + 0.35 * loss_ps
            total.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 2.0)
            opt.step()

        if ep == 0 or (ep + 1) % 2 == 0 or ep == epochs - 1:
            vp_pos = _predict_v7(net, val_pos, feat_idxs, mean, std, device)
            vp_all = _predict_v7(net, val_all, feat_idxs, mean, std, device)
            nd = evaluate_scores(val_pos, vp_pos["scores"])["ndcg10"]
            y_ans = np.array([h["answerable"] for h in val_all], dtype=np.int64)
            auroc = roc_auc_score(y_ans, vp_all["ans_probs"]) * 100.0
            # Joint selection objective: ranking quality + answerability discrimination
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
    t_start = time.perf_counter()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    manifest, v5_hops, html_hops, neg_pages = load_or_build_v7_cache()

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
    neg_ca = [h for h in neg_pages if h["split"] == "cal"]
    neg_te_empty = [h for h in neg_pages if h["split"] in ("test_html", "test_v5") and h["modality"] == "neg_empty"]
    neg_te_gate = [h for h in neg_pages if h["split"] in ("test_html", "test_v5") and h["modality"] == "neg_gate"]
    neg_te_all = neg_te_empty + neg_te_gate

    tr_pos = v5_tr + h_tr
    va_pos = v5_va + h_va
    ca_pos = v5_ca + h_ca
    tr_full = tr_pos + neg_tr
    va_full = va_pos + neg_va
    te_full = v5_te + h_te + neg_te_all

    print(
        f"\n[V7 Tier S] Device={device} | Manifest={manifest['fingerprint'][:12]}\n"
        f"  Pos pages : train={len(tr_pos)} val={len(va_pos)} cal={len(ca_pos)} | test_v5={len(v5_te)} test_html={len(h_te)}\n"
        f"  Neg pages : train={len(neg_tr)} val={len(neg_va)} cal={len(neg_ca)} | test_empty={len(neg_te_empty)} test_gate={len(neg_te_gate)}",
        flush=True,
    )

    # 1. Track #9 Ablation: M1 64-feat (V6.3) vs M1 68-feat (+C1 Container Contrast), 3 seeds
    print("\n=== TIER S.1 (TRACK #9): M1 64-FEAT (V6.3) vs 68-FEAT (+C1 CONTAINER CONTRAST, 3 SEEDS) ===", flush=True)
    m1_64_v5_r, m1_64_h_r = [], []
    m1_68_v5_r, m1_68_h_r, m1_68_ca_r, m1_68_hca_r = [], [], [], []
    m1_68_neg_empty_r, m1_68_neg_gate_r = [], []
    for sd in SEEDS:
        b64, nt64 = _train_m1(tr_pos, va_pos, IDX_64, objective="rank:pairwise", w_pu=1.0, mask_siblings=True, seed=sd)
        m1_64_v5_r.append(_pred_m1(b64, nt64, v5_te, IDX_64))
        m1_64_h_r.append(_pred_m1(b64, nt64, h_te, IDX_64))

        b68, nt68 = _train_m1(tr_pos, va_pos, IDX_68, objective="rank:pairwise", w_pu=1.0, mask_siblings=True, seed=sd)
        m1_68_v5_r.append(_pred_m1(b68, nt68, v5_te, IDX_68))
        m1_68_h_r.append(_pred_m1(b68, nt68, h_te, IDX_68))
        m1_68_ca_r.append(_pred_m1(b68, nt68, ca_pos, IDX_68))
        m1_68_hca_r.append(_pred_m1(b68, nt68, h_ca, IDX_68))
        if neg_te_empty:
            m1_68_neg_empty_r.append(_pred_m1(b68, nt68, neg_te_empty, IDX_68))
        if neg_te_gate:
            m1_68_neg_gate_r.append(_pred_m1(b68, nt68, neg_te_gate, IDX_68))

    m1_64_v5, m1_64_h = _avg_scores(m1_64_v5_r), _avg_scores(m1_64_h_r)
    m1_68_v5, m1_68_h = _avg_scores(m1_68_v5_r), _avg_scores(m1_68_h_r)
    m1_68_ca, m1_68_hca = _avg_scores(m1_68_ca_r), _avg_scores(m1_68_hca_r)
    m1_68_ne = _avg_scores(m1_68_neg_empty_r) if m1_68_neg_empty_r else []
    m1_68_ng = _avg_scores(m1_68_neg_gate_r) if m1_68_neg_gate_r else []

    ev64_v5, ev64_h = evaluate_scores(v5_te, m1_64_v5), evaluate_scores(h_te, m1_64_h)
    ev68_v5, ev68_h = evaluate_scores(v5_te, m1_68_v5), evaluate_scores(h_te, m1_68_h)
    ci_c1_v5 = paired_domain_bootstrap(v5_te, m1_64_v5, m1_68_v5)
    ci_c1_h = paired_domain_bootstrap(h_te, m1_64_h, m1_68_h)
    print(f"  M1 64-feat (V6.3) : V5={ev64_v5['top1']:5.2f}/{ev64_v5['ndcg10']:5.2f}% Col={ev64_v5['collection_recall']:5.2f}% | HTML={ev64_h['top1']:5.2f}/{ev64_h['ndcg10']:5.2f}% Col={ev64_h['collection_recall']:5.2f}%", flush=True)
    print(f"  M1 68-feat (+C1)  : V5={ev68_v5['top1']:5.2f}/{ev68_v5['ndcg10']:5.2f}% Col={ev68_v5['collection_recall']:5.2f}% (ΔNDCG={ci_c1_v5['ndcg10']['delta']:+.2f}) | HTML={ev68_h['top1']:5.2f}/{ev68_h['ndcg10']:5.2f}% Col={ev68_h['collection_recall']:5.2f}% (ΔNDCG={ci_c1_h['ndcg10']['delta']:+.2f})", flush=True)

    # 2. Track #3: Train V7SetDecisionModel (3 seeds on RTX 4060 GPU)
    print("\n=== TIER S.2 (TRACK #3): V7SetDecisionModel (ISAB M=16 + P_answerable + 5-Class Page-State, 3 SEEDS GPU) ===", flush=True)
    m2_v5_r, m2_h_r, m2_ca_r, m2_hca_r = [], [], [], []
    m2_ne_r, m2_ng_r = [], []
    ans_te_runs, ps_logits_runs, dts = [], [], []
    ans_v5_r, ans_h_r, ans_ne_r, ans_ng_r = [], [], [], []
    first_export_model = None

    for sd in SEEDS:
        net, mean, std, dt = train_v7_tier_s_model(tr_full, va_pos, va_full, IDX_68, seed=sd, epochs=24)
        dts.append(dt)
        p_v5 = _predict_v7(net, v5_te, IDX_68, mean, std, device)
        p_h = _predict_v7(net, h_te, IDX_68, mean, std, device)
        p_ca = _predict_v7(net, ca_pos, IDX_68, mean, std, device)
        p_hca = _predict_v7(net, h_ca, IDX_68, mean, std, device)
        p_te_full = _predict_v7(net, te_full, IDX_68, mean, std, device)
        m2_v5_r.append(p_v5["scores"]); m2_h_r.append(p_h["scores"])
        m2_ca_r.append(p_ca["scores"]); m2_hca_r.append(p_hca["scores"])
        ans_v5_r.append(p_v5["ans_probs"]); ans_h_r.append(p_h["ans_probs"])
        ans_te_runs.append(p_te_full["ans_probs"]); ps_logits_runs.append(p_te_full["pstate_logits"])
        if neg_te_empty:
            p_ne = _predict_v7(net, neg_te_empty, IDX_68, mean, std, device)
            m2_ne_r.append(p_ne["scores"]); ans_ne_r.append(p_ne["ans_probs"])
        if neg_te_gate:
            p_ng = _predict_v7(net, neg_te_gate, IDX_68, mean, std, device)
            m2_ng_r.append(p_ng["scores"]); ans_ng_r.append(p_ng["ans_probs"])
        if first_export_model is None:
            first_export_model = (net, mean, std)

    m2_v5, m2_h = _avg_scores(m2_v5_r), _avg_scores(m2_h_r)
    m2_ca, m2_hca = _avg_scores(m2_ca_r), _avg_scores(m2_hca_r)
    m2_ne = _avg_scores(m2_ne_r) if m2_ne_r else []
    m2_ng = _avg_scores(m2_ng_r) if m2_ng_r else []
    ans_te = np.mean(ans_te_runs, axis=0)
    ps_logits_te = np.mean(ps_logits_runs, axis=0)
    ps_pred_te = np.argmax(ps_logits_te, axis=1)
    ans_v5 = np.mean(ans_v5_r, axis=0)
    ans_h = np.mean(ans_h_r, axis=0)
    ans_ne = np.mean(ans_ne_r, axis=0) if ans_ne_r else np.array([])
    ans_ng = np.mean(ans_ng_r, axis=0) if ans_ng_r else np.array([])

    # Blend M1 (68) + M2 (V7 ISAB) on cal_pos
    best_a, best_cn = 0.70, -1.0
    for a in np.linspace(0.55, 0.85, 7):
        nd = evaluate_scores(ca_pos, [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_68_ca, m2_ca)])["ndcg10"]
        if nd > best_cn:
            best_cn, best_a = nd, float(a)

    ens_v5 = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_68_v5, m2_v5)]
    ens_h = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_68_h, m2_h)]
    ens_hca = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_68_hca, m2_hca)]
    ens_ne = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_68_ne, m2_ne)]
    ens_ng = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_68_ng, m2_ng)]

    pa, pb = _calibrate_for_target_recall(ens_hca, [h["y"] for h in h_ca], target_recall_at_70=0.88)

    def _cond_probs(scores_list: list[np.ndarray]) -> list[np.ndarray]:
        return [1.0 / (1.0 + np.exp(-np.clip(pa * s + pb, -30.0, 30.0))) for s in scores_list]

    # Page-state & Answerability metrics on te_full (unseen V5 + HTML + empty + gate)
    y_ans_true = np.array([h["answerable"] for h in te_full], dtype=np.int64)
    y_ps_true = np.array([h["page_state_idx"] for h in te_full], dtype=np.int64)
    ans_auroc = round(float(roc_auc_score(y_ans_true, ans_te)) * 100.0, 2)
    ans_acc = round(float(np.mean((ans_te >= 0.5) == (y_ans_true == 1))) * 100.0, 2)
    ps_acc = round(float(np.mean(ps_pred_te == y_ps_true)) * 100.0, 2)
    ps_f1 = round(float(f1_score(y_ps_true, ps_pred_te, average="macro", zero_division=0)) * 100.0, 2)

    # Empty-page & Gate-page FPR BEFORE (conditional only) vs AFTER (factored P(A=1|X)*P(Y_i=1|A=1,X))!
    def _fpr_stats(scores_list: list[np.ndarray], ans_arr: np.ndarray) -> dict[str, float]:
        if not scores_list:
            return {}
        cond = _cond_probs(scores_list)
        raw_max = [float(p.max()) for p in cond]
        fac_max = [float(p.max() * float(a)) for p, a in zip(cond, ans_arr)]
        return {
            "n_pages": len(scores_list),
            "unfactored_fpr_70": round(float(np.mean([m >= 0.70 for m in raw_max])) * 100.0, 2),
            "factored_fpr_70": round(float(np.mean([m >= 0.70 for m in fac_max])) * 100.0, 2),
            "unfactored_fpr_90": round(float(np.mean([m >= 0.90 for m in raw_max])) * 100.0, 2),
            "factored_fpr_90": round(float(np.mean([m >= 0.90 for m in fac_max])) * 100.0, 2),
            "median_p_answerable": round(float(np.median(ans_arr)) * 100.0, 1),
        }

    empty_fpr = _fpr_stats(ens_ne, ans_ne)
    gate_fpr = _fpr_stats(ens_ng, ans_ng)

    # Measure positive-page recall retention after factoring (make sure abstention doesn't kill valid downloads!)
    def _pos_retention(hops_l: list[dict[str, Any]], scores_l: list[np.ndarray], ans_arr: np.ndarray) -> dict[str, float]:
        cond = _cond_probs(scores_l)
        raw_rec_70, fac_rec_70, auto_prec_list = [], [], []
        for h, cp, pa_i in zip(hops_l, cond, ans_arr):
            y = h["y"]
            fp = cp * float(pa_i)
            raw_rec_70.append(float(y[cp >= 0.70].sum() / max(1.0, float(y.sum()))))
            fac_rec_70.append(float(y[fp >= 0.70].sum() / max(1.0, float(y.sum()))))
            dec = evaluate_page_policy(cp.tolist(), page_answerable_prob=float(pa_i), page_state=h["page_state"])
            for cd in dec.candidates:
                if cd.auto_follow_allowed:
                    auto_prec_list.append(float(y[cd.index] > 0.5))
        return {
            "median_p_answerable": round(float(np.median(ans_arr)) * 100.0, 1),
            "unfactored_recall_70": round(float(np.mean(raw_rec_70)) * 100.0, 2),
            "factored_recall_70": round(float(np.mean(fac_rec_70)) * 100.0, 2),
            "auto_follow_pages": len(auto_prec_list),
            "auto_follow_precision": round(float(np.mean(auto_prec_list)) * 100.0, 2) if auto_prec_list else 0.0,
        }

    v5_ret = _pos_retention(v5_te, ens_v5, ans_v5)
    html_ret = _pos_retention(h_te, ens_h, ans_h)

    ev_ens_v5 = evaluate_scores(v5_te, ens_v5)
    ev_ens_h = evaluate_scores(h_te, ens_h)
    pr_v5 = _pr_at_matched_recall(v5_te, ens_v5)
    pr_h = _pr_at_matched_recall(h_te, ens_h)
    journey_v5 = evaluate_journeys(v5_te, ens_v5)

    print(f"  Avg GPU train time/seed : {np.mean(dts):.1f}s (3 seeds on {device})", flush=True)
    print(f"  Answerability AUROC     : {ans_auroc:.2f}% | Acc={ans_acc:.2f}%", flush=True)
    print(f"  5-Class Page-State Acc  : {ps_acc:.2f}% | Macro-F1={ps_f1:.2f}%", flush=True)
    print(f"  Empty-Page FPR@70       : {empty_fpr.get('unfactored_fpr_70', 0):.1f}% (raw) -> {empty_fpr.get('factored_fpr_70', 0):.1f}% (factored) | FPR@90: {empty_fpr.get('unfactored_fpr_90', 0):.1f}% -> {empty_fpr.get('factored_fpr_90', 0):.1f}% (med P_ans={empty_fpr.get('median_p_answerable', 0):.1f}%)", flush=True)
    print(f"  Real-Gate FPR@70        : {gate_fpr.get('unfactored_fpr_70', 0):.1f}% (raw) -> {gate_fpr.get('factored_fpr_70', 0):.1f}% (factored) | FPR@90: {gate_fpr.get('unfactored_fpr_90', 0):.1f}% -> {gate_fpr.get('factored_fpr_90', 0):.1f}% (med P_ans={gate_fpr.get('median_p_answerable', 0):.1f}%)", flush=True)
    print(f"  HTML Positive Retention : med P_ans={html_ret['median_p_answerable']:.1f}% | Recall@70 {html_ret['unfactored_recall_70']:.1f}% -> {html_ret['factored_recall_70']:.1f}% | Auto-Follow Prec={html_ret['auto_follow_precision']:.1f}% ({html_ret['auto_follow_pages']} pages)", flush=True)
    print(f"  V5 Positive Retention   : med P_ans={v5_ret['median_p_answerable']:.1f}% | Recall@70 {v5_ret['unfactored_recall_70']:.1f}% -> {v5_ret['factored_recall_70']:.1f}% | Auto-Follow Prec={v5_ret['auto_follow_precision']:.1f}% ({v5_ret['auto_follow_pages']} pages)", flush=True)
    print(f"  Ensemble (a={best_a:.2f}) HTML    : Top1={ev_ens_h['top1']:.2f}% NDCG={ev_ens_h['ndcg10']:.2f}% Col={ev_ens_h['collection_recall']:.2f}% PR-AUC={pr_h['pr_auc']:.2f}% (@R70 Prec={pr_h['matched_recall']['R70']['prec']:.1f}%, FP/pg={pr_h['matched_recall']['R70']['fp_per_page']:.2f})", flush=True)
    print(f"  Ensemble (a={best_a:.2f}) V5      : Top1={ev_ens_v5['top1']:.2f}% NDCG={ev_ens_v5['ndcg10']:.2f}% Col={ev_ens_v5['collection_recall']:.2f}% PR-AUC={pr_v5['pr_auc']:.2f}%", flush=True)

    print("\n=== TIER S.3 (TRACK #8): COMPLETE MULTI-HOP JOURNEY BENCHMARK (UNSEEN test_v5) ===", flush=True)
    print(
        f"  Journeys={journey_v5['n_journeys']} (multi-hop={journey_v5['n_multi_hop_journeys']}) | "
        f"Journey Top-1={journey_v5['journey_success_top1']:.2f}% | Journey Top-3={journey_v5['journey_success_top3']:.2f}%\n"
        f"  Multi-Hop Top-1={journey_v5['multi_hop_success_top1']:.2f}% | Multi-Hop Top-3={journey_v5['multi_hop_success_top3']:.2f}%\n"
        f"  Payload-Hop Top-1={journey_v5['payload_hop_top1']:.2f}% (NDCG={journey_v5['payload_hop_ndcg10']:.2f}%) | "
        f"Intermediate-Route-Hop Top-1={journey_v5['route_hop_top1']:.2f}% (NDCG={journey_v5['route_hop_ndcg10']:.2f}%)\n"
        f"  Collection Recall={journey_v5['collection_recall']:.2f}% | Complete Collection Rate={journey_v5['complete_collection_rate']:.2f}% | Mean Excess Clicks={journey_v5['mean_excess_clicks']:.2f}",
        flush=True,
    )

    # Export v3 parity fixture for Rust parity test
    assert first_export_model is not None
    exp_net, exp_mean, exp_std = first_export_model
    cal_cfg = {"alpha_m1": round(best_a, 3), "platt_a": pa, "platt_b": pb}
    v3_path = V6_DIR / "m2_v7_tier_s_v3_parity.json"
    export_v7_to_rust_json(exp_net, exp_mean, exp_std, ALL_68_NAMES, v3_path, meta_combiner=cal_cfg)
    # Write Python reference outputs on 12 random 68-feat rows for exact Rust parity verification
    rng_ref = np.random.default_rng(777)
    X_ref = rng_ref.normal(0.0, 1.2, size=(12, 68)).astype(np.float32)
    X_ref_n = np.clip((X_ref - exp_mean) / np.maximum(exp_std, 1e-5), -5.0, 5.0)
    exp_net_cpu = exp_net.cpu().eval()
    with torch.inference_mode():
        o_ref = exp_net_cpu(torch.from_numpy(X_ref_n))
        comb_ref = (o_ref["rank"] + 0.25 * (torch.maximum(o_ref["role"][:, 1], o_ref["role"][:, 2]) - o_ref["role"][:, 0]) + 0.10 * o_ref["col"]).numpy()
        ans_ref = float(torch.sigmoid(o_ref["answerable"]).item())
        ps_ref = o_ref["page_state"].numpy().tolist()
    (V6_DIR / "m2_v7_tier_s_v3_parity_ref.json").write_text(
        json.dumps({"X": X_ref.tolist(), "combined": comb_ref.tolist(), "page_answerable_prob": ans_ref, "page_state_logits": ps_ref}),
        encoding="utf-8",
    )

    report = {
        "manifest_fingerprint": manifest["fingerprint"],
        "device": str(device),
        "elapsed_s": round(time.perf_counter() - t_start, 1),
        "avg_m2_train_s": round(float(np.mean(dts)), 1),
        "alpha_m1": round(best_a, 3),
        "platt_cfg": cal_cfg,
        "track9_c1_ablation": {
            "m1_64_v5": ev64_v5, "m1_64_html": ev64_h,
            "m1_68_v5": ev68_v5, "m1_68_html": ev68_h,
            "ci_v5": ci_c1_v5, "ci_html": ci_c1_h,
        },
        "track3_abstention_page_state": {
            "answerable_auroc": ans_auroc,
            "answerable_acc": ans_acc,
            "page_state_acc": ps_acc,
            "page_state_macro_f1": ps_f1,
            "empty_page_fpr": empty_fpr,
            "real_gate_fpr": gate_fpr,
            "html_positive_retention": html_ret,
            "v5_positive_retention": v5_ret,
        },
        "tier_s_ensemble": {
            "v5": ev_ens_v5, "html": ev_ens_h,
            "pr_v5": pr_v5, "pr_html": pr_h,
        },
        "track8_journey_eval": journey_v5,
    }
    out_p = V6_DIR / "v7_tier_s_report.json"
    out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n[V7 Tier S] Complete in {report['elapsed_s']}s -> {out_p}", flush=True)


if __name__ == "__main__":
    main()
