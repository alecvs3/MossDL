"""Run the matrix. `python -m tests.explore_matrix.run --list` to see the cases."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.explore_matrix import conditions  # noqa: E402
from tests.explore_matrix.judge import PASSING, expected  # noqa: E402

HERE = Path(__file__).resolve().parent
MIN_FREE_BROWSER = 800 * 1024 * 1024
TIMEOUTS = {"none": 200, "clearcote": 240, "camoufox": 280}
_browser_slot = threading.Semaphore(1)  # one browser case at a time: at most 2 pages


def probe_availability() -> None:
    from engine.camoufox_manager import get_camoufox_executable
    from engine.clearcote_manager import get_clearcote_executable
    from engine.rust_session import find_transfer_core

    if find_transfer_core() is None:
        raise SystemExit("transfer-core is not built; no download can be tested")
    for name, finder in (("clearcote", get_clearcote_executable), ("camoufox", get_camoufox_executable)):
        exe = finder()
        if not exe or not Path(exe).is_file():
            conditions.register("browser", name, f"{name} is not installed on this machine")


def _kill_tree(proc: subprocess.Popen) -> None:
    """Only the case process and what it started."""
    try:
        parent = psutil.Process(proc.pid)
        family = parent.children(recursive=True) + [parent]
    except psutil.NoSuchProcess:
        return
    for member in family:
        try:
            member.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(family, timeout=10)


def _execute(case: dict, seed: int, tmp: Path) -> dict:
    token = f"{os.getpid()}-{threading.get_ident()}-{time.monotonic_ns()}"
    spec, out, log = tmp / f"{token}.in.json", tmp / f"{token}.out.json", tmp / f"{token}.log"
    spec.write_text(json.dumps({"case": case, "seed": seed, "tmp": str(tmp)}), encoding="utf-8")
    started = time.monotonic()
    with log.open("wb") as sink:
        proc = subprocess.Popen([sys.executable, str(HERE / "one_case.py"), str(spec), str(out)],
                                cwd=str(tmp), stdout=sink, stderr=subprocess.STDOUT)
        # Track descendants while the case runs so none outlives it.
        seen: dict[int, psutil.Process] = {}
        timed_out = False
        while proc.poll() is None:
            try:
                for child in psutil.Process(proc.pid).children(recursive=True):
                    seen[child.pid] = child
            except psutil.NoSuchProcess:
                pass
            if time.monotonic() - started > TIMEOUTS[case["browser"]]:
                timed_out = True
                _kill_tree(proc)
                break
            time.sleep(0.5)
        proc.wait(timeout=20)
    orphans = [p for p in seen.values() if p.is_running()]
    gone, alive = psutil.wait_procs(orphans, timeout=3)
    for member in alive:
        try:
            member.kill()
        except psutil.NoSuchProcess:
            pass
    if out.exists():
        record = json.loads(out.read_text(encoding="utf-8"))
    else:
        tail = log.read_bytes()[-1500:].decode("utf-8", "replace")
        record = {"outcome": "hang" if timed_out else "crash", "seconds": round(time.monotonic() - started, 2),
                  "cause": f"no result after {TIMEOUTS[case['browser']]}s" if timed_out
                  else f"case process exited {proc.returncode}", "log_tail": tail}
    record["orphans_killed"] = len(alive)
    return record


def run_one(case: dict, seed: int, tmp: Path) -> dict:
    if case["browser"] == "none":
        record = _execute(case, seed, tmp)
    else:
        with _browser_slot:
            waited = time.monotonic()
            while psutil.virtual_memory().available < MIN_FREE_BROWSER and time.monotonic() - waited < 600:
                time.sleep(5)
            free = psutil.virtual_memory().available
            if free < MIN_FREE_BROWSER:
                record = {"outcome": "not_run", "cause": f"only {free >> 20} MB free", "seconds": 0}
            else:
                record = _execute(case, seed, tmp)
                record["free_mb_before"] = free >> 20
    record.setdefault("expected", expected(case))
    return {"id": conditions.case_id(case), "case": case, "passed": record["outcome"] in PASSING, **record}


def parse_only(items: list[str]) -> list[tuple[str, set[str]]]:
    parsed = []
    for item in items or []:
        key, _, values = item.partition("=")
        if key not in conditions.DIMENSIONS or not values:
            raise SystemExit(f"--only expects key=value[,value]; keys: {', '.join(conditions.DIMENSIONS)}")
        parsed.append((key, set(values.split(","))))
    return parsed


def rates(results: list[dict], key: str) -> str:
    total, good = Counter(), Counter()
    for r in results:
        if r["outcome"] != "not_run":
            total[r["case"][key]] += 1
            good[r["case"][key]] += r["passed"]
    return "\n".join(f"  {name:<14} {good[name]:>3}/{total[name]:<3} {100 * good[name] / total[name]:5.1f}%"
                     for name in conditions.DIMENSIONS[key] if total[name])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", help="comma list of case ids or 1-based numbers, or @results.json for its failures")
    parser.add_argument("--only", action="append", help="key=value[,value], repeatable")
    parser.add_argument("--jobs", type=int, default=1, help="parallel cases (browser cases still go one at a time)")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--seed", type=int, default=conditions.SEED)
    parser.add_argument("--out", help="write results JSON here")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--suite", choices=sorted(conditions.SUITES), default="baseline")
    args = parser.parse_args()

    probe_availability()
    cases, dropped, universe = conditions.generate(args.seed, suite=args.suite)
    print(f"{args.suite} suite, seed {args.seed}: {len(cases)} cases cover every pair and every gate x plugin x connection")
    print(f"{sum(dropped.values())} of {universe} combinations dropped as impossible:")
    for reason, count in sorted(dropped.items(), key=lambda kv: -kv[1]):
        print(f"  {count:>5}  {reason}")
    print("unavailable conditions:")
    for (dim, value), reason in conditions.UNAVAILABLE.items():
        print(f"  {dim}={value}: {reason}")

    numbered = list(enumerate(cases, 1))
    for key, values in parse_only(args.only):
        numbered = [(n, c) for n, c in numbered if c[key] in values]
    if args.cases:
        if args.cases.startswith("@"):
            data = json.loads(Path(args.cases[1:]).read_text(encoding="utf-8"))
            wanted = {r["id"] for r in data["results"] if not r["passed"]}
        elif args.cases.startswith("all@"):
            data = json.loads(Path(args.cases[4:]).read_text(encoding="utf-8"))
            wanted = {r["id"] for r in data["results"]}
        else:
            wanted = set(args.cases.split(","))
        numbered = [(n, c) for n, c in numbered if str(n) in wanted or conditions.case_id(c) in wanted]
        # An exact id outside the generated set still runs, if it is possible.
        have = {conditions.case_id(c) for _, c in numbered}
        for ident in sorted(wanted - have):
            if ident.count("~") == len(conditions.DIMENSIONS) - 1:
                case = dict(zip(conditions.DIMENSIONS, ident.split("~")))
                if not conditions.violations(case):
                    numbered.append((0, case))
    if args.list:
        for number, case in numbered:
            print(f"{number:>4} {conditions.case_id(case)}  -> {expected(case)}")
        return 0

    jobs = max(1, min(args.jobs, 2))
    results, lock = [], threading.Lock()
    with tempfile.TemporaryDirectory(prefix="explore-matrix-", ignore_cleanup_errors=True) as tmpdir:
        def work(item):
            attempt, number, case = item
            record = run_one(case, args.seed, Path(tmpdir))
            record.update({"number": number, "attempt": attempt})
            with lock:
                results.append(record)
                print(f"[{len(results)}/{len(numbered) * args.repeat}] #{number} {record['id']} "
                      f"{record['outcome']} {record['seconds']}s {record.get('cause', '')[:110]}", flush=True)
                if args.out:
                    _write(Path(args.out), args.seed, results, dropped)

        work_items = [(a, n, c) for a in range(1, args.repeat + 1) for n, c in numbered]
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            list(pool.map(work, work_items))

    passed = sum(r["passed"] for r in results)
    ran = sum(r["outcome"] != "not_run" for r in results)
    print(f"\npassed {passed}/{ran}; outcomes: {dict(Counter(r['outcome'] for r in results))}")
    strong = [r for r in results if r["outcome"] == "wrong_file" and (r.get("chance") or 0) >= 0.85]
    print(f"wrong files at chance 0.85 or higher: {len(strong)}")
    for r in strong:
        print(f"  {r['chance']:.3f} {r['id']}: {r.get('cause', '')[:90]}")
    for key in ("page", "gate", "browser", "connection", "plugin", "model", "request"):
        print(f"pass rate by {key}:\n{rates(results, key)}")
    return 0 if passed == len(results) else 1


def _write(path: Path, seed: int, results: list[dict], dropped: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"seed": seed, "dropped": dropped,
               "unavailable": {f"{d}={v}": r for (d, v), r in conditions.UNAVAILABLE.items()},
               "results": sorted(results, key=lambda r: (r["number"], r["attempt"]))}
    path.write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
