"""Prove a marked problem is fixed: the whole journey, replayed offline with the same result every time.

  python scripts/livewire/prove.py list
  python scripts/livewire/prove.py record NAME            # walk it on the live site once and keep every answer
  python scripts/livewire/prove.py check [NAME ...]       # replay offline 3 times: must match the case and itself
  python scripts/livewire/prove.py before NAME COMMIT     # the same replay on the engine from before the fix: must fail
  python scripts/livewire/prove.py live [NAME ...]        # does the real site still behave this way today?

A case is `.data_factory/marks/cases/NAME/case.json`, written by hand from what the user asked for:

  {"bundle": "bundle-...", "about": "...", "steps": [
    {"explore": "https://...", "expect": {"gate": null, "first": "MP3 320", "hidden": ["rss.xml"]}},
    {"follow": "MP3 320", "expect": {"url": "turbobit.net"}},
    {"add": "turbobit", "expect": {"end": "needs_user", "reason": "..."}}]}

Steps: explore URL, follow LINK, add LINK, add_url URL. LINK and most expectations are regular expressions.
An add step with "solve": true lets the app answer CAPTCHAs.
Expect: outcome gate url ended first shown hidden | end provider action reason name. `"end": "file"` means the server
sent the right kind of file. `live` downloads it completely to a temporary folder, checks it and removes it.
Cases and recordings hold real addresses and cookies, so they stay out of Git.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
CASES = Path(os.environ.get("MOSSDL_PROOF_CASES") or ROOT / ".data_factory" / "marks" / "cases")
JOURNEY = Path(__file__).resolve().parent / "proof" / "journey.py"
REPLAYS = 3
LIMIT, WHOLE_LIMIT = 420, 1500  # seconds; free hosts send whole files slowly


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=True,
                          text=True, encoding="utf-8", errors="replace").stdout.strip()


def _helper() -> str:
    name = "transfer-core.exe" if os.name == "nt" else "transfer-core"
    built = [p for kind in ("release", "debug") if (p := ROOT / "src-tauri" / "target" / kind / name).is_file()]
    return os.environ.get("TRANSFER_CORE_PATH") or (str(max(built, key=lambda p: p.stat().st_mtime)) if built else "")


def walk(folder: Path, mode: str, tape: Path, *, engine: Path = ROOT, seed: int = 0, whole: bool = False) -> dict[str, Any]:
    """One run in its own process and data folder."""
    with tempfile.TemporaryDirectory(prefix="mossdl-proof-", ignore_cleanup_errors=True) as temp:
        work, limit = Path(temp), WHOLE_LIMIT if whole else LIMIT
        clock = _json(tape / "recorded.json")["clock"] if mode == "replay" else time.time()
        env = {**os.environ, "MOSSDL_PROOF_TAPE": str(tape), "MOSSDL_PROOF_MODE": mode, "MOSSDL_PROOF_CURSOR": str(work / "cursor"),
               "MOSSDL_PROOF_CLOCK": str(clock), "PYTHONHASHSEED": str(seed), "PYTHONIOENCODING": "utf-8",
               "MOSSDL_PROOF_WHOLE_FILE": str(int(whole)), "TRANSFER_CORE_PATH": _helper(), "MOSSDL_EXPLORE_TRACE_DIR": str(work / "traces")}
        (work / "data").mkdir()
        try:
            run = subprocess.run([sys.executable, str(JOURNEY), str(folder / "case.json"), str(work / "out.json"),
                                  "--engine", str(engine), "--data", str(work / "data")],
                                 env=env, cwd=engine, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=limit)
            tail = (run.stderr or run.stdout)[-1200:]
        except subprocess.TimeoutExpired:
            tail = f"still running after {limit} s"
        steps = _json(work / "out.json") if (work / "out.json").is_file() else [{"step": 0, "do": "start", "bad": [f"the run crashed: {tail}"]}]
        notes = [json.loads(line) for file in (work / "cursor").glob("notes-*.jsonl") for line in file.read_text(encoding="utf-8").splitlines()]
    misses = sorted({f"{note['key']} (asked by {note['by']})" for note in notes if note["what"] == "miss"})
    return {"steps": steps, "misses": misses, "bad": [f"step {row['step']} ({row['do'][:90]}): {text}" for row in steps for text in row["bad"]]}


def _same(run: dict[str, Any]) -> str:
    """What must be identical between replays: everything but how long it took."""
    return json.dumps([[{k: v for k, v in row.items() if k not in ("seconds", "trace")} for row in run["steps"]], run["misses"]], sort_keys=True)


def check(name: str, *, engine: Path = ROOT) -> dict[str, Any]:
    folder = CASES / name
    if not (folder / "tape" / "recorded.json").is_file():
        return {"verdict": "NOT RECORDED", "lines": [f"run: prove.py record {name}"]}
    with ThreadPoolExecutor(REPLAYS) as pool:
        runs = list(pool.map(lambda seed: walk(folder, "replay", folder / "tape", engine=engine, seed=seed), range(REPLAYS)))
    if len({_same(run) for run in runs}) > 1:
        lines = [f"replay {n}: " + ("; ".join(run["bad"] + run["misses"]) or "passed, but with different details") for n, run in enumerate(runs, 1)]
        return {"verdict": "UNSTABLE", "lines": lines, "runs": runs}
    first = runs[0]
    if first["misses"]:
        # Passing while something was refused proves nothing, and failing may only mean the path changed.
        return {"verdict": "RE-RECORD", "lines": first["bad"] + [f"not in the recording: {miss}" for miss in first["misses"]], "runs": runs}
    return {"verdict": "FAILED" if first["bad"] else "PASSED", "lines": first["bad"], "runs": runs}


def _save_result(name: str, **update: Any) -> None:
    path = CASES / name / "result.json"
    path.write_text(json.dumps({**(_json(path) if path.is_file() else {}), **update}, indent=1), encoding="utf-8")


_ENGINE_PATHS: tuple[str, ...] = (
    "engine",
    "plugins",
    "src-tauri/crates/mossdl-explore-rank",
    "src-tauri/crates/mossdl-explore",
    "src-tauri/crates/transfer-core",
    "src-tauri/crates/stealth-cdp",
    "src-tauri/crates/control-plane",
    "src-tauri/crates/mossdl-plugins",
    "src-tauri/crates/mossdl-solver",
)


def _engine_state() -> str:
    """Changes when any Python or Rust engine/Explore/provider file does, so an old pass is not taken for current."""
    listed = _git("ls-files", "-s", "--", *_ENGINE_PATHS) + _git("diff", "HEAD", "--", *_ENGINE_PATHS)
    return subprocess.run(["git", "hash-object", "--stdin"], input=listed.encode(), capture_output=True, check=True).stdout.decode().strip()[:16]


def _show(name: str, verdict: str, lines: list[str], steps: list[dict[str, Any]] = ()) -> None:
    print(f"\n{verdict:<13}{name}")
    for row in steps:
        got = row.get("got") or {}
        links = [link for link in got.get("links", []) if link["shown"]]
        best = f" | {len(links)} downloads, first {links[0]['text'][:50]!r}" if links else ""
        state = got.get("end") or got.get("gate") or got.get("outcome") or "-"
        print(f"   {'x' if row['bad'] else 'ok':<3}{row['do'][:80]} -> {state} {str(got.get('url') or '')[:80]}{best} ({row.get('seconds', 0)} s)")
        if got.get("via") == "browser":
            print("      clicked through in the browser; replay reuses the recorded result")
        if got.get("file") or got.get("reason") or got.get("ended"):
            print(f"      {got.get('file') or got.get('reason') or got.get('ended')}")
        for said in (row.get("trace") or "").splitlines()[-14:] if row["bad"] else ():
            print(f"        | {said}")
    for line in lines:
        print(f"      ! {line[:600]}")


def record(name: str, whole: bool = False) -> bool:
    folder = CASES / name
    fresh = folder / "tape.new"
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir(parents=True)
    clock = time.time()
    run = walk(folder, "record", fresh, whole=whole)
    (fresh / "recorded.json").write_text(json.dumps({"clock": clock, "commit": _git("rev-parse", "--short", "HEAD")}), encoding="utf-8")
    if (folder / "tape").exists():
        shutil.rmtree(folder / "tape.old", ignore_errors=True)
        (folder / "tape").rename(folder / "tape.old")
    fresh.rename(folder / "tape")
    _show(name, "RECORDED" if not run["bad"] else "RECORDED BAD", run["bad"], run["steps"])
    if whole:
        _save_result(name, live={"verdict": "DIFFERENT" if run["bad"] else "WORKS", "day": time.strftime("%Y-%m-%d"), "why": run["bad"][:4]})
    return not run["bad"]


def before(name: str, commit: str) -> bool:
    """A case that also passes on the broken engine does not test the fix."""
    commit = _git("rev-parse", "--short", commit)
    with tempfile.TemporaryDirectory(prefix="mossdl-before-", ignore_cleanup_errors=True) as temp:
        archive = subprocess.run(["git", "-C", str(ROOT), "archive", commit, "engine", "plugins"], capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(temp, filter="data")
        old = Path(temp)
        result = check(name, engine=old)
        if result["verdict"] == "RE-RECORD":
            # The old engine asked for other pages, so let it walk the live site itself.
            (tape := old / "tape").mkdir()
            run = walk(CASES / name, "record", tape, engine=old)
            result = {"verdict": "FAILED" if run["bad"] else "PASSED", "lines": run["bad"], "runs": [run]}
    caught = result["verdict"] == "FAILED"
    verdict = {"FAILED": "CAUGHT", "PASSED": "NOT CAUGHT"}.get(result["verdict"], result["verdict"])
    _show(name, verdict, result["lines"], result["runs"][0]["steps"] if result.get("runs") else ())
    _save_result(name, before={"commit": commit, "verdict": verdict, "why": result["lines"][:4]})
    return caught


def _live(name: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="mossdl-live-", ignore_cleanup_errors=True) as temp:
        run = walk(CASES / name, "record", Path(temp), whole=True)
    return {"verdict": "DIFFERENT" if run["bad"] else "WORKS", "lines": run["bad"], "runs": [run]}


def proof_of(bundle: str) -> tuple[bool, str]:
    """Whether every case for this mark passes now and failed before the fix. Used by triage.py."""
    names = [f.parent.name for f in sorted(CASES.glob("*/case.json")) if _json(f).get("bundle") == bundle]
    if not names:
        return False, "no case covers this mark"
    for name in names:
        path = CASES / name / "result.json"
        result = _json(path) if path.is_file() else {}
        if result.get("verdict") != "PASSED":
            return False, f"{name}: {result.get('verdict', 'never checked')}"
        if result.get("engine") != _engine_state():
            return False, f"{name}: the engine changed since the last check"
        if result.get("before", {}).get("verdict") != "CAUGHT":
            return False, f"{name}: not shown to fail on the engine from before the fix"
    return True, ", ".join(names)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("list", "record", "check", "before", "live"))
    parser.add_argument("names", nargs="*")
    parser.add_argument("--whole", action="store_true", help="record: download the complete file too, so one run also counts as live")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    known = sorted(f.parent.name for f in CASES.glob("*/case.json"))
    if args.action == "before":
        if len(args.names) != 2 or args.names[0] not in known:
            parser.error("before needs a case name and a commit")
        return 0 if before(*args.names) else 1
    names = args.names or known
    if unknown := set(names) - set(known):
        parser.error(f"no such case: {', '.join(sorted(unknown))}")
    if not names:
        print(f"No cases under {CASES}")
        return 1
    if args.action == "record":
        if not args.names:
            parser.error("record needs the names of the cases")
        return 0 if all([record(name, args.whole) for name in names]) else 1
    if args.action == "list":
        for name in names:
            path = CASES / name / "result.json"
            result = _json(path) if path.is_file() else {}
            print(f"{result.get('verdict', 'never checked'):<14}{name:<28}before fix: {result.get('before', {}).get('verdict', '-'):<12}"
                  f"live: {result.get('live', {}).get('verdict', '-')} {result.get('live', {}).get('day', '')}")
        return 0
    good, engine, day = True, _engine_state(), time.strftime("%Y-%m-%d")
    # Each check is three processes and each live walk may open a browser, so only a few at once.
    with ThreadPoolExecutor(2 if args.action == "check" else 3) as pool:
        for name, result in zip(names, pool.map(check if args.action == "check" else _live, names)):
            _show(name, result["verdict"], result["lines"], result["runs"][0]["steps"] if result.get("runs") else ())
            if args.action == "check":
                _save_result(name, verdict=result["verdict"], engine=engine, day=day)
            else:
                _save_result(name, live={"verdict": result["verdict"], "day": day, "why": result["lines"][:4]})
            good &= result["verdict"] in ("PASSED", "WORKS")
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
