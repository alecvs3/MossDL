"""Matched-Recall V6.2 vs V6.3 Stabilization Benchmark & Recall-Matched Exporter.

Compares current production V6.2 (54-feat, Full Attention) against arch-aware V6.3
candidates (60-feat F6 pairwise, 64-feat F6+S1/S2 pairwise, 64-feat rank:ndcg + ISAB_M16)
on the frozen `v6_manifest.json` test suites (`test_html` and `test_v5`) at **EQUAL RECALL**
(70%, 80%, 85%, 90%) plus PR-AUC, Top-1, NDCG@10, and Collection Recall.

Usage:
    python -u -m benchmark.explore_corpus.v63_matched_recall
    python -u -m benchmark.explore_corpus.v63_matched_recall --export-winner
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

from benchmark.explore_corpus.v63_ablation import (
    ALL_64_NAMES,
    IDX_ALL_64,
    IDX_F6_60,
    IDX_S0_54,
    _load_or_build_v63_cache,
    _pred_m1,
    _pred_m2,
    _train_m1,
    _train_m2_variant,
)
from benchmark.explore_corpus.v6_calibration_audit import _fit_platt, _round_obj
from benchmark.explore_corpus.v6_isab import export_isab_to_rust_json
from benchmark.explore_corpus.v6_manifest import V6_DIR, paired_domain_bootstrap
from benchmark.explore_corpus.v6_train_eval import evaluate_scores, export_xgb_to_mossdl_json

RUST_DIR = ROOT / "src-tauri" / "crates" / "transfer-core" / "src" / "transfer_core"


def _pr_at_matched_recall(
    hops: list[dict[str, Any]],
    scores: list[np.ndarray],
    recalls: tuple[float, ...] = (0.70, 0.80, 0.85, 0.90),
) -> dict[str, Any]:
    s_all = np.concatenate(scores).astype(np.float64)
    y_all = np.concatenate([h["y"] for h in hops]).astype(np.float64)
    order = np.argsort(-s_all, kind="mergesort")
    y_ord = y_all[order]
    s_ord = s_all[order]

    tp_cum = np.cumsum(y_ord > 0.5)
    fp_cum = np.cumsum(y_ord <= 0.5)
    tot_pos = max(1.0, float(tp_cum[-1]))
    rec_arr = tp_cum / tot_pos
    prec_arr = tp_cum / np.maximum(1.0, tp_cum + fp_cum)

    # Exact step Average Precision (PR-AUC)
    ap = float(np.sum(prec_arr[y_ord > 0.5]) / tot_pos) * 100.0

    at_rec: dict[str, dict[str, float]] = {}
    n_pages = max(1, len(hops))
    for target_r in recalls:
        idx = int(np.searchsorted(rec_arr, target_r, side="left"))
        idx = min(idx, len(s_ord) - 1)
        at_rec[f"R{int(target_r*100)}"] = {
            "prec": round(float(prec_arr[idx]) * 100.0, 2),
            "fp_per_page": round(float(fp_cum[idx]) / n_pages, 2),
            "threshold_z": round(float(s_ord[idx]), 4),
        }
    return {"pr_auc": round(ap, 2), "matched_recall": at_rec}


def _calibrate_for_target_recall(
    z_cal: list[np.ndarray],
    y_cal: list[np.ndarray],
    *,
    target_recall_at_70: float = 0.88,
) -> tuple[float, float]:
    """Fit slope `a` via balanced Platt, then calibrate `b` on `cal_all` so score>=70 hits target recall."""
    pa, pb_bal = _fit_platt(z_cal, y_cal, balanced=True)
    # Find score threshold on cal_all that achieves target_recall_at_70 on HTML+V5 positives
    z_all = np.concatenate(z_cal).astype(np.float64)
    y_all = np.concatenate(y_cal).astype(np.float64)
    pos_z = np.sort(z_all[y_all > 0.5])
    if len(pos_z) == 0:
        return pa, pb_bal
    # Quantile (1 - target_recall) of positive scores should map to sigmoid(a * z_thr + b) = 0.70 -> logit = ln(0.7/0.3) = 0.8473
    z_thr = float(np.quantile(pos_z, max(0.01, min(0.50, 1.0 - target_recall_at_70))))
    pb_rec = round(0.847298 - pa * z_thr, 5)
    # Keep slope from balanced Platt, choose the slightly higher intercept if balanced Platt was too conservative
    return pa, max(pb_bal, pb_rec)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--export-winner", action="store_true", help="Export best recall-matched 64-feat V6.3 model to transfer-core")
    parser.add_argument("--target-recall", type=float, default=0.88, help="Target cal positive recall at score>=70")
    args = parser.parse_args()

    t0 = time.perf_counter()
    manifest, v5_hops, html_hops = _load_or_build_v63_cache()
    tr_all = [h for h in v5_hops + html_hops if h["split"] == "train"]
    va_all = [h for h in v5_hops + html_hops if h["split"] == "val"]
    ca_all = [h for h in v5_hops + html_hops if h["split"] == "cal"]
    h_ca = [h for h in html_hops if h["split"] == "cal"]
    v5_te = [h for h in v5_hops if h["split"] == "test_v5"]
    h_te = [h for h in html_hops if h["split"] == "test_html"]

    print(f"[MatchedRecall] Frozen manifest {manifest['fingerprint'][:12]} | test_v5={len(v5_te)} | test_html={len(h_te)}", flush=True)

    specs = [
        ("V6.2_base (54 pairwise + Full256)", IDX_S0_54, "rank:pairwise", "full", 256),
        ("V6.3_A (60 F6 pairwise + ISAB16)", IDX_F6_60, "rank:pairwise", "isab", None),
        ("V6.3_B (64 F6+S12 pairwise + ISAB16)", IDX_ALL_64, "rank:pairwise", "isab", None),
        ("V6.3_C (64 F6+S12 ndcg + ISAB16)", IDX_ALL_64, "rank:ndcg", "isab", None),
    ]

    results: dict[str, Any] = {"manifest_fingerprint": manifest["fingerprint"], "models": {}}
    base_h_sc = base_v5_sc = None
    artifacts: dict[str, Any] = {}

    for label, f_idxs, obj, arch, max_n in specs:
        m1, nt = _train_m1(tr_all, va_all, f_idxs, objective=obj, w_pu=1.0, mask_siblings=True, seed=42)
        m2, mean, std, dt = _train_m2_variant(
            tr_all, va_all, f_idxs, arch=arch, m_inducing=16, max_train_n=max_n, w_pu=1.0, seed=42, epochs=18
        )
        m1_ca = _pred_m1(m1, nt, ca_all, f_idxs)
        m2_ca = _pred_m2(m2, ca_all, f_idxs, mean, std, arch=arch)
        best_a, best_cn = 0.70, -1.0
        for a in np.linspace(0.65, 0.85, 5):
            nd = evaluate_scores(ca_all, [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_ca, m2_ca)])["ndcg10"]
            if nd > best_cn:
                best_cn, best_a = nd, float(a)

        s_v5 = [best_a * a + (1.0 - best_a) * b for a, b in zip(_pred_m1(m1, nt, v5_te, f_idxs), _pred_m2(m2, v5_te, f_idxs, mean, std, arch=arch))]
        s_h = [best_a * a + (1.0 - best_a) * b for a, b in zip(_pred_m1(m1, nt, h_te, f_idxs), _pred_m2(m2, h_te, f_idxs, mean, std, arch=arch))]

        ev_v5 = evaluate_scores(v5_te, s_v5)
        ev_h = evaluate_scores(h_te, s_h)
        pr_v5 = _pr_at_matched_recall(v5_te, s_v5)
        pr_h = _pr_at_matched_recall(h_te, s_h)
        ci_v5 = paired_domain_bootstrap(v5_te, base_v5_sc, s_v5) if base_v5_sc is not None else {}
        ci_h = paired_domain_bootstrap(h_te, base_h_sc, s_h) if base_h_sc is not None else {}
        if base_h_sc is None:
            base_v5_sc, base_h_sc = s_v5, s_h

        results["models"][label] = {
            "alpha_m1": round(best_a, 2),
            "m1_trees": int(nt),
            "train_m2_s": round(dt, 1),
            "v5": ev_v5,
            "html": ev_h,
            "pr_v5": pr_v5,
            "pr_html": pr_h,
            "ci_v5": ci_v5,
            "ci_html": ci_h,
        }
        artifacts[label] = (m1, nt, m2, mean, std, best_a, f_idxs, arch)

        mr_h = pr_h["matched_recall"]
        print(
            f"\n  {label} (a={best_a:.2f}, m2={dt:.1f}s)\n"
            f"    HTML: Top1={ev_h['top1']:5.2f}% NDCG={ev_h['ndcg10']:5.2f}% Col={ev_h['collection_recall']:5.2f}% PR-AUC={pr_h['pr_auc']:5.2f}%"
            f" | @R70: Prec={mr_h['R70']['prec']:5.1f}% FP/pg={mr_h['R70']['fp_per_page']:4.2f}"
            f" | @R85: Prec={mr_h['R85']['prec']:5.1f}% FP/pg={mr_h['R85']['fp_per_page']:4.2f}"
            f" | @R90: Prec={mr_h['R90']['prec']:5.1f}% FP/pg={mr_h['R90']['fp_per_page']:4.2f}\n"
            f"    V5  : Top1={ev_v5['top1']:5.2f}% NDCG={ev_v5['ndcg10']:5.2f}% Col={ev_v5['collection_recall']:5.2f}% PR-AUC={pr_v5['pr_auc']:5.2f}%",
            flush=True,
        )

    out_p = V6_DIR / "v63_matched_recall_report.json"
    out_p.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\n[MatchedRecall] Done in {time.perf_counter()-t0:.1f}s -> {out_p}", flush=True)

    if args.export_winner:
        # Pick highest HTML PR-AUC among 64-feat ISAB candidates (B vs C)
        cand_b = "V6.3_B (64 F6+S12 pairwise + ISAB16)"
        cand_c = "V6.3_C (64 F6+S12 ndcg + ISAB16)"
        win_key = cand_b if results["models"][cand_b]["pr_html"]["pr_auc"] >= results["models"][cand_c]["pr_html"]["pr_auc"] else cand_c
        m1, nt, m2, mean, std, best_a, f_idxs, arch = artifacts[win_key]
        # Calibrate Platt slope on cal_all, intercept on HTML cal to guarantee >= target_recall at score>=70
        m1_hca = _pred_m1(m1, nt, h_ca, f_idxs)
        m2_hca = _pred_m2(m2, h_ca, f_idxs, mean, std, arch=arch)
        z_hca = [best_a * a + (1.0 - best_a) * b for a, b in zip(m1_hca, m2_hca)]
        pa, pb = _calibrate_for_target_recall(z_hca, [h["y"] for h in h_ca], target_recall_at_70=args.target_recall)
        cal_cfg = {"alpha_m1": round(best_a, 3), "platt_a": pa, "platt_b": pb}
        print(f"[MatchedRecall] Exporting winner '{win_key}' with recall-matched cal_cfg={cal_cfg}", flush=True)

        m1_tmp = V6_DIR / "m1_v63_winner.json"
        export_xgb_to_mossdl_json(m1[:nt], ALL_64_NAMES, m1_tmp)
        m1_art = json.loads(m1_tmp.read_text(encoding="utf-8"))
        m1_art["version"] = 2
        p1 = RUST_DIR / "explore_m1_v2_model.json"
        p1.write_text(json.dumps(_round_obj(m1_art, 5), separators=(",", ":")), encoding="utf-8")

        m2_tmp = V6_DIR / "m2_v63_winner.json"
        export_isab_to_rust_json(m2, mean, std, ALL_64_NAMES, m2_tmp, meta_combiner=cal_cfg)
        m2_art = json.loads(m2_tmp.read_text(encoding="utf-8"))
        p2 = RUST_DIR / "explore_m2_set_model.json"
        p2.write_text(json.dumps(_round_obj(m2_art, 5), separators=(",", ":")), encoding="utf-8")
        print(f"[MatchedRecall] Exported {p1.name} ({p1.stat().st_size:,} B) + {p2.name} ({p2.stat().st_size:,} B)", flush=True)


if __name__ == "__main__":
    main()
