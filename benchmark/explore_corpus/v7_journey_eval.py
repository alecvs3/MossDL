"""Explore V7 Track #8 — Complete Multi-Hop Journey Evaluator.

Measures end-to-end journey outcomes on strictly unseen `test_v5` trajectories from the
frozen `v6_manifest.json` (zero domain or trajectory leakage), breaking out:
  - Journey Success Rate (Top-1 every hop; Top-3 with 1-retry budget)
  - Multi-Hop (`>= 2` hops) vs Single-Hop Journey Success Rate
  - Payload-Hop vs Intermediate-Route-Hop Top-1 & NDCG@10 (tracks the ~42% multi-hop gap directly!)
  - Unique Artifact Recall & Complete Collection Rate (every positive recovered in top-K)
  - Expected Excess Clicks (rank of first valid candidate minus 1, summed per journey)
  - Worst-Domain Performance
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Sequence

import numpy as np

from benchmark.explore_corpus.v6_train_eval import _ndcg_at_k


def evaluate_journeys(
    hops: Sequence[dict[str, Any]],
    scores: Sequence[np.ndarray],
) -> dict[str, Any]:
    """Evaluate complete end-to-end journeys grouped by `record_id`."""
    by_rec: dict[str, list[tuple[dict[str, Any], np.ndarray]]] = defaultdict(list)
    payload_t1, payload_nd = [], []
    route_t1, route_nd = [], []
    by_dom: dict[str, list[float]] = defaultdict(list)
    col_complete, col_recall = [], []

    for h, sc in zip(hops, scores):
        y = h["y"]
        if y.sum() <= 0:
            continue
        by_rec[str(h["record_id"])].append((h, sc))
        best = int(np.argmax(sc))
        t1 = float(y[best] > 0.5)
        nd = _ndcg_at_k(y, sc, k=10)
        if h.get("positive_role") == "route_control":
            route_t1.append(t1)
            route_nd.append(nd)
        else:
            payload_t1.append(t1)
            payload_nd.append(nd)
        by_dom[str(h.get("root_domain") or h.get("entity") or "unknown")].append(nd * 100.0)
        k_pos = int(y.sum())
        if k_pos >= 2:
            top_k = np.argsort(-sc, kind="mergesort")[:k_pos]
            hits = int(y[top_k].sum())
            col_recall.append(hits / k_pos)
            col_complete.append(1.0 if hits == k_pos else 0.0)

    j_all_t1, j_all_t3 = [], []
    j_multi_t1, j_multi_t3 = [], []
    excess_clicks = []

    for rec_id, items in by_rec.items():
        items.sort(key=lambda pair: int(pair[0].get("hop_index") or 0))
        all_t1_ok = True
        all_t3_ok = True
        rec_excess = 0
        for h, sc in items:
            y = h["y"]
            order = np.argsort(-sc, kind="mergesort")
            pos_ranks = np.where(y[order] > 0.5)[0]
            first_rank = int(pos_ranks[0]) if len(pos_ranks) > 0 else len(order)
            if first_rank > 0:
                all_t1_ok = False
            if first_rank >= 3:
                all_t3_ok = False
            rec_excess += min(first_rank, 10)
        j_all_t1.append(1.0 if all_t1_ok else 0.0)
        j_all_t3.append(1.0 if all_t3_ok else 0.0)
        excess_clicks.append(float(rec_excess))
        if len(items) >= 2:
            j_multi_t1.append(1.0 if all_t1_ok else 0.0)
            j_multi_t3.append(1.0 if all_t3_ok else 0.0)

    worst_doms = sorted([(round(float(np.mean(vs)), 1), len(vs), d) for d, vs in by_dom.items()])[:5]
    return {
        "n_journeys": len(by_rec),
        "n_multi_hop_journeys": len(j_multi_t1),
        "journey_success_top1": round(float(np.mean(j_all_t1)) * 100.0, 2) if j_all_t1 else 0.0,
        "journey_success_top3": round(float(np.mean(j_all_t3)) * 100.0, 2) if j_all_t3 else 0.0,
        "multi_hop_success_top1": round(float(np.mean(j_multi_t1)) * 100.0, 2) if j_multi_t1 else 0.0,
        "multi_hop_success_top3": round(float(np.mean(j_multi_t3)) * 100.0, 2) if j_multi_t3 else 0.0,
        "payload_hop_top1": round(float(np.mean(payload_t1)) * 100.0, 2) if payload_t1 else 0.0,
        "payload_hop_ndcg10": round(float(np.mean(payload_nd)) * 100.0, 2) if payload_nd else 0.0,
        "route_hop_top1": round(float(np.mean(route_t1)) * 100.0, 2) if route_t1 else 0.0,
        "route_hop_ndcg10": round(float(np.mean(route_nd)) * 100.0, 2) if route_nd else 0.0,
        "collection_recall": round(float(np.mean(col_recall)) * 100.0, 2) if col_recall else 0.0,
        "complete_collection_rate": round(float(np.mean(col_complete)) * 100.0, 2) if col_complete else 0.0,
        "mean_excess_clicks": round(float(np.mean(excess_clicks)), 2) if excess_clicks else 0.0,
        "worst_domains": [{"domain": d, "ndcg10": sc, "n_hops": n} for sc, n, d in worst_doms],
    }
