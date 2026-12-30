"""Automated Runtime Guardrails & Golden Contract Comparator.

Implements the non-obvious guardrails documented in PRECEDENTS_AND_GUARDRAILS.md:
  1. WCAG 2.1 contrast ratio math (>= 4.5 AA normal text)
  2. Engine-truth invariant (UI cannot fabricate tasks or drift from SQLite)
  3. Golden contract persistence & structural comparison (Tauri vs future Rust UI)
  4. Self-contained failure bundle writer for delta-debugging
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from rust_migration.parity.protocol import (
    CanonicalAppState,
    GuardrailViolation,
    RpcCallRecord,
    diff_canonical_states,
    diff_rpc_contracts,
)

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
ARTIFACTS_DIR = Path(__file__).resolve().parents[2] / ".test-artifacts" / "ui-parity"


def parse_rgb(color: str) -> tuple[float, float, float] | None:
    m = re.match(r"rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)", color or "")
    if not m:
        return None
    return float(m.group(1)), float(m.group(2)), float(m.group(3))


def relative_luminance(rgb: tuple[float, float, float]) -> float:
    def ch(v: float) -> float:
        s = v / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast_ratio(fg: str, bg: str) -> float:
    c1, c2 = parse_rgb(fg), parse_rgb(bg)
    if not c1 or not c2:
        return 0.0
    l1, l2 = relative_luminance(c1), relative_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def check_engine_truth_invariant(
    ui_state: CanonicalAppState,
    db_tasks: list[dict[str, Any]],
    *,
    expect_on_downloads: bool = True,
) -> list[GuardrailViolation]:
    """Verify UI does not hallucinate tasks absent from SQLite or hide active DB tasks."""
    violations: list[GuardrailViolation] = []
    if not expect_on_downloads or ui_state.active_page != "downloads":
        return violations

    db_non_empty = len(db_tasks) > 0
    ui_rows = len(ui_state.visible_rows)
    if not db_non_empty and ui_rows > 0:
        violations.append(
            GuardrailViolation(
                code="ENGINE_TRUTH_PHANTOM_ROWS",
                severity="error",
                message=f"UI rendered {ui_rows} download row(s) while SQLite has 0 tasks",
                details={"ui_rows": [r.name for r in ui_state.visible_rows]},
            )
        )
    if db_non_empty and ui_rows == 0 and not ui_state.wizard_visible:
        violations.append(
            GuardrailViolation(
                code="ENGINE_TRUTH_MISSING_ROWS",
                severity="error",
                message=f"SQLite has {len(db_tasks)} task(s) but UI rendered 0 download rows",
            )
        )
    return violations


def save_golden(
    scenario_id: str,
    checkpoints: dict[str, dict[str, Any]],
    rpc_log: list[RpcCallRecord],
) -> Path:
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    path = GOLDEN_DIR / f"{scenario_id}.golden.json"
    payload = {
        "scenario_id": scenario_id,
        "checkpoints": checkpoints,
        "rpc_contract": [r.signature() for r in rpc_log],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def compare_golden(
    scenario_id: str,
    checkpoints: dict[str, dict[str, Any]],
    rpc_log: list[RpcCallRecord],
    *,
    compare_rpcs: bool = True,
) -> list[str]:
    path = GOLDEN_DIR / f"{scenario_id}.golden.json"
    if not path.is_file():
        return [f"Golden file missing for {scenario_id}: run with --record-golden first ({path.name})"]
    golden = json.loads(path.read_text(encoding="utf-8"))
    diffs: list[str] = []
    exp_cp = golden.get("checkpoints", {})
    for cp_name in sorted(set(exp_cp.keys()) | set(checkpoints.keys())):
        if cp_name not in exp_cp:
            diffs.append(f"[checkpoint:{cp_name}] extra checkpoint not in golden")
            continue
        if cp_name not in checkpoints:
            diffs.append(f"[checkpoint:{cp_name}] missing checkpoint expected by golden")
            continue
        cp_diffs = diff_canonical_states(exp_cp[cp_name], checkpoints[cp_name])
        for d in cp_diffs:
            diffs.append(f"[checkpoint:{cp_name}] {d}")

    if compare_rpcs:
        rpc_diffs = diff_rpc_contracts(golden.get("rpc_contract", []), [r.signature() for r in rpc_log])
        diffs.extend(rpc_diffs)
    return diffs


def write_failure_bundle(
    scenario_id: str,
    *,
    steps: list[str],
    state: CanonicalAppState | None,
    rpc_log: list[RpcCallRecord],
    violations: list[GuardrailViolation],
    error: str | None,
    golden_diffs: list[str],
) -> Path:
    bundle_dir = ARTIFACTS_DIR / "failures" / scenario_id
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "trace.json").write_text(json.dumps({"steps": steps, "error": error}, indent=2), encoding="utf-8")
    if state is not None:
        (bundle_dir / "canonical_state.json").write_text(json.dumps(state.to_dict(), indent=2), encoding="utf-8")
    (bundle_dir / "rpc_transcript.json").write_text(
        json.dumps([r.__dict__ for r in rpc_log], indent=2),
        encoding="utf-8",
    )
    (bundle_dir / "guardrail_violations.json").write_text(
        json.dumps({"violations": [v.to_dict() for v in violations], "golden_diffs": golden_diffs}, indent=2),
        encoding="utf-8",
    )
    return bundle_dir
