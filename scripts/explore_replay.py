"""Offline Explore lifecycle trace inspector and mock-engine replay CLI.

Reads temporary dev-build traces from `<dev_data_dir>/logs/explore_traces/`
and replays saved HTML/candidate snapshots through MossDL's exact DomCleaner,
ElementScorer, rank_page_links, and button_follower.pick() — completely offline.

Usage:
  python scripts/explore_replay.py list
  python scripts/explore_replay.py inspect [latest|<trace_id>]
  python scripts/explore_replay.py replay [latest|<trace_id>|<path.html>] [--step N] [--no-rust] [--url URL] [--json]
  python scripts/explore_replay.py clear
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def default_trace_root(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env_dir = os.environ.get("MOSSDL_EXPLORE_TRACE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "ai.transfer.manager-dev"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "ai.transfer.manager-dev"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "ai.transfer.manager-dev"
    return base / "logs" / "explore_traces"


def list_trace_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    dirs = [p for p in root.iterdir() if p.is_dir() and (p / "trace.json").is_file()]
    dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return dirs


def resolve_trace_dir(root: Path, target: str) -> Path:
    p = Path(target)
    if p.is_dir() and (p / "trace.json").is_file():
        return p
    dirs = list_trace_dirs(root)
    if not dirs:
        raise SystemExit(f"No Explore traces found in {root}")
    if target in ("latest", "last", ""):
        return dirs[0]
    for d in dirs:
        if d.name == target or target in d.name:
            return d
    raise SystemExit(f"Trace '{target}' not found in {root}")


def load_manifest(trace_dir: Path) -> dict[str, Any]:
    return json.loads((trace_dir / "trace.json").read_text(encoding="utf-8"))


def replay_html(html: str, url: str, *, use_rust: bool = True) -> dict[str, Any]:
    from engine.dom_cleaner import DomCleaner
    from engine.element_scorer import ElementScorer
    from engine.explore_orchestrator import _ranked_diagnostics, rank_page_links
    from engine.password_hints import extract_password_hints

    cleaner = DomCleaner(base_url=url, use_rust=use_rust)
    cleaner.feed(html)
    cleaner.close()
    if use_rust:
        scored, mirror_rows = rank_page_links(cleaner, html, url, original_url=url, contextual=True)
    else:
        scored = ElementScorer.score_all(cleaner.elements, source_url=url, page_title=cleaner.page_title or "", use_rust=False)
        mirror_rows = 0
    best = next((e for e in scored if getattr(e, "is_best", False)), None)
    diag = _ranked_diagnostics(cleaner, scored, html, url)
    top = [
        {
            "id": e.id,
            "tag": e.tag,
            "text": (e.text or "")[:80],
            "host": e.mirror_host or e.host,
            "score": e.score,
            "category": e.category,
            "file_kind": e.file_kind,
            "payload_role": getattr(e, "payload_role", ""),
            "is_best": bool(getattr(e, "is_best", False)),
            "is_chrome": bool(getattr(e, "is_chrome", False)),
        }
        for e in sorted(scored, key=lambda x: x.score, reverse=True)[:10]
    ]
    return {
        "url": url,
        "page_title": (cleaner.page_title or "")[:120],
        "total_elements": len(scored),
        "declared_mirror_rows": mirror_rows,
        "high_utility": sum(1 for e in scored if e.category == "high_utility"),
        "chrome_demoted": sum(1 for e in scored if getattr(e, "is_chrome", False)),
        "winner": (best.package_name or best.filename_hint or best.text) if best else None,
        "winner_host": (best.mirror_host or best.host) if best else None,
        "password_hints_count": len(extract_password_hints(html)),
        "top_candidates": top,
        "diagnostics": diag,
    }


def replay_candidates(candidates: list[dict[str, Any]], url: str, button_hint: dict[str, Any] | None = None) -> dict[str, Any]:
    from engine.button_follower import _match_hint, pick

    hint_choice = _match_hint(candidates, button_hint, set(), set()) if button_hint else None
    picked, rejected = pick(candidates, url, set(), set())
    return {
        "candidates_count": len(candidates),
        "hint_choice": hint_choice,
        "picked": picked,
        "rejected_count": len(rejected),
        "rejected_top": rejected[:10],
    }


def cmd_list(root: Path, limit: int) -> int:
    dirs = list_trace_dirs(root)
    if not dirs:
        print(f"No Explore traces in {root}")
        return 0
    for d in dirs[:limit]:
        m = load_manifest(d)
        summ = m.get("summary") or {}
        extra = summ.get("winner") or summ.get("filename") or summ.get("plugin_provider") or summ.get("gate_type") or summ.get("error") or ""
        print(f"{d.name}  [{m.get('kind', '?'):6s}]  {m.get('outcome', '?'):14s}  steps={len(m.get('steps') or []):2d}  {m.get('start_url', '')[:70]}  {str(extra)[:40]}")
    return 0


def cmd_inspect(trace_dir: Path) -> int:
    m = load_manifest(trace_dir)
    print(f"=== {m.get('trace_id')} ({m.get('kind')}) ===")
    print(f"Start:   {m.get('start_url')}")
    print(f"Final:   {m.get('final_url')}")
    print(f"Outcome: {m.get('outcome')}  Started: {m.get('started_at')}  Finished: {m.get('finished_at')}")
    if m.get("summary"):
        print(f"Summary: {json.dumps(m['summary'], ensure_ascii=False)}")
    for step in m.get("steps") or []:
        print(f"\n--- Step {step['step']:02d}: {step.get('stage')} ---")
        print(f"  URL:   {step.get('url')}")
        if step.get("title"):
            print(f"  Title: {step.get('title')}")
        if step.get("meta"):
            print(f"  Meta:  {json.dumps(step['meta'], ensure_ascii=False)}")
        if step.get("selected"):
            print(f"  Picked: {json.dumps(step['selected'], ensure_ascii=False)}")
        if step.get("rejected_count"):
            print(f"  Rejected ({step['rejected_count']}): {json.dumps(step.get('rejected_sample', [])[:5], ensure_ascii=False)}")
        files = [f"{k}={step[k]}" for k in ("html_file", "elements_file", "candidates_file") if step.get(k)]
        if files:
            print(f"  Files: {', '.join(files)}")
    return 0


def cmd_replay(root: Path, target: str, *, step_filter: int | None, use_rust: bool, explicit_url: str, as_json: bool) -> int:
    p = Path(target)
    if p.is_file() and p.suffix.lower() in {".html", ".htm"}:
        html = p.read_text(encoding="utf-8", errors="replace")
        res = replay_html(html, explicit_url or f"https://offline.local/{p.name}", use_rust=use_rust)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    trace_dir = resolve_trace_dir(root, target)
    m = load_manifest(trace_dir)
    hint = (m.get("extra") or {}).get("button_hint")
    results: list[dict[str, Any]] = []
    for step in m.get("steps") or []:
        if step_filter is not None and step.get("step") != step_filter:
            continue
        out: dict[str, Any] = {"step": step["step"], "stage": step.get("stage"), "url": step.get("url")}
        if step.get("html_file"):
            html_path = trace_dir / step["html_file"]
            if html_path.is_file():
                html = html_path.read_text(encoding="utf-8", errors="replace")
                out["html_replay"] = replay_html(html, explicit_url or step.get("url") or m.get("start_url") or "", use_rust=use_rust)
        if step.get("candidates_file"):
            cand_path = trace_dir / step["candidates_file"]
            if cand_path.is_file():
                cands = json.loads(cand_path.read_text(encoding="utf-8"))
                out["follower_replay"] = replay_candidates(cands, explicit_url or step.get("url") or m.get("start_url") or "", button_hint=hint)
                out["originally_selected"] = step.get("selected")
        if "html_replay" in out or "follower_replay" in out:
            results.append(out)

    if as_json:
        print(json.dumps({"trace_id": m.get("trace_id"), "results": results}, ensure_ascii=False, indent=2))
        return 0

    print(f"=== Offline Replay: {m.get('trace_id')} (use_rust={use_rust}) ===")
    for r in results:
        print(f"\n--- Step {r['step']:02d}: {r['stage']} ({r['url']}) ---")
        if "html_replay" in r:
            hr = r["html_replay"]
            diag = hr["diagnostics"]
            print(f"  HTML: total={hr['total_elements']} high_utility={hr['high_utility']} chrome={hr['chrome_demoted']} winner={hr['winner']} ({hr['winner_host']})")
            print(f"  Hoster mentions: {diag.get('plain_hoster_mentions')} | stripped={diag.get('ads_stripped')} | non_chrome_other={len(diag.get('non_chrome_other_items') or [])}")
            for cand in hr["top_candidates"][:5]:
                print(f"    [{cand['score']:3d}] {cand['category']:12s} {cand['file_kind']:8s} {cand['tag']:6s} {cand['host']:24s} {cand['text'][:50]}")
        if "follower_replay" in r:
            fr = r["follower_replay"]
            orig = r.get("originally_selected")
            picked = fr.get("picked")
            print(f"  Follower: candidates={fr['candidates_count']} rejected={fr['rejected_count']}")
            print(f"    Original: {(orig or {}).get('text')} ({(orig or {}).get('href') or (orig or {}).get('id') or 'none'})")
            print(f"    Replayed: {(picked or {}).get('text')} ({(picked or {}).get('href') or (picked or {}).get('id') or 'none'})")
    return 0


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Inspect and replay dev Explore lifecycle traces offline.")
    parser.add_argument("--dir", dest="trace_dir", help="Override explore_traces directory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List recent Explore traces")
    p_list.add_argument("--limit", type=int, default=20)

    p_insp = sub.add_parser("inspect", help="Inspect a trace's step-by-step lifecycle")
    p_insp.add_argument("target", nargs="?", default="latest")

    p_rep = sub.add_parser("replay", help="Replay saved HTML/candidates offline through MossDL's engine")
    p_rep.add_argument("target", nargs="?", default="latest")
    p_rep.add_argument("--step", type=int, default=None)
    p_rep.add_argument("--no-rust", action="store_true")
    p_rep.add_argument("--url", default="")
    p_rep.add_argument("--json", action="store_true")

    sub.add_parser("clear", help="Delete all temporary Explore traces")

    args = parser.parse_args(argv)
    root = default_trace_root(args.trace_dir)

    if args.cmd == "list":
        return cmd_list(root, args.limit)
    if args.cmd == "inspect":
        return cmd_inspect(resolve_trace_dir(root, args.target))
    if args.cmd == "replay":
        return cmd_replay(root, args.target, step_filter=args.step, use_rust=not args.no_rust, explicit_url=args.url, as_json=args.json)
    if args.cmd == "clear":
        from engine.explore_trace import clear_all_traces
        removed = clear_all_traces(root)
        print(f"Cleared {removed} temporary Explore trace(s) from {root}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
