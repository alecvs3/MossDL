"""Score Explore's ranking on saved release pages nobody tuned a rule for. No network, no browser.

  python -m benchmark.explore_corpus.release_score open     # totals and every failing page
  python -m benchmark.explore_corpus.release_score hidden   # totals only
  python -m benchmark.explore_corpus.release_score own_open # or own_hidden: pages the app traced (own_pages.py)

Agents that write ranking rules must not read the release_hidden or own_hidden folder. Score it to see whether a change that helps
the open half also helps pages it was never shown. Every run adds a dated line to release_scores.jsonl.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.parse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from typing import Any

from benchmark.explore_corpus import ranking_gate as gate

TOTALS = ("pages", "failed_to_run", "right_first", "right_shown_pages", "right_links", "right_links_shown",
          "page_share_sum", "wrong_links_shown", "wrong_pages", "starred_pages", "starred_right")


def folder(half: str) -> str:
    return half if half.startswith("own_") else f"release_{half}"


def cases(half: str) -> list[dict[str, Any]]:
    return [dict(gate._json(f), id=f.parent.name, html=str(f.parent / "page.html"))
            for f in sorted((gate.OUT / folder(half)).glob("*/case.json"))]


def _silence() -> None:
    """A held-out page must not reach the screen through a log line or a traceback."""
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)


def score(case: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    try:
        from engine import explore_orchestrator as explore
        real, seen = explore.rank_page_links, {}

        def spy(cleaner, *args, **kwargs):
            items, rows = real(cleaner, *args, **kwargs)
            seen.update(cleaner=cleaner, items=items)
            return items, rows

        explore.rank_page_links = spy
        try:
            result = gate.run(case)[1]
        finally:
            explore.rank_page_links = real
        items = [item for item in seen["items"] if not item.is_chrome]
        address = lambda item: item.target_url or f"button:{item.text}"
        linked = {e.target_url or f"button:{e.text}" for e in seen["cleaner"].elements}
        right = {a for a in linked | {address(i) for i in items} if gate._matches(case["right"], a)}
        star = next((item for item in items if item.is_best), None)
        return case["id"], dict(result, total=len(right), star=address(star) if star else "",
                                star_right=bool(star) and gate._matches(case["right"], address(star)))
    except Exception:
        return case["id"], None


def totals(results: dict[str, dict[str, Any] | None]) -> dict[str, Any]:
    ran = [r for r in results.values() if r is not None]
    shown = [min(len(r["right_shown"]), r["total"]) for r in ran]
    return dict(zip(TOTALS, (
        len(results), len(results) - len(ran), sum(r["first"] for r in ran), sum(bool(r["right_shown"]) for r in ran),
        sum(r["total"] for r in ran), sum(shown), round(sum(n / r["total"] for n, r in zip(shown, ran) if r["total"]), 2),
        sum(len(r["wrong_shown"]) for r in ran), sum(bool(r["wrong_shown"]) for r in ran),
        sum(bool(r["star"]) for r in ran), sum(r["star_right"] for r in ran))))


def summary(half: str, t: dict[str, Any]) -> str:
    ran = max(1, t["pages"] - t["failed_to_run"])
    return "\n".join((
        f"{half}: {t['pages']} pages, {t['failed_to_run']} failed to run",
        f"  right link first: {t['right_first']} of {t['pages']}",
        f"  pages showing a right link among detected downloads: {t['right_shown_pages']} of {t['pages']}",
        f"  right links shown: {t['right_links_shown']} of {t['right_links']} "
        f"(average per page {100 * t['page_share_sum'] / ran:.0f}%)",
        f"  wrong links shown: {t['wrong_links_shown']} on {t['wrong_pages']} pages",
        f"  starred link right: {t['starred_right']} of {t['starred_pages']} pages with a star"))


def failures(results: dict[str, dict[str, Any] | None]) -> list[str]:
    lines = []
    for name, r in sorted(results.items()):
        if r is None:
            lines.append(f"{name}: failed to run")
            continue
        why = []
        if not r["first"]:
            why.append(("no right link ranked" if not r["has_right"] else "right link not first") + f"; first is {r['top']}")
        if not r["right_shown"]:
            why.append("no right link among detected downloads")
        elif len(r["right_shown"]) < r["total"]:
            why.append(f"shows {len(r['right_shown'])} of {r['total']} right links")
        if r["wrong_shown"]:
            why.append(f"shows {len(r['wrong_shown'])} wrong, e.g. {r['wrong_shown'][0][:120]}")
        if r["star"] and not r["star_right"]:
            why.append(f"star on {r['star'][:120]}")
        if why:
            lines.append(f"{name}: " + " | ".join(why))
    return lines


def _commit() -> str:
    done = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=gate.ROOT, capture_output=True, text=True)
    return done.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("half", choices=("open", "hidden", "own_open", "own_hidden"))
    parser.add_argument("--workers", type=int, default=min(6, max(1, (os.cpu_count() or 2) // 2)))
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    todo = cases(args.half)
    if not todo:
        raise SystemExit(f"No saved pages in {gate.OUT / folder(args.half)}")
    with ProcessPoolExecutor(args.workers, initializer=_silence if args.half.endswith("hidden") else None) as pool:
        results = dict(pool.map(score, todo))
    t = totals(results)
    print(summary(args.half, t))
    if args.half.endswith("open"):
        lines = failures(results)
        print(f"\nPages with a fault: {len(lines)}")
        print("\n".join(f"  {line}" for line in lines))
    # "code" is the last commit; uncommitted edits are not told apart.
    line = {"at": datetime.now().isoformat(timespec="seconds"), "half": args.half, "code": _commit(), **t}
    with (gate.OUT / "release_scores.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(line) + "\n")
    return 1 if t["failed_to_run"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
