"""Before/after check for Explore ranking rules, on saved pages only. No network, no browser.

  python -m benchmark.explore_corpus.ranking_gate save            # before editing a rule
  python -m benchmark.explore_corpus.ranking_gate check           # after: every page whose downloads changed
  python -m benchmark.explore_corpus.ranking_gate keep NAME --right REGEX --wrong REGEX   # keep the newest app trace

`check` fails when a right link stops being first, stops being shown, or a kept page shows a link marked wrong.
These pages have been seen many times: use them to catch regressions, never to claim an improvement. The sealed test
sites are skipped. Rebuild transfer-core (release) first when Rust ranking code changed.

`.data_factory/ranking_gate/answer_fixes.json` corrects recorded answers without editing them, per case id:
{"action": "drop"} leaves a case out (its goal asked for something the gate does not ask), "right" replaces the
pattern, "platform" (mac, mac-intel, linux, arm64) scores it as that computer. A saved run only compares with the
same corrections.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
DATA = ROOT / ".data_factory"
OUT = DATA / "ranking_gate"
HARD = DATA / "v5" / "hard50"
FRESH = DATA / "v5" / "nodesc"
RECORDED = ("n_b3home", "n_b3file", "n_blind2", "n_home", "n_dev2", "b5home", "b5file", "b6home", "b6file")
WINDOWS = ("windows", "x86_64")
PLATFORMS = {"mac": ("macos", "aarch64"), "mac-intel": ("macos", "x86_64"), "linux": ("linux", "x86_64"),
             "arm64": ("windows", "aarch64")}
SAVED_FORMAT = 2


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _matches(pattern: str, url: str) -> bool:
    return bool(pattern and url) and any(re.search(pattern, form, re.I) for form in (url, unquote(url)))


def _fixes_file() -> Path:
    return OUT / "answer_fixes.json"


def fixes_stamp() -> str:
    path = _fixes_file()
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12] if path.is_file() else ""


def load_cases() -> tuple[list[dict[str, Any]], int, int]:
    """Every case with its corrections applied, plus how many were corrected and how many left out."""
    fixes = _json(_fixes_file()) if _fixes_file().is_file() else {}
    corrected = dropped = 0
    out = [dict(_json(f), id=f"kept/{f.parent.name}", html=str(f.parent / "page.html"))
           for f in sorted((OUT / "kept").glob("*/case.json"))]
    if (FRESH / "fresh_answers.json").is_file():
        for site, answer in _json(FRESH / "fresh_answers.json").items():
            for kind in ("home", "last"):
                page = FRESH / "fresh_html" / f"{site}.{kind}.html"
                if page.is_file():
                    out.append({"id": f"html/{site}.{kind}", "html": str(page), "url": answer.get(kind + "_final") or answer[kind],
                                "right": answer["right"], "mac": answer["device"] == "mac"})
    if (HARD / "split5.json").is_file():
        skip = set(_json(HARD / "split5.json")["test"])
        skip |= {site for site, value in _json(HARD / "ai_train_notice.json").items() if value is True or value == "no"}
        for folder in RECORDED:
            for site, answer in _json(HARD / folder / "answers.json").items():
                page = HARD / folder / f"{site}.json"
                if site not in skip and page.is_file():
                    case = {"id": f"recorded/{folder}/{site}", "recorded": str(page), "right": answer["right"]}
                    fix = fixes.get(case["id"])
                    if fix and fix.get("action") == "drop":
                        dropped += 1
                        continue
                    if fix:
                        case.update({key: fix[key] for key in ("right", "platform") if key in fix})
                        corrected += 1
                    out.append(case)
    return out, corrected, dropped


def cases() -> list[dict[str, Any]]:
    return load_cases()[0]


class _Recorded:
    """A recorded page's links in the shape the ranking reads. Hints around a link were not recorded."""

    mirror_rows: list = []

    def __init__(self, page: dict[str, Any]):
        from engine.dom_cleaner import CleanedElement
        self.page_title = page.get("title") or ""
        self.elements = []
        for link in page["cands"]:
            href = link.get("raw_href") or ""
            if isinstance(href, dict):  # links drawn as SVG
                href = href.get("baseVal") or ""
            self.elements.append(CleanedElement(
                tag=link.get("tag") or "a", text=link.get("text") or "", target_url=urljoin(page["url"], str(href)) if href else "",
                element_classes=list(link.get("element_classes") or []), dom_region=link.get("dom_region") or "",
                section_heading=link.get("heading") or ""))


def device_of(case: dict[str, Any]) -> tuple[str, str]:
    """(system, chip) the case is scored as."""
    name = case.get("platform") or ("mac" if case.get("mac") else "")
    return PLATFORMS[name] if name else WINDOWS


def _pretend(system: str, chip: str) -> None:
    """Python rules ask engine.explore_systems which computer this is, on code that has that module."""
    if importlib.util.find_spec("engine.explore_systems"):
        importlib.import_module("engine.explore_systems").this_computer = lambda: (system, chip)


def run(case: dict[str, Any], backend: str = "python") -> tuple[str, dict[str, Any]]:
    from engine import explore_likely, explore_orchestrator as explore
    from engine.rust_session import session

    if not session().available():
        raise RuntimeError("transfer-core is not built; the fallback ranking would be measured instead")
    system, chip = device_of(case)
    if backend == "rust":
        if "html" in case:
            payload = {"url": case["url"], "html": Path(case["html"]).read_text(encoding="utf-8"),
                       "system": system, "chip": chip}
        else:
            page = _json(Path(case["recorded"]))
            payload = {"url": page["url"], "title": page.get("title") or "", "recorded_cands": page["cands"],
                       "system": system, "chip": chip}
        result, _ = session().request("explore_rank_page", payload, timeout=15.0)
        raw_items = [item for item in (result.get("elements") or []) if not item.get("is_chrome")]
        shown = [item for item in raw_items if item.get("category") == "high_utility"]
        address = lambda item: item.get("target_url") or f"button:{item.get('text') or ''}"
        row = lambda item: f"{int(item.get('score') or 0):3d} {' '.join(str(item.get('text') or '').split())[:50]!r} {str(item.get('target_url') or '')[:130]}"
        return case["id"], {
            "has_right": any(_matches(case["right"], address(item)) for item in raw_items),
            "first": bool(raw_items) and _matches(case["right"], address(raw_items[0])),
            "top": row(raw_items[0]) if raw_items else "",
            "right_shown": sorted({address(item) for item in shown if _matches(case["right"], address(item))}),
            "wrong_shown": sorted({address(item) for item in shown if _matches(case.get("wrong", ""), address(item))}),
            "shown": {f"{item.get('target_url') or ''} {str(item.get('text') or '')[:60]}": row(item) for item in shown},
        }
    device = {"system": system, "chip": chip}
    _pretend(system, chip)
    explore.star_likely = lambda items, url, **kw: explore_likely.star_likely(
        items, url, lambda params: explore_likely.ask_rust({**params, **device}), **kw)
    if "html" in case:
        html, url = Path(case["html"]).read_text(encoding="utf-8"), case["url"]
        cleaner = explore._parse_html(html, url)
    else:
        page = _json(Path(case["recorded"]))
        html, url, cleaner = "", page["url"], _Recorded(page)
    items = explore.rank_page_links(cleaner, html, url, contextual=True)[0]
    items = [item for item in items if not item.is_chrome]
    shown = [item for item in items if item.category == "high_utility"]
    # A button has no address, so a case names it by its label: "button:rapidgator".
    address = lambda item: item.target_url or f"button:{item.text}"
    row = lambda item: f"{item.score:3d} {' '.join(item.text.split())[:50]!r} {item.target_url[:130]}"
    return case["id"], {
        "has_right": any(_matches(case["right"], address(item)) for item in items),
        "first": bool(items) and _matches(case["right"], address(items[0])),
        "top": row(items[0]) if items else "",
        "right_shown": sorted({address(item) for item in shown if _matches(case["right"], address(item))}),
        "wrong_shown": sorted({address(item) for item in shown if _matches(case.get("wrong", ""), address(item))}),
        "shown": {f"{item.target_url} {item.text[:60]}": row(item) for item in shown},
    }


def _run_with_backend(args: tuple[dict[str, Any], str]) -> tuple[str, dict[str, Any]]:
    return run(args[0], args[1])


def measure(workers: int, todo: list[dict[str, Any]] | None = None, backend: str = "python") -> dict[str, Any]:
    todo = cases() if todo is None else todo
    if not todo:
        raise SystemExit(f"No saved pages under {DATA}")
    with ProcessPoolExecutor(workers) as pool:
        return dict(pool.map(_run_with_backend, [(c, backend) for c in todo], chunksize=8))


def compare(old: dict[str, Any], new: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """Failures, improvements, and every other change to what is shown, for reading by eye."""
    bad, good, seen = [], [], []
    for name, now in new.items():
        bad += [f"{name}: shows a link marked wrong: {url}" for url in now["wrong_shown"]]
        was = old.get(name)
        if was is None:
            continue
        if was["first"] != now["first"]:
            (good if now["first"] else bad).append(f"{name}: first was {was['top']} | now {now['top']}")
        lost = set(was["right_shown"]) - set(now["right_shown"])
        bad += [f"{name}: right link no longer shown: {url}" for url in sorted(lost)]
        seen += [f"{name}: hidden {was['shown'][key]}" for key in was["shown"].keys() - now["shown"].keys()]
        seen += [f"{name}: added {now['shown'][key]}" for key in now["shown"].keys() - was["shown"].keys()]
    bad += [f"{name}: page missing from this run" for name in old.keys() - new.keys()]
    return bad, good, seen


def write_saved(path: Path, results: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = {"format": SAVED_FORMAT, "fixes": fixes_stamp(), "results": results}
    path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")


def read_saved(path: Path) -> dict[str, Any]:
    """The results of a saved run, refusing one whose answers differ from today's."""
    if not path.is_file():
        raise SystemExit(f"No saved run at {path}; run `save` on the code before the change")
    saved = _json(path)
    if saved.get("format") != SAVED_FORMAT:
        why = "was written by an older ranking gate"
    elif saved.get("fixes") != fixes_stamp():
        why = "was scored with a different answer_fixes.json"
    else:
        return saved["results"]
    raise SystemExit(f"The saved run at {path} {why}, so comparing would report false changes. "
                     "Run `save` again on the code before your change.")


def keep(name: str, right: str, wrong: str) -> None:
    """Copy the newest app trace: the app prunes its own copies after two hours."""
    from scripts.explore_replay import default_trace_root, load_manifest, resolve_trace_dir

    trace = resolve_trace_dir(default_trace_root(), "latest")
    manifest = load_manifest(trace)
    page = [step for step in manifest["steps"] if step.get("html_file")][-1]
    target = OUT / "kept" / name
    target.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(trace / page["html_file"], target / "page.html")
    case = {"url": page.get("url") or manifest["final_url"], "right": right, "wrong": wrong}
    (target / "case.json").write_text(json.dumps(case, indent=1), encoding="utf-8")
    print(f"Kept {case['url']} as {target}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("save", "check", "keep"))
    parser.add_argument("name", nargs="?", default="baseline")
    parser.add_argument("--right", default="")
    parser.add_argument("--wrong", default="")
    parser.add_argument("--workers", type=int, default=min(6, max(1, (os.cpu_count() or 2) // 2)))
    parser.add_argument("--backend", choices=("python", "rust"), default="python")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.action == "keep":
        if not args.right or args.name == "baseline":
            parser.error("keep needs a name and --right")
        keep(args.name, args.right, args.wrong)
        return 0
    saved = OUT / f"{args.name}.json"
    old = read_saved(saved) if args.action == "check" else {}  # fail before the run, not after it
    todo, corrected, dropped = load_cases()
    began, new = time.perf_counter(), measure(args.workers, todo, backend=args.backend)
    usable = [r for r in new.values() if r["has_right"]]
    print(f"{len(new)} pages in {time.perf_counter() - began:.0f}s | right link first on {sum(r['first'] for r in usable)} of "
          f"{len(usable)}, shown on {sum(bool(r['right_shown']) for r in usable)} | {sum(len(r['shown']) for r in new.values())} links shown")
    print(f"answer_fixes.json: {corrected} cases corrected, {dropped} left out")
    if args.action == "save":
        write_saved(saved, new)
        return 0
    for title, lines in zip(("FAILED", "BETTER", "OTHER CHANGES (read these)"), (groups := compare(old, new))):
        print(f"\n{title}: {len(lines)}")
        print("\n".join(f"  {line}" for line in sorted(lines)))
    return 1 if groups[0] else 0


if __name__ == "__main__":
    raise SystemExit(main())
