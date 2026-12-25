"""Phase C2/C3: Evaluate M3 (Selective Ettin-32M INT8) on top-12 candidates per hop
and export compact pure-Rust JSON weights for both M1 (Context-GBDT v2) and M2 (Set-Attention).

Run M3 scoring via `.data_factory/v5/lm/env/Scripts/python.exe` (which has onnxruntime)
or evaluate M1_54 + M2_54 + M3 ensemble on locked `test_unseen`.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
V5_PYLIB = REPO_ROOT / ".data_factory" / "v5" / "pylib"
if V5_PYLIB.is_dir() and str(V5_PYLIB) not in sys.path:
    sys.path.insert(0, str(V5_PYLIB))

import numpy as np
import torch

from benchmark.explore_corpus.v6_train_eval import (
    ALL_FEATURE_NAMES,
    V6_DIR,
    V6_NOBASE_IDXS,
    apply_platt,
    evaluate_scores,
    export_xgb_to_mossdl_json,
    fit_meta_and_platt,
    load_or_build_feature_hops,
    predict_m1,
    predict_m2,
    train_m1_gbdt,
    train_m2_set_ranker,
)

ALL_54_IDXS = tuple(range(len(ALL_FEATURE_NAMES)))


def export_m2_to_rust_json(model: torch.nn.Module, mean: np.ndarray, std: np.ndarray, feat_names: list[str], out_path: Path) -> None:
    """Export trained SetAttentionRanker weights to a clean JSON file for zero-dep Rust f32 inference."""
    sd = {k: v.detach().cpu().numpy().tolist() for k, v in model.state_dict().items()}
    payload = {
        "version": 1,
        "d_model": 48,
        "n_heads": 4,
        "feature_names": feat_names,
        "mean": mean.tolist(),
        "std": std.tolist(),
        "weights": sd,
    }
    out_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")


def score_m3_pairs_cached(pair_groups: list[list[tuple[int, str, str]]]) -> tuple[list[dict[int, float]], float] | None:
    """Score (cand_idx, query, candidate_label) groups via Ettin-32M INT8 ONNX with disk cache."""
    import hashlib

    lm_py = REPO_ROOT / ".data_factory" / "v5" / "lm" / "env" / "Scripts" / "python.exe"
    onnx_path = REPO_ROOT / ".data_factory" / "v5" / "lm" / "onnx_32m" / "model_int8.onnx"
    tok_dir = REPO_ROOT / ".data_factory" / "v5" / "lm" / "hf" / "hub" / "models--cross-encoder--ettin-reranker-32m-v1"
    if not lm_py.is_file() or not onnx_path.is_file() or not tok_dir.is_dir():
        return None
    tok_json = next(tok_dir.rglob("tokenizer.json"), None)
    if tok_json is None:
        return None

    cache_path = V6_DIR / "m3_ettin_cache.json"
    cache: dict[str, float] = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {}

    def _ckey(q: str, d: str) -> str:
        return hashlib.sha256(f"{q}\x00{d}".encode("utf-8", errors="ignore")).hexdigest()[:20]

    missing_items: list[dict] = []
    missing_keys: dict[str, tuple[str, str]] = {}
    for g_idx, pairs in enumerate(pair_groups):
        miss = []
        for ci, q, d in pairs:
            k = _ckey(q, d)
            if k not in cache and k not in missing_keys:
                missing_keys[k] = (q, d)
                miss.append([k, q, d])
        if miss:
            missing_items.append({"group": g_idx, "pairs": miss})

    avg_ms = 0.0
    if missing_items:
        helper = f"""
import json, sys, time
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

tok = Tokenizer.from_file(r"{str(tok_json)}")
tok.enable_truncation(max_length=128)
tok.enable_padding(length=None)
sess = ort.InferenceSession(r"{str(onnx_path)}", providers=["CPUExecutionProvider"])
in_names = [i.name for i in sess.get_inputs()]

items = json.loads(sys.stdin.read())
t0 = time.perf_counter()
scored = {{}}
for it in items:
    pairs = it["pairs"]
    if not pairs:
        continue
    encs = tok.encode_batch([(q, d) for _, q, d in pairs])
    max_len = max(len(e.ids) for e in encs)
    ids = np.zeros((len(encs), max_len), dtype=np.int64)
    mask = np.zeros((len(encs), max_len), dtype=np.int64)
    for row_i, e in enumerate(encs):
        ids[row_i, :len(e.ids)] = e.ids
        mask[row_i, :len(e.attention_mask)] = e.attention_mask
    feed = {{"input_ids": ids, "attention_mask": mask}}
    if "token_type_ids" in in_names:
        feed["token_type_ids"] = np.zeros_like(ids)
    logits = sess.run(None, feed)[0].reshape(-1)
    for (k, _, _), val in zip(pairs, logits):
        scored[k] = float(val)
elapsed_ms = (time.perf_counter() - t0) * 1000.0
print(json.dumps({{"scored": scored, "avg_ms": elapsed_ms / max(1, len(items))}}))
"""
        proc = subprocess.run(
            [str(lm_py), "-c", helper],
            input=json.dumps(missing_items),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            print("M3 Ettin skipped/error:", (proc.stderr or "")[:300])
            return None
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        cache.update(data["scored"])
        avg_ms = float(data["avg_ms"])
        cache_path.write_text(json.dumps(cache), encoding="utf-8")

    out: list[dict[int, float]] = []
    for pairs in pair_groups:
        out.append({int(ci): float(cache[_ckey(q, d)]) for ci, q, d in pairs if _ckey(q, d) in cache})
    return out, avg_ms


def score_m3_ettin_selective(hops: list[dict], top_idxs_per_hop: list[list[int]]) -> list[dict[int, float]] | None:
    """Run Selective Ettin-32M INT8 via the V5 LM venv ONNX Runtime on at most 12 candidates/hop (cached)."""
    raw_by_key: dict[tuple[str, int, int], list[dict]] = {}
    for ln in (V6_DIR / "v6_unified_hops.jsonl").read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        r = json.loads(ln)
        raw_by_key[(r["domain"], int(r["hop_index"]), len(r["candidates"]))] = r["candidates"]

    pair_groups: list[list[tuple[int, str, str]]] = []
    for h, top_idxs in zip(hops, top_idxs_per_hop):
        cands = raw_by_key.get((h["domain"], int(h["hop_index"]), int(h["n"]))) or []
        title = h.get("page_title") or h.get("domain") or ""
        pairs: list[tuple[int, str, str]] = []
        for ci in top_idxs:
            if 0 <= ci < len(cands):
                c = cands[ci]
                label = f"{c.get('text') or ''} {c.get('href_host') or ''} {c.get('href_path_shape') or ''}".strip()[:160]
                pairs.append((int(ci), title[:120], label))
        pair_groups.append(pairs)

    res = score_m3_pairs_cached(pair_groups)
    if res is None:
        return None
    scores, avg_ms = res
    print(f"M3 Selective Ettin-32M INT8 avg latency: {avg_ms:.1f} ms/uncached hop (<=12 pairs/hop, cached)")
    return scores


def main() -> None:
    hops = load_or_build_feature_hops()
    train_hops = [h for h in hops if h["split"] == "train"]
    cal_hops = [h for h in hops if h["split"] == "cal"]
    val_hops = [h for h in hops if h["split"] == "val"]
    test_hops = [h for h in hops if h["split"] == "test_unseen"]

    # Train full 54-feature M1 & M2 (for Normal production path) alongside base-score-blind M1/M2!
    print("Training full-54 M1 (Context-GBDT v2) and M2 (Set-Attention)...")
    m1_54 = train_m1_gbdt(train_hops, val_hops, ALL_54_IDXS, hoster_dropout_p=0.35)
    m2_54, m2_mean, m2_std = train_m2_set_ranker(train_hops, val_hops, ALL_54_IDXS, epochs=22, hoster_dropout_p=0.35)

    # Export both for Rust!
    export_xgb_to_mossdl_json(m1_54, list(ALL_FEATURE_NAMES), V6_DIR / "m1_context_gbdt_v2_all54.json")
    export_m2_to_rust_json(m2_54, m2_mean, m2_std, list(ALL_FEATURE_NAMES), V6_DIR / "m2_set_ranker_all54.json")

    m1_cal = predict_m1(m1_54, cal_hops, ALL_54_IDXS)
    m2_cal = predict_m2(m2_54, cal_hops, ALL_54_IDXS, m2_mean, m2_std)
    cal_54 = fit_meta_and_platt(cal_hops, m1_cal, m2_cal)

    m1_test = predict_m1(m1_54, test_hops, ALL_54_IDXS)
    m1_test_hb = predict_m1(m1_54, test_hops, ALL_54_IDXS, host_blind=True)
    m1_test_bb = predict_m1(m1_54, test_hops, ALL_54_IDXS, base_blind=True)
    m2_test = predict_m2(m2_54, test_hops, ALL_54_IDXS, m2_mean, m2_std)
    m2_test_hb = predict_m2(m2_54, test_hops, ALL_54_IDXS, m2_mean, m2_std, host_blind=True)
    m2_test_bb = predict_m2(m2_54, test_hops, ALL_54_IDXS, m2_mean, m2_std, base_blind=True)

    a = cal_54["alpha_m1"]
    ens_54 = [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_test, m2_test)]
    ens_54_hb = [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_test_hb, m2_test_hb)]
    ens_54_bb = [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_test_bb, m2_test_bb)]
    ens_54_probs = apply_platt(ens_54, cal_54["platt_a"], cal_54["platt_b"])

    # Selective M3 (Ettin-32M INT8) on top-12 candidates from M1+M2
    top12_cal = [np.argsort(-(a * s1 + (1.0 - a) * s2))[:12].tolist() for s1, s2 in zip(m1_cal, m2_cal)]
    top12_test = [np.argsort(-s)[:12].tolist() for s in ens_54]
    m3_cal = score_m3_ettin_selective(cal_hops, top12_cal)
    m3_test = score_m3_ettin_selective(test_hops, top12_test)

    results = {
        "cal_54": cal_54,
        "M1_54_normal": evaluate_scores(test_hops, m1_test),
        "M2_54_normal": evaluate_scores(test_hops, m2_test),
        "M1_plus_M2_54_normal": evaluate_scores(test_hops, ens_54, probs_list=ens_54_probs),
        "M1_plus_M2_54_host_blind": evaluate_scores(test_hops, ens_54_hb),
        "M1_plus_M2_54_base_blind": evaluate_scores(test_hops, ens_54_bb),
    }

    if m3_cal is not None and m3_test is not None:
        # Fit beta weight for M3 strictly on cal
        cal_base = [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_cal, m2_cal)]
        best_beta, best_nd = 0.0, evaluate_scores(cal_hops, cal_base)["ndcg10"]
        for beta in (0.02, 0.05, 0.1, 0.15, 0.25):
            cand_sc = []
            for base_s, m3_map in zip(cal_base, m3_cal):
                s = base_s.copy()
                for ci, val in m3_map.items():
                    s[ci] += beta * val
                cand_sc.append(s)
            nd = evaluate_scores(cal_hops, cand_sc)["ndcg10"]
            if nd > best_nd:
                best_nd = nd
                best_beta = beta
        ens_m3 = []
        for base_s, m3_map in zip(ens_54, m3_test):
            s = base_s.copy()
            for ci, val in m3_map.items():
                s[ci] += best_beta * val
            ens_m3.append(s)
        results["m3_beta"] = best_beta
        results["M1_plus_M2_plus_M3_54_normal"] = evaluate_scores(test_hops, ens_m3)

    (V6_DIR / "v6_full54_and_m3.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print("\n=== FULL 54-FEATURE + M3 SELECTIVE ETTIN SCOREBOARD (LOCKED test_unseen) ===")
    for k, r in results.items():
        if not isinstance(r, dict) or "top1" not in r:
            continue
        sl = r["slices"]
        print(f"  {k:32s} | Top1={r['top1']:5.1f}% NDCG10={r['ndcg10']:5.1f}% ColRec={r['collection_recall']:5.1f}% | "
              f"1File={sl.get('single_file',{}).get('top1',0):5.1f}% MultiHop={sl.get('multi_hop',{}).get('top1',0):5.1f}% Col={sl.get('collection',{}).get('top1',0):5.1f}% | ECE={r['ece']}")


if __name__ == "__main__":
    main()
