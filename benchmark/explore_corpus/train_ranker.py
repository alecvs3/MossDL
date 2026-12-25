"""Offline ranker experiments using synthetic controls and reviewed training snapshots.

CLI validation is a synthetic smoke test only. Export requires reviewed data,
an explicit output path and a separate release process.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
from collections import Counter
from pathlib import Path
from typing import Any

from benchmark.explore_corpus.loader import CorpusEntry, load_corpus
from benchmark.explore_corpus.plugin_gap import PluginIndexMatcher
from benchmark.explore_corpus.recorder import DEFAULT_SNAPSHOTS_DIR
from benchmark.explore_corpus.split_audit import SplitAudit, audit_snapshots
from scripts.data_factory.store import extract_root_domain
from engine.explore_features import (
    FEATURE_NAMES,
    ExploreFeatureCandidate,
    ExploreFeaturePageContext,
    extract_page_features,
)
from engine.explore_gbdt import GbdtModel

DEFAULT_MODEL_OUT = (
    Path(__file__).resolve().parents[2]
    / "src-tauri"
    / "crates"
    / "transfer-core"
    / "src"
    / "transfer_core"
    / "explore_ranker_model.json"
)


def _deterministic_rng(seed_str: str) -> random.Random:
    digest = hashlib.sha256(seed_str.encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _synthesize_labeled_page(
    entry: CorpusEntry,
) -> tuple[ExploreFeaturePageContext, list[ExploreFeatureCandidate], list[int]]:
    """Generate a realistic multi-candidate labeled page matching `entry`'s archetype."""
    rng = _deterministic_rng(f"{entry.id}:{entry.domain}:{entry.archetype}")
    dom = entry.domain
    title = f"{entry.id.replace('_', ' ').title()} v{rng.randint(1, 5)}.{rng.randint(0, 9)}"
    ctx = ExploreFeaturePageContext(page_title=title, source_url=entry.url)
    cands: list[ExploreFeatureCandidate] = []
    labels: list[int] = []

    def add(cand: ExploreFeatureCandidate, label: int) -> None:
        cands.append(cand)
        labels.append(label)

    # Common chrome / nav / social / ad distractors present on almost every page.
    add(ExploreFeatureCandidate(
        id="nav_home", url=f"https://{dom}/", text="Home", host=dom,
        dom_region="nav", base_score=5.0, bbox_width=70.0, bbox_height=32.0, above_fold=True,
    ), 0)
    add(ExploreFeatureCandidate(
        id="footer_privacy", url=f"https://{dom}/privacy", text="Privacy Policy", host=dom,
        dom_region="footer", base_score=2.0, bbox_width=90.0, bbox_height=24.0, above_fold=False,
    ), 0)
    add(ExploreFeatureCandidate(
        id="social_share", url="https://x.com/intent/tweet?text=share", text="Share on X",
        host="x.com", dom_region="main", base_score=10.0, bbox_width=80.0, bbox_height=30.0, above_fold=True,
    ), 0)
    add(ExploreFeatureCandidate(
        id="sidebar_cover", url=f"https://{dom}/img/cover.jpg", text="Popular Release Cover",
        host=dom, filename_hint="cover.jpg", file_kind="pictures", dom_region="aside",
        is_image=True, base_score=48.0, bbox_width=220.0, bbox_height=200.0, above_fold=True,
    ), 0)
    if rng.random() < 0.7:
        add(ExploreFeatureCandidate(
            id="ad_banner", url="https://doubleclick.net/click?ad=1", text="Fast Download Now",
            host="doubleclick.net", dom_region="aside", base_score=30.0, bbox_width=300.0, bbox_height=200.0,
            above_fold=True, is_ad=True,
        ), 0)

    arch = entry.archetype
    term_host = entry.expected_terminal_host or "mediafire.com"

    if arch in ("official_installer", "direct_mirror", "open_directory"):
        ext = rng.choice([".exe", ".msi", ".zip", ".7z", ".tar.gz", ".iso"])
        fname = f"{entry.id}-v2.4-x64{ext}"
        add(ExploreFeatureCandidate(
            id="main_dl", url=f"https://dl.{dom}/files/{fname}", text=f"Download {title} ({fname})",
            host=f"dl.{dom}", filename_hint=fname, file_kind="applications" if ext in (".exe", ".msi") else "archives",
            dom_region="main", size_hint="142 MB",
            base_score=float(rng.randint(78, 95)), bbox_width=240.0, bbox_height=60.0, above_fold=True,
            element_classes=["btn", "btn-primary", "download-btn"],
        ), 1)
        add(ExploreFeatureCandidate(
            id="checksum", url=f"https://dl.{dom}/files/{fname}.sha256", text=f"{fname}.sha256",
            host=f"dl.{dom}", filename_hint=f"{fname}.sha256", file_kind="checksums",
            dom_region="main", base_score=38.0, bbox_width=120.0, bbox_height=24.0, above_fold=False,
        ), 0)
        add(ExploreFeatureCandidate(
            id="locale_alt", url=f"https://{dom}/fr/download/{entry.id}/", text="Télécharger",
            host=dom, dom_region="main", base_score=32.0, bbox_width=120.0, bbox_height=30.0, above_fold=False,
        ), 0)
    elif arch == "git_release":
        fname = f"{entry.id}-1.8.0-win64.zip"
        add(ExploreFeatureCandidate(
            id="gh_asset", url=f"https://{dom}/org/{entry.id}/releases/download/v1.8.0/{fname}",
            text=fname, host=dom, filename_hint=fname, file_kind="archives", dom_region="main",
            size_hint="48.2 MB",
            base_score=float(rng.randint(84, 96)), bbox_width=220.0, bbox_height=44.0, above_fold=True,
        ), 1)
        add(ExploreFeatureCandidate(
            id="gh_issues", url=f"https://{dom}/org/{entry.id}/issues", text="Issues",
            host=dom, dom_region="main", base_score=18.0, bbox_width=80.0, bbox_height=28.0, above_fold=True,
        ), 0)
        add(ExploreFeatureCandidate(
            id="gh_source", url=f"https://{dom}/org/{entry.id}/blob/main/README.md", text="README.md",
            host=dom, dom_region="main", base_score=24.0, bbox_width=90.0, bbox_height=28.0, above_fold=True,
        ), 0)
    elif arch == "media_collection":
        if rng.random() < 0.5:
            # Pure image gallery page (no archive/binary downloads): main photo is the real download.
            add(ExploreFeatureCandidate(
                id="gallery_photo", url=f"https://cdn.{dom}/full/{entry.id}_01.jpg",
                text=f"{title} Full Photo", host=f"cdn.{dom}", filename_hint=f"{entry.id}_01.jpg",
                file_kind="pictures", dom_region="main", is_image=True, size_hint="6.4 MB",
                base_score=float(rng.randint(68, 86)), bbox_width=400.0, bbox_height=300.0, above_fold=True,
            ), 1)
            add(ExploreFeatureCandidate(
                id="small_icon", url=f"https://{dom}/assets/icon.png", text="Avatar",
                host=dom, filename_hint="icon.png", file_kind="pictures", dom_region="aside",
                is_image=True, base_score=22.0, bbox_width=40.0, bbox_height=40.0, above_fold=True,
            ), 0)
        else:
            add(ExploreFeatureCandidate(
                id="media_dl", url=f"https://cdn.{dom}/media/{entry.id}_track01.flac",
                text=f"{title} - Track 01.flac", host=f"cdn.{dom}", filename_hint=f"{entry.id}_track01.flac",
                file_kind="audio", dom_region="main", size_hint="38 MB",
                base_score=float(rng.randint(76, 92)), bbox_width=200.0, bbox_height=40.0, above_fold=True,
            ), 1)
            add(ExploreFeatureCandidate(
                id="thumb_img", url=f"https://cdn.{dom}/thumbs/art.jpg", text="Album Art",
                host=f"cdn.{dom}", filename_hint="art.jpg", file_kind="pictures", dom_region="main",
                is_image=True, base_score=44.0, bbox_width=160.0, bbox_height=160.0, above_fold=True,
            ), 0)
    elif arch in ("spa_download_card", "js_blob_popup_iframe_shadow"):
        # Hard case: static base_score ties or under-scores the temporal-unlocked JS button
        # vs a static decoy button and an HTML landing page.
        btn_score = float(rng.randint(44, 62))
        add(ExploreFeatureCandidate(
            id="spa_cta", url=f"https://{dom}/api/download?token=9f8a7c6b5e4d&expires=1999999999",
            text=rng.choice(["Download", "Continue", "Get File"]), host=dom, tag="button", dom_region="main",
            base_score=btn_score, bbox_width=240.0, bbox_height=64.0, above_fold=True,
            element_classes=["cta", "btn-download"], newly_appeared=True,
            became_enabled=True, href_mutated=rng.random() < 0.6, hop_index=rng.randint(1, 3),
        ), 1)
        add(ExploreFeatureCandidate(
            id="static_decoy_btn", url=f"https://{dom}/api/info",
            text="Download", host=dom, tag="button", dom_region="main",
            base_score=btn_score, bbox_width=240.0, bbox_height=64.0, above_fold=True,
            element_classes=["cta", "btn-download"], newly_appeared=False,
            became_enabled=False, href_mutated=False, hop_index=0,
        ), 0)
        add(ExploreFeatureCandidate(
            id="html_trap", url=f"https://{dom}/release/{entry.id}-download.html",
            text="Download Page Details", host=dom, dom_region="main",
            base_score=float(rng.randint(58, 72)), bbox_width=140.0, bbox_height=32.0, above_fold=False,
        ), 0)
    elif arch in ("shortlink_to_supported_host", "shortlink_to_unsupported_host"):
        short_host = rng.choice(["ouo.io", "adfoc.us", "lootlabs.gg", "shrinkme.io", "work.ink"])
        add(ExploreFeatureCandidate(
            id="short_target", url=f"https://{short_host}/go/{entry.id[:8]}",
            text=f"Download {title} ({term_host})", host=short_host, dom_region="main",
            is_shortlink=True, is_known_hoster=False, size_hint="1.4 GB",
            base_score=float(rng.randint(62, 82)), bbox_width=220.0, bbox_height=54.0, above_fold=True,
            element_classes=["btn-primary", "download"],
        ), 1)
        add(ExploreFeatureCandidate(
            id="fake_premium", url=f"https://{dom}/upgrade?plan=vip", text="Upgrade to Premium Fast Download",
            host=dom, dom_region="main", base_score=42.0, bbox_width=250.0, bbox_height=56.0, above_fold=True,
        ), 0)
    elif arch == "countdown_post_locker":
        # Hard case: unlocked POST button has modest base_score while premium upsell / sidebar cover scores higher.
        add(ExploreFeatureCandidate(
            id="post_unlock", url=f"https://{dom}/download/create", text="Create Download Link",
            host=dom, tag="button", method="POST", dom_region="main",
            base_score=float(rng.randint(36, 56)), bbox_width=240.0, bbox_height=56.0, above_fold=True,
            element_classes=["btn-success", "download-submit"],
            became_enabled=True, hop_index=rng.randint(1, 3),
        ), 1)
        add(ExploreFeatureCandidate(
            id="premium_trap", url=f"https://{dom}/upgrade?plan=fast", text="Upgrade to Premium Fast Download",
            host=dom, dom_region="main", base_score=float(rng.randint(60, 74)),
            bbox_width=250.0, bbox_height=56.0, above_fold=True,
        ), 0)
        add(ExploreFeatureCandidate(
            id="disabled_wait", url="", text="Please wait...", host=dom, tag="button",
            dom_region="main", base_score=25.0, bbox_width=180.0, bbox_height=44.0, above_fold=True, is_disabled=True,
        ), 0)
    else:  # waf_multi_mirror_hub
        for part in (1, 2):
            add(ExploreFeatureCandidate(
                id=f"mirror_p{part}", url=f"https://{term_host}/file/{entry.id}.part{part}.rar",
                text=f"{title} Part {part} ({term_host})", host=term_host,
                filename_hint=f"{entry.id}.part{part}.rar", file_kind="archives",
                dom_region="main", is_known_hoster=True, size_hint="2.0 GB",
                base_score=float(rng.randint(82, 95)),
                bbox_width=200.0, bbox_height=40.0, above_fold=True,
            ), 1)
        add(ExploreFeatureCandidate(
            id="bonus_doc", url=f"https://{dom}/faq.html", text="Installation Guide",
            host=dom, dom_region="main", base_score=22.0, bbox_width=140.0, bbox_height=28.0, above_fold=False,
        ), 0)

    return ctx, cands, labels


def _sigmoid(x: float) -> float:
    if x >= 0.0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def _fit_tree(
    rows: list[list[float]],
    grads: list[float],
    hess: list[float],
    indices: list[int],
    *,
    max_depth: int = 3,
    reg_lambda: float = 2.0,
    min_child_weight: float = 1.0,
) -> list[dict[str, Any]]:
    """Build a single CART regression tree minimizing second-order Newton loss."""
    nodes: list[dict[str, Any]] = []
    n_features = len(FEATURE_NAMES)

    def build(idxs: list[int], depth: int) -> int:
        node_idx = len(nodes)
        g_sum = sum(grads[i] for i in idxs)
        h_sum = sum(hess[i] for i in idxs)
        leaf_val = -g_sum / (h_sum + reg_lambda)
        nodes.append({"feature": -1, "threshold": 0.0, "left": -1, "right": -1, "value": round(leaf_val, 6)})

        if depth >= max_depth or len(idxs) < 4:
            return node_idx

        parent_gain = (g_sum * g_sum) / (h_sum + reg_lambda)
        best_gain = 1e-6
        best_feat = -1
        best_thresh = 0.0
        best_left: list[int] = []
        best_right: list[int] = []

        for f in range(n_features):
            vals = sorted({rows[i][f] for i in idxs})
            if len(vals) < 2:
                continue
            # Subsample candidate thresholds if many unique values
            if len(vals) > 16:
                step = max(1, len(vals) // 16)
                vals = vals[::step]
            for j in range(len(vals) - 1):
                thresh = 0.5 * (vals[j] + vals[j + 1])
                left_i = [i for i in idxs if rows[i][f] <= thresh]
                right_i = [i for i in idxs if rows[i][f] > thresh]
                if not left_i or not right_i:
                    continue
                hl = sum(hess[i] for i in left_i)
                hr = sum(hess[i] for i in right_i)
                if hl < min_child_weight or hr < min_child_weight:
                    continue
                gl = sum(grads[i] for i in left_i)
                gr = sum(hess[i] * 0.0 + grads[i] for i in right_i)
                gain = (gl * gl) / (hl + reg_lambda) + (gr * gr) / (hr + reg_lambda) - parent_gain
                if gain > best_gain:
                    best_gain = gain
                    best_feat = f
                    best_thresh = thresh
                    best_left = left_i
                    best_right = right_i

        if best_feat >= 0:
            left_child = build(best_left, depth + 1)
            right_child = build(best_right, depth + 1)
            nodes[node_idx] = {
                "feature": best_feat,
                "threshold": round(best_thresh, 6),
                "left": left_child,
                "right": right_child,
                "value": 0.0,
            }
        return node_idx

    build(indices, 0)
    return nodes


def _eval_tree(nodes: list[dict[str, Any]], feats: list[float]) -> float:
    idx = 0
    while 0 <= idx < len(nodes):
        node = nodes[idx]
        f = node["feature"]
        if f < 0:
            return float(node["value"])
        idx = node["left"] if feats[f] <= node["threshold"] else node["right"]
    return 0.0


def _review_path(path: Path) -> Path:
    return path.with_name(path.name.removesuffix(".explore.json") + ".review.json")


def _blank_review(digest: str) -> dict:
    return {
        "snapshot_sha256": digest,
        "reviewer": "",
        "task_id": "",
        "positive_indices": [],
        "negative_indices": [],
    }


def _create_review_template(snapshot: Path, audit: SplitAudit) -> None:
    if snapshot not in audit.allowed_paths:
        raise ValueError("Snapshot is ineligible or absent")
    template = _blank_review(audit.allowed_digests[snapshot])
    with _review_path(snapshot).open("x", encoding="utf-8") as output:
        json.dump(template, output, indent=2)
        output.write("\n")


def _reviewed_labels(review: dict, digest: str, count: int) -> list[int | None]:
    """Indices address the full original ordering, bound to exact file bytes."""
    if not isinstance(review, dict) or review.get("snapshot_sha256") != digest:
        raise ValueError("Invalid or stale snapshot review digest")
    for field in ("reviewer", "task_id"):
        if not isinstance(review.get(field), str) or not review[field].strip():
            raise ValueError(f"Missing review {field}")
    labels: list[int | None] = [None] * count
    for key, label in (("positive_indices", 1), ("negative_indices", 0)):
        indices = review.get(key)
        if not isinstance(indices, list):
            raise ValueError(f"Expected list for {key}")
        for idx in indices:
            if type(idx) is not int or not 0 <= idx < count or labels[idx] is not None:
                raise ValueError("Invalid or repeated review index")
            labels[idx] = label
    return labels


def _read_review(path: Path, audit: SplitAudit) -> list[int | None] | None:
    """Ignore a newly created blank template. Reject stale or incomplete edits."""
    sidecar = _review_path(path)
    if not sidecar.is_file():
        return None
    review = json.loads(sidecar.read_text(encoding="utf-8-sig"))
    digest = audit.allowed_digests[path]
    if review == _blank_review(digest):
        return None
    return _reviewed_labels(review, digest, len(audit.allowed_records[path]["elements"]))


def _load_real_train_snapshots(
    snapshots_dir: Path = DEFAULT_SNAPSHOTS_DIR,
    *,
    audit: SplitAudit | None = None,
    counts: Counter | None = None,
) -> list[tuple[ExploreFeaturePageContext, list[ExploreFeatureCandidate], list[int | None]]]:
    """Use explicit review pairs, retaining unknown candidates for feature context."""
    audit = audit if audit is not None else audit_snapshots(snapshots_dir)
    counts = counts if counts is not None else Counter()
    matcher = PluginIndexMatcher()
    pages = []
    for path in sorted(audit.allowed_paths):
        labels = _read_review(path, audit)
        if labels is None:
            counts["unreviewed"] += 1
            continue
        data = audit.allowed_records[path]
        raw_elems = data["elements"]
        if 1 not in labels or 0 not in labels:
            counts["without_reviewed_pair"] += 1
            continue
        ctx = ExploreFeaturePageContext(
            page_title=str(data.get("title") or ""),
            source_url=str(data.get("url") or ""),
        )
        cands = []
        for idx, el in enumerate(raw_elems):
            host = str(el.get("host") or "").lower().removeprefix("www.")
            cands.append(ExploreFeatureCandidate.from_mapping({
                **el,
                "id": str(el.get("id") or f"r{idx}"),
                "url": str(el.get("target_url") or ""),
                "host": host,
                "dom_region": el.get("dom_region") or ("aside" if el.get("is_chrome") else "main"),
                "base_score": float(el.get("score") or 0.0),
                "is_image": el.get("file_kind") == "pictures" or el.get("payload_role") == "page_media",
                "is_known_hoster": bool(matcher.match(host)[0]),
            }))
        counts["reviewed_groups"] += 1
        counts["reviewed_rows"] += len(labels) - labels.count(None)
        counts["context_only_rows"] += labels.count(None)
        pages.append((ctx, cands, labels))
    return pages


def _lambdarank_gradients(
    preds: list[float],
    targets: list[float],
    groups: list[list[int]],
    *,
    rank_weight: float = 0.65,
) -> tuple[list[float], list[float]]:
    """Hybrid LambdaRank (pairwise within-page |ΔNDCG|) + calibrated logistic gradients."""
    n = len(preds)
    grads = [(1.0 - rank_weight) * (_sigmoid(p) - y) for p, y in zip(preds, targets)]
    hess = [(1.0 - rank_weight) * max(_sigmoid(p) * (1.0 - _sigmoid(p)), 1e-4) for p in preds]

    for g_idxs in groups:
        pos_idxs = [i for i in g_idxs if targets[i] > 0.5]
        neg_idxs = [i for i in g_idxs if targets[i] <= 0.5]
        if not pos_idxs or not neg_idxs:
            continue
        # Rank positions sorted by descending predicted score for NDCG discounts.
        ranked = sorted(g_idxs, key=lambda i: preds[i], reverse=True)
        rank_of = {idx: r + 1 for r, idx in enumerate(ranked)}
        ideal_dcg = sum(1.0 / math.log2(r + 2.0) for r in range(len(pos_idxs)))
        if ideal_dcg <= 0.0:
            continue
        pair_scale = rank_weight / max(len(pos_idxs) * len(neg_idxs), 1)
        for pi in pos_idxs:
            disc_p = 1.0 / math.log2(rank_of[pi] + 1.0)
            for ni in neg_idxs:
                disc_n = 1.0 / math.log2(rank_of[ni] + 1.0)
                delta_ndcg = abs(disc_p - disc_n) / ideal_dcg
                if delta_ndcg < 1e-6:
                    delta_ndcg = 0.05 / ideal_dcg
                rho = _sigmoid(preds[ni] - preds[pi])
                lam = rho * delta_ndcg * pair_scale
                h_pair = max(rho * (1.0 - rho), 1e-4) * delta_ndcg * pair_scale
                grads[pi] -= lam
                grads[ni] += lam
                hess[pi] += h_pair
                hess[ni] += h_pair
    return grads, hess


def train_model(
    train_entries: list[CorpusEntry],
    *,
    n_trees: int = 28,
    max_depth: int = 3,
    learning_rate: float = 0.22,
    reg_lambda: float = 2.0,
    include_real_snapshots: bool = True,
    snapshots_dir: Path = DEFAULT_SNAPSHOTS_DIR,
) -> dict[str, Any]:
    rows: list[list[float]] = []
    targets: list[float] = []
    groups: list[list[int]] = []

    def _add_page(ctx: ExploreFeaturePageContext, cands: list[ExploreFeatureCandidate], labels: list[int | None]) -> None:
        feats_list = extract_page_features(cands, ctx)
        start = len(rows)
        for vec, lbl in zip(feats_list, labels, strict=True):
            if lbl is not None:
                rows.append(vec)
                targets.append(float(lbl))
        groups.append(list(range(start, len(rows))))

    audit = audit_snapshots(snapshots_dir)
    counts = Counter(reviewed_groups=0, synthetic_groups=0)
    for entry in train_entries:
        if entry.split != "train":
            raise ValueError("Only train entries are allowed")
        if entry.id in audit.blocked_train_ids or extract_root_domain(entry.domain) in audit.blocked_roots:
            counts["blocked_catalog_entries"] += 1
            continue
        ctx, cands, labels = _synthesize_labeled_page(entry)
        _add_page(ctx, cands, labels)
        counts["synthetic_groups"] += 1

    if include_real_snapshots:
        for ctx, cands, labels in _load_real_train_snapshots(snapshots_dir, audit=audit, counts=counts):
            _add_page(ctx, cands, labels)
        # Explicit pure-gallery vs real-download media contrast pairs so the model preserves
        # gallery image scoring when page_has_real_downloads=0 while suppressing page_media when 1.
        counts["synthetic_groups"] += 20
        for gi in range(10):
            g_ctx = ExploreFeaturePageContext(page_title=f"Gallery Set {gi}", source_url=f"https://gallery{gi}.example/set")
            _add_page(g_ctx, [
                ExploreFeatureCandidate(id=f"gp{gi}", url=f"https://cdn.gallery{gi}.example/full_{gi}.jpg", text=f"Gallery Set {gi} Full", host=f"cdn.gallery{gi}.example", filename_hint=f"full_{gi}.jpg", file_kind="pictures", dom_region="main", is_image=True, base_score=75.0, bbox_width=400.0, bbox_height=300.0, above_fold=True),
                ExploreFeatureCandidate(id=f"gn{gi}", url=f"https://gallery{gi}.example/", text="Home", host=f"gallery{gi}.example", dom_region="nav", base_score=5.0),
            ], [1, 0])
            d_ctx = ExploreFeaturePageContext(page_title=f"Release {gi}", source_url=f"https://rel{gi}.example/dl")
            _add_page(d_ctx, [
                ExploreFeatureCandidate(id=f"da{gi}", url=f"https://dl.rel{gi}.example/release_{gi}.zip", text=f"Download Release {gi}", host=f"dl.rel{gi}.example", filename_hint=f"release_{gi}.zip", file_kind="archives", dom_region="main", is_known_hoster=True, base_score=90.0, bbox_width=220.0, bbox_height=50.0, above_fold=True),
                ExploreFeatureCandidate(id=f"dp{gi}", url=f"https://cdn.rel{gi}.example/full_{gi}.jpg", text=f"Release {gi} Cover", host=f"cdn.rel{gi}.example", filename_hint=f"full_{gi}.jpg", file_kind="pictures", dom_region="main", is_image=True, base_score=75.0, bbox_width=400.0, bbox_height=300.0, above_fold=True),
            ], [1, 0])

    pos = sum(targets)
    neg = len(targets) - pos
    base_score = round(math.log(max(pos, 1.0) / max(neg, 1.0)), 6)
    preds = [base_score] * len(rows)
    all_indices = list(range(len(rows)))
    trees: list[dict[str, Any]] = []

    for _ in range(n_trees):
        grads, hess = _lambdarank_gradients(preds, targets, groups)
        nodes = _fit_tree(rows, grads, hess, all_indices, max_depth=max_depth, reg_lambda=reg_lambda)
        trees.append({"nodes": nodes})
        for i, vec in enumerate(rows):
            preds[i] += learning_rate * _eval_tree(nodes, vec)

    return {
        "version": 1,
        "training": {"counts": dict(counts), "split_audit": audit.summary()},
        "feature_names": list(FEATURE_NAMES),
        "base_score": base_score,
        "learning_rate": learning_rate,
        "trees": trees,
    }


def evaluate_model(model_dict: dict[str, Any], val_entries: list[CorpusEntry]) -> dict[str, float]:
    model = GbdtModel.from_dict(model_dict)
    total = 0
    gbdt_top1 = 0
    base_top1 = 0
    wrong_artwork = 0

    for entry in val_entries:
        ctx, cands, labels = _synthesize_labeled_page(entry)
        feats_list = extract_page_features(cands, ctx)
        gbdt_scores = [model.predict_raw(vec) for vec in feats_list]
        base_scores = [c.base_score for c in cands]

        best_gbdt_idx = max(range(len(cands)), key=lambda i: gbdt_scores[i])
        best_base_idx = max(range(len(cands)), key=lambda i: base_scores[i])
        total += 1
        if labels[best_gbdt_idx] == 1:
            gbdt_top1 += 1
        if labels[best_base_idx] == 1:
            base_top1 += 1
        if cands[best_gbdt_idx].is_image or cands[best_gbdt_idx].dom_region in ("aside", "nav", "footer"):
            wrong_artwork += 1

    return {
        "pages": float(total),
        "base_top1_acc": round(base_top1 / max(total, 1), 4),
        "gbdt_top1_acc": round(gbdt_top1 / max(total, 1), 4),
        "wrong_artwork_rate": round(wrong_artwork / max(total, 1), 4),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline Explore ranker experiment with synthetic smoke validation.")
    parser.add_argument("--trees", type=int, default=24)
    parser.add_argument("--depth", type=int, default=3)
    parser.add_argument("--lr", type=float, default=0.22)
    parser.add_argument("--out", type=Path, help="New experimental JSON file (default dry run)")
    parser.add_argument("--snapshots-dir", type=Path, default=DEFAULT_SNAPSHOTS_DIR)
    parser.add_argument("--review-template", help="Eligible snapshot filename under --snapshots-dir")
    args = parser.parse_args(argv)
    if args.review_template:
        if args.out:
            parser.error("Review creation and model export are separate operations")
        try:
            _create_review_template(args.snapshots_dir / args.review_template, audit_snapshots(args.snapshots_dir))
        except (OSError, ValueError):
            parser.error("Ineligible snapshot or review already exists")
        print("Created blank .review.json. Fill reviewer, task_id and zero-based candidate indices.")
        return 0

    train_entries = load_corpus(split="train")
    val_entries = load_corpus(split="val")
    if args.out and args.out.resolve() == DEFAULT_MODEL_OUT.resolve():
        parser.error("Direct export to the shipped model is disabled")
    if args.trees < 1 or args.depth < 1 or not math.isfinite(args.lr) or args.lr <= 0:
        parser.error("Require positive tree count, depth and finite learning rate")
    try:
        model_dict = train_model(train_entries, n_trees=args.trees, max_depth=args.depth,
                                 learning_rate=args.lr, snapshots_dir=args.snapshots_dir)
    except (ValueError, TypeError, OSError):
        parser.error("Invalid training input. Check split registry, snapshots and review digests/indices.")
    metrics = evaluate_model(model_dict, val_entries)

    print(f"Training inventory: {json.dumps(model_dict['training'])}")
    print(f"Synthetic smoke validation only: {json.dumps(metrics)}")
    if args.out:
        if not model_dict["training"]["counts"]["reviewed_groups"]:
            parser.error("Synthetic-only model export refused. Add eligible reviewed pairs.")
        try:
            encoded = json.dumps(model_dict, indent=2, allow_nan=False)
            with args.out.open("x", encoding="utf-8") as output:
                output.write(encoded + "\n")
        except (OSError, ValueError):
            parser.error("Export failed. Require finite model values and a writable new destination.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
