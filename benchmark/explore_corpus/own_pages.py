"""Keep the pages Explore has traced in the app, before the app deletes them. No network, no browser.

  python -m benchmark.explore_corpus.own_pages            # copy the finished traces there are now
  python -m benchmark.explore_corpus.own_pages --follow   # keep copying new ones until Ctrl+C
  python -m benchmark.explore_corpus.own_pages label TRACE_FOLDER --right REGEX --wrong REGEX

Copies go to .data_factory/ranking_gate/own_new, under tuned/ (a site rules were already fitted to) or untuned/.
`label` turns one into a scored page for release_score: a tuned site goes to own_open, and any other site goes to
own_open or own_hidden by a hash of its name. Write the label from the page itself, before looking at any ranking.
Only counts are printed, never a site. The app's traces are only read.
"""
from __future__ import annotations

import argparse
import hashlib
import html as markup
import json
import re
import shutil
import signal
import sys
import time
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urljoin, urlsplit

from benchmark.explore_corpus import ranking_gate as gate
from benchmark.explore_corpus.own_scrub import scrub_html, scrub_json
from scripts.explore_replay import default_trace_root

HOLDING = "own_new"


def site(url: str) -> str:
    """A site's name without its ending, so that a move from one ending to another does not make it new."""
    try:
        host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""
    parts = host.split(".")
    if len(parts) < 2 or parts[-1].isdigit():
        return ""
    return parts[-3] if len(parts) > 2 and parts[-2] in ("co", "com", "org", "net", "ac", "gov") else parts[-2]


def half_of(name: str, tuned: set[str]) -> str:
    if name in tuned:
        return "own_open"
    return "own_hidden" if hashlib.sha256(name.encode()).digest()[0] & 1 else "own_open"


def file_hosts(page: str, url: str) -> set[str]:
    """The file hosts other than the page's own site that its links go to."""
    from engine.explore_mirror_choice import _plugin

    found = set()
    for href in re.findall(r"""<a\b[^>]*?\bhref\s*=\s*["']?([^"' >]+)""", page, re.I):
        try:
            target = urljoin(url, markup.unescape(href))
            host = (urlsplit(target).hostname or "").lower()
        except ValueError:
            continue
        plugin = _plugin(host)
        if (plugin and plugin.get("category") in ("file-host", "cloud") and site(target) != site(url)
                and not host.startswith(("web.archive.", "docs.google."))):
            found.add(plugin["id"])
    return found


def tuned_sites() -> set[str]:
    """Every site a ranking rule has had in front of it. Fails rather than calling a site new by mistake."""
    urls: list[str] = []
    for case in gate.cases():
        urls.append(case.get("url") or gate._json(Path(case["recorded"]))["url"])
    for found in (gate.OUT / "release_open").glob("*/case.json"):
        urls.append(gate._json(found)["url"])
    for found in (gate.DATA / "marks" / "cases").glob("*/case.json"):
        urls += re.findall(r"""https?://[^"'\\\s<>]+""", found.read_text(encoding="utf-8"))
    for found in (gate.OUT / "own_pages").glob("*/trace.json"):
        urls += _urls(gate._json(found))
    return {site(url) for url in urls} - {""}


def _urls(manifest: dict[str, Any]) -> list[str]:
    steps = manifest.get("steps") or []
    return [str(url) for url in (manifest.get("start_url"), manifest.get("final_url"),
                                 *(step.get("url") for step in steps)) if url]


def _pages(folder: Path, manifest: dict[str, Any]) -> Iterable[tuple[dict[str, Any], Path]]:
    for step in manifest.get("steps") or []:
        name = step.get("html_file")
        if name and Path(name).name == name and (folder / name).is_file():
            yield step, folder / name


def _copy(source: Path, manifest: dict[str, Any], target: Path) -> None:
    """Write beside the target and rename, so that a stop part way leaves no half trace."""
    part = target.with_name(target.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    try:
        for step in manifest.get("steps") or []:
            for key in ("html_file", "elements_file"):
                name = step.get(key)
                if not name or Path(name).name != name or not (source / name).is_file():
                    continue
                text = (source / name).read_text(encoding="utf-8", errors="replace")
                text = scrub_html(text) if key == "html_file" else json.dumps(scrub_json(json.loads(text)), ensure_ascii=False)
                (part / name).write_text(text, encoding="utf-8")
        (part / "trace.json").write_text(json.dumps(scrub_json(manifest), ensure_ascii=False, indent=1), encoding="utf-8")
        part.replace(target)
    finally:
        shutil.rmtree(part, ignore_errors=True)


def collect(source: Path, out: Path, tuned: set[str] | None = None) -> dict[str, int]:
    """One pass. A trace already kept, unfinished, without a saved page or from this PC is left alone."""
    counts = {"tuned": 0, "untuned": 0, "several_hosts": 0, "failed": 0}
    for folder in sorted(source.iterdir()) if source.is_dir() else []:
        held = [out / HOLDING / kind / folder.name for kind in ("tuned", "untuned")] + [out / "own_pages" / folder.name]
        if any(path.exists() for path in held) or not (folder / "trace.json").is_file():
            continue
        try:
            manifest = gate._json(folder / "trace.json")
            pages = list(_pages(folder, manifest))
            sites = {site(url) for url in _urls(manifest)} - {""}
            if not manifest.get("finished_at") or not pages or not sites:
                continue
            tuned = tuned_sites() if tuned is None else tuned
            kind = "tuned" if sites & tuned else "untuned"
            several = any(len(file_hosts(path.read_text(encoding="utf-8", errors="replace"),
                                         step.get("url") or manifest.get("final_url") or "")) > 1 for step, path in pages)
            _copy(folder, manifest, out / HOLDING / kind / folder.name)
        except (OSError, ValueError) as exc:  # the app may delete a trace while it is being read
            counts["failed"] += 1
            print(f"Skipped one trace ({type(exc).__name__})", flush=True)
            continue
        counts[kind] += 1
        counts["several_hosts"] += several
    return counts


def label(folder: Path, out: Path, right: str, wrong: str, step: int | None = None,
          tuned: set[str] | None = None) -> str:
    """Add one kept page to own_open or own_hidden and say which."""
    re.compile(right), re.compile(wrong)
    manifest = gate._json(folder / "trace.json")
    pages = [(found, path) for found, path in _pages(folder, manifest) if step is None or found.get("step") == step]
    if not pages:
        raise SystemExit("That trace has no such saved page")
    found, path = pages[-1]
    url = found.get("url") or manifest.get("final_url") or ""
    tuned = tuned_sites() if tuned is None else tuned
    sites = {site(each) for each in _urls(manifest)} - {""}
    half = "own_open" if sites & tuned else half_of(site(url), tuned)
    page = scrub_html(path.read_text(encoding="utf-8", errors="replace"))
    target = out / half / hashlib.sha256(page.encode()).hexdigest()[:12]
    target.mkdir(parents=True, exist_ok=True)
    (target / "page.html").write_text(page, encoding="utf-8")
    (target / "case.json").write_text(json.dumps({"url": url, "right": right, "wrong": wrong}, indent=1), encoding="utf-8")
    return half


def _say(counts: dict[str, int]) -> None:
    print(f"{time.strftime('%H:%M:%S')} copied {counts['tuned'] + counts['untuned']}: {counts['tuned']} tuned, "
          f"{counts['untuned']} untuned, {counts['several_hosts']} with 2+ file hosts, {counts['failed']} failed", flush=True)


def _stop(*_: object) -> None:
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", nargs="?", choices=("copy", "label"), default="copy")
    parser.add_argument("trace", nargs="?", type=Path)
    parser.add_argument("--follow", action="store_true")
    parser.add_argument("--every", type=float, default=5.0, help="seconds between looks with --follow")
    parser.add_argument("--traces", help="the app's trace folder, when it is not the usual one")
    parser.add_argument("--right", default="")
    parser.add_argument("--wrong", default="")
    parser.add_argument("--step", type=int)
    args = parser.parse_args(argv)
    if args.action == "label":
        if not args.trace or not args.right:
            parser.error("label needs a trace folder and --right")
        print(f"Added to {label(args.trace, gate.OUT, args.right, args.wrong, args.step)}")
        return 0
    source = default_trace_root(args.traces)
    if not args.follow:
        _say(collect(source, gate.OUT))
        return 0
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _stop)
    print("Following the app's Explore traces. Ctrl+C stops.", flush=True)
    try:
        while True:
            counts = collect(source, gate.OUT)
            if any(counts.values()):
                _say(counts)
            time.sleep(max(1.0, args.every))
    except KeyboardInterrupt:
        print("Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
