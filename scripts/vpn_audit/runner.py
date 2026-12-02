"""Parallel execution engine, severity scoring, and report formatting."""
from __future__ import annotations

import json
import os
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
ARTIFACT_DIR = ROOT / ".test-artifacts" / "vpn-audit"

SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "INFO": 4}


@dataclass
class AuditFinding:
    case_id: str
    suite: str
    tier: int
    status: str  # PASS | FAIL | WARN | SKIP
    severity: str = "MEDIUM"  # CRITICAL | HIGH | MEDIUM | LOW | INFO
    duration_ms: float = 0.0
    summary: str = ""
    permutation: dict[str, Any] = field(default_factory=dict)
    details: str = ""
    repro: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def make_finding(
    case_id: str,
    suite: str,
    tier: int,
    status: str,
    *,
    severity: str = "MEDIUM",
    duration_ms: float = 0.0,
    summary: str = "",
    permutation: dict[str, Any] | None = None,
    details: str = "",
) -> AuditFinding:
    return AuditFinding(
        case_id=case_id,
        suite=suite,
        tier=tier,
        status=status,
        severity=severity,
        duration_ms=round(duration_ms, 2),
        summary=summary,
        permutation=permutation or {},
        details=details,
        repro=f"python -m scripts.vpn_audit --repro {case_id}",
    )


def run_check(
    case_id: str,
    suite: str,
    tier: int,
    fn: Callable[[], tuple[str, str, str] | None],
    *,
    severity: str = "MEDIUM",
    permutation: dict[str, Any] | None = None,
) -> AuditFinding:
    """Execute a single check, timing it and capturing exceptions cleanly.

    `fn` may return None (PASS), or `(status, summary, details)`.
    """
    t0 = time.perf_counter()
    try:
        res = fn()
        ms = (time.perf_counter() - t0) * 1000.0
        if res is None:
            return make_finding(case_id, suite, tier, "PASS", severity="INFO",
                                duration_ms=ms, summary="ok", permutation=permutation)
        status, summary, details = res
        return make_finding(case_id, suite, tier, status,
                            severity="INFO" if status == "PASS" else severity,
                            duration_ms=ms, summary=summary,
                            permutation=permutation, details=details)
    except AssertionError as exc:
        ms = (time.perf_counter() - t0) * 1000.0
        return make_finding(case_id, suite, tier, "FAIL", severity=severity,
                            duration_ms=ms, summary=str(exc) or "assertion failed",
                            permutation=permutation, details=traceback.format_exc())
    except Exception as exc:
        ms = (time.perf_counter() - t0) * 1000.0
        return make_finding(case_id, suite, tier, "FAIL", severity=severity,
                            duration_ms=ms, summary=f"{type(exc).__name__}: {exc}",
                            permutation=permutation, details=traceback.format_exc())


def _invoke_suite_worker(module_path: str, func_name: str, repro: str | None, live_config: str | None) -> list[dict[str, Any]]:
    """Top-level picklable worker for ProcessPoolExecutor."""
    import importlib
    import sys
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    mod = importlib.import_module(module_path)
    fn = getattr(mod, func_name)
    findings: list[AuditFinding] = fn(repro=repro, live_config=live_config)
    return [f.to_dict() for f in findings]


def run_suites_parallel(
    specs: list[tuple[str, str, str, bool]],
    *,
    workers: int = 4,
    repro: str | None = None,
    live_config: str | None = None,
) -> list[AuditFinding]:
    """Run `(name, module_path, func_name, isolate_process)` specs in parallel."""
    findings: list[AuditFinding] = []
    proc_specs = [s for s in specs if s[3]]
    thread_specs = [s for s in specs if not s[3]]

    # Thread-safe fast suites (Tier 0) run in a thread pool; process-isolated
    # suites (Tier 1) run in separate processes so EngineService / route_http
    # globals and transfer-core sessions never collide across suites.
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(thread_specs) or 1))) as tpool:
        tfuts = {
            tpool.submit(_invoke_suite_worker, mod, fn, repro, live_config): name
            for name, mod, fn, _ in thread_specs
        }
        pfuts = {}
        ppool = ProcessPoolExecutor(max_workers=max(1, min(workers, len(proc_specs) or 1))) if proc_specs else None
        try:
            if ppool is not None:
                pfuts = {
                    ppool.submit(_invoke_suite_worker, mod, fn, repro, live_config): name
                    for name, mod, fn, _ in proc_specs
                }
            for fut in as_completed(list(tfuts.keys()) + list(pfuts.keys())):
                name = tfuts.get(fut) or pfuts.get(fut) or "unknown"
                try:
                    for raw in fut.result():
                        findings.append(AuditFinding(**raw))
                except Exception as exc:
                    findings.append(make_finding(
                        f"{name}.crash", name, 1, "FAIL", severity="HIGH",
                        summary=f"Suite worker crashed: {type(exc).__name__}: {exc}",
                        details=traceback.format_exc(),
                    ))
        finally:
            if ppool is not None:
                ppool.shutdown(wait=True, cancel_futures=False)
    return findings


def write_report(findings: list[AuditFinding], elapsed_s: float, output_path: Path | None = None) -> Path:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    target = output_path or (ARTIFACT_DIR / "latest.json")
    counts = {k: sum(1 for f in findings if f.status == k) for k in ("PASS", "FAIL", "WARN", "SKIP")}
    payload = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "elapsed_seconds": round(elapsed_s, 3),
        "counts": counts,
        "findings": [f.to_dict() for f in findings],
    }
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target


def format_terminal_report(findings: list[AuditFinding], elapsed_s: float, report_path: Path, verbose: bool = False) -> str:
    counts = {k: sum(1 for f in findings if f.status == k) for k in ("PASS", "FAIL", "WARN", "SKIP")}
    lines = [
        "",
        "=" * 78,
        f"  VPN PERMUTATION AUDIT  |  {len(findings)} checks in {elapsed_s:.2f}s",
        f"  PASS: {counts['PASS']}   FAIL: {counts['FAIL']}   WARN: {counts['WARN']}   SKIP: {counts['SKIP']}",
        "=" * 78,
    ]
    # Per-suite rollup
    suites: dict[str, list[AuditFinding]] = {}
    for f in findings:
        suites.setdefault(f.suite, []).append(f)
    lines.append(f"  {'SUITE':<24} {'PASS':>5} {'FAIL':>5} {'WARN':>5} {'SKIP':>5} {'TIME':>9}")
    lines.append("  " + "-" * 58)
    for suite_name, items in sorted(suites.items()):
        p = sum(1 for x in items if x.status == "PASS")
        fl = sum(1 for x in items if x.status == "FAIL")
        w = sum(1 for x in items if x.status == "WARN")
        sk = sum(1 for x in items if x.status == "SKIP")
        ms = sum(x.duration_ms for x in items)
        lines.append(f"  {suite_name:<24} {p:>5} {fl:>5} {w:>5} {sk:>5} {ms:>7.0f}ms")

    issues = [f for f in findings if f.status in ("FAIL", "WARN")]
    issues.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.suite, f.case_id))
    if issues:
        lines.append("")
        lines.append("  FINDINGS (sorted by severity):")
        lines.append("  " + "-" * 74)
        for item in issues:
            tag = f"[{item.status}:{item.severity}]"
            lines.append(f"  {tag:<18} {item.case_id} ({item.duration_ms:.0f}ms)")
            lines.append(f"      {item.summary}")
            if item.permutation:
                lines.append(f"      perm: {json.dumps(item.permutation, sort_keys=True)}")
            if verbose and item.details:
                for dl in item.details.strip().splitlines()[:8]:
                    lines.append(f"      | {dl}")
            lines.append(f"      repro: {item.repro}")
    lines.append("")
    lines.append(f"  JSON report: {report_path}")
    lines.append("=" * 78)
    return "\n".join(lines)
