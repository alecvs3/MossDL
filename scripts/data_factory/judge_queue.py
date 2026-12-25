"""Agent-in-the-Loop Set-of-Mark batch exporter & verdict ingester (zero external API keys).

Exports compact batches (`manifest.json` + numbered Set-of-Mark bounding-box screenshots)
for Antigravity / parallel subagents to judge directly via `read_file`, then validates and
ingests structured JSON verdicts back into `.data_factory/index.sqlite`.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from . import CAPTCHA_VENDORS, DEFAULT_FACTORY_DIR, DOWNLOAD_METHODS, PAGE_STATES, V1_QUOTA_TARGETS
from .store import DataFactoryStore

_TAG_STRIP_RE = re.compile(r"<(?:script|style)\b[\s\S]*?</(?:script|style)>|<[^>]+>", re.I)


def _visible_text_excerpt(html: str, limit: int = 800) -> str:
    if not html:
        return ""
    txt = _TAG_STRIP_RE.sub(" ", html[:80_000])
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:limit]


def _render_set_of_mark(src_path: Path, dst_path: Path, candidates: list[dict[str, Any]], max_boxes: int = 30) -> bool:
    """Draw numbered [1..N] bounding boxes over a screenshot using Pillow when bbox coords exist."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return False
    if not src_path.is_file():
        return False
    with Image.open(src_path) as im:
        img = im.convert("RGB")
        draw = ImageDraw.Draw(img)
        w, h = img.size
        drawn = 0
        for idx, c in enumerate(candidates[:max_boxes], 1):
            bw = float(c.get("bbox_width") or 0.0)
            bh = float(c.get("bbox_height") or 0.0)
            bt = c.get("bbox_top")
            bl = c.get("bbox_left", 8.0)
            if bw <= 4 or bh <= 4 or bt is None:
                continue
            x0 = max(0, min(w - 2, int(float(bl))))
            y0 = max(0, min(h - 2, int(float(bt))))
            x1 = max(x0 + 2, min(w - 1, int(x0 + bw)))
            y1 = max(y0 + 2, min(h - 1, int(y0 + bh)))
            draw.rectangle([x0, y0, x1, y1], outline=(235, 64, 52), width=2)
            tag_box = [x0, max(0, y0 - 14), min(w - 1, x0 + 26), max(14, y0)]
            draw.rectangle(tag_box, fill=(235, 64, 52))
            draw.text((tag_box[0] + 3, tag_box[1] + 1), str(idx), fill=(255, 255, 255))
            drawn += 1
        img.save(dst_path, format="PNG")
    return drawn > 0


def _restrict_review(conn: sqlite3.Connection) -> None:
    """Exclude complete connected components touching a protected assignment."""
    from benchmark.explore_corpus.split_audit import audit_snapshots

    blocked = audit_snapshots().blocked_roots
    conn.execute("CREATE TEMP TABLE protected_roots(root TEXT PRIMARY KEY)")
    conn.executemany("INSERT INTO protected_roots VALUES (?)", ((root,) for root in blocked))
    # Include v2's old raw snapshot copies in quarantine. Their assigned split
    # was derived from a hash rather than inherited from the source catalog.
    conn.execute("""
        CREATE TEMP TABLE excluded AS
        WITH RECURSIVE protected(bundle_id, root_domain, template_cluster) AS (
            SELECT bundle_id, root_domain, template_cluster FROM bundles
            WHERE split != 'train' OR root_domain = '' OR source_engine = 'corpus_snapshot_import'
               OR root_domain IN (SELECT root FROM protected_roots)
            UNION
            SELECT b.bundle_id, b.root_domain, b.template_cluster
            FROM bundles b JOIN protected p ON b.root_domain = p.root_domain
               OR (b.template_cluster != '' AND b.template_cluster = p.template_cluster)
        ) SELECT bundle_id FROM protected
    """)


def export_judge_batch(
    store: DataFactoryStore,
    *,
    limit: int = 20,
    strategy: str = "uncertainty",
) -> dict[str, Any]:
    """Select highest-value unjudged bundles and write an Agent-ready batch folder."""
    with store._connect() as conn:
        _restrict_review(conn)
        order = (
            "COALESCE(l.confidence, 0.0) ASC, b.has_screenshot DESC, b.has_trajectory DESC, b.created_at DESC"
            if strategy == "uncertainty"
            else "b.has_screenshot DESC, b.has_trajectory DESC, b.created_at DESC"
        )
        rows = conn.execute(
            f"""
            SELECT b.bundle_id
            FROM bundles b
            LEFT JOIN labels l ON l.bundle_id = b.bundle_id AND l.label_source IN ('weak_oracle', 'corpus_manifest_prior')
            WHERE b.bundle_id NOT IN (SELECT bundle_id FROM excluded) AND NOT EXISTS (
                SELECT 1 FROM labels aj WHERE aj.bundle_id = b.bundle_id AND aj.label_source = 'agent_judge'
            )
            GROUP BY b.bundle_id
            ORDER BY {order}
            LIMIT ?
            """,
            (max(1, min(limit, 100)),),
        ).fetchall()

    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    batch_id = f"batch_{ts}_{uuid.uuid4().hex}"
    bdir = store.batches_dir / batch_id
    bdir.mkdir(parents=True, exist_ok=True)

    items: list[dict[str, Any]] = []
    bundle_ids: list[str] = []
    for r in rows:
        bid = str(r["bundle_id"])
        bundle_ids.append(bid)
        art = store.load_bundle_artifacts(bid)
        cands_compact: list[dict[str, Any]] = []
        for idx, c in enumerate(art["candidates"], 1):
            cands_compact.append({
                "som_id": idx,
                "id": c.get("id") or f"c{idx}",
                "tag": c.get("tag"),
                "text": str(c.get("text") or "")[:90],
                "region": c.get("dom_region"),
                "disabled": bool(c.get("disabled", False)),
            })
        som_image: str | None = None
        if art["screenshot_path"]:
            dst_ss = bdir / f"{bid}_som.png"
            _render_set_of_mark(Path(art["screenshot_path"]), dst_ss, art["candidates"])
            if dst_ss.is_file():
                som_image = str(dst_ss)
        items.append({
            "bundle_id": bid,
            "domain": art["row"]["domain"],
            "split": art["row"]["split"],
            "network": {
                "status": art["row"]["http_status"],
                "ads_blocked": art["row"]["ads_blocked"],
                "popups_blocked": art["row"]["popups_blocked"],
                "title": art["network"].get("title"),
            },
            "text_excerpt": _visible_text_excerpt(art["html"]),
            "candidates": cands_compact,
            "som_screenshot": som_image,
        })

    manifest = {
        "batch_id": batch_id,
        "strategy": strategy,
        "valid_page_states": list(PAGE_STATES),
        "valid_captcha_vendors": list(CAPTCHA_VENDORS),
        "valid_download_methods": list(DOWNLOAD_METHODS),
        "verdict_schema": {
            "batch_id": batch_id,
            "verdicts": [
                {
                    "bundle_id": "<bundle_id>",
                    "page_state": "<one of valid_page_states>",
                    "secondary_states": [],
                    "captcha_vendor": "none",
                    "download_method": "<one of valid_download_methods>",
                    "best_action_ids": [],
                    "decoy_button_ids": [],
                    "confidence": 0.95,
                    "reasoning": "<concise justification>",
                    "suggested_feature": "<optional generalizable structural feature>",
                }
            ],
        },
        "items": items,
    }
    manifest_path = bdir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    with store._connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO judge_batches (batch_id, strategy, bundle_ids_json, status, created_at) VALUES (?, ?, ?, 'exported', ?)",
            (batch_id, strategy, json.dumps(bundle_ids), time.time()),
        )
    return {"batch_id": batch_id, "count": len(items), "manifest_path": str(manifest_path)}


def ingest_verdicts(store: DataFactoryStore, verdicts_path: Path) -> dict[str, Any]:
    """Validate and ingest Agent-Judge verdicts into `.data_factory/index.sqlite`."""
    payload = json.loads(verdicts_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("verdicts"), list):
        raise ValueError("Expected an exported batch with verdicts")
    verdicts = payload["verdicts"]
    batch_id = payload.get("batch_id")

    if not isinstance(batch_id, str) or not batch_id:
        raise ValueError("An exported batch_id is required")
    with store._connect() as conn:
        _restrict_review(conn)
        batch = conn.execute(
            "SELECT bundle_ids_json FROM judge_batches WHERE batch_id=? AND status='exported'",
            (batch_id,),
        ).fetchone()
        if batch is None:
            raise ValueError("Unknown or closed batch")
        eligible = set(json.loads(batch[0])) - {r[0] for r in conn.execute("SELECT bundle_id FROM excluded")}
        if any(not isinstance(v, dict) or not isinstance(v.get("bundle_id"), str) for v in verdicts):
            raise ValueError("Invalid batch member")
        ids = [v["bundle_id"] for v in verdicts]
        if not ids or len(set(ids)) != len(ids) or not set(ids) <= eligible:
            raise ValueError("Ineligible, missing or duplicate batch member")

    ingested = 0
    disagreements: list[dict[str, Any]] = []
    suggested_features: list[str] = []

    for v in verdicts:
        bid = str(v["bundle_id"])
        state = str(v["page_state"])
        vendor = str(v.get("captcha_vendor") or "none")
        method = str(v.get("download_method") or "none_dead")
        if state not in PAGE_STATES:
            raise ValueError(f"{bid}: invalid page_state {state!r}")
        if vendor not in CAPTCHA_VENDORS:
            raise ValueError(f"{bid}: invalid captcha_vendor {vendor!r}")
        if method not in DOWNLOAD_METHODS:
            raise ValueError(f"{bid}: invalid download_method {method!r}")

        with store._connect() as conn:
            prev = conn.execute(
                "SELECT page_state FROM labels WHERE bundle_id = ? AND label_source = 'weak_oracle'",
                (bid,),
            ).fetchone()
        if prev and prev["page_state"] != state:
            disagreements.append({"bundle_id": bid, "weak_oracle": prev["page_state"], "agent_judge": state})

        store.upsert_label(
            bundle_id=bid,
            label_source="agent_judge",
            page_state=state,
            secondary_states=[s for s in (v.get("secondary_states") or []) if s in PAGE_STATES],
            captcha_vendor=vendor,
            download_method=method,
            best_action_ids=[str(x) for x in (v.get("best_action_ids") or [])],
            decoy_button_ids=[str(x) for x in (v.get("decoy_button_ids") or [])],
            confidence=float(v.get("confidence", 0.9)),
            reasoning=str(v.get("reasoning") or ""),
            suggested_feature=str(v.get("suggested_feature") or ""),
        )
        sf = str(v.get("suggested_feature") or "").strip()
        if sf:
            suggested_features.append(sf)
        ingested += 1

    if batch_id:
        with store._connect() as conn:
            conn.execute(
                "UPDATE judge_batches SET status = 'ingested', ingested_at = ? WHERE batch_id = ?",
                (time.time(), str(batch_id)),
            )

    return {
        "batch_id": batch_id,
        "ingested": ingested,
        "disagreement_count": len(disagreements),
        "disagreements": disagreements[:20],
        "suggested_features": suggested_features[:20],
    }


def status_report(store: DataFactoryStore) -> dict[str, Any]:
    st = store.stats()
    with store._connect() as conn:
        _restrict_review(conn)
        st["excluded_from_review"] = conn.execute("SELECT COUNT(*) FROM excluded").fetchone()[0]
        judged = conn.execute(
            "SELECT COUNT(DISTINCT bundle_id) FROM labels WHERE label_source='agent_judge' "
            "AND bundle_id NOT IN (SELECT bundle_id FROM excluded)"
        ).fetchone()[0]
        judged_by_state = dict(
            conn.execute("SELECT page_state, COUNT(*) FROM labels WHERE label_source = 'agent_judge' AND bundle_id NOT IN (SELECT bundle_id FROM excluded) GROUP BY page_state").fetchall()
        )
    quota_progress = {
        k: {"judged": judged_by_state.get(k, 0), "weak_or_total": st["labels_by_state"].get(k, 0), "v1_target": tgt}
        for k, tgt in V1_QUOTA_TARGETS.items()
    }
    return {"summary": st, "agent_judged_total": judged, "v1_quota_progress": quota_progress}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Agent-in-the-Loop Set-of-Mark judge queue.")
    parser.add_argument("--factory-dir", type=Path, default=DEFAULT_FACTORY_DIR)
    sub = parser.add_subparsers(dest="cmd", required=True)
    exp = sub.add_parser("export")
    exp.add_argument("--limit", type=int, default=20)
    exp.add_argument("--strategy", choices=("uncertainty", "recent"), default="uncertainty")
    ing = sub.add_parser("ingest")
    ing.add_argument("verdicts_json", type=Path)
    sub.add_parser("status")
    args = parser.parse_args(argv)

    st = DataFactoryStore(args.factory_dir)
    if args.cmd == "export":
        out = export_judge_batch(st, limit=args.limit, strategy=args.strategy)
    elif args.cmd == "ingest":
        out = ingest_verdicts(st, args.verdicts_json)
    else:
        out = status_report(st)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
