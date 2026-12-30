"""Test runner executing Python test suites in isolated, hang-proof processes.

Each module runs inside a managed process tree (Win32 Job Object on Windows)
with a C-level faulthandler watchdog that dumps all thread stacks before the
outer timeout triggers. Heavy I/O and native-sidecar modules are throttled via
a dedicated semaphore so Windows disk/Defender isn't thrashed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._proc import Heartbeat, python_watchdog_command, run_managed  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

TIMINGS_PATH = ROOT / ".test-artifacts" / "test-timings.json"
LOGS_DIR = ROOT / ".test-artifacts" / "logs" / "python-tests"

SUITE_DIRS = (
    "tests/unit", "tests/integration", "tests/browser_capture",
    "tests/browser_extension", "tests/crawling", "tests/e2e",
)
CI_DIRS = ("tests/unit", "tests/integration")
FAST_DIRS = ("tests/unit",)
FAST_EXTRA = ("tests/integration/test_handoff_invariants.py",)

# Root/unit tests that run multi-second stress or packaging flows; run in ci/full.
SLOW_FOR_FAST = {
    "tests/test_release_hardening.py",
    "tests/test_segment_stealer.py",
    "tests/test_direct_to_disk.py",
    "tests/unit/test_custom_engine.py",
}

RESOURCE_INTENSIVE = {
    "tests/e2e/test_lifecycle_matrix.py",
    "tests/integration/test_button_follower.py",
    "tests/integration/test_choice_presses.py",
    "tests/integration/test_cyberdrop_import.py",
    "tests/integration/test_high_performance_downloader.py",
    "tests/integration/test_multipart_download_hardening.py",
    "tests/integration/test_rust_crash_resume.py",
    "tests/integration/test_rust_orchestrator.py",
    "tests/integration/test_rust_recovery.py",
    "tests/integration/test_transfer_benchmark.py",
    "tests/integration/test_wireguard_tunnel.py",
    "tests/test_direct_to_disk.py",
    "tests/test_release_hardening.py",
    "tests/test_resume_after_fast_start.py",
    "tests/test_rust_calls_match_python.py",  # about a minute on a fast computer
    "tests/test_segment_stealer.py",
    "tests/unit/test_custom_engine.py",
    "tests/unit/test_datanodes_multipart_fix.py",
    "tests/unit/test_vikingfile_turnstile_fix.py",
}


def _discover_modules(profile: str) -> list[str]:
    if profile == "fast":
        suite_dirs = FAST_DIRS
    elif profile == "ci":
        suite_dirs = CI_DIRS
    else:
        suite_dirs = SUITE_DIRS

    modules: list[str] = []
    for suite in suite_dirs:
        suite_path = ROOT / suite
        if not suite_path.is_dir():
            continue
        for test_path in sorted(suite_path.glob("test_*.py")):
            rel = test_path.relative_to(ROOT).as_posix()
            if profile == "fast" and rel in SLOW_FOR_FAST:
                continue
            modules.append(rel)

    for test_path in sorted((ROOT / "tests").glob("test_*.py")):
        rel = test_path.relative_to(ROOT).as_posix()
        if profile == "fast" and rel in SLOW_FOR_FAST:
            continue
        modules.append(rel)
    if profile == "fast":
        for rel in FAST_EXTRA:
            if (ROOT / rel).is_file() and rel not in modules:
                modules.append(rel)
    return modules


def build_jobs(
    *,
    profile: str = "full",
    granularity: str = "module",
    modules: list[str] | None = None,
    timeout: int = 60,
    heavy_timeout: int = 360,
) -> list[tuple[str, list[str], int]]:
    if modules:
        selected = [m.replace("\\", "/") for m in modules]
        jobs = [
            (rel, python_watchdog_command([rel], heavy_timeout if rel in RESOURCE_INTENSIVE else timeout),
             heavy_timeout if rel in RESOURCE_INTENSIVE else timeout)
            for rel in selected
        ]
    elif granularity == "suite":
        suite_dirs = FAST_DIRS if profile == "fast" else (CI_DIRS if profile == "ci" else SUITE_DIRS)
        jobs = [
            (suite, python_watchdog_command(["discover", "-s", suite, "-p", "test_*.py"], heavy_timeout), heavy_timeout)
            for suite in suite_dirs
        ]
        for test_path in sorted((ROOT / "tests").glob("test_*.py")):
            rel = test_path.relative_to(ROOT).as_posix()
            if profile == "fast" and rel in SLOW_FOR_FAST:
                continue
            job_timeout = heavy_timeout if rel in RESOURCE_INTENSIVE else timeout
            jobs.append((rel, python_watchdog_command([rel], job_timeout), job_timeout))
    else:
        jobs = []
        for rel in _discover_modules(profile):
            job_timeout = heavy_timeout if rel in RESOURCE_INTENSIVE else timeout
            jobs.append((rel, python_watchdog_command([rel], job_timeout), job_timeout))

    try:
        timings = json.loads(TIMINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        timings = {}
    if granularity == "module":
        jobs.sort(key=lambda job: (-float(timings.get(job[0], 0.0)), job[0]))
    return jobs


def _save_timings(results: dict[str, dict]) -> None:
    try:
        prior = json.loads(TIMINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        prior = {}
    for name, result in results.items():
        if result.get("seconds") is not None:
            prior[name] = float(result["seconds"])
    TIMINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = TIMINGS_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(prior, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(TIMINGS_PATH)


def _safe_name(name: str) -> str:
    return "".join(char if char.isalnum() or char in "._-" else "_" for char in name)


def run_job(
    name: str,
    command: list[str],
    timeout: int,
    temp_root: Path,
    heavy_gate: threading.Semaphore,
    heartbeat: Heartbeat,
) -> dict:
    safe = _safe_name(name)
    temp_dir = temp_root / safe
    temp_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(temp_dir)
    env["PYTHONIOENCODING"] = "utf-8"
    # Keep tests out of the real password store; the engine then keeps secrets in memory.
    env.setdefault("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    gate = heavy_gate if name in RESOURCE_INTENSIVE else nullcontext()
    with gate:
        heartbeat.start_job(name)
        try:
            res = run_managed(
                command,
                cwd=ROOT,
                env=env,
                timeout=timeout,
                log_path=LOGS_DIR / f"{safe}.log",
            )
        finally:
            heartbeat.finish_job(name)

    if res.timed_out:
        tail = res.output[-1500:] if res.output else ""
        msg = f"timeout after {timeout}s" + (f"\n{tail}" if tail else "")
        return {"name": name, "status": "failed", "seconds": res.seconds, "output": msg}
    if res.error:
        return {"name": name, "status": "failed", "seconds": res.seconds, "output": res.error}
    return {
        "name": name,
        "status": "passed" if res.returncode == 0 else "failed",
        "seconds": res.seconds,
        "output": res.output,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Python test suite")
    parser.add_argument(
        "-j", "--jobs", type=int, default=min(8, os.cpu_count() or 2),
        help="concurrent test processes (default: min(8, cpu count); pass 1 for serial)",
    )
    parser.add_argument(
        "--profile", choices=("fast", "ci", "full"), default="full",
        help="fast: unit tests; ci: unit+integration+root; full: adds browser, crawling, e2e",
    )
    parser.add_argument("--granularity", choices=("module", "suite"), default="module")
    parser.add_argument(
        "--heavy-jobs", type=int, default=2,
        help="maximum simultaneous heavy/native modules (default: 2)",
    )
    parser.add_argument("--timeout", type=int, default=60, help="per-module timeout for standard tests (s)")
    parser.add_argument("--heavy-timeout", type=int, default=360, help="per-module timeout for heavy tests (s)")
    parser.add_argument("--heartbeat", type=float, default=20.0, help="progress heartbeat interval in seconds (0=off)")
    parser.add_argument("--modules", nargs="*", help="run only these specific test module paths")
    args = parser.parse_args()

    jobs = build_jobs(
        profile=args.profile,
        granularity=args.granularity,
        modules=args.modules,
        timeout=args.timeout,
        heavy_timeout=args.heavy_timeout,
    )
    if not jobs:
        print("No test jobs found", flush=True)
        return 1
    workers = max(1, min(args.jobs, len(jobs)))
    failed = False
    results_by_name: dict[str, dict] = {}
    run_started = time.monotonic()
    heavy_gate = threading.Semaphore(max(1, min(args.heavy_jobs, workers)))

    with tempfile.TemporaryDirectory(prefix="transfer-tests-", ignore_cleanup_errors=True) as temp_root_str:
        temp_root = Path(temp_root_str)
        print(
            f"=== Running {len(jobs)} Python test job(s) [{args.profile}] with {workers} worker(s) "
            f"(heavy cap: {args.heavy_jobs}) ===",
            flush=True,
        )
        with Heartbeat(interval=args.heartbeat, label="python-tests") as heartbeat:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(run_job, name, command, job_timeout, temp_root, heavy_gate, heartbeat): name
                    for name, command, job_timeout in jobs
                }
                for future in as_completed(futures):
                    name = futures[future]
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = {
                            "name": name,
                            "status": "failed",
                            "seconds": 0.0,
                            "output": f"runner error: {type(exc).__name__}: {exc}",
                        }
                    results_by_name[name] = result
                    if result["status"] == "passed":
                        print(f"PASSED: {result['name']} ({result['seconds']}s)", flush=True)
                    else:
                        failed = True
                        print(f"FAILED: {result['name']} ({result['seconds']}s)", flush=True)
                        if result.get("output"):
                            print(result["output"][-1500:], flush=True)

    _save_timings(results_by_name)
    for result in results_by_name.values():
        if result["status"] != "passed":
            print(f"=== FAILED {result['name']} ===\n{(result.get('output') or '')[-1500:]}", flush=True)
    print(f"=== Finished in {round(time.monotonic() - run_started, 2)}s ===", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
