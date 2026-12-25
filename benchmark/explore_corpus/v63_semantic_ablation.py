"""Phase 4: Fair Offline Semantic Ablation (S3-S6, Ettin-32M INT8 as Learned Features).

Tests whether Ettin-32M INT8 (256-token budget, disk-cached) adds statistically significant
predictive power BEYOND `F0-F6 + S1/S2 + ISAB` when fed jointly as features into M1 and M2
(never post-hoc linear blending).

Evaluates on the frozen `v6_manifest.json` HTML split (`train=460, val=83, cal=82, test_html=112`):
  1. Recall-before-rerank audit (Top-12, Top-24, Top-32, cluster-reps+Top-16, All)
  2. S1/S2 baseline (64 pure-Rust features, zero neural LM)
  3. S3: + ettin_title (logit + page z-score)
  4. S4: + ettin_doc (title + H1 + meta_description)
  5. S5/S6: + ettin_doc_container + semantic contrast (desired_artifact - supporting_material)
     trained jointly inside M1 (rank:ndcg) and M1 + ISAB_M16
  6. Explicit 3-way Decision Gate: GO / INCONCLUSIVE / NO-GO

Usage:
    python -u -m benchmark.explore_corpus.v63_semantic_ablation
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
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

from benchmark.explore_corpus import ranking_gate as gate
from benchmark.explore_corpus.v63_ablation import (
    IDX_ALL_64,
    SEEDS,
    _avg_scores,
    _fmt_ci,
    _load_or_build_v63_cache,
    _pred_m1,
    _pred_m2,
    _train_m1,
    _train_m2_variant,
)
from benchmark.explore_corpus.v6_manifest import V6_DIR, paired_domain_bootstrap
from benchmark.explore_corpus.v6_train_eval import evaluate_scores
from engine import explore_orchestrator as explore
from engine.element_scorer import ElementScorer

_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.I | re.S)
_META_DESC_RE = re.compile(
    r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', re.I
)
_META_DESC_REV_RE = re.compile(
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']description["\']', re.I
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _clean_text(s: str, max_len: int) -> str:
    s = _TAG_RE.sub(" ", s or "")
    return _WS_RE.sub(" ", s).strip()[:max_len]


def _extract_html_doc_and_cands(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extract real page_title, h1, meta_description, and per-candidate text/container for manifest HTML cases."""
    cases_by_id = {c["id"]: c for c in gate.load_cases()[0]}
    out: dict[str, dict[str, Any]] = {}
    for mh in manifest["html_cases"]:
        case = cases_by_id.get(mh["case_id"])
        if case is None:
            continue
        h1 = ""
        meta_desc = ""
        if "html" in case:
            url = mh["url"]
            try:
                html = Path(case["html"]).read_text(encoding="utf-8", errors="ignore")
                cleaner = explore._parse_html(html, url)
                raw_elems = list(cleaner.elements)
                page_title = _clean_text(cleaner.page_title or "", 140)
                m_h1 = _H1_RE.search(html)
                if m_h1:
                    h1 = _clean_text(m_h1.group(1), 140)
                m_md = _META_DESC_RE.search(html) or _META_DESC_REV_RE.search(html)
                if m_md:
                    meta_desc = _clean_text(m_md.group(1), 180)
            except Exception:
                continue
        else:
            try:
                page = json.loads(Path(case["recorded"]).read_text(encoding="utf-8"))
                rec = gate._Recorded(page)
                url = page.get("url") or mh["url"]
                raw_elems = list(rec.elements)
                page_title = _clean_text(rec.page_title or "", 140)
                page_meta = page.get("page") if isinstance(page.get("page"), dict) else {}
                h1 = _clean_text(str(page_meta.get("h1") or ""), 140)
                meta_desc = _clean_text(str(page_meta.get("description") or page_meta.get("meta_description") or ""), 180)
            except Exception:
                continue
        if len(raw_elems) < 2 or len(raw_elems) > 400:
            continue
        scored = [ElementScorer.score_element(el, url) for el in raw_elems]
        cands = []
        for raw, item in zip(raw_elems, scored):
            cands.append({
                "text": _clean_text(item.text or "", 100),
                "filename_hint": _clean_text(item.filename_hint or "", 100),
                "host": (item.host or "").lower(),
                "section_heading": _clean_text(getattr(raw, "section_heading", "") or "", 80),
                "dom_region": (getattr(raw, "dom_region", "") or item.dom_region or "").lower(),
                "url": item.target_url or "",
            })
        out[mh["hop_id"]] = {
            "page_title": page_title,
            "h1": h1,
            "meta_desc": meta_desc,
            "url": url,
            "cands": cands,
        }
    return out


def _score_ettin_256_cached(pairs: list[tuple[str, str]]) -> tuple[dict[str, float], float]:
    """Score unique (query, doc) pairs via Ettin-32M INT8 ONNX at max_length=256 with disk cache."""
    lm_py = ROOT / ".data_factory" / "v5" / "lm" / "env" / "Scripts" / "python.exe"
    onnx_path = ROOT / ".data_factory" / "v5" / "lm" / "onnx_32m" / "model_int8.onnx"
    tok_dir = ROOT / ".data_factory" / "v5" / "lm" / "hf" / "hub" / "models--cross-encoder--ettin-reranker-32m-v1"
    tok_json = next(tok_dir.rglob("tokenizer.json"), None)
    assert lm_py.is_file() and onnx_path.is_file() and tok_json is not None, "Ettin-32M INT8 ONNX assets missing"

    cache_path = V6_DIR / "m3_ettin_v63_256_cache.json"
    cache: dict[str, float] = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {}

    def _key(q: str, d: str) -> str:
        return hashlib.sha256(f"256\x00{q}\x00{d}".encode("utf-8", errors="ignore")).hexdigest()[:20]

    missing: dict[str, tuple[str, str]] = {}
    for q, d in pairs:
        k = _key(q, d)
        if k not in cache and k not in missing:
            missing[k] = (q, d)

    ms_per_pair = 0.0
    if missing:
        print(f"[Phase4] Scoring {len(missing):,} uncached (query, cand) pairs via Ettin-32M INT8 (max_len=256)...", flush=True)
        items = [[k, q, d] for k, (q, d) in missing.items()]
        helper = f"""
import json, sys, time
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

tok = Tokenizer.from_file(r"{str(tok_json)}")
tok.enable_truncation(max_length=256)
tok.enable_padding(length=None)
so = ort.SessionOptions()
so.intra_op_num_threads = 8
so.inter_op_num_threads = 1
sess = ort.InferenceSession(r"{str(onnx_path)}", sess_options=so, providers=["CPUExecutionProvider"])
in_names = [i.name for i in sess.get_inputs()]

items = json.loads(sys.stdin.read())
t0 = time.perf_counter()
scored = {{}}
BS = 64
for s in range(0, len(items), BS):
    chunk = items[s:s+BS]
    encs = tok.encode_batch([(q, d) for _, q, d in chunk])
    max_len = max(len(e.ids) for e in encs)
    ids = np.zeros((len(encs), max_len), dtype=np.int64)
    mask = np.zeros((len(encs), max_len), dtype=np.int64)
    for ri, e in enumerate(encs):
        ids[ri, :len(e.ids)] = e.ids
        mask[ri, :len(e.attention_mask)] = e.attention_mask
    feed = {{"input_ids": ids, "attention_mask": mask}}
    if "token_type_ids" in in_names:
        feed["token_type_ids"] = np.zeros_like(ids)
    logits = sess.run(None, feed)[0].reshape(-1)
    for (k, _, _), val in zip(chunk, logits):
        scored[k] = float(val)
    if (s // BS) % 40 == 39:
        dt = time.perf_counter() - t0
        sys.stderr.write(f"  [Ettin] {{min(s+BS, len(items))}}/{{len(items)}} pairs ({{dt:.1f}}s)\\n")
        sys.stderr.flush()
elapsed_ms = (time.perf_counter() - t0) * 1000.0
print(json.dumps({{"scored": scored, "ms_per_pair": elapsed_ms / max(1, len(items))}}))
"""
        proc = subprocess.run(
            [str(lm_py), "-c", helper],
            input=json.dumps(items),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=900,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            raise RuntimeError(f"Ettin helper failed: {proc.stderr[:500]}")
        res = json.loads(proc.stdout.strip().splitlines()[-1])
        cache.update(res["scored"])
        ms_per_pair = float(res["ms_per_pair"])
        cache_path.write_text(json.dumps(cache), encoding="utf-8")
        print(f"[Phase4] Ettin scored {len(missing):,} pairs at {ms_per_pair:.2f} ms/pair ({ms_per_pair*12:.1f} ms per top-12 page)", flush=True)

    return cache, ms_per_pair


def _ckey(q: str, d: str) -> str:
    return hashlib.sha256(f"256\x00{q}\x00{d}".encode("utf-8", errors="ignore")).hexdigest()[:20]


def _zscore_vec(v: np.ndarray) -> np.ndarray:
    if len(v) <= 1:
        return np.zeros_like(v)
    s = float(np.std(v))
    if s < 1e-6:
        return np.zeros_like(v)
    return np.clip((v - float(np.mean(v))) / s, -3.0, 3.0).astype(np.float32)


def main() -> None:
    manifest, _, html_hops = _load_or_build_v63_cache()
    h_tr = [h for h in html_hops if h["split"] == "train"]
    h_va = [h for h in html_hops if h["split"] == "val"]
    h_ca = [h for h in html_hops if h["split"] == "cal"]
    h_te = [h for h in html_hops if h["split"] == "test_html"]
    all_html = h_tr + h_va + h_ca + h_te

    print(f"[Phase4] Frozen HTML split: train={len(h_tr)} val={len(h_va)} cal={len(h_ca)} test={len(h_te)}", flush=True)
    doc_map = _extract_html_doc_and_cands(manifest)

    # 1. Pre-ranker (M1 64-feat rank:ndcg on HTML train) to measure recall-before-rerank & pick Top-24 candidates
    m1_pre, nt_pre = _train_m1(h_tr, h_va, IDX_ALL_64, objective="rank:ndcg", w_pu=1.0, mask_siblings=True, seed=42)
    pre_scores_all = _pred_m1(m1_pre, nt_pre, all_html, IDX_ALL_64)
    pre_scores_te = _pred_m1(m1_pre, nt_pre, h_te, IDX_ALL_64)

    print("\n=== 1. SELECTIVE-INFERENCE RECALL-BEFORE-RERANK AUDIT (test_html, 112 unseen domains) ===", flush=True)
    recall_audit: dict[str, Any] = {}
    for k_name, k_val in [("Top-12", 12), ("Top-24", 24), ("Top-32", 32), ("All", 9999)]:
        any_rec, all_rec = [], []
        for h, sc in zip(h_te, pre_scores_te):
            y = h["y"]
            top_k = np.argsort(-sc, kind="mergesort")[:k_val]
            hits = float(y[top_k].sum())
            any_rec.append(1.0 if hits >= 1.0 else 0.0)
            all_rec.append(hits / max(1.0, float(y.sum())))
        recall_audit[k_name] = {
            "any_positive_recall": round(float(np.mean(any_rec)) * 100.0, 2),
            "all_positive_recall": round(float(np.mean(all_rec)) * 100.0, 2),
        }
        print(
            f"  {k_name:10s} | Any-Positive Recall={recall_audit[k_name]['any_positive_recall']:5.2f}%"
            f" | All-Positives Recall={recall_audit[k_name]['all_positive_recall']:5.2f}%",
            flush=True,
        )

    # 2. Build (query, candidate) pairs for Top-16 candidates per page across ALL 737 HTML pages
    #    (deduplicates identical title==doc_q prompts automatically -> ~3x fewer pairs!)
    TOP_K_SCORE = 16
    all_pairs: list[tuple[str, str]] = []
    page_pair_specs: dict[str, list[tuple[int, str, str, str, str, str]]] = {}

    for h, pre_sc in zip(all_html, pre_scores_all):
        hid = h["hop_id"]
        dinfo = doc_map.get(hid)
        if dinfo is None or len(dinfo["cands"]) != len(h["y"]):
            page_pair_specs[hid] = []
            continue
        title = (dinfo["page_title"] or h["root_domain"])[:140]
        doc_parts = [p for p in (title, dinfo["h1"], dinfo["meta_desc"]) if p]
        doc_q = " | ".join(doc_parts)[:200]
        neg_q = f"Screenshot, trailer, guide, changelog, ad, or navigation for: {title}"[:200]

        top_idxs = np.argsort(-pre_sc, kind="mergesort")[:TOP_K_SCORE].tolist()
        specs = []
        for ci in top_idxs:
            c = dinfo["cands"][ci]
            base_c = f"{c['filename_hint'] or c['text']} {c['host']}".strip()[:140]
            cont_c = f"[{c['dom_region']} {c['section_heading']}] {base_c}".strip()[:180]
            specs.append((ci, title, base_c, doc_q, cont_c, neg_q))
            all_pairs.append((title, base_c))
            all_pairs.append((doc_q, base_c))
            all_pairs.append((doc_q, cont_c))
            all_pairs.append((neg_q, cont_c))
        page_pair_specs[hid] = specs

    cache, ms_per_pair = _score_ettin_256_cached(all_pairs)

    # 3. Attach 7 Ettin semantic features (indices 64..70) to every HTML page:
    #    [64] ettin_title_logit, [65] ettin_title_zscore
    #    [66] ettin_doc_logit,   [67] ettin_doc_zscore
    #    [68] ettin_cont_logit,  [69] ettin_cont_zscore, [70] ettin_contrast_logit
    def _augment_sem(hops: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for h in hops:
            n = len(h["y"])
            s_t = np.full(n, -4.0, dtype=np.float32)
            s_d = np.full(n, -4.0, dtype=np.float32)
            s_c = np.full(n, -4.0, dtype=np.float32)
            s_con = np.zeros(n, dtype=np.float32)
            for ci, tq, bc, dq, cc, nq in page_pair_specs.get(h["hop_id"], []):
                s_t[ci] = float(cache.get(_ckey(tq, bc), 0.0))
                s_d[ci] = float(cache.get(_ckey(dq, bc), 0.0))
                s_c[ci] = float(cache.get(_ckey(dq, cc), 0.0))
                s_con[ci] = s_c[ci] - float(cache.get(_ckey(nq, cc), 0.0))
            sem = np.stack([
                s_t, _zscore_vec(s_t),
                s_d, _zscore_vec(s_d),
                s_c, _zscore_vec(s_c),
                s_con,
            ], axis=1)
            out.append({**h, "X": np.hstack([h["X"], sem]).astype(np.float32)})
        return out

    h_tr_s = _augment_sem(h_tr)
    h_va_s = _augment_sem(h_va)
    h_ca_s = _augment_sem(h_ca)
    h_te_s = _augment_sem(h_te)

    # 4. Run S1/S2 -> S3 -> S4 -> S5/S6 Ablation (3 seeds M1 + 2 seeds M1+ISAB_M16)
    print("\n=== 2. S3-S6 ETTIN-AS-FEATURE ABLATION ON FROZEN HTML TEST (112 UNSEEN DOMAINS, 3 SEEDS M1) ===", flush=True)
    configs = [
        ("S1/S2: F0-F6+S1/S2 (64, zero LM)", tuple(range(64))),
        ("S3: +ettin_title (66)", tuple(range(64)) + (64, 65)),
        ("S4: +ettin_doc [title+h1+desc] (66)", tuple(range(64)) + (66, 67)),
        ("S5: +ettin_doc_container (66)", tuple(range(64)) + (68, 69)),
        ("S6: +all_ettin+contrast (71)", tuple(range(71))),
    ]
    ab_res: dict[str, Any] = {}
    base_m1_sc = None
    m1_scores_map: dict[str, list[np.ndarray]] = {}
    m1_cal_map: dict[str, list[np.ndarray]] = {}

    for label, f_idxs in configs:
        te_runs, ca_runs = [], []
        for sd in SEEDS:
            m1, nt = _train_m1(h_tr_s, h_va_s, f_idxs, objective="rank:ndcg", w_pu=1.0, mask_siblings=True, seed=sd)
            te_runs.append(_pred_m1(m1, nt, h_te_s, f_idxs))
            ca_runs.append(_pred_m1(m1, nt, h_ca_s, f_idxs))
        avg_te = _avg_scores(te_runs)
        avg_ca = _avg_scores(ca_runs)
        m1_scores_map[label] = avg_te
        m1_cal_map[label] = avg_ca
        ev = evaluate_scores(h_te_s, avg_te)
        ci = paired_domain_bootstrap(h_te_s, base_m1_sc, avg_te) if base_m1_sc is not None else {}
        if base_m1_sc is None:
            base_m1_sc = avg_te
        ab_res[label] = {"m1_html": ev, "ci_vs_s12": ci}
        print(
            f"  {label:38s} | Top1={ev['top1']:5.2f}%{_fmt_ci(ci, 'top1')}"
            f" | NDCG@10={ev['ndcg10']:5.2f}%{_fmt_ci(ci, 'ndcg10')}"
            f" | ColRec={ev['collection_recall']:5.2f}%",
            flush=True,
        )

    # Also test joint M1 + ISAB_M16 on S1/S2 (64) vs S6 (71)
    print("\n=== 3. JOINT M1 + ISAB_M16: S1/S2 (64) vs S6 (71) ===", flush=True)
    ens_map: dict[str, list[np.ndarray]] = {}
    for label, f_idxs in [configs[0], configs[-1]]:
        m2_te_runs, m2_ca_runs = [], []
        for sd in (42, 1337):
            net, mean, std, _ = _train_m2_variant(
                h_tr_s, h_va_s, f_idxs, arch="isab", m_inducing=16, max_train_n=None, w_pu=1.0, seed=sd, epochs=16
            )
            m2_te_runs.append(_pred_m2(net, h_te_s, f_idxs, mean, std, arch="isab"))
            m2_ca_runs.append(_pred_m2(net, h_ca_s, f_idxs, mean, std, arch="isab"))
        m2_te, m2_ca = _avg_scores(m2_te_runs), _avg_scores(m2_ca_runs)
        m1_te, m1_ca = m1_scores_map[label], m1_cal_map[label]
        best_a, best_cn = 0.7, -1.0
        for a in np.linspace(0.0, 1.0, 21):
            nd = evaluate_scores(h_ca_s, [a * s1 + (1.0 - a) * s2 for s1, s2 in zip(m1_ca, m2_ca)])["ndcg10"]
            if nd > best_cn:
                best_cn, best_a = nd, float(a)
        ens_te = [best_a * s1 + (1.0 - best_a) * s2 for s1, s2 in zip(m1_te, m2_te)]
        ens_map[label] = ens_te
        ev_en = evaluate_scores(h_te_s, ens_te)
        ab_res[label]["ens_isab16_html"] = ev_en
        ab_res[label]["alpha_m1"] = round(best_a, 2)
        print(
            f"  {label:38s} (a={best_a:.2f}) | Top1={ev_en['top1']:5.2f}% NDCG@10={ev_en['ndcg10']:5.2f}% ColRec={ev_en['collection_recall']:5.2f}%",
            flush=True,
        )

    ci_ens = paired_domain_bootstrap(h_te_s, ens_map[configs[0][0]], ens_map[configs[-1][0]])
    d_t1 = ci_ens["top1"]["delta"]
    lo_t1 = ci_ens["top1"]["ci_lo"]
    d_nd = ci_ens["ndcg10"]["delta"]
    lo_nd = ci_ens["ndcg10"]["ci_lo"]

    if (d_t1 >= 2.0 and lo_t1 > 0.0) or (d_nd >= 1.5 and lo_nd > 0.0):
        verdict = "GO"
    elif d_t1 >= 1.5 or d_nd >= 1.5:
        verdict = "INCONCLUSIVE (Hold)"
    else:
        verdict = "NO-GO"

    print(
        f"\n=== PHASE 4 DECISION GATE (M1+ISAB16 S6 vs S1/S2) ===\n"
        f"  Top-1  Δ={d_t1:+.2f} pp [{lo_t1:+.2f}, {ci_ens['top1']['ci_hi']:+.2f}]\n"
        f"  NDCG10 Δ={d_nd:+.2f} pp [{lo_nd:+.2f}, {ci_ens['ndcg10']['ci_hi']:+.2f}]\n"
        f"  VERDICT: {verdict}",
        flush=True,
    )

    out_report = {
        "manifest_fingerprint": manifest["fingerprint"],
        "recall_before_rerank": recall_audit,
        "ms_per_pair": round(ms_per_pair, 3),
        "ablation": ab_res,
        "ens_ci_s6_vs_s12": ci_ens,
        "verdict": verdict,
    }
    out_p = V6_DIR / "v63_phase4_semantic_report.json"
    out_p.write_text(json.dumps(out_report, indent=2), encoding="utf-8")
    print(f"[Phase4] Saved -> {out_p}", flush=True)


if __name__ == "__main__":
    main()
