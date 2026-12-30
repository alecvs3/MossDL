"""CLI Runner for the MossDL Cross-UI Parity Testing Framework.

Examples:
  python -m rust_migration.parity.runner
  python -m rust_migration.parity.runner --record-golden
  python -m rust_migration.parity.runner --compare-golden
  python -m rust_migration.parity.runner --suite s01,s03,s05 --fuzz-steps 25 --seed 42
  python -m rust_migration.parity.runner --driver rust-ipc --rust-cmd "mossdl-ui.exe --test-bridge" --compare-golden
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rust_migration.parity.drivers.rust_ipc_driver import RustIpcDriver
from rust_migration.parity.drivers.tauri_web_driver import TauriWebDriver
from rust_migration.parity.engine_harness import EngineHarness
from rust_migration.parity.guardrails import (
    ARTIFACTS_DIR,
    compare_golden,
    save_golden,
    write_failure_bundle,
)
from rust_migration.parity.protocol import ScenarioResult, UiDriver
from rust_migration.parity.scenarios import ScenarioContext, ScenarioSpec
from rust_migration.parity.scenarios import (
    s01_onboarding_and_themes,
    s02_navigation_menus_and_hotkeys,
    s03_downloads_buttons_and_lifecycle,
    s04_selection_and_multipart_edge_cases,
    s05_live_updates_and_races,
    s06_explore_captchas_routes_history,
    s07_settings_and_persistence,
    s08_fault_injection_and_stress,
)

ALL_SCENARIOS: list[ScenarioSpec] = [
    s01_onboarding_and_themes.SCENARIO,
    s02_navigation_menus_and_hotkeys.SCENARIO,
    s03_downloads_buttons_and_lifecycle.SCENARIO,
    s04_selection_and_multipart_edge_cases.SCENARIO,
    s05_live_updates_and_races.SCENARIO,
    s06_explore_captchas_routes_history.SCENARIO,
    s07_settings_and_persistence.SCENARIO,
    s08_fault_injection_and_stress.SCENARIO,
]


def _make_driver(args: argparse.Namespace, harness: EngineHarness) -> UiDriver:
    if args.driver == "rust-ipc":
        if not args.rust_cmd:
            raise SystemExit("--rust-cmd is required when --driver rust-ipc is used")
        return RustIpcDriver(harness, rust_cmd=args.rust_cmd)
    return TauriWebDriver(harness)


def run_scenario(spec: ScenarioSpec, args: argparse.Namespace) -> ScenarioResult:
    t0 = time.perf_counter()
    harness = EngineHarness()
    driver = _make_driver(args, harness)
    ctx = ScenarioContext(driver=driver, harness=harness, fuzz_steps=args.fuzz_steps, seed=args.seed)
    error_msg: str | None = None
    golden_diffs: list[str] = []
    artifact_dir: str | None = None
    final_state = None

    try:
        driver.start(fresh_profile=spec.fresh_profile)
        spec.run(ctx)
        final_state = driver.project_state()
        ctx.violations.extend(driver.collect_runtime_errors())

        if args.record_golden:
            save_golden(spec.id, ctx.checkpoints, harness.rpc_log)
        elif args.compare_golden:
            golden_diffs = compare_golden(
                spec.id,
                ctx.checkpoints,
                harness.rpc_log,
                compare_rpcs=(args.driver == "tauri-web"),
            )
    except Exception as exc:
        error_msg = f"{type(exc).__name__}: {exc}"
        try:
            final_state = driver.project_state()
        except Exception:
            final_state = None
        try:
            ctx.violations.extend(driver.collect_runtime_errors())
        except Exception:
            pass
    finally:
        hard_violations = [v for v in ctx.violations if v.severity == "error"]
        passed = error_msg is None and not hard_violations and not golden_diffs
        if not passed:
            bundle = write_failure_bundle(
                spec.id,
                steps=ctx.steps,
                state=final_state,
                rpc_log=harness.rpc_log,
                violations=ctx.violations,
                error=error_msg,
                golden_diffs=golden_diffs,
            )
            try:
                driver.save_screenshot(str(bundle / "failure.png"))
            except Exception:
                pass
            artifact_dir = str(bundle)
        try:
            driver.stop()
        finally:
            harness.close()

    return ScenarioResult(
        scenario_id=spec.id,
        title=spec.title,
        passed=passed,
        duration_ms=(time.perf_counter() - t0) * 1000,
        steps=ctx.steps,
        violations=ctx.violations,
        rpc_count=len(harness.rpc_log),
        error=error_msg,
        golden_diffs=golden_diffs,
        artifact_dir=artifact_dir,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MossDL Cross-UI Parity Testing Framework")
    parser.add_argument("--driver", choices=["tauri-web", "rust-ipc"], default="tauri-web")
    parser.add_argument("--rust-cmd", default="", help="Command to launch Rust UI binary in --test-bridge mode")
    parser.add_argument("--suite", default="", help="Comma-separated scenario prefixes (e.g. s01,s03)")
    parser.add_argument("--record-golden", action="store_true", help="Record golden canonical state + RPC contracts")
    parser.add_argument("--compare-golden", action="store_true", help="Compare against recorded golden contracts")
    parser.add_argument("--fuzz-steps", type=int, default=30, help="Number of seeded fuzzer transitions in s08")
    parser.add_argument("--seed", type=int, default=42, help="PRNG seed for deterministic UI fuzzing")
    args = parser.parse_args(argv)

    selected = ALL_SCENARIOS
    if args.suite:
        prefixes = [p.strip().lower() for p in args.suite.split(",") if p.strip()]
        selected = [s for s in ALL_SCENARIOS if any(s.id.lower().startswith(p) for p in prefixes)]
        if not selected:
            print(f"[UI-PARITY] No scenarios matched --suite {args.suite!r}")
            return 2

    print(f"[UI-PARITY] Driver={args.driver} | Scenarios={len(selected)} | Seed={args.seed} | Mode={'record' if args.record_golden else 'compare' if args.compare_golden else 'verify'}")
    results: list[ScenarioResult] = []
    for spec in selected:
        print(f"  -> Running {spec.id}: {spec.title} ...", flush=True)
        res = run_scenario(spec, args)
        results.append(res)
        status = "PASS" if res.passed else "FAIL"
        warns = sum(1 for v in res.violations if v.severity == "warning")
        print(
            f"     [{status}] {spec.id} ({res.duration_ms:.0f}ms, {len(res.steps)} steps, {res.rpc_count} RPCs, {warns} warnings)",
            flush=True,
        )
        if not res.passed:
            if res.error:
                print(f"       error: {res.error}")
            for v in res.violations:
                if v.severity == "error":
                    print(f"       guardrail[{v.code}]: {v.message}")
            for d in res.golden_diffs[:8]:
                print(f"       golden-diff: {d}")
            if res.artifact_dir:
                print(f"       bundle: {res.artifact_dir}")

    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = ARTIFACTS_DIR / "latest_report.json"
    report_path.write_text(
        json.dumps(
            {
                "driver": args.driver,
                "seed": args.seed,
                "passed": all(r.passed for r in results),
                "total": len(results),
                "passed_count": sum(1 for r in results if r.passed),
                "results": [r.to_dict() for r in results],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    failed = [r for r in results if not r.passed]
    print(f"\n[UI-PARITY] Summary: {len(results) - len(failed)}/{len(results)} passed. Report: {report_path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
