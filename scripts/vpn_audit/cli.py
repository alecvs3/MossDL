"""CLI entrypoint for the high-speed parallel VPN permutation auditor."""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .runner import format_terminal_report, run_suites_parallel, write_report

# (suite_name, tier, module_path, func_name, isolate_process)
SUITE_REGISTRY: list[tuple[str, int, str, str, bool]] = [
    ("static_leaks", 0, "scripts.vpn_audit.static_leaks", "run_suite", False),
    ("fuzz_wg_conf", 0, "scripts.vpn_audit.fuzz_wg_conf", "run_suite", False),
    ("fuzz_routes", 0, "scripts.vpn_audit.fuzz_routes", "run_suite", False),
    ("matrix", 1, "scripts.vpn_audit.suites.matrix", "run_suite", True),
    ("races", 1, "scripts.vpn_audit.suites.races", "run_suite", True),
    ("stack", 1, "scripts.vpn_audit.suites.stack", "run_suite", True),
    ("lifecycle", 1, "scripts.vpn_audit.suites.lifecycle", "run_suite", True),
    ("live_smoke", 2, "scripts.vpn_audit.suites.live_smoke", "run_suite", True),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="High-speed parallel VPN & routing permutation auditor")
    parser.add_argument("--tier", choices=["0", "1", "2", "all"], default="all",
                        help="Tier to run: 0=static/fuzz, 1=local real-network lab, 2=live smoke, all=0+1 (default)")
    parser.add_argument("--filter", dest="suite_filter", default="",
                        help="Comma-separated suite names to include (e.g. races,stack)")
    parser.add_argument("--repro", default=None, help="Run a single case_id reproducer")
    parser.add_argument("--workers", type=int, default=4, help="Parallel worker count (default: 4)")
    parser.add_argument("--live-config", default=None, help="JSON config path for Tier 2 live smoke")
    parser.add_argument("--json", dest="json_out", default=None, help="Custom JSON report output path")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print detailed tracebacks/context")
    args = parser.parse_args(argv)

    allowed_tiers = {0, 1} if args.tier == "all" else {int(args.tier)}
    if args.live_config and args.tier == "all":
        allowed_tiers.add(2)

    want_suites = {s.strip() for s in args.suite_filter.split(",") if s.strip()}
    if args.repro:
        prefix = args.repro.split(".", 1)[0]
        want_suites = {prefix}
        allowed_tiers = {0, 1, 2}

    selected = [
        (name, mod, fn, isolate)
        for name, tier, mod, fn, isolate in SUITE_REGISTRY
        if tier in allowed_tiers and (not want_suites or name in want_suites)
    ]
    if not selected:
        print("No audit suites matched the given --tier / --filter / --repro.", file=sys.stderr)
        return 2

    t0 = time.perf_counter()
    findings = run_suites_parallel(
        selected,
        workers=max(1, args.workers),
        repro=args.repro,
        live_config=args.live_config,
    )
    elapsed_s = time.perf_counter() - t0

    report_path = write_report(findings, elapsed_s, Path(args.json_out) if args.json_out else None)
    print(format_terminal_report(findings, elapsed_s, report_path, verbose=args.verbose))

    has_fail = any(f.status == "FAIL" for f in findings)
    return 1 if has_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
