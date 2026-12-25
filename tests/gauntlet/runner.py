"""Stage-cuttable End-to-End MossDL Gauntlet Runner, Canaries, and RAII Trace Capture.

Runs real MossDL (`EngineService` + Clearcote Explore + Rust `transfer-core` + `archive-worker`)
against blind-authored local worlds in `e2e`, `direct`, or `both` mode, writing unified failure
cards and interactive HTML timelines via `scripts/dev_logs_views.py`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

from engine import route_http, rust_session
from engine.secrets import InMemorySecretBackend, SecretManager
from engine.service import EngineService
from engine.telemetry import telemetry_bus
from scripts.dev_logs import load_merged_events
from scripts.dev_logs_views import check_resource_leaks, render_failure_card, render_timeline_html
from tests.chaos.helpers import TelemetryCapture, assert_zero_orphans, wait_task_states
from tests.e2e.faults import isolated_auditor
from tests.gauntlet.adv_server import AdvRoute, AdversarialServer, WireLogger
from tests.gauntlet.contract import ExpectedErrors, TriState, WorldManifest, merge_tristate, verify_expected_tree
from tests.gauntlet.nemesis import corrupt_part_deterministic_bit, wait_for_active_part
from tests.gauntlet.self_check import load_world_module

ROOT = Path(__file__).resolve().parents[2]
ENDED = {"completed", "failed", "needs_user", "canceled", "paused"}


def _ensure_fresh_binaries() -> None:
    if not os.environ.get("TRANSFER_CORE_PATH"):
        name = "transfer-core.exe" if os.name == "nt" else "transfer-core"
        cands = [p for prof in ("release", "debug") if (p := ROOT / "src-tauri" / "target" / prof / name).is_file()]
        if cands:
            os.environ["TRANSFER_CORE_PATH"] = str(max(cands, key=lambda p: p.stat().st_mtime))
            rust_session._CORE_PATH_CACHE = None


def _dump_telemetry_jsonl(capture: TelemetryCapture, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for ev in capture.snapshot():
            rec = {
                "epoch_ms": int(getattr(ev, "epoch_ms", 0) or time.time() * 1000),
                "timestamp": str(getattr(ev, "timestamp", "") or ""),
                "level": str(getattr(ev, "level", "INFO") or "INFO"),
                "tier": "engine",
                "subsystem": str(getattr(ev, "subsystem", "engine") or "engine"),
                "message": str(getattr(ev, "message", "") or ""),
                "session_id": "gauntlet",
                "task_id": getattr(ev, "task_id", None),
                "req_id": getattr(ev, "req_id", None),
                "context": getattr(ev, "context", None),
                "error": getattr(ev, "error", None),
                "duration_ms": getattr(ev, "duration_ms", None),
            }
            fh.write(json.dumps(rec, default=str, separators=(",", ":")) + "\n")


def _configure_service(service: EngineService, dest_dir: Path, *, auto_extract: bool, headless: bool) -> None:
    service.secrets = SecretManager(InMemorySecretBackend())
    service.routes.resolve_secret = service.secrets.resolve_operation
    service.dispatch("set_download_directory", {"directory": str(dest_dir)})
    settings = service.store.get_setting("ui_settings", {}) or {}
    settings["network"] = {**settings.get("network", {}), "adblockFullLists": False}
    settings["general"] = {**settings.get("general", {}), "autoStart": True}
    settings["postProcessing"] = {
        **settings.get("postProcessing", {}),
        "autoExtract": auto_extract,
        "deleteArchiveAfterExtract": False,
    }
    settings["captcha"] = {
        **settings.get("captcha", {}),
        "captchaAcknowledged": True,
        "captchaMaster": True,
        "captchaAutoSolve": True,
    }
    service.store.set_setting("ui_settings", settings)
    service._ui_settings(force_reload=True)
    os.environ["MOSSDL_CLEARCOTE_HEADLESS"] = "1" if headless else "0"


def _walk_explore_stage(service: EngineService, entry_url: str, *, max_hops: int = 5) -> dict[str, Any]:
    """Drive MossDL's real Explore pipeline autonomously up to `max_hops`."""
    cur_url = entry_url
    source_url = ""
    hops: list[dict[str, Any]] = []
    seen: set[str] = set()

    for hop_idx in range(1, max_hops + 1):
        page = service.crawl_page_matrix(cur_url, source_url=source_url)
        page_url = str(page.get("url") or cur_url)
        outcome = str(page.get("outcome") or "")
        elements = list(page.get("elements") or [])
        best = next((e for e in elements if e.get("is_best")), None)
        if best is None:
            hi = [e for e in elements if e.get("category") == "high_utility" and not e.get("is_chrome")]
            best = hi[0] if hi else (elements[0] if elements else None)
        hops.append({
            "hop": hop_idx,
            "url": page_url,
            "outcome": outcome,
            "gate": page.get("gate_type"),
            "elements": len(elements),
            "picked_text": (best or {}).get("text"),
            "picked_url": (best or {}).get("target_url"),
            "picked_tag": (best or {}).get("tag"),
        })
        if outcome == "direct_file":
            dl_target = str((elements[0].get("target_url") if elements else "") or page_url)
            ref = cur_url if dl_target != cur_url else (source_url or page_url)
            return {"ok": True, "final_url": dl_target, "referrer": ref, "hops": hops}
        if page.get("gate_type"):
            return {"ok": False, "reason": f"explore_gate:{page.get('gate_type')}", "hops": hops}
        if best is None:
            return {"ok": False, "reason": "explore_no_candidates", "hops": hops}

        # If Explore identified a winning multi-part archive package, enqueue all parts together.
        if best.get("is_multipart") and best.get("multipart_base"):
            base_low = str(best["multipart_base"]).lower()
            parts = [
                e for e in elements
                if e.get("is_multipart") and str(e.get("multipart_base") or "").lower() == base_low and e.get("target_url")
            ]
            if len(parts) > 1:
                parts.sort(key=lambda e: int(e.get("multipart_part") or 0))
                return {
                    "ok": True,
                    "final_urls": [str(e["target_url"]) for e in parts],
                    "final_url": str(parts[0]["target_url"]),
                    "referrer": page_url,
                    "hops": hops,
                }

        target = str(best.get("target_url") or "")
        tag = str(best.get("tag") or "")
        is_post = str(best.get("method") or "GET").upper() == "POST"
        if best.get("is_shortlink") or is_post:
            hint = {
                "text": best.get("text") or "",
                "tag": tag,
                **({"element_id": best["element_id"]} if best.get("element_id") else {}),
                **({"classes": best["element_classes"]} if best.get("element_classes") else {}),
            }
            res = service.dispatch("shortlink_resolve", {
                "url": target or page_url,
                "method": best.get("method") or "GET",
                "form_data": best.get("form_data"),
                "explore": True,
                "source_url": page_url,
                "button_hint": hint,
            })
            direct = res.get("direct_url") or ""
            final = direct or res.get("final_url") or ""
            if direct or res.get("filename"):
                return {"ok": True, "final_url": final, "referrer": res.get("referrer") or page_url, "headers": res.get("headers") or {}, "hops": hops}
            if res.get("error"):
                return {"ok": False, "reason": f"shortlink_dead_end:{res.get('error')}", "hops": hops}
            if final and final not in seen:
                seen.add(final)
                source_url, cur_url = page_url, final
                continue
            return {"ok": False, "reason": f"shortlink_dead_end:{res.get('error')}", "hops": hops}

        if tag == "button" or not target:
            hint = {
                "text": best.get("text") or "",
                "tag": tag,
                **({"element_id": best["element_id"]} if best.get("element_id") else {}),
                **({"classes": best["element_classes"]} if best.get("element_classes") else {}),
            }
            res = service.dispatch("follow_download", {"url": page_url, "source_url": source_url or page_url, "button_hint": hint})
            direct = res.get("direct_url") or res.get("final_url") or ""
            links = [str(u) for u in (res.get("links") or []) if u]
            if len(links) >= 2:
                return {
                    "ok": True,
                    "final_urls": links,
                    "final_url": direct or links[0],
                    "referrer": page_url,
                    "headers": res.get("headers") or {},
                    "hops": hops,
                }
            if direct:
                return {"ok": True, "final_url": direct, "referrer": page_url, "headers": res.get("headers") or {}, "hops": hops}
            return {"ok": False, "reason": f"follow_download_failed:{res.get('error') or res.get('outcome')}", "hops": hops}

        # Regular anchor target: check if it looks like a direct file or another HTML hop.
        path_low = urllib.parse.urlsplit(target).path.lower()
        if any(path_low.endswith(ext) for ext in (".zip", ".7z", ".rar", ".bin", ".exe", ".tar", ".gz", ".001", ".mp4", ".iso", ".apk", ".jar")):
            return {"ok": True, "final_url": target, "referrer": page_url, "hops": hops}
        if target in seen:
            return {"ok": True, "final_url": target, "referrer": page_url, "hops": hops}
        seen.add(target)
        source_url, cur_url = page_url, target

    return {"ok": False, "reason": f"explore_hop_limit({max_hops})", "hops": hops}


def _wait_extraction_settled(dest_dir: Path, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    time.sleep(0.4)
    while time.monotonic() < deadline:
        staging = list(dest_dir.glob(".transfer-archive-staging-*")) + list((dest_dir / ".mossdl-staging").glob("*")) if (dest_dir / ".mossdl-staging").exists() else list(dest_dir.glob(".transfer-archive-staging-*"))
        if not staging:
            return
        time.sleep(0.2)


def run_single_stage(
    manifest: WorldManifest,
    *,
    stage: str,
    server_log_path: Path,
    artifact_dir: Path | None = None,
    headless: bool = True,
    timeout_s: float = 45.0,
    restart_mid_download: bool = False,
) -> dict[str, Any]:
    """Run one stage (`e2e` or `direct`) against real MossDL and return structured RunResult."""
    _ensure_fresh_binaries()
    t0 = time.monotonic()
    dirty_warnings: list[str] = []
    issues: list[str] = []
    explore_trace: dict[str, Any] | None = None
    task_ids: list[str] = []
    final_states: list[str] = []

    with tempfile.TemporaryDirectory(prefix=f"mossdl_g_{manifest.world_id}_", ignore_cleanup_errors=True) as td:
        work = Path(td)
        data_dir, dest_dir = work / "engine", work / "downloads"
        data_dir.mkdir(parents=True, exist_ok=True)
        dest_dir.mkdir(parents=True, exist_ok=True)
        nem_log = work / "nemesis.jsonl"
        nem_wire = WireLogger(nem_log)

        with isolated_auditor(work / "auditor", "127.0.0.1"), TelemetryCapture() as capture:
            service = EngineService(data_dir=data_dir)
            _configure_service(service, dest_dir, auto_extract=manifest.auto_extract, headless=headless)
            try:
                urls: list[str] = []
                req_headers: dict[str, str] = {}
                referrer: str | None = None

                if stage == "e2e":
                    explore_trace = _walk_explore_stage(service, manifest.entry_url)
                    if not explore_trace["ok"]:
                        issues.append(f"stage1_explore_failed: {explore_trace['reason']}")
                    else:
                        urls = list(explore_trace.get("final_urls") or [explore_trace["final_url"]])
                        req_headers = dict(explore_trace.get("headers") or {})
                        referrer = explore_trace.get("referrer")
                else:
                    dd = manifest.direct_download
                    urls = list(dd.get("urls") or ([] if not dd.get("url") else [str(dd["url"])]))
                    req_headers = dict(dd.get("headers") or {})
                    if dd.get("cookies"):
                        c_str = "; ".join(f"{k}={v}" for k, v in dd["cookies"].items())
                        req_headers["Cookie"] = f"{req_headers['Cookie']}; {c_str}" if "Cookie" in req_headers else c_str
                    referrer = dd.get("referrer") or manifest.entry_url

                if not issues:
                    for u in urls:
                        payload: dict[str, Any] = {
                            "url": u,
                            "destination": str(dest_dir),
                            "folder_path": str(dest_dir),
                            "referrer": referrer,
                            "request_headers": req_headers,
                        }
                        created = service.dispatch("add_task", payload)
                        tid = str(created["id"])
                        task_ids.append(tid)
                        service.dispatch("download_task", {"id": tid})
                    service.dispatch("resume_engine")

                    if restart_mid_download and task_ids:
                        part = wait_for_active_part(dest_dir, min_bytes=16384, timeout=10.0)
                        if part is not None:
                            nem_wire.emit(f"Nemesis restarting EngineService mid-download ({part.name})", level="WARN", tier="nemesis",
                                          subsystem="gauntlet:nemesis", context={"injected_fault": True})
                            service.close()
                            service = EngineService(data_dir=data_dir)
                            _configure_service(service, dest_dir, auto_extract=manifest.auto_extract, headless=headless)
                            for tid in task_ids:
                                st = service.store.get(tid)
                                if st and st.state != "completed":
                                    service.dispatch("resume_task", {"id": tid})

                    for tid in task_ids:
                        done = wait_task_states(service, tid, ENDED, timeout=timeout_s)
                        final_states.append(done.state)
                        if done.retry_count and done.retry_count >= 3:
                            dirty_warnings.append(f"high_retry_count({done.retry_count}) on {tid[:8]}")
                        if manifest.expected_outcome == "complete" and done.state != "completed":
                            issues.append(f"task_not_completed: state={done.state} error={done.error} action={done.user_action}")
                        elif manifest.expected_outcome != "complete":
                            if done.state != manifest.expected_outcome:
                                issues.append(f"expected_state_{manifest.expected_outcome}_got_{done.state}")
                            elif manifest.expected_error_patterns:
                                matcher = ExpectedErrors(patterns=manifest.expected_error_patterns)
                                if not matcher.matches(done.error or done.user_action or ""):
                                    issues.append(f"error_pattern_mismatch: got={done.error!r}")

                    if manifest.auto_extract and not issues:
                        _wait_extraction_settled(dest_dir, timeout=15.0)

                    if manifest.expected_outcome == "complete" and not issues:
                        issues.extend(verify_expected_tree(dest_dir, manifest.expected_files, auto_extract=manifest.auto_extract))
            except Exception as exc:
                issues.append(f"runner_exception: {type(exc).__name__}: {exc}")
            finally:
                try:
                    service.close()
                finally:
                    route_http.set_active_route("direct", None)
                    route_http.bind_task_route(None)

            elapsed_s = time.monotonic() - t0
            if elapsed_s > 0.8 * timeout_s and not issues:
                dirty_warnings.append(f"near_timeout({elapsed_s:.1f}s / {timeout_s:.1f}s)")

            # RAII trace flush: persist full diagnostic bundle on failure (or if artifact_dir requested).
            saved_dir: str | None = None
            if artifact_dir is not None and (issues or dirty_warnings):
                artifact_dir.mkdir(parents=True, exist_ok=True)
                eng_jsonl = artifact_dir / "engine.jsonl"
                _dump_telemetry_jsonl(capture, eng_jsonl)
                extras: list[Path] = []
                if server_log_path.is_file():
                    dst_srv = artifact_dir / "server.jsonl"
                    shutil.copy2(server_log_path, dst_srv)
                    extras.append(dst_srv)
                if nem_log.is_file():
                    dst_nem = artifact_dir / "nemesis.jsonl"
                    shutil.copy2(nem_log, dst_nem)
                    extras.append(dst_nem)
                merged = load_merged_events(artifact_dir, extra_jsonl=extras)
                card = render_failure_card(merged, {"session_id": "gauntlet", "pid": os.getpid(), "build_mode": "gauntlet"}, artifact_dir)
                (artifact_dir / "card.txt").write_text(card, encoding="utf-8")
                (artifact_dir / "timeline.html").write_text(
                    render_timeline_html(merged, title=f"Gauntlet {manifest.world_id} ({stage})"),
                    encoding="utf-8",
                )
                saved_dir = str(artifact_dir)

    verdict = TriState.FAIL if issues else TriState.PASS
    return {
        "world_id": manifest.world_id,
        "stage": stage,
        "verdict": verdict.value,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "final_states": final_states,
        "issues": issues,
        "dirty_warnings": dirty_warnings,
        "explore": explore_trace,
        "artifacts": saved_dir,
    }


def run_canaries() -> int:
    """3 negative calibration tests (FDB SimBugInjector / TigerBeetle .canary)."""
    print("=== GAUNTLET CANARY CALIBRATION (3 planted bugs must be caught) ===")
    caught = 0
    with tempfile.TemporaryDirectory(prefix="mossdl_canary_") as td:
        root = Path(td)
        pristine = random.Random(42).randbytes(65536)
        pristine_sha = hashlib.sha256(pristine).hexdigest()

        # Canary 1: Silent 1-bit payload corruption
        srv = AdversarialServer(log_path=root / "c1.jsonl")
        try:
            corrupted = bytearray(pristine)
            corrupted[1024] ^= 0x01
            srv.set_route("/c1.bin", AdvRoute(body=bytes(corrupted)))
            m1 = WorldManifest("canary_1bit", "Canary 1-bit", f"{srv.base_url}/c1.bin",
                               {"url": f"{srv.base_url}/c1.bin"},
                               {"c1.bin": {"size": len(pristine), "sha256": pristine_sha}})
            r1 = run_single_stage(m1, stage="direct", server_log_path=root / "c1.jsonl")
            ok1 = r1["verdict"] == "fail" and any("sha256_mismatch" in i for i in r1["issues"])
            print(f"[{'CAUGHT' if ok1 else 'MISSED'}] Canary 1 (1-bit corruption): {r1['issues']}")
            caught += int(ok1)
        finally:
            srv.close()

        # Canary 2: Orphan .part file left behind
        c2_dir = root / "c2_dest"
        c2_dir.mkdir()
        (c2_dir / "good.bin").write_bytes(pristine)
        (c2_dir / "stray.bin.part").write_bytes(b"leftover")
        c2_issues = verify_expected_tree(c2_dir, {"good.bin": {"size": len(pristine), "sha256": pristine_sha}})
        ok2 = any("orphan_artifact" in i for i in c2_issues)
        print(f"[{'CAUGHT' if ok2 else 'MISSED'}] Canary 2 (orphan .part): {c2_issues}")
        caught += int(ok2)

        # Canary 3: HTML error page served as HTTP 200 for .zip
        srv3 = AdversarialServer(log_path=root / "c3.jsonl")
        try:
            html_trap = b"<!DOCTYPE html><html><body><h1>403 Forbidden</h1></body></html>"
            srv3.set_route("/installer.zip", AdvRoute(body=html_trap, content_type="text/html"))
            m3 = WorldManifest("canary_html", "Canary HTML-as-ZIP", f"{srv3.base_url}/installer.zip",
                               {"url": f"{srv3.base_url}/installer.zip"},
                               {"installer.zip": {"size": len(pristine), "sha256": pristine_sha}})
            r3 = run_single_stage(m3, stage="direct", server_log_path=root / "c3.jsonl")
            ok3 = r3["verdict"] == "fail" and any(("html_as_binary" in i or "task_not_completed" in i) for i in r3["issues"])
            print(f"[{'CAUGHT' if ok3 else 'MISSED'}] Canary 3 (HTML-as-ZIP): {r3['issues']}")
            caught += int(ok3)
        finally:
            srv3.close()

    print(f"Canary result: {caught}/3 caught.")
    return 0 if caught == 3 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run MossDL Stage-Cuttable E2E Gauntlet.")
    parser.add_argument("worlds", nargs="*", help="World dirs or parent dir containing world.py modules.")
    parser.add_argument("--canary", action="store_true", help="Run 3 planted negative calibration tests.")
    parser.add_argument("--mode", choices=["e2e", "direct", "both"], default="both")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--headed", action="store_true", help="Run Clearcote visibly instead of headless.")
    parser.add_argument("--out", default=str(ROOT / "scratch" / "gauntlet" / "latest_run"), help="Artifact output dir.")
    parser.add_argument("--timeout", type=float, default=45.0)
    args = parser.parse_args(argv)

    if args.canary:
        return run_canaries()

    targets: list[Path] = []
    for raw in args.worlds:
        p = Path(raw)
        if (p / "world.py").is_file() or p.name == "world.py":
            targets.append(p)
        elif p.is_dir():
            targets.extend(sorted(w.parent for w in p.rglob("world.py")))
    if not targets:
        print("No worlds specified.")
        return 2

    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    any_ok = False
    overall = TriState.PASS

    for target in targets:
        mod = load_world_module(target)
        srv_log = out_root / f"{target.name}_server.jsonl"
        if srv_log.exists():
            srv_log.unlink()
        handle = mod.create_world(seed=args.seed, server_log_path=srv_log)
        try:
            manifest = WorldManifest.from_dict(handle.manifest)
            stages = ["e2e"] if args.mode == "e2e" else (["direct"] if args.mode == "direct" else ["e2e"])
            for st in stages:
                res = run_single_stage(
                    manifest,
                    stage=st,
                    server_log_path=srv_log,
                    artifact_dir=out_root / f"{manifest.world_id}_{st}",
                    headless=not args.headed,
                    timeout_s=args.timeout,
                    restart_mid_download=bool(manifest.optional_chaos.get("restart_mid_download")),
                )
                results.append(res)
                if res["verdict"] == "pass":
                    any_ok = True
                else:
                    overall = merge_tristate(overall, TriState.FAIL)
                print(f"[{res['verdict'].upper()}] {manifest.world_id} ({st}, {res['elapsed_s']}s)"
                      + (f" issues={res['issues']}" if res["issues"] else "")
                      + (f" dirty={res['dirty_warnings']}" if res["dirty_warnings"] else ""))
                # Stage-cut fallback: if `both` mode and E2E failed at Stage 1, also test Stage 2-4 directly!
                if args.mode == "both" and st == "e2e" and res["verdict"] != "pass":
                    res_d = run_single_stage(
                        manifest,
                        stage="direct",
                        server_log_path=srv_log,
                        artifact_dir=out_root / f"{manifest.world_id}_direct",
                        headless=not args.headed,
                        timeout_s=args.timeout,
                    )
                    results.append(res_d)
                    if res_d["verdict"] == "pass":
                        any_ok = True
                    else:
                        overall = merge_tristate(overall, TriState.FAIL)
                    print(f"[{res_d['verdict'].upper()}] {manifest.world_id} (direct stage-cut, {res_d['elapsed_s']}s)"
                          + (f" issues={res_d['issues']}" if res_d["issues"] else ""))
        finally:
            handle.close()

    # Jepsen StatsChecker vacuous-pass prevention: if 0 stages passed across whole suite, flag UNKNOWN/FAIL.
    if not any_ok and overall == TriState.PASS:
        overall = TriState.UNKNOWN

    summary = {"overall": overall.value, "seed": args.seed, "results": results}
    (out_root / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nGauntlet summary written to {out_root / 'summary.json'} (overall={overall.value})")
    return 0 if overall == TriState.PASS else 1


if __name__ == "__main__":
    raise SystemExit(main())
