"""Active Disk & Network Nemesis Gauntlet (TigerBeetle + Jepsen + SQLite fault patterns).

Tests deep transfer-core / recovery invariants that standard HTTP mocks never hit:
1. Multi-segment (>2 MiB) download through ByteBudgetProxy (RST + swizzle stalls).
2. Pause -> deterministic 1-bit `.part` corruption -> resume (with checksum verification).
3. Pause -> `.part` truncation behind `.ranges.json` -> restart -> resume.
4. Pause -> `.part` chunk rollback (stale bytes) -> restart -> resume (with checksum).
"""

from __future__ import annotations

import hashlib
import json
import random
import tempfile
import time
from pathlib import Path
from typing import Any

from engine import route_http
from engine.models import ResolvedItem
from tests.chaos.helpers import (
    assert_zero_orphans,
    chaos_engine_env,
    set_direct_resolver,
    wait_task_states,
    wait_until,
)
from tests.gauntlet.adv_server import AdvRoute, AdversarialServer, ByteBudgetProxy, WireLogger
from tests.gauntlet.nemesis import (
    corrupt_part_deterministic_bit,
    restore_part_chunk,
    snapshot_part_chunk,
    wait_for_active_part,
)
from tests.gauntlet.runner import _configure_service, _ensure_fresh_binaries


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_nemesis_suite(out_dir: Path) -> dict[str, Any]:
    _ensure_fresh_binaries()
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    # 1. Multi-segment (>2.5 MiB) through ByteBudgetProxy (RST on conn 1 + swizzle stalls on odd conns)
    t0 = time.monotonic()
    payload_big = random.Random(9001).randbytes(3 * 1024 * 1024)
    sha_big = _sha256(payload_big)
    srv1 = AdversarialServer(log_path=out_dir / "n1_server.jsonl")
    proxy1 = ByteBudgetProxy("127.0.0.1", srv1.port, fwd_limit_bytes=128 * 1024, swizzle_delay_s=0.35,
                             log_path=out_dir / "n1_nemesis.jsonl")
    try:
        srv1.set_route("/big.bin", AdvRoute(body=payload_big, etag='"big-v1"', accept_ranges=True))
        with chaos_engine_env("nem_n1_") as (_wd, dest_dir, svc, _cap):
            _configure_service(svc, dest_dir, auto_extract=False, headless=True)
            url = f"{proxy1.base_url}/big.bin"
            set_direct_resolver(svc, lambda u, *_a, **_kw: [ResolvedItem(
                "generic", u, "big.bin", size=len(payload_big), checksum=f"sha256:{sha_big}", direct_url=u,
            )])
            tid = svc.dispatch("add_task", {"url": url, "destination": str(dest_dir)})["id"]
            svc.dispatch("download_task", {"id": tid})
            done = wait_task_states(svc, tid, {"completed", "failed"}, timeout=30.0)
            issues: list[str] = []
            if done.state != "completed":
                issues.append(f"state={done.state} error={done.error}")
            else:
                out_file = dest_dir / "big.bin"
                if not out_file.is_file() or _sha256(out_file.read_bytes()) != sha_big:
                    issues.append("sha256_mismatch")
                try:
                    assert_zero_orphans(dest_dir)
                except AssertionError as exc:
                    issues.append(str(exc))
            results.append({"name": "n1_multiseg_proxy_rst_swizzle", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "issues": issues})
    finally:
        proxy1.close()
        srv1.close()

    # 2. Pause mid-download -> deterministic 1-bit flip in `.part` -> resume (must detect via checksum OR fail, NEVER silently complete corrupt!)
    t0 = time.monotonic()
    payload2 = random.Random(9002).randbytes(3 * 1024 * 1024)
    sha2 = _sha256(payload2)
    srv2 = AdversarialServer(log_path=out_dir / "n2_server.jsonl")
    wire2 = WireLogger(out_dir / "n2_nemesis.jsonl")
    try:
        srv2.set_route("/flip.bin", AdvRoute(body=payload2, etag='"flip-v1"', accept_ranges=True))
        with chaos_engine_env("nem_n2_") as (_wd, dest_dir, svc, _cap):
            _configure_service(svc, dest_dir, auto_extract=False, headless=True)
            url = f"{srv2.base_url}/flip.bin?pipe=trickle(0.08,32768)"
            set_direct_resolver(svc, lambda u, *_a, **_kw: [ResolvedItem(
                "generic", u, "flip.bin", size=len(payload2), checksum=f"sha256:{sha2}", direct_url=u,
            )])
            tid = svc.dispatch("add_task", {"url": url, "destination": str(dest_dir)})["id"]
            svc.dispatch("download_task", {"id": tid})
            part = wait_for_active_part(dest_dir, min_bytes=65536, timeout=10.0)
            issues = []
            done2 = None
            if part is None:
                issues.append("part_never_created")
            else:
                svc.dispatch("pause_task", {"id": tid})
                wait_task_states(svc, tid, {"paused", "completed", "failed"}, timeout=10.0)
                time.sleep(0.2)
                if part.is_file():
                    corrupt_part_deterministic_bit(part, wire2)
                srv2.set_route("/flip.bin", AdvRoute(body=payload2, etag='"flip-v1"', accept_ranges=True))
                svc.dispatch("resume_task", {"id": tid})
                done2 = wait_task_states(svc, tid, {"completed", "failed"}, timeout=25.0)
                out_file = dest_dir / "flip.bin"
                if done2.state != "completed":
                    issues.append(f"did_not_self_heal_corrupted_part: state={done2.state} error={done2.error}")
                else:
                    actual = _sha256(out_file.read_bytes()) if out_file.is_file() else ""
                    if actual != sha2:
                        issues.append(f"SILENT_CORRUPTION: completed with wrong sha256 ({actual[:12]} != {sha2[:12]})")
            results.append({"name": "n2_part_1bit_flip_on_resume", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "issues": issues, "final_state": getattr(done2, "state", None), "error": getattr(done2, "error", None)})
    finally:
        srv2.close()

    # 3. Pause mid-download -> truncate `.part` to half its size behind `.ranges.json` -> resume (must recover intact bytes!)
    t0 = time.monotonic()
    payload3 = random.Random(9003).randbytes(3 * 1024 * 1024)
    sha3 = _sha256(payload3)
    srv3 = AdversarialServer(log_path=out_dir / "n3_server.jsonl")
    try:
        srv3.set_route("/trunc.bin", AdvRoute(body=payload3, etag='"trunc-v1"', accept_ranges=True))
        with chaos_engine_env("nem_n3_") as (_wd, dest_dir, svc, _cap):
            _configure_service(svc, dest_dir, auto_extract=False, headless=True)
            url = f"{srv3.base_url}/trunc.bin?pipe=trickle(0.08,32768)"
            set_direct_resolver(svc, lambda u, *_a, **_kw: [ResolvedItem(
                "generic", u, "trunc.bin", size=len(payload3), checksum=f"sha256:{sha3}", direct_url=u,
            )])
            tid = svc.dispatch("add_task", {"url": url, "destination": str(dest_dir)})["id"]
            svc.dispatch("download_task", {"id": tid})
            part = wait_for_active_part(dest_dir, min_bytes=65536, timeout=10.0)
            issues = []
            done3 = None
            if part is None:
                issues.append("part_never_created")
            else:
                svc.dispatch("pause_task", {"id": tid})
                wait_task_states(svc, tid, {"paused", "completed", "failed"}, timeout=10.0)
                time.sleep(0.2)
                if part.is_file():
                    cur_sz = part.stat().st_size
                    with part.open("r+b") as fh:
                        fh.truncate(cur_sz // 2)
                srv3.set_route("/trunc.bin", AdvRoute(body=payload3, etag='"trunc-v1"', accept_ranges=True))
                svc.dispatch("resume_task", {"id": tid})
                done3 = wait_task_states(svc, tid, {"completed", "failed"}, timeout=25.0)
                out_file = dest_dir / "trunc.bin"
                if done3.state != "completed":
                    issues.append(f"did_not_recover_truncated_part: state={done3.state} error={done3.error}")
                elif not out_file.is_file() or _sha256(out_file.read_bytes()) != sha3:
                    issues.append("SILENT_CORRUPTION_AFTER_TRUNCATE")
            results.append({"name": "n3_part_truncated_behind_ranges", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "issues": issues, "final_state": getattr(done3, "state", None), "error": getattr(done3, "error", None)})
    finally:
        srv3.close()

    # 4. Pause mid-download -> rollback 4KB chunk of `.part` to zeroes/stale bytes -> resume (must never silently complete corrupt!)
    t0 = time.monotonic()
    payload4 = random.Random(9004).randbytes(3 * 1024 * 1024)
    sha4 = _sha256(payload4)
    srv4 = AdversarialServer(log_path=out_dir / "n4_server.jsonl")
    wire4 = WireLogger(out_dir / "n4_nemesis.jsonl")
    try:
        srv4.set_route("/roll.bin", AdvRoute(body=payload4, etag='"roll-v1"', accept_ranges=True))
        with chaos_engine_env("nem_n4_") as (_wd, dest_dir, svc, _cap):
            _configure_service(svc, dest_dir, auto_extract=False, headless=True)
            url = f"{srv4.base_url}/roll.bin?pipe=trickle(0.08,32768)"
            set_direct_resolver(svc, lambda u, *_a, **_kw: [ResolvedItem(
                "generic", u, "roll.bin", size=len(payload4), checksum=f"sha256:{sha4}", direct_url=u,
            )])
            tid = svc.dispatch("add_task", {"url": url, "destination": str(dest_dir)})["id"]
            svc.dispatch("download_task", {"id": tid})
            part = wait_for_active_part(dest_dir, min_bytes=65536, timeout=10.0)
            issues = []
            done4 = None
            if part is None:
                issues.append("part_never_created")
            else:
                svc.dispatch("pause_task", {"id": tid})
                wait_task_states(svc, tid, {"paused", "completed", "failed"}, timeout=10.0)
                time.sleep(0.2)
                if part.is_file():
                    restore_part_chunk(part, b"\x00" * 4096, offset=8192, wire=wire4)
                srv4.set_route("/roll.bin", AdvRoute(body=payload4, etag='"roll-v1"', accept_ranges=True))
                svc.dispatch("resume_task", {"id": tid})
                done4 = wait_task_states(svc, tid, {"completed", "failed"}, timeout=25.0)
                out_file = dest_dir / "roll.bin"
                if done4.state != "completed":
                    issues.append(f"did_not_self_heal_rolled_back_part: state={done4.state} error={done4.error}")
                else:
                    actual = _sha256(out_file.read_bytes()) if out_file.is_file() else ""
                    if actual != sha4:
                        issues.append(f"SILENT_CORRUPTION_AFTER_ROLLBACK: {actual[:12]} != {sha4[:12]}")
            results.append({"name": "n4_part_chunk_rollback_on_resume", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "issues": issues, "final_state": getattr(done4, "state", None), "error": getattr(done4, "error", None)})
    finally:
        srv4.close()

    report = {"passed": sum(1 for r in results if r["ok"]), "total": len(results), "results": results}
    (out_dir / "nemesis_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_nemesis_suite(Path("scratch/gauntlet/nemesis_run1"))
    for r in rep["results"]:
        print(f"[{'PASS' if r['ok'] else 'FAIL'}] {r['name']} ({r['elapsed_s']}s) state={r.get('final_state')} issues={r['issues']} err={r.get('error')}")
    raise SystemExit(0 if rep["passed"] == rep["total"] else 1)
