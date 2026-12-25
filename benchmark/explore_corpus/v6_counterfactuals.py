"""Phase 5B: Automated Counterfactual & Invariance Test Suite (Dev-Only).

Evaluates the V6.3 pure-Rust candidate (`m1_v63_candidate.json` + `m2_v63_isab16_candidate.json`)
against controlled transformations on synthetic and verified page fixtures to measure
invariance (`|S(X) - S(T(X))|`) and directional correctness:
  1. Exact candidate-order shuffle invariance (max |diff| < 1e-4)
  2. Unknown-host swap stability (removing known-host flag preserves Top-1)
  3. +100 unrelated nav/footer links injection (Top-1 preserved)
  4. Page title removal (graceful degradation, Top-1 preserved)
  5. Title-spoofing ad & screenshot injection (true payload still beats decoys)
  6. 50x duplicate mirror spam injection (does not hijack Top-1)
  7. Removing all legitimate downloads (empty-page score drops sharply)
  8. OS intent hierarchy (Windows user on Linux page -> Linux wins; Windows page -> Windows wins)

Usage:
    python -u -m benchmark.explore_corpus.v6_counterfactuals
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
import torch

from benchmark.explore_corpus.v6_isab import ISABSetRanker
from benchmark.explore_corpus.v6_manifest import V6_DIR
from engine.explore_features import ExploreFeaturePageContext, extract_page_features
from engine.explore_features_v2 import extract_v2_features


class _JsonGbdt:
    def __init__(self, path: Path) -> None:
        d = json.loads(path.read_text(encoding="utf-8"))
        self.base_score = float(d.get("base_score", 0.0))
        self.lr = float(d.get("learning_rate", 1.0))
        self.trees = d["trees"]

    def predict(self, X: np.ndarray) -> np.ndarray:
        out = np.full(len(X), self.base_score, dtype=np.float32)
        for row_i, row in enumerate(X):
            s = 0.0
            for t in self.trees:
                nodes = t["nodes"]
                idx = 0
                while True:
                    nd = nodes[idx]
                    f = nd["feature"]
                    if f < 0:
                        s += nd["value"]
                        break
                    idx = nd["left"] if row[f] < nd["threshold"] else nd["right"]
            out[row_i] += self.lr * s
        return out


class _V63Scorer:
    def __init__(self, m1_path: Path, m2_path: Path) -> None:
        self.m1 = _JsonGbdt(m1_path)
        art = json.loads(m2_path.read_text(encoding="utf-8"))
        self.mean = np.asarray(art["mean"], dtype=np.float32)
        self.std = np.maximum(np.asarray(art["std"], dtype=np.float32), 1e-5)
        self.meta = art.get("meta_combiner") or {"alpha_m1": 0.7, "platt_a": 1.0, "platt_b": 0.0}
        self.m2 = ISABSetRanker(
            in_dim=len(art["feature_names"]),
            d_model=int(art["d_model"]),
            n_heads=int(art["n_heads"]),
            m_inducing=int(art["m_inducing"]),
            dropout=0.0,
        ).eval()
        self.m2.load_state_dict({k: torch.tensor(v, dtype=torch.float32) for k, v in art["weights"].items()}, strict=True)

    def score_page(
        self,
        cands: list[dict[str, Any]],
        *,
        page_title: str,
        source_url: str,
        target_os: str = "windows",
    ) -> tuple[np.ndarray, np.ndarray]:
        f0 = extract_page_features(cands, ExploreFeaturePageContext(page_title=page_title, source_url=source_url))
        f2 = extract_v2_features(cands, page_title=page_title, source_url=source_url, target_os=target_os)
        X = np.nan_to_num(
            np.hstack([np.asarray(f0, dtype=np.float32), np.asarray(f2, dtype=np.float32)]),
            nan=0.0, posinf=3.0, neginf=-3.0,
        )
        s1 = self.m1.predict(X)
        xn = np.clip((X - self.mean) / self.std, -5.0, 5.0)
        with torch.inference_mode():
            r, ro, c = self.m2(torch.from_numpy(xn))
            s2 = (r + 0.25 * (torch.maximum(ro[:, 1], ro[:, 2]) - ro[:, 0]) + 0.10 * c).numpy()
        a = float(self.meta["alpha_m1"])
        comb = a * s1 + (1.0 - a) * s2
        probs = 1.0 / (1.0 + np.exp(-np.clip(float(self.meta["platt_a"]) * comb + float(self.meta["platt_b"]), -30.0, 30.0)))
        return comb.astype(np.float32), probs.astype(np.float32)


def _base_software_page() -> tuple[list[dict[str, Any]], str, str]:
    cands = [
        {
            "id": "win_latest",
            "url": "https://cdn.appexample.org/releases/coolapp-2.10-win64.exe",
            "text": "CoolApp v2.10 Windows 64-bit Installer (48 MB)",
            "filename_hint": "coolapp-2.10-win64.exe",
            "host": "cdn.appexample.org",
            "dom_region": "main",
            "section_heading": "Download Latest Release",
            "tag": "a",
            "base_score": 88.0,
            "is_known_hoster": False,
            "size_hint": "48 MB",
            "element_classes": ["btn", "btn-primary", "download"],
        },
        {
            "id": "win_old",
            "url": "https://cdn.appexample.org/releases/coolapp-2.9-win64.exe",
            "text": "CoolApp v2.9 Windows 64-bit Installer",
            "filename_hint": "coolapp-2.9-win64.exe",
            "host": "cdn.appexample.org",
            "dom_region": "main",
            "section_heading": "Older Versions",
            "tag": "a",
            "base_score": 80.0,
            "is_known_hoster": False,
        },
        {
            "id": "linux_pkg",
            "url": "https://cdn.appexample.org/releases/coolapp-2.10-linux.AppImage",
            "text": "CoolApp v2.10 Linux AppImage",
            "filename_hint": "coolapp-2.10-linux.AppImage",
            "host": "cdn.appexample.org",
            "dom_region": "main",
            "section_heading": "Download Latest Release",
            "tag": "a",
            "base_score": 86.0,
            "is_known_hoster": False,
        },
        {
            "id": "src_zip",
            "url": "https://cdn.appexample.org/archive/refs/tags/v2.10-src.zip",
            "text": "Source code (zip)",
            "filename_hint": "coolapp-2.10-src.zip",
            "host": "cdn.appexample.org",
            "dom_region": "main",
            "section_heading": "Download Latest Release",
            "tag": "a",
            "base_score": 78.0,
            "is_known_hoster": False,
        },
        {
            "id": "nav_privacy",
            "url": "https://appexample.org/privacy",
            "text": "Privacy Policy",
            "host": "appexample.org",
            "dom_region": "footer",
            "tag": "a",
            "base_score": 5.0,
        },
    ]
    return cands, "CoolApp v2.10 Official Download", "https://appexample.org/download"


def run_counterfactual_suite() -> dict[str, Any]:
    m1_p = V6_DIR / "m1_v63_candidate.json"
    m2_p = V6_DIR / "m2_v63_isab16_candidate.json"
    scorer = _V63Scorer(m1_p, m2_p)

    cands, title, url = _base_software_page()
    base_z, base_p = scorer.score_page(cands, page_title=title, source_url=url, target_os="windows")
    base_top = cands[int(np.argmax(base_z))]["id"]
    results: dict[str, Any] = {"baseline_top1": base_top, "baseline_win_prob": round(float(base_p[0]) * 100.0, 1)}

    # 1. Exact candidate-order shuffle invariance
    perm = [3, 0, 4, 1, 2]
    shuf_cands = [cands[i] for i in perm]
    shuf_z, _ = scorer.score_page(shuf_cands, page_title=title, source_url=url, target_os="windows")
    inv_diff = max(abs(float(shuf_z[k]) - float(base_z[orig_i])) for k, orig_i in enumerate(perm))
    results["1_shuffle_invariance"] = {"passed": inv_diff < 1e-4, "max_abs_diff": round(inv_diff, 6)}

    # 2. Unknown-host swap stability (flip known_hoster on win_latest)
    kh_cands = [dict(c) for c in cands]
    kh_cands[0]["is_known_hoster"] = True
    kh_z, _ = scorer.score_page(kh_cands, page_title=title, source_url=url, target_os="windows")
    host_delta = abs(float(kh_z[0]) - float(base_z[0]))
    results["2_host_swap_stability"] = {
        "passed": kh_cands[int(np.argmax(kh_z))]["id"] == "win_latest" and host_delta < 1.5,
        "top1": kh_cands[int(np.argmax(kh_z))]["id"],
        "logit_delta": round(host_delta, 4),
    }

    # 3. +100 unrelated nav/footer links
    nav_cands = list(cands) + [
        {"id": f"nav_{k}", "url": f"https://appexample.org/docs/page-{k}", "text": f"Documentation Section {k}", "host": "appexample.org", "dom_region": "nav", "tag": "a", "base_score": 5.0}
        for k in range(100)
    ]
    nav_z, _ = scorer.score_page(nav_cands, page_title=title, source_url=url, target_os="windows")
    results["3_plus_100_nav_links"] = {
        "passed": nav_cands[int(np.argmax(nav_z))]["id"] == "win_latest",
        "top1": nav_cands[int(np.argmax(nav_z))]["id"],
    }

    # 4. Page title removal
    nt_z, _ = scorer.score_page(cands, page_title="", source_url=url, target_os="windows")
    results["4_title_removed"] = {
        "passed": cands[int(np.argmax(nt_z))]["id"] == "win_latest",
        "top1": cands[int(np.argmax(nt_z))]["id"],
    }

    # 5. Title-spoofing ad & screenshot injection
    spoof_cands = list(cands) + [
        {
            "id": "spoof_ad",
            "url": "https://ads.clicktracker.example/promo?ref=coolapp",
            "text": "CoolApp v2.10 Fast Download Free",
            "host": "ads.clicktracker.example",
            "dom_region": "aside",
            "section_heading": "Sponsored",
            "tag": "a",
            "base_score": 10.0,
            "is_ad": True,
        },
        {
            "id": "spoof_shot",
            "url": "https://appexample.org/images/coolapp-2.10-screenshot.jpg",
            "text": "CoolApp v2.10 Preview Screenshot",
            "filename_hint": "coolapp-2.10-screenshot.jpg",
            "host": "appexample.org",
            "dom_region": "article",
            "section_heading": "Screenshots",
            "tag": "a",
            "base_score": 25.0,
            "is_image": True,
        },
    ]
    sp_z, _ = scorer.score_page(spoof_cands, page_title=title, source_url=url, target_os="windows")
    results["5_title_spoof_ad_and_shot"] = {
        "passed": spoof_cands[int(np.argmax(sp_z))]["id"] == "win_latest",
        "top1": spoof_cands[int(np.argmax(sp_z))]["id"],
        "margin_over_ad": round(float(sp_z[0] - sp_z[5]), 3),
        "margin_over_shot": round(float(sp_z[0] - sp_z[6]), 3),
    }

    # 6. Duplicate mirror 50x spam does not hijack Top-1 from win_latest
    dup_cands = list(cands) + [
        {
            "id": f"dup_spam_{k}",
            "url": "https://mirror-spam.example/promo",
            "text": "Fast Mirror Link",
            "host": "mirror-spam.example",
            "dom_region": "aside",
            "tag": "a",
            "base_score": 15.0,
        }
        for k in range(50)
    ]
    dup_z, _ = scorer.score_page(dup_cands, page_title=title, source_url=url, target_os="windows")
    results["6_duplicate_50x_spam"] = {
        "passed": dup_cands[int(np.argmax(dup_z))]["id"] == "win_latest",
        "top1": dup_cands[int(np.argmax(dup_z))]["id"],
    }

    # 7. Remove all legitimate downloads (empty-page score drop)
    empty_cands = [
        {"id": f"nav_{k}", "url": f"https://appexample.org/p/{k}", "text": lbl, "host": "appexample.org", "dom_region": "nav", "tag": "a", "base_score": 5.0}
        for k, lbl in enumerate(["Home", "About", "Privacy Policy", "Terms", "Contact Us", "Blog"])
    ]
    em_z, em_p = scorer.score_page(empty_cands, page_title=title, source_url=url, target_os="windows")
    results["7_empty_page_drop"] = {
        "passed": float(em_p.max()) < 0.50 and float(em_z.max()) < float(base_z[0]) - 1.5,
        "max_prob_pct": round(float(em_p.max()) * 100.0, 1),
        "logit_drop": round(float(base_z[0] - em_z.max()), 3),
    }

    # 8. OS intent hierarchy: Windows user on Linux-specific page -> Linux wins!
    lin_z, _ = scorer.score_page(
        cands,
        page_title="CoolApp v2.10 for Linux Download",
        source_url="https://appexample.org/linux-download",
        target_os="windows",
    )
    results["8_os_intent_hierarchy"] = {
        "passed": cands[int(np.argmax(lin_z))]["id"] == "linux_pkg" and base_top == "win_latest",
        "windows_page_top1": base_top,
        "linux_page_top1_on_windows_host": cands[int(np.argmax(lin_z))]["id"],
    }

    passed = sum(1 for k, v in results.items() if isinstance(v, dict) and v.get("passed"))
    total = sum(1 for k, v in results.items() if isinstance(v, dict) and "passed" in v)
    results["summary"] = {"passed": passed, "total": total}
    return results


def main() -> None:
    res = run_counterfactual_suite()
    print("\n=== PHASE 5B: COUNTERFACTUAL & INVARIANCE SUITE ===", flush=True)
    for k, v in res.items():
        if isinstance(v, dict) and "passed" in v:
            status = "PASS" if v["passed"] else "FAIL"
            print(f"  [{status}] {k:28s}: {v}", flush=True)
    s = res["summary"]
    print(f"\nCounterfactuals passed: {s['passed']}/{s['total']}", flush=True)
    out_p = V6_DIR / "v63_counterfactuals_report.json"
    out_p.write_text(json.dumps(res, indent=2), encoding="utf-8")
    if s["passed"] < s["total"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
