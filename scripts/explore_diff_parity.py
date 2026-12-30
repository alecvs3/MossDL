"""Full-row, full-field Python <-> Rust differential parity harness for Wave 7 Explore.

Validates:
1. All local HTML fixtures in `tests/fixtures/explore_html/manifest.json` (CI-safe, no network),
   verifying that every HTML-reading contextual rule and access/bot gate actually triggers.
2. Optionally all saved `ranking_gate` cases (`--suite gate` or `--suite all`).
3. Full-row, full-field equality between Python `rank_page_links` + gate detectors and Rust
   `transfer-core` (`explore_rank_page`, added in Phase 3) on every returned `MatrixElement`.

Usage:
  python scripts/explore_diff_parity.py --suite fixtures --mode self-check
  python scripts/explore_diff_parity.py --suite all --mode self-check
  python scripts/explore_diff_parity.py --suite all --mode diff
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES_DIR = ROOT / "tests" / "fixtures" / "explore_html"
FIXTURES_MANIFEST = FIXTURES_DIR / "manifest.json"

ROW_FIELDS: tuple[str, ...] = (
    "tag",
    "text",
    "target_url",
    "host",
    "method",
    "score",
    "category",
    "is_best",
    "is_chrome",
    "payload_role",
    "file_kind",
    "filename_hint",
    "size_hint",
    "package_name",
    "logical_group_id",
    "mirror_host",
    "is_multipart",
    "multipart_part",
    "multipart_total",
    "multipart_format",
    "group_path",
    "followable",
    "unfollowable_reason",
    "dom_region",
    "dom_order",
    "mirrors",
)


def _canonical_mirrors(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(raw, list):
        return out
    for m in raw:
        if isinstance(m, dict):
            out.append({
                "host": str(m.get("host") or ""),
                "url": str(m.get("url") or ""),
                "text": " ".join(str(m.get("text") or "").split()),
            })
    return out


def canonical_row(elem: dict[str, Any]) -> dict[str, Any]:
    """Project a MatrixElement dict into a deterministic, full-field parity record."""
    row: dict[str, Any] = {}
    for field in ROW_FIELDS:
        val = elem.get(field)
        if field == "text":
            row[field] = " ".join(str(val or "").split())
        elif field == "group_path":
            row[field] = [str(x) for x in (val or [])]
        elif field == "mirrors":
            row[field] = _canonical_mirrors(val)
        elif field in ("score", "multipart_part", "multipart_total", "dom_order"):
            row[field] = int(val) if val is not None else 0
        elif field in ("is_best", "is_chrome", "is_multipart", "followable"):
            row[field] = bool(val)
        else:
            row[field] = "" if val is None else str(val)
    return row


def load_fixture_cases() -> list[dict[str, Any]]:
    manifest = json.loads(FIXTURES_MANIFEST.read_text(encoding="utf-8"))
    out: list[dict[str, Any]] = []
    for entry in manifest["cases"]:
        case = dict(entry)
        case["html_path"] = str(FIXTURES_DIR / entry["html"])
        out.append(case)
    return out


def load_gate_cases() -> list[dict[str, Any]]:
    from benchmark.explore_corpus import ranking_gate

    cases, _, _ = ranking_gate.load_cases()
    out: list[dict[str, Any]] = []
    for c in cases:
        item = dict(c)
        if "html" in item:
            item["html_path"] = item["html"]
        out.append(item)
    return out


def _pretend_device(system: str, chip: str) -> None:
    if importlib.util.find_spec("engine.explore_systems"):
        importlib.import_module("engine.explore_systems").this_computer = lambda: (system, chip)


def _device_of(case: dict[str, Any]) -> tuple[str, str]:
    from benchmark.explore_corpus.ranking_gate import PLATFORMS, WINDOWS

    name = case.get("platform") or ("mac" if case.get("mac") else "")
    return PLATFORMS[name] if name else WINDOWS


def eval_python(case: dict[str, Any]) -> dict[str, Any]:
    """Run Python's exact rank_page_links + gate + bot + password_hints pipeline."""
    from engine import explore_likely, explore_orchestrator as explore
    from engine.dom_cleaner import CleanedElement
    from engine.password_hints import extract_password_hints
    from engine.rust_session import session

    if not session().available():
        raise RuntimeError("transfer-core binary is required for parity evaluation")
    system, chip = _device_of(case)
    device = {"system": system, "chip": chip}
    _pretend_device(system, chip)
    explore.star_likely = lambda items, url, **kw: explore_likely.star_likely(
        items, url, lambda params: explore_likely.ask_rust({**params, **device}), **kw
    )

    if "html_path" in case:
        html = Path(case["html_path"]).read_text(encoding="utf-8")
        url = case["url"]
        cleaner = explore._parse_html(html, url)
        has_html = True
    else:
        page = json.loads(Path(case["recorded"]).read_text(encoding="utf-8"))
        html, url = "", page["url"]
        has_html = False

        class _Recorded:
            mirror_rows: list[Any] = []

            def __init__(self, rec: dict[str, Any]) -> None:
                self.page_title = rec.get("title") or ""
                self.elements = []
                for link in rec["cands"]:
                    href = link.get("raw_href") or ""
                    if isinstance(href, dict):
                        href = href.get("baseVal") or ""
                    self.elements.append(
                        CleanedElement(
                            tag=link.get("tag") or "a",
                            text=link.get("text") or "",
                            target_url=urljoin(rec["url"], str(href)) if href else "",
                            element_classes=list(link.get("element_classes") or []),
                            dom_region=link.get("dom_region") or "",
                            section_heading=link.get("heading") or "",
                        )
                    )

        cleaner = _Recorded(page)

    items, mirror_rows = explore.rank_page_links(cleaner, html, url, contextual=True)
    bot_signals = sorted(set(explore.detect_bot_protection(200, {}, html, cleaner))) if has_html else []
    gate_type, gate_reason = (
        explore._evaluate_page_gate(
            cleaner,
            html,
            url,
            200,
            used_headless=True,
            static_signals=bot_signals,
        )
        if has_html
        else (None, None)
    )
    pw_hints = extract_password_hints(html) if has_html else []

    return {
        "id": case["id"],
        "url": url,
        "has_html": has_html,
        "gate_type": gate_type,
        "gate_reason": gate_reason,
        "bot_signals": bot_signals,
        "password_hints": pw_hints,
        "mirror_rows": int(mirror_rows),
        "rows": [canonical_row(item.to_dict()) for item in items],
    }


def eval_rust(case: dict[str, Any]) -> dict[str, Any]:
    """Run Rust transfer-core's batched `explore_rank_page` RPC (added in Phase 3)."""
    from engine.rust_session import session

    core = session()
    if not core.available():
        raise RuntimeError("transfer-core binary is required")
    system, chip = _device_of(case)
    if "html_path" in case:
        payload = {
            "url": case["url"],
            "html": Path(case["html_path"]).read_text(encoding="utf-8"),
            "system": system,
            "chip": chip,
        }
    else:
        page = json.loads(Path(case["recorded"]).read_text(encoding="utf-8"))
        payload = {
            "url": page["url"],
            "title": page.get("title") or "",
            "recorded_cands": page["cands"],
            "system": system,
            "chip": chip,
        }
    result, _ = core.request("explore_rank_page", payload, timeout=15.0)
    return {
        "id": case["id"],
        "url": result.get("url") or payload["url"],
        "has_html": "html_path" in case,
        "gate_type": result.get("gate_type"),
        "gate_reason": result.get("gate_reason"),
        "bot_signals": sorted(set(result.get("bot_signals") or [])),
        "password_hints": list(result.get("password_hints") or []),
        "mirror_rows": int(result.get("mirror_rows") or 0),
        "rows": [canonical_row(elem) for elem in (result.get("elements") or [])],
    }


def check_fixture_expectations(case: dict[str, Any], out: dict[str, Any]) -> list[str]:
    """Ensure a fixture genuinely triggers its intended rule or gate on the engine."""
    errs: list[str] = []
    cid = case["id"]
    rows = out["rows"]
    non_chrome = [r for r in rows if not r["is_chrome"]]

    if "expect_gate" in case and out["gate_type"] != case["expect_gate"]:
        errs.append(f"{cid}: expected gate_type={case['expect_gate']!r}, got {out['gate_type']!r}")
    if tok := case.get("expect_unfollowable_contains"):
        if not any(tok.lower() in r["unfollowable_reason"].lower() and not r["followable"] for r in rows):
            errs.append(f"{cid}: no unfollowable row containing {tok!r}")
    if hosts := case.get("expect_top_host_in"):
        top = non_chrome[0] if non_chrome else None
        got_host = (top["mirror_host"] or top["host"]) if top else ""
        if got_host not in hosts:
            errs.append(f"{cid}: expected top host in {hosts}, got {got_host!r} (top={top['text'] if top else None!r})")
    if fmt := case.get("expect_multipart_format"):
        if not any(r["multipart_format"] == fmt for r in rows):
            errs.append(f"{cid}: no row with multipart_format={fmt!r}")
    if sub := case.get("expect_top_url_contains"):
        top = non_chrome[0] if non_chrome else None
        if not top or sub.lower() not in top["target_url"].lower():
            errs.append(f"{cid}: expected top url containing {sub!r}, got {top['target_url'] if top else None!r}")
    if sub := case.get("expect_top_text_contains"):
        top = non_chrome[0] if non_chrome else None
        if not top or sub.lower() not in top["text"].lower():
            errs.append(f"{cid}: expected top text containing {sub!r}, got {top['text'] if top else None!r}")
    if sub := case.get("expect_has_text_contains"):
        if not any(sub.lower() in r["text"].lower() for r in rows):
            errs.append(f"{cid}: no row text containing {sub!r}")
    if hint := case.get("expect_password_hint"):
        if hint not in out["password_hints"]:
            errs.append(f"{cid}: expected password hint {hint!r}, got {out['password_hints']!r}")
    if case.get("expect_rule") == "password_hints_cf":
        cf_rows = [r for r in rows if "/cdn-cgi/" in r["target_url"]]
        if any(r["score"] != 0 or not r["is_chrome"] or r["followable"] for r in cf_rows):
            errs.append(f"{cid}: cloudflare utility link was not zeroed/chrome-marked")
    if case.get("expect_rule") == "background_video":
        vid_rows = [r for r in rows if "ambient-hero-loop.mp4" in r["target_url"]]
        if any(r["score"] > 35 or r["is_best"] or r["payload_role"] != "page_media" for r in vid_rows):
            errs.append(f"{cid}: background video was not demoted to page_media <= 35: {vid_rows}")
    if case.get("expect_rule") == "choice_panels":
        if not any("- Free Mirrors" in r["text"] for r in rows):
            errs.append(f"{cid}: choice_panels did not attach '- Free Mirrors' label to panel links")
        vip_btns = [r for r in rows if r["tag"] == "button" and "VIP" in r["text"]]
        if any(r["score"] >= 50 for r in vip_btns):
            errs.append(f"{cid}: disabled VIP choice button was promoted: {vip_btns}")
    return errs


def diff_outputs(py_out: dict[str, Any], rs_out: dict[str, Any]) -> list[str]:
    """Full-row, full-field structural comparison between Python and Rust outputs."""
    diffs: list[str] = []
    cid = py_out["id"]
    for key in ("gate_type", "bot_signals", "password_hints", "mirror_rows"):
        if py_out[key] != rs_out[key]:
            diffs.append(f"{cid} [{key}]: py={py_out[key]!r} vs rs={rs_out[key]!r}")
    py_rows, rs_rows = py_out["rows"], rs_out["rows"]
    if len(py_rows) != len(rs_rows):
        diffs.append(f"{cid} [row_count]: py={len(py_rows)} vs rs={len(rs_rows)}")
    for idx, (pr, rr) in enumerate(zip(py_rows, rs_rows)):
        for field in ROW_FIELDS:
            if pr[field] != rr[field]:
                diffs.append(
                    f"{cid} [row {idx} {pr['target_url'][:60]!r} .{field}]: py={pr[field]!r} vs rs={rr[field]!r}"
                )
                if len(diffs) >= 40:
                    return diffs
    return diffs


def _run_case_tuple(args: tuple[dict[str, Any], str]) -> tuple[str, list[str], list[str], dict[str, int]]:
    case, mode = args
    py_out = eval_python(case)
    expect_errs = check_fixture_expectations(case, py_out) if case["id"].startswith("fixture/") else []
    if mode == "self-check":
        cmp_errs = diff_outputs(py_out, py_out)
    else:
        rs_out = eval_rust(case)
        cmp_errs = diff_outputs(py_out, rs_out)
    stats = {
        "rows": len(py_out["rows"]),
        "has_html": int(py_out["has_html"]),
        "gated": int(py_out["gate_type"] is not None),
    }
    return case["id"], expect_errs, cmp_errs, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", choices=("fixtures", "gate", "all"), default="fixtures")
    parser.add_argument("--mode", choices=("self-check", "diff"), default="self-check")
    parser.add_argument("--workers", type=int, default=min(6, max(1, (os.cpu_count() or 2) // 2)))
    parser.add_argument("--json-out", default="")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    todo: list[dict[str, Any]] = []
    if args.suite in ("fixtures", "all"):
        todo.extend(load_fixture_cases())
    if args.suite in ("gate", "all"):
        todo.extend(load_gate_cases())
    if not todo:
        print("No cases loaded.")
        return 1

    t0 = time.perf_counter()
    if len(todo) <= 20 or args.workers <= 1:
        results = [_run_case_tuple((c, args.mode)) for c in todo]
    else:
        with ProcessPoolExecutor(args.workers) as pool:
            results = list(pool.map(_run_case_tuple, [(c, args.mode) for c in todo], chunksize=8))

    expect_failures: list[str] = []
    diff_failures: list[str] = []
    total_rows = total_html = total_gated = 0
    for _cid, exp_errs, cmp_errs, stats in results:
        expect_failures.extend(exp_errs)
        diff_failures.extend(cmp_errs)
        total_rows += stats["rows"]
        total_html += stats["has_html"]
        total_gated += stats["gated"]

    elapsed = time.perf_counter() - t0
    print(
        f"explore_diff_parity ({args.suite}/{args.mode}): {len(results)} cases "
        f"({total_html} full HTML, {total_gated} gated, {total_rows} rows) in {elapsed:.1f}s"
    )
    print(f"  fixture expectations failed: {len(expect_failures)}")
    for line in expect_failures[:30]:
        print(f"    ! {line}")
    print(f"  field diffs: {len(diff_failures)}")
    for line in diff_failures[:30]:
        print(f"    ! {line}")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(
                {
                    "suite": args.suite,
                    "mode": args.mode,
                    "cases": len(results),
                    "full_html": total_html,
                    "gated": total_gated,
                    "rows": total_rows,
                    "expect_failures": expect_failures,
                    "diff_failures": diff_failures,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    return 1 if (expect_failures or diff_failures) else 0


if __name__ == "__main__":
    raise SystemExit(main())
