"""Master verification runner with tiered profiles, git-diff routing, and hang protection."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._proc import Heartbeat, run_managed  # noqa: E402

LOGS_DIR = ROOT / ".test-artifacts" / "logs" / "quality-gate"


@dataclass(frozen=True)
class CheckSpec:
    name: str
    command: list[str]
    timeout: int
    extra_env: dict[str, str] | None = None
    cwd: Path | None = None


def _redact(value: str) -> str:
    value = re.sub(
        r"(?i)(authorization|cookie|token|password|secret|signature)\s*[:=]\s*[^\s,;]+",
        r"\1=<redacted>",
        value,
    )
    return re.sub(r"https?://[^\s'\"]+", "<url-redacted>", value)


def _git_changed_files(base: str | None = None) -> list[str]:
    """Return workspace-relative POSIX paths for modified, staged, and untracked files."""
    files: set[str] = set()
    cmds = [
        ["git", "diff", "--name-only", base] if base else ["git", "diff", "--name-only", "HEAD"],
        ["git", "ls-files", "--others", "--exclude-standard"],
    ]
    for cmd in cmds:
        try:
            proc = subprocess.run(
                cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    cleaned = line.strip().replace("\\", "/")
                    if cleaned:
                        files.add(cleaned)
        except Exception:
            continue
    return sorted(files)


def _rust_test_command() -> list[str]:
    if shutil.which("cargo-nextest"):
        return [
            "cargo", "nextest", "run",
            "--manifest-path", "src-tauri/Cargo.toml",
            "--workspace",
            "--features", "transfer-core/test-helpers",
            "--tests",
            "--test-threads", "4",  # nextest does not read RUST_TEST_THREADS
        ]
    return [
        "cargo", "test",
        "--manifest-path", "src-tauri/Cargo.toml",
        "--workspace",
        "--features", "transfer-core/test-helpers",
        "--tests",
    ]


# Folders and files the native app (rust_migration/mossdl-ui) is built from.
NATIVE_UI_SOURCES = (
    "rust_migration/mossdl-ui/",
    "src-tauri/crates/ui-model/",
    "src-tauri/crates/engine-host/",
    "src-tauri/crates/platform-shell/",
    "src-tauri/crates/file-types/",
    "src-tauri/crates/control-plane/",
    "src/figma/assets/",
    "src/i18n/locales/",
    "engine/settings_schema.json",
    "engine/file_types.json",
)


def _build_checks(args: argparse.Namespace) -> list[CheckSpec]:
    python = sys.executable
    npm = "npm.cmd" if os.name == "nt" else "npm"
    py_jobs = str(min(6, os.cpu_count() or 4))
    profile = "fast" if args.changed else args.profile

    has_ext_deps = (ROOT / "browser_extension" / "node_modules").is_dir()
    has_cyberdrop_ref = (ROOT / "clone_reference" / "cyberdrop-dl").is_dir()
    py_timeout = 180 if profile == "fast" else (900 if profile == "ci" else 900)

    root_hygiene = CheckSpec(
        "root-hygiene",
        [
            python, "-c",
            "from pathlib import Path; import sys; "
            "root_tests = list(Path('.').glob('test_*.py')); "
            "(print(f'Root hygiene error: loose test files in root: {root_tests}'), sys.exit(1)) "
            "if root_tests else print('Root is clean')",
        ],
        timeout=30,
    )
    contract_scanner = CheckSpec("contract-scanner", [python, "scripts/contract_scanner.py"], timeout=60)
    i18n_integrity = CheckSpec("i18n-integrity", [python, "scripts/i18n_verify.py"], timeout=30)
    ui_guardrails = CheckSpec("ui-static-guardrails", [python, "scripts/ui_static_guardrails.py"], timeout=30)
    duplication = CheckSpec("duplication-check", [npm, "run", "bloat:dups"], timeout=120)
    dead_py = CheckSpec(
        "dead-code-python",
        [python, "-m", "vulture", "engine/", ".vulture_whitelist", "--min-confidence", "90"],
        timeout=90,
    )
    dead_fe = CheckSpec("dead-code-frontend", [npm, "run", "bloat:dead"], timeout=120)
    fe_typecheck = CheckSpec("frontend-typecheck", [npm, "run", "typecheck"], timeout=90)
    fe_tests = CheckSpec("frontend-tests", ["node", "scripts/run_frontend_tests.mjs"], timeout=90)
    fe_build = CheckSpec("frontend-build", [npm, "run", "build"], timeout=150)
    ext_bundle_freshness = CheckSpec(
        "extension-bundle-freshness",
        [
            python, "-c",
            "import hashlib, pathlib, sys; "
            "src = pathlib.Path('browser_extension/src'); "
            "d = hashlib.sha256(); "
            "[d.update(p.name.encode()) or d.update(p.read_bytes()) for p in sorted(src.glob('*.ts'))]; "
            "hash_file = pathlib.Path('browser_extension/build/common/source.sha256'); "
            "actual = hash_file.read_text(encoding='utf-8').strip() if hash_file.is_file() else ''; "
            "(print('Stale browser_extension/build/common bundle; run npm run build --prefix browser_extension'), sys.exit(1)) "
            "if actual != d.hexdigest() else print('Extension bundles match source.sha256')",
        ],
        timeout=30,
    )
    ext_tests = CheckSpec(
        "extension-tests",
        ["node", "scripts/test.mjs"],
        timeout=90,
        cwd=ROOT / "browser_extension",
    )
    rust_check = CheckSpec(
        "rust-check",
        [
            "cargo", "check",
            "--manifest-path", "src-tauri/Cargo.toml",
            "--workspace",
            "--features", "transfer-core/test-helpers",
            "--tests",
        ],
        timeout=300,
    )
    rust_tests = CheckSpec(
        "rust-tests",
        _rust_test_command(),
        timeout=600,
        extra_env={"RUST_TEST_THREADS": "4"},
    )
    # Runs in its own folder: Cargo reads the 8 MB stack GPUI needs from the .cargo folder there.
    native_ui_dir = ROOT / "rust_migration" / "mossdl-ui"
    native_ui = [
        CheckSpec(
            "native-ui-tests",
            ["cargo", "test", "--features", "driver", "--lib", "--test", "ui"],
            timeout=900,
            extra_env={"RUST_TEST_THREADS": "4"},
            cwd=native_ui_dir,
        ),
        CheckSpec(
            "python-rust-parity",
            [
                python, "-m", "unittest",
                "rust_migration.parity.test_wave1_differential",
                "rust_migration.parity.test_wave2_differential",
            ],
            timeout=60,
        ),
    ] if (native_ui_dir / "Cargo.toml").is_file() else []
    py_tests = CheckSpec(
        "python-tests",
        [
            python, "scripts/run_all_tests.py",
            "--profile", profile,
            "-j", py_jobs,
            "--heartbeat", "0",
        ],
        timeout=py_timeout,
    )
    vcr_suite = CheckSpec(
        "vcr-suite",
        [python, "-m", "unittest", "tests.canary.vcr.test_vcr_all_plugins"],
        timeout=60,
    )
    chaos_lab = CheckSpec(
        "chaos-lab",
        [python, "-m", "unittest", "tests.chaos.test_chaos_suite"],
        timeout=120,
    )
    provider_health = CheckSpec(
        "provider-health",
        [python, "scripts/import_cyberdrop_plugins.py", "check"] + (["--live"] if args.live else []),
        timeout=120,
    )

    if args.changed:
        changed = _git_changed_files(args.base)
        if not changed:
            print("No git diff detected; running fast profile.", flush=True)
        else:
            print(f"Routing checks for {len(changed)} changed file(s)...", flush=True)
            selected: list[CheckSpec] = [root_hygiene]
            touched_py = any(p.startswith(("engine/", "tests/", "benchmark/explore_corpus/")) and p.endswith(".py") for p in changed)
            touched_fe = any(p.startswith(("src/", "i18n/")) or (p.startswith("tests/") and p.endswith((".ts", ".mjs"))) for p in changed)
            touched_rust = any(p.startswith("src-tauri/") for p in changed)
            touched_native_ui = any(p.startswith(NATIVE_UI_SOURCES) for p in changed)
            touched_parity = any(p.startswith(("engine/", "rust_migration/parity/")) for p in changed)
            touched_ext = any(p.startswith("browser_extension/") for p in changed)
            touched_shared = any(p in {"package.json", "tsconfig.json"} or p.startswith("scripts/") for p in changed)
            touched_vcr = any(
                p.startswith(("tests/canary/vcr/", "plugins/", "engine/providers/"))
                for p in changed
            )
            touched_chaos = any(
                p.startswith(("tests/chaos/", "src-tauri/crates/transfer-core/")) or p == "engine/service.py"
                for p in changed
            )

            if touched_shared:
                touched_py = touched_fe = touched_rust = touched_vcr = touched_chaos = True

            if touched_py:
                changed_test_mods = [
                    p for p in changed
                    if p.startswith("tests/") and Path(p).name.startswith("test_") and p.endswith(".py")
                    and not p.startswith(("tests/canary/vcr/", "tests/chaos/"))
                    and (ROOT / p).is_file()
                ]
                touched_engine = any(p.startswith(("engine/", "benchmark/explore_corpus/")) for p in changed)
                selected.append(contract_scanner)
                if changed_test_mods and not touched_engine and not touched_shared:
                    selected.append(CheckSpec(
                        "python-tests",
                        [python, "scripts/run_all_tests.py", "-j", py_jobs, "--heartbeat", "0", "--modules", *changed_test_mods],
                        timeout=180,
                    ))
                else:
                    selected.append(py_tests)
            if touched_vcr:
                selected.append(vcr_suite)
            if touched_chaos:
                selected.append(chaos_lab)
            if touched_fe:
                selected.extend([i18n_integrity, ui_guardrails, fe_typecheck, fe_tests])
            if touched_ext:
                selected.append(ext_bundle_freshness)
                if has_ext_deps:
                    selected.append(ext_tests)
            if touched_rust:
                selected.append(rust_tests)
            if touched_native_ui:
                selected.extend(native_ui)
            elif touched_parity:
                selected.extend(spec for spec in native_ui if spec.name == "python-rust-parity")
            if len(selected) > 1:
                return selected

    if profile == "fast":
        checks = [root_hygiene, i18n_integrity, ui_guardrails, contract_scanner, ext_bundle_freshness, fe_typecheck, fe_tests, vcr_suite, py_tests, rust_check]
        if has_ext_deps:
            checks.append(ext_tests)
        return checks

    checks = [
        root_hygiene,
        i18n_integrity,
        ui_guardrails,
        duplication,
        dead_py,
        contract_scanner,
        ext_bundle_freshness,
        dead_fe,
        vcr_suite,
        chaos_lab,
        py_tests,
        fe_tests,
        fe_build,
        rust_tests,
        *native_ui,
    ]
    if has_ext_deps:
        checks.append(ext_tests)
    # Avoid duplicating test_cyberdrop_import.py when the reference repo is present (unless --live).
    if args.live or not has_cyberdrop_ref:
        checks.append(provider_health)
    if args.live:
        checks.append(CheckSpec(
            "adblock-live",
            [python, "-m", "unittest", "tests.live.test_adblock_live"],
            timeout=120,
        ))
    return checks


def _run_check(spec: CheckSpec, timeout_override: int | None, temp_dir: Path, heartbeat: Heartbeat) -> dict[str, Any]:
    timeout = timeout_override if timeout_override is not None else spec.timeout
    temp_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "TEMP": str(temp_dir),
        "TMP": str(temp_dir),
        "TMPDIR": str(temp_dir),
        "PYTHONIOENCODING": "utf-8",
    })
    if spec.extra_env:
        env.update(spec.extra_env)

    heartbeat.start_job(spec.name)
    try:
        res = run_managed(
            spec.command,
            cwd=spec.cwd or ROOT,
            env=env,
            timeout=timeout,
            log_path=LOGS_DIR / f"{spec.name}.log",
        )
    finally:
        heartbeat.finish_job(spec.name)

    output = _redact(res.output)
    if res.timed_out:
        return {
            "name": spec.name,
            "status": "failed",
            "error": f"timeout after {timeout}s",
            "seconds": res.seconds,
            "output_tail": _failure_text(output),
        }
    if res.error:
        return {
            "name": spec.name,
            "status": "environment_error",
            "error": res.error,
            "seconds": res.seconds,
        }
    return {
        "name": spec.name,
        "status": "passed" if res.returncode == 0 else "failed",
        "returncode": res.returncode,
        "seconds": res.seconds,
        "output_tail": _failure_text(output),
    }


def _failure_text(output: str) -> str:
    """Every failure the Python runner summed up, or else the end of the output."""
    start = output.find("=== FAILED")
    return output[start:start + 20000] if start >= 0 else output[-2000:]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the MossDL verification & quality gate")
    parser.add_argument("--live", action="store_true", help="run configured live provider checks as well")
    parser.add_argument(
        "-j", "--jobs", type=int, default=min(4, os.cpu_count() or 2),
        help="concurrent checks (default: min(4, cpu count); pass 1 for serial)",
    )
    parser.add_argument(
        "--profile", choices=("fast", "ci", "full"), default="full",
        help="fast: quick local sanity; ci: PR/pre-merge gate; full: complete suite including e2e",
    )
    parser.add_argument("--changed", action="store_true", help="route only gates affected by git diff")
    parser.add_argument("--base", help="git base ref for --changed (default: HEAD)")
    parser.add_argument("--only", help="comma-separated list of gate names to run")
    parser.add_argument("--skip", help="comma-separated list of gate names to skip")
    parser.add_argument("--list", action="store_true", help="list selected gates and exit")
    parser.add_argument("--timeout", type=int, default=None, help="override per-gate timeout in seconds")
    parser.add_argument("--heartbeat", type=float, default=20.0, help="progress heartbeat interval in seconds (0=off)")
    args = parser.parse_args()

    checks = _build_checks(args)
    if args.only:
        wanted = {name.strip() for name in args.only.split(",") if name.strip()}
        checks = [spec for spec in checks if spec.name in wanted]
    if args.skip:
        skipped = {name.strip() for name in args.skip.split(",") if name.strip()}
        checks = [spec for spec in checks if spec.name not in skipped]

    if args.list:
        for spec in checks:
            print(f"{spec.name:20s} timeout={args.timeout or spec.timeout}s  cmd={' '.join(spec.command)}")
        return 0

    if not checks:
        print("No checks selected.", flush=True)
        return 1

    workers = max(1, min(args.jobs, len(checks)))
    mode = "changed" if args.changed else args.profile
    print(f"=== Running {len(checks)} check(s) [{mode}] with {workers} worker(s) ===", flush=True)
    run_started = time.monotonic()
    results_by_name: dict[str, dict[str, Any]] = {}

    with tempfile.TemporaryDirectory(prefix="transfer-quality-gate-", ignore_cleanup_errors=True) as temp_root_str:
        temp_root = Path(temp_root_str)
        with Heartbeat(interval=args.heartbeat, label="quality-gate") as heartbeat:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(_run_check, spec, args.timeout, temp_root / spec.name, heartbeat): spec.name
                    for spec in checks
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
                            "error": f"runner error: {type(exc).__name__}: {exc}",
                        }
                    results_by_name[name] = result
                    marker = "PASSED" if result["status"] == "passed" else "FAILED"
                    print(f"{marker}: {name} ({result['seconds']}s)", flush=True)

    results = [results_by_name[spec.name] for spec in checks]
    report = {
        "schema": 1,
        "mode": mode,
        "root": str(ROOT),
        "results": results,
        "summary": {
            "checks": len(results),
            "passed": sum(item["status"] == "passed" for item in results),
            "failed": sum(item["status"] != "passed" for item in results),
            "seconds": round(time.monotonic() - run_started, 2),
        },
    }
    output = ROOT / ".test-artifacts" / "quality-gate.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for item in results:
        if item["status"] != "passed":
            print(f"--- {item['name']} output tail ---", flush=True)
            print(item.get("output_tail") or item.get("error") or "(no output)", flush=True)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
