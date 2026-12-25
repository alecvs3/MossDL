"""Phase 5A: V6.3 Calibration, Empty-Page FPR, Risk-Coverage Audit & Model Export.

Trains the V6.3 pure-Rust candidate (`M1 64-feat rank:ndcg` + `M2 64-feat ISAB M=16` on
frozen `v6_manifest.json` with sibling-masked 3-state supervision), compares natural-prior
vs class-balanced Platt calibration on untouched `test_v5` and `test_html`, and audits:
  - Reliability bucket table (95-100%, 90-95%, 80-90%, 70-80%, 50-70%, <50%)
  - Precision@70, Precision@90, Recall@70, FP/page@70
  - Empty-Page FPR (pages with all positive candidates removed)
  - Risk-Coverage curve (Top-1 accuracy when abstaining on low-confidence pages)
  - Worst-domain performance

Usage:
    python -u -m benchmark.explore_corpus.v6_calibration_audit
    python -u -m benchmark.explore_corpus.v6_calibration_audit --export-rust
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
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
from scipy.optimize import minimize

from benchmark.explore_corpus.v63_ablation import (
    ALL_64_NAMES,
    IDX_ALL_64,
    _load_or_build_v63_cache,
    _pred_m1,
    _pred_m2,
    _train_m1,
    _train_m2_variant,
)
from benchmark.explore_corpus.v6_isab import export_isab_to_rust_json
from benchmark.explore_corpus.v6_manifest import V6_DIR
from benchmark.explore_corpus.v6_train_eval import evaluate_scores, export_xgb_to_mossdl_json

RUST_DIR = ROOT / "src-tauri" / "crates" / "transfer-core" / "src" / "transfer_core"

BUCKETS = [
    ("95-100%", 0.95, 1.01),
    ("90-95%", 0.90, 0.95),
    ("80-90%", 0.80, 0.90),
    ("70-80%", 0.70, 0.80),
    ("50-70%", 0.50, 0.70),
    ("<50%", 0.00, 0.50),
]


def _round_obj(x: Any, nd: int = 5) -> Any:
    if isinstance(x, float):
        return round(x, nd)
    if isinstance(x, list):
        return [_round_obj(v, nd) for v in x]
    if isinstance(x, dict):
        return {k: _round_obj(v, nd) for k, v in x.items()}
    return x


def _fit_platt(z_list: list[np.ndarray], y_list: list[np.ndarray], *, balanced: bool) -> tuple[float, float]:
    zs, ys, ws = [], [], []
    for z, y in zip(z_list, y_list):
        yf = y.astype(np.float64)
        if balanced:
            n_pos = max(1.0, float((yf > 0.5).sum()))
            n_neg = max(1.0, float((yf <= 0.5).sum()))
            w = np.where(yf > 0.5, 0.5 / n_pos, 0.5 / n_neg)
        else:
            w = np.ones_like(yf)
        zs.append(z.astype(np.float64))
        ys.append(yf)
        ws.append(w)
    zc, yc, wc = np.concatenate(zs), np.concatenate(ys), np.concatenate(ws)
    w_tot = float(np.sum(wc))

    def nll(p: np.ndarray) -> float:
        logits = np.clip(p[0] * zc + p[1], -30.0, 30.0)
        return float(np.sum(wc * (np.logaddexp(0.0, logits) - yc * logits)) / w_tot) + 1e-4 * float(p[0] ** 2 + p[1] ** 2)

    res = minimize(nll, x0=np.array([1.0, 0.0 if balanced else -2.0]), method="BFGS")
    return round(float(res.x[0]), 5), round(float(res.x[1]), 5)


def _apply_platt(scores: list[np.ndarray], a: float, b: float) -> list[np.ndarray]:
    return [1.0 / (1.0 + np.exp(-np.clip(a * s.astype(np.float64) + b, -30.0, 30.0))) for s in scores]


def _audit_suite(hops: list[dict[str, Any]], scores: list[np.ndarray], probs: list[np.ndarray]) -> dict[str, Any]:
    p_all = np.concatenate(probs)
    y_all = np.concatenate([h["y"] for h in hops]).astype(np.float64)

    bucket_rows = []
    for name, lo, hi in BUCKETS:
        m = (p_all >= lo) & (p_all < hi)
        cnt = int(m.sum())
        if cnt == 0:
            bucket_rows.append({"bucket": name, "count": 0, "mean_pred_pct": None, "actual_prec_pct": None})
        else:
            bucket_rows.append({
                "bucket": name,
                "count": cnt,
                "mean_pred_pct": round(float(p_all[m].mean()) * 100.0, 1),
                "actual_prec_pct": round(float(y_all[m].mean()) * 100.0, 1),
            })

    def _at_thr(thr: float) -> dict[str, float]:
        m = p_all >= thr
        tp = float((y_all[m] > 0.5).sum())
        fp = float((y_all[m] <= 0.5).sum())
        tot_pos = max(1.0, float((y_all > 0.5).sum()))
        return {
            "precision": round(tp / max(1.0, tp + fp) * 100.0, 2),
            "recall": round(tp / tot_pos * 100.0, 2),
            "fp_per_page": round(fp / max(1, len(hops)), 2),
            "flagged_count": int(m.sum()),
        }

    # Risk-coverage curve (sort pages by max candidate probability descending)
    page_conf_t1 = []
    by_dom: dict[str, list[float]] = defaultdict(list)
    from benchmark.explore_corpus.v6_train_eval import _ndcg_at_k

    for h, sc, pr in zip(hops, scores, probs):
        y = h["y"]
        if y.sum() <= 0:
            continue
        best = int(np.argmax(sc))
        t1 = float(y[best] > 0.5)
        page_conf_t1.append((float(pr[best]), t1))
        by_dom[h["root_domain"]].append(_ndcg_at_k(y, sc, k=10) * 100.0)

    page_conf_t1.sort(key=lambda x: -x[0])
    risk_cov = {}
    for cov in (0.25, 0.50, 0.75, 0.90, 1.00):
        k = max(1, int(round(len(page_conf_t1) * cov)))
        acc = float(np.mean([x[1] for x in page_conf_t1[:k]])) * 100.0
        thr_p = page_conf_t1[k - 1][0] * 100.0
        risk_cov[f"{int(cov*100)}%"] = {"top1_pct": round(acc, 2), "min_conf_pct": round(thr_p, 1)}

    worst_doms = sorted([(round(float(np.mean(vs)), 1), len(vs), d) for d, vs in by_dom.items()])[:8]

    return {
        "buckets": bucket_rows,
        "at_70": _at_thr(0.70),
        "at_90": _at_thr(0.90),
        "risk_coverage": risk_cov,
        "worst_domains": [{"domain": d, "ndcg10": sc, "n_pages": n} for sc, n, d in worst_doms],
    }


def _empty_page_fpr(
    m1: Any,
    best_nt: int,
    m2: torch.nn.Module,
    mean: np.ndarray,
    std: np.ndarray,
    alpha: float,
    pa: float,
    pb: float,
    hops: list[dict[str, Any]],
) -> dict[str, float]:
    """Remove all positive candidates from real pages and measure false-positive confidence rate."""
    empty_hops = []
    for h in hops:
        neg_mask = h["y"] <= 0.5
        if int(neg_mask.sum()) >= 3:
            empty_hops.append({**h, "X": h["X"][neg_mask], "y": np.zeros(int(neg_mask.sum()), dtype=np.float32)})
    if not empty_hops:
        return {}
    p1 = _pred_m1(m1, best_nt, empty_hops, IDX_ALL_64)
    p2 = _pred_m2(m2, empty_hops, IDX_ALL_64, mean, std, arch="isab")
    comb = [alpha * a + (1.0 - alpha) * b for a, b in zip(p1, p2)]
    probs = _apply_platt(comb, pa, pb)
    max_ps = [float(pr.max()) for pr in probs]
    return {
        "n_empty_pages": len(empty_hops),
        "fpr_at_70_pct": round(float(np.mean([p >= 0.70 for p in max_ps])) * 100.0, 2),
        "fpr_at_90_pct": round(float(np.mean([p >= 0.90 for p in max_ps])) * 100.0, 2),
        "median_max_conf_pct": round(float(np.median(max_ps)) * 100.0, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--export-rust", action="store_true", help="Export trained V6.3 M1+ISAB models to transfer-core")
    args = parser.parse_args()

    t0 = time.perf_counter()
    manifest, v5_hops, html_hops = _load_or_build_v63_cache()
    tr_all = [h for h in v5_hops + html_hops if h["split"] == "train"]
    va_all = [h for h in v5_hops + html_hops if h["split"] == "val"]
    ca_all = [h for h in v5_hops + html_hops if h["split"] == "cal"]
    v5_te = [h for h in v5_hops if h["split"] == "test_v5"]
    h_te = [h for h in html_hops if h["split"] == "test_html"]

    print(f"[Phase5] Training V6.3 M1 (64-feat rank:ndcg) + M2 (ISAB_M16 All) on frozen manifest {manifest['fingerprint'][:12]}...", flush=True)
    m1, best_nt = _train_m1(tr_all, va_all, IDX_ALL_64, objective="rank:ndcg", w_pu=1.0, mask_siblings=True, seed=42)
    m2, mean, std, dt_m2 = _train_m2_variant(
        tr_all, va_all, IDX_ALL_64, arch="isab", m_inducing=16, max_train_n=None, w_pu=1.0, seed=42, epochs=20
    )
    print(f"[Phase5] Trained M1 ({best_nt} trees) + ISAB_M16 ({dt_m2:.1f}s) in {time.perf_counter()-t0:.1f}s", flush=True)

    # Fit alpha on cal_all
    m1_ca = _pred_m1(m1, best_nt, ca_all, IDX_ALL_64)
    m2_ca = _pred_m2(m2, ca_all, IDX_ALL_64, mean, std, arch="isab")
    best_a, best_cn = 0.70, -1.0
    # Anchor M1 tree weight in [0.65, 0.85] so calibrated ensemble preserves F6 tree splits
    for a in np.linspace(0.65, 0.85, 5):
        nd = evaluate_scores(ca_all, [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_ca, m2_ca)])["ndcg10"]
        if nd > best_cn:
            best_cn, best_a = nd, float(a)
    comb_ca = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_ca, m2_ca)]
    y_ca = [h["y"] for h in ca_all]

    nat_a, nat_b = _fit_platt(comb_ca, y_ca, balanced=False)
    bal_a, bal_b = _fit_platt(comb_ca, y_ca, balanced=True)
    print(f"[Phase5] Calibrated on cal_all ({len(ca_all)} pages): alpha_m1={best_a:.2f} | natural=({nat_a}, {nat_b}) | balanced=({bal_a}, {bal_b})", flush=True)

    # Evaluate on test_v5 and test_html
    report: dict[str, Any] = {
        "manifest_fingerprint": manifest["fingerprint"],
        "m1_trees": int(best_nt),
        "alpha_m1": round(best_a, 3),
        "platt_natural": {"platt_a": nat_a, "platt_b": nat_b},
        "platt_balanced": {"platt_a": bal_a, "platt_b": bal_b},
    }

    for suite_name, suite_hops in [("test_v5", v5_te), ("test_html", h_te)]:
        s1 = _pred_m1(m1, best_nt, suite_hops, IDX_ALL_64)
        s2 = _pred_m2(m2, suite_hops, IDX_ALL_64, mean, std, arch="isab")
        comb = [best_a * a + (1.0 - best_a) * b for a, b in zip(s1, s2)]
        ev = evaluate_scores(suite_hops, comb)
        print(f"\n=== {suite_name.upper()} ({len(suite_hops)} pages) | Top1={ev['top1']:.2f}% NDCG@10={ev['ndcg10']:.2f}% ColRec={ev['collection_recall']:.2f}% ===", flush=True)
        suite_rep: dict[str, Any] = {"ranking": ev}
        for cal_name, pa, pb in [("balanced", bal_a, bal_b), ("natural", nat_a, nat_b)]:
            probs = _apply_platt(comb, pa, pb)
            aud = _audit_suite(suite_hops, comb, probs)
            efpr = _empty_page_fpr(m1, best_nt, m2, mean, std, best_a, pa, pb, suite_hops)
            suite_rep[cal_name] = {**aud, "empty_page": efpr}
            print(f"\n  [{cal_name.upper()} Platt] Prec@70={aud['at_70']['precision']:.1f}% (Rec={aud['at_70']['recall']:.1f}%, FP/pg={aud['at_70']['fp_per_page']:.2f}) | Prec@90={aud['at_90']['precision']:.1f}% | Empty-Page FPR@70={efpr.get('fpr_at_70_pct', 0):.1f}% (med max={efpr.get('median_max_conf_pct', 0):.1f}%)", flush=True)
            print("    Bucket     | Count | Mean Pred | Actual Prec", flush=True)
            for b in aud["buckets"]:
                mp = f"{b['mean_pred_pct']:5.1f}%" if b["mean_pred_pct"] is not None else "    - "
                ap = f"{b['actual_prec_pct']:5.1f}%" if b["actual_prec_pct"] is not None else "    - "
                print(f"    {b['bucket']:10s} | {b['count']:5d} | {mp:9s} | {ap}", flush=True)
            rc_str = "  ".join(f"{k}:{v['top1_pct']:.1f}%" for k, v in aud["risk_coverage"].items())
            print(f"    Risk-Coverage Top-1: {rc_str}", flush=True)
        report[suite_name] = suite_rep

    # Save checkpoints for counterfactuals & optional Rust export
    cal_cfg = {"alpha_m1": round(best_a, 3), "platt_a": bal_a, "platt_b": bal_b}
    m1_tmp = V6_DIR / "m1_v63_candidate.json"
    export_xgb_to_mossdl_json(m1[:best_nt], ALL_64_NAMES, m1_tmp)
    m2_tmp = V6_DIR / "m2_v63_isab16_candidate.json"
    export_isab_to_rust_json(m2, mean, std, ALL_64_NAMES, m2_tmp, meta_combiner=cal_cfg)
    torch.save({"state_dict": m2.state_dict(), "mean": mean, "std": std, "meta": cal_cfg}, V6_DIR / "m2_v63_isab16.pt")

    out_p = V6_DIR / "v63_calibration_audit.json"
    out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n[Phase5] Saved calibration audit -> {out_p}", flush=True)

    if args.export_rust:
        m1_art = json.loads(m1_tmp.read_text(encoding="utf-8"))
        m1_art["version"] = 2
        p1 = RUST_DIR / "explore_m1_v2_model.json"
        p1.write_text(json.dumps(_round_obj(m1_art, 5), separators=(",", ":")), encoding="utf-8")
        m2_art = json.loads(m2_tmp.read_text(encoding="utf-8"))
        p2 = RUST_DIR / "explore_m2_set_model.json"
        p2.write_text(json.dumps(_round_obj(m2_art, 5), separators=(",", ":")), encoding="utf-8")
        print(f"[Phase5] Exported V6.3 Rust weights: {p1.name} ({p1.stat().st_size:,} B), {p2.name} ({p2.stat().st_size:,} B)", flush=True)


if __name__ == "__main__":
    main()
