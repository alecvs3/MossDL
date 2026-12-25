"""Train, Calibrate, and Export the Final Explore V7 84-Feature Production Models.

Exports pure-Rust artifacts to `src-tauri/crates/transfer-core/src/transfer_core/`:
  1. `explore_m1_v2_model.json` (version=2, 84 features = 36 F0 + 32 V2 + 16 R1, XGBoost rank:pairwise)
  2. `explore_m2_set_model.json` (version=3, arch="isab_v7", M=16 inducing points, 84 features,
     with Page-Level Answerability P(A=1|X), 5-Class Page-State, and matched-recall Platt combiner)

Protocol:
  - Frozen `v6_manifest.json` (`bcacfe3d8e99`) with zero-leakage R1 features on ALL splits (incl. neg_empty & neg_gate).
  - Trains 3 seeds on RTX 4060 GPU, selects the best validation checkpoint, calibrates `alpha_m1` and
    `(platt_a, platt_b)` strictly on `cal` to hit `--target-recall` at `score >= 70`.
  - Reports complete untouched `test_v5`, `test_html`, `neg_empty` abstention, and journey metrics.

Usage:
    python scripts/ml_python.py -u -m benchmark.explore_corpus.v7_export_final --export --target-recall 0.92
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
import time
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
from sklearn.metrics import roc_auc_score

from benchmark.explore_corpus.v63_ablation import _pred_m1, _train_m1
from benchmark.explore_corpus.v63_matched_recall import _calibrate_for_target_recall, _pr_at_matched_recall
from benchmark.explore_corpus.v6_calibration_audit import _round_obj
from benchmark.explore_corpus.v6_manifest import V6_DIR
from benchmark.explore_corpus.v6_train_eval import evaluate_scores, export_xgb_to_mossdl_json
from benchmark.explore_corpus.v7_journey_eval import evaluate_journeys
from benchmark.explore_corpus.v7_models import PAGE_STATES, export_v7_to_rust_json
from benchmark.explore_corpus.v7_page_states import ALL_68_NAMES, load_or_build_v7_cache
from benchmark.explore_corpus.v72_multiroute_train import (
    IDX_84,
    IDX_IS_SELF,
    _build_v72_features,
    _predict_net,
    _train_neural_variant,
)
from engine.explore_features_route import ROUTE_FEATURE_NAMES

RUST_DIR = ROOT / "src-tauri" / "crates" / "transfer-core" / "src" / "transfer_core"
ALL_84_NAMES: list[str] = list(ALL_68_NAMES) + list(ROUTE_FEATURE_NAMES)
SEEDS = (42, 1337, 2026)


def _calibrate_combine(m1_list: list[np.ndarray], m2_list: list[np.ndarray], alpha: float) -> list[np.ndarray]:
    return [(alpha * s1 + (1.0 - alpha) * s2).astype(np.float32) for s1, s2 in zip(m1_list, m2_list)]


def _to_pct(
    logits: np.ndarray,
    is_self: np.ndarray,
    *,
    platt_a: float,
    platt_b: float,
    page_ans: float,
) -> np.ndarray:
    adj = logits - np.where(is_self > 0.5, 2.5, 0.0)
    raw = 100.0 / (1.0 + np.exp(-np.clip(platt_a * adj + platt_b, -30.0, 30.0)))
    if page_ans < 0.50:
        raw = raw * page_ans
    return np.round(raw).clip(0, 100)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--export", action="store_true", help="Write final V7 84-feat JSONs into src-tauri")
    parser.add_argument("--target-recall", type=float, default=0.92, help="Target cal_html recall at score >= 70")
    args = parser.parse_args()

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
    neg_te_empty = [h for h in neg_pages if h["split"] in ("test_html", "test_v5") and h["modality"] == "neg_empty"]
    neg_te_gate = [h for h in neg_pages if h["split"] in ("test_html", "test_v5") and h["modality"] == "neg_gate"]
    neg_te = neg_te_empty + neg_te_gate

    tr_pos, va_pos, ca_pos = v5_tr + h_tr, v5_va + h_va, v5_ca + h_ca
    tr_full, va_full, te_full = tr_pos + neg_tr, va_pos + neg_va, v5_te + h_te + neg_te

    print(f"[V7 Final Export] Device={device} | 84 features | target_recall={args.target_recall:.2f}", flush=True)

    # 1. Select best M1 (84-feat) across 3 seeds on val_pos
    best_m1, best_m1_nt, best_m1_obj = None, 0, -1.0
    for sd in SEEDS:
        b, nt = _train_m1(tr_pos, va_pos, IDX_84, objective="rank:pairwise", w_pu=1.0, mask_siblings=True, seed=sd)
        nd_v5 = evaluate_scores(v5_va, _pred_m1(b, nt, v5_va, IDX_84))["ndcg10"]
        nd_h = evaluate_scores(h_va, _pred_m1(b, nt, h_va, IDX_84))["ndcg10"]
        obj = 0.50 * nd_v5 + 0.50 * nd_h
        print(f"  M1 seed={sd}: val V5 NDCG={nd_v5:.2f}% HTML NDCG={nd_h:.2f}% trees={nt}", flush=True)
        if obj > best_m1_obj:
            best_m1, best_m1_nt, best_m1_obj = b, nt, obj
    assert best_m1 is not None

    # 2. Select best M2 (V7SetDecisionModel ISAB M=16, 84-feat, version=3) across 3 seeds on val_full
    best_m2, best_mean, best_std, best_m2_obj = None, None, None, -1.0
    for sd in SEEDS:
        net, mean, std, dt = _train_neural_variant(tr_full, va_pos, va_full, IDX_84, use_moe=False, fair_training=False, seed=sd)
        pv5 = _predict_net(net, v5_va, IDX_84, mean, std, device)
        ph = _predict_net(net, h_va, IDX_84, mean, std, device)
        pall = _predict_net(net, va_full, IDX_84, mean, std, device)
        nd_v5 = evaluate_scores(v5_va, pv5["scores"])["ndcg10"]
        nd_h = evaluate_scores(h_va, ph["scores"])["ndcg10"]
        auroc = roc_auc_score([h["answerable"] for h in va_full], pall["ans_probs"]) * 100.0
        obj = 0.40 * nd_v5 + 0.40 * nd_h + 0.20 * auroc
        print(f"  M2 seed={sd}: val V5 NDCG={nd_v5:.2f}% HTML NDCG={nd_h:.2f}% AnsAUC={auroc:.2f}% ({dt:.1f}s)", flush=True)
        if obj > best_m2_obj:
            best_m2, best_mean, best_std, best_m2_obj = net, mean, std, obj
    assert best_m2 is not None and best_mean is not None and best_std is not None

    # 3. Tune alpha_m1 and matched-recall Platt (a, b) strictly on `cal`
    m1_ca_v5 = _pred_m1(best_m1, best_m1_nt, v5_ca, IDX_84)
    m1_ca_h = _pred_m1(best_m1, best_m1_nt, h_ca, IDX_84)
    m2_ca_v5 = _predict_net(best_m2, v5_ca, IDX_84, best_mean, best_std, device)["scores"]
    m2_ca_h = _predict_net(best_m2, h_ca, IDX_84, best_mean, best_std, device)["scores"]

    best_alpha, best_cal_obj = 0.65, -1.0
    for a in np.linspace(0.55, 0.80, 6):
        nd_v = evaluate_scores(v5_ca, _calibrate_combine(m1_ca_v5, m2_ca_v5, float(a)))["ndcg10"]
        nd_h = evaluate_scores(h_ca, _calibrate_combine(m1_ca_h, m2_ca_h, float(a)))["ndcg10"]
        obj = 0.50 * nd_v + 0.50 * nd_h
        if obj > best_cal_obj:
            best_cal_obj, best_alpha = obj, float(a)

    z_ca_h = _calibrate_combine(m1_ca_h, m2_ca_h, best_alpha)
    platt_a, platt_b = _calibrate_for_target_recall(z_ca_h, [h["y"] for h in h_ca], target_recall_at_70=args.target_recall)
    meta_combiner = {
        "alpha_m1": round(best_alpha, 4),
        "platt_a": round(float(platt_a), 5),
        "platt_b": round(float(platt_b), 5),
    }
    print(f"  Calibrated meta_combiner (cal): {meta_combiner}", flush=True)

    # 4. Evaluate exported single-model pair on untouched frozen test splits
    m1_te_v5 = _pred_m1(best_m1, best_m1_nt, v5_te, IDX_84)
    m1_te_h = _pred_m1(best_m1, best_m1_nt, h_te, IDX_84)
    m1_te_ne = _pred_m1(best_m1, best_m1_nt, neg_te_empty, IDX_84)

    p_te_v5 = _predict_net(best_m2, v5_te, IDX_84, best_mean, best_std, device)
    p_te_h = _predict_net(best_m2, h_te, IDX_84, best_mean, best_std, device)
    p_te_ne = _predict_net(best_m2, neg_te_empty, IDX_84, best_mean, best_std, device)
    p_te_full = _predict_net(best_m2, te_full, IDX_84, best_mean, best_std, device)

    z_te_v5 = _calibrate_combine(m1_te_v5, p_te_v5["scores"], best_alpha)
    z_te_h = _calibrate_combine(m1_te_h, p_te_h["scores"], best_alpha)
    z_te_ne = _calibrate_combine(m1_te_ne, p_te_ne["scores"], best_alpha)

    # Apply exact Rust runtime self-loop penalty for evaluation parity
    z_te_v5_rt = [(z - np.where(h["X"][:, IDX_IS_SELF] > 0.5, 2.5, 0.0)).astype(np.float32) for h, z in zip(v5_te, z_te_v5)]
    z_te_h_rt = [(z - np.where(h["X"][:, IDX_IS_SELF] > 0.5, 2.5, 0.0)).astype(np.float32) for h, z in zip(h_te, z_te_h)]

    ev_v5 = evaluate_scores(v5_te, z_te_v5_rt)
    ev_h = evaluate_scores(h_te, z_te_h_rt)
    pr_h = _pr_at_matched_recall(h_te, z_te_h_rt)
    j_v5 = evaluate_journeys(v5_te, z_te_v5_rt)
    ans_auroc = round(float(roc_auc_score([h["answerable"] for h in te_full], p_te_full["ans_probs"])) * 100.0, 2)
    ps_acc = round(float(np.mean(np.argmax(p_te_full["ps_logits"], axis=1) == np.array([h["page_state_idx"] for h in te_full]))) * 100.0, 2)

    # Measure empty-page abstention & positive recall at score >= 70 with exact Rust formula
    ne_fpr70 = np.mean([
        float(_to_pct(z, h["X"][:, IDX_IS_SELF], platt_a=platt_a, platt_b=platt_b, page_ans=float(pa)).max() >= 70)
        for h, z, pa in zip(neg_te_empty, z_te_ne, p_te_ne["ans_probs"])
    ]) * 100.0
    ne_fpr90 = np.mean([
        float(_to_pct(z, h["X"][:, IDX_IS_SELF], platt_a=platt_a, platt_b=platt_b, page_ans=float(pa)).max() >= 90)
        for h, z, pa in zip(neg_te_empty, z_te_ne, p_te_ne["ans_probs"])
    ]) * 100.0
    h_rec70 = float(np.sum([
        ((_to_pct(z, h["X"][:, IDX_IS_SELF], platt_a=platt_a, platt_b=platt_b, page_ans=float(pa)) >= 70) & (h["y"] > 0.5)).sum()
        for h, z, pa in zip(h_te, z_te_h, p_te_h["ans_probs"])
    ])) / max(1.0, float(sum(h["y"].sum() for h in h_te))) * 100.0

    print(
        f"\n=== FINAL V7 84-FEAT SINGLE-MODEL EVALUATION ({time.perf_counter()-t0:.1f}s) ===\n"
        f"  V5 Unseen   : Top1={ev_v5['top1']:.2f}% NDCG={ev_v5['ndcg10']:.2f}% ColRec={ev_v5['collection_recall']:.2f}% | "
        f"RouteT1={j_v5['route_hop_top1']:.2f}% PayT1={j_v5['payload_hop_top1']:.2f}% JrnT1={j_v5['journey_success_top1']:.2f}% JrnT3={j_v5['journey_success_top3']:.2f}%\n"
        f"  HTML Unseen : Top1={ev_h['top1']:.2f}% NDCG={ev_h['ndcg10']:.2f}% ColRec={ev_h['collection_recall']:.2f}% "
        f"PR-AUC={pr_h['pr_auc']:.2f}% | Recall@70={h_rec70:.2f}%\n"
        f"  Abstention  : AnsAUC={ans_auroc:.2f}% PageStateAcc={ps_acc:.2f}% | Empty FPR@70={ne_fpr70:.2f}% FPR@90={ne_fpr90:.2f}%",
        flush=True,
    )

    report = {
        "manifest_fingerprint": manifest["fingerprint"],
        "feature_count": 84,
        "m1_trees": best_m1_nt,
        "meta_combiner": meta_combiner,
        "v5": ev_v5,
        "html": ev_h,
        "pr_html": pr_h,
        "journeys": j_v5,
        "answerable_auroc": ans_auroc,
        "page_state_acc": ps_acc,
        "html_recall_at_70": round(h_rec70, 2),
        "empty_page_fpr_70": round(ne_fpr70, 2),
        "empty_page_fpr_90": round(ne_fpr90, 2),
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }
    (V6_DIR / "v7_final_export_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    if args.export:
        backup_dir = V6_DIR / "backup_pre_v7"
        backup_dir.mkdir(parents=True, exist_ok=True)
        m1_dst = RUST_DIR / "explore_m1_v2_model.json"
        m2_dst = RUST_DIR / "explore_m2_set_model.json"
        if m1_dst.exists() and not (backup_dir / m1_dst.name).exists():
            shutil.copy2(m1_dst, backup_dir / m1_dst.name)
        if m2_dst.exists() and not (backup_dir / m2_dst.name).exists():
            shutil.copy2(m2_dst, backup_dir / m2_dst.name)

        # Export M1 (version=2, 84 features, exact best_m1_nt trees for 100% parity)
        export_xgb_to_mossdl_json(best_m1[:best_m1_nt], ALL_84_NAMES, m1_dst)
        m1_raw = json.loads(m1_dst.read_text(encoding="utf-8"))
        m1_dst.write_text(json.dumps(_round_obj(m1_raw, 5), separators=(",", ":")), encoding="utf-8")

        # Export M2 (version=3, ISAB M=16, 84 features + Page-Level Answerability & Page-State)
        m2_payload = export_v7_to_rust_json(
            best_m2,
            best_mean,
            best_std,
            ALL_84_NAMES,
            m2_dst,
            meta_combiner=meta_combiner,
        )
        m2_dst.write_text(json.dumps(_round_obj(m2_payload, 5), separators=(",", ":")), encoding="utf-8")

        print(
            f"\n[V7 Final Export] Exported pure-Rust production models:\n"
            f"  M1 -> {m1_dst} ({m1_dst.stat().st_size / 1024:.1f} KB, 84 feats, {best_m1_nt} trees)\n"
            f"  M2 -> {m2_dst} ({m2_dst.stat().st_size / 1024:.1f} KB, 84 feats, ISAB v3 M=16)",
            flush=True,
        )


if __name__ == "__main__":
    main()
