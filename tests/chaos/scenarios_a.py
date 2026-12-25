"""Layer 2 Chaos Scenarios 1-3: Quota failover, holdover resume, multipart chaos."""

from __future__ import annotations

import json
import time
import unittest
import urllib.parse
from pathlib import Path
from typing import Any

from engine import route_http, rust_session
from engine.errors import NeedsCaptcha, ProviderMappedError
from engine.models import ResolvedItem
from engine.providers.mega import MegaProvider
from tests.chaos.chaos_hoster import ChaosHoster, ChaosProxy, ChaosRouteSpec
from tests.chaos.helpers import (
    assert_zero_orphans,
    build_split_zip,
    chaos_engine_env,
    deterministic_bytes,
    run_wg_subcase,
    set_direct_resolver,
    sha256_hex,
    wait_task_states,
    wait_until,
)


def run_vpn_quota_failover(test: unittest.TestCase) -> None:
    """Scenario 1: HTTP 509 quota failover (Route A -> Route B), needs_user, MEGA -17, WG."""
    hoster = ChaosHoster()
    proxy_a = ChaosProxy(inject_509=True, retry_after=120)
    proxy_b = ChaosProxy(inject_509=False)
    try:
        payload = deterministic_bytes(256 * 1024, seed=101)
        expected_sha = sha256_hex(payload)
        hoster.set_route("/quota_file.bin", ChaosRouteSpec(body=payload))

        orig_urlopen = route_http.urlopen

        def _mega_local_open(req, timeout=30, **kw):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "g.api.mega.co.nz" in url:
                req = type(req)(f"{hoster.base_url}/mega-api", data=req.data,
                                headers=dict(req.header_items()), method=req.get_method())
                return orig_urlopen(req, timeout=timeout, proxy=None)
            return orig_urlopen(req, timeout=timeout, **kw)

        route_http.urlopen = _mega_local_open  # type: ignore[assignment]
        try:
            with test.assertRaises(ProviderMappedError) as ctx:
                MegaProvider._api({"a": "g", "p": "chaos"})
            test.assertEqual(ctx.exception.category, "quota_exceeded")
            test.assertEqual(ctx.exception.status_code, 509)
        finally:
            route_http.urlopen = orig_urlopen  # type: ignore[assignment]

        with chaos_engine_env("mossdl_chaos_s1_") as (_wd, dest_dir, service, _cap):
            hoster.set_route("/health/a", ChaosRouteSpec(body=b'{"ip":"10.0.0.1"}', content_type="application/json"))
            hoster.set_route("/health/b", ChaosRouteSpec(body=b'{"ip":"10.0.0.2"}', content_type="application/json"))
            health_url = f"{hoster.base_url}/health"
            service.dispatch("route_save", {"id": "direct", "kind": "direct", "healthcheck_url": health_url})
            service.dispatch("route_save", {"id": "route_a", "kind": "http_proxy", "endpoint": proxy_a.endpoint, "healthcheck_url": f"{hoster.base_url}/health/a", "enabled": True})
            service.dispatch("route_save", {"id": "route_b", "kind": "http_proxy", "endpoint": proxy_b.endpoint, "healthcheck_url": f"{hoster.base_url}/health/b", "enabled": True})
            service.dispatch("ui_settings_update", {"settings": {"routes": {
                "activeLocation": "route_a", "autoSwitchOnQuota": True,
                "switchIncludesProxies": True, "allowDirectFallback": False,
            }}})
            set_direct_resolver(service, lambda url, *_a, **_kw: [ResolvedItem(
                "generic", url, Path(urllib.parse.urlsplit(url).path).name,
                size=len(payload), checksum=f"sha256:{expected_sha}", direct_url=url,
            )])

            t_a = service.dispatch("add_task", {"url": f"{hoster.base_url}/quota_file.bin", "destination": str(dest_dir), "display_name": "quota_file.bin"})
            started = time.monotonic()
            service.dispatch("download_task", {"id": t_a["id"]})
            done_a = wait_task_states(service, t_a["id"], {"completed", "failed"}, timeout=15.0)
            test.assertEqual(done_a.state, "completed", done_a.error)
            test.assertEqual(done_a.integrity_state, "verified")
            test.assertLess(time.monotonic() - started, 8.0)
            test.assertGreaterEqual(proxy_a.non_health_count, 1)
            test.assertGreaterEqual(proxy_b.non_health_count, 1)
            test.assertEqual(sha256_hex((dest_dir / "quota_file.bin").read_bytes()), expected_sha)

            events = service.events.events_since(0, 500)
            ev_types = [e["event_type"] for e in events if e.get("task_id") == t_a["id"]]
            test.assertIn("TaskQuotaExceeded", ev_types)
            rotated = [e["payload"] for e in events if e.get("task_id") == t_a["id"] and e["event_type"] == "TaskRouteRotated"]
            test.assertTrue(rotated and rotated[0]["from_route"] == "route_a" and rotated[0]["to_route"] == "route_b")

            service.dispatch("route_save", {"id": "route_b", "kind": "http_proxy", "endpoint": proxy_b.endpoint, "healthcheck_url": health_url, "enabled": False})
            service.dispatch("ui_settings_update", {"settings": {"routes": {
                "activeLocation": "route_a", "autoSwitchOnQuota": True,
                "switchIncludesProxies": True, "allowDirectFallback": False,
            }}})
            # Use a distinct URL (avoiding add_task dedup against t_a) and omit Retry-After
            # so exhausted routes transition straight to needs_user(action="quota").
            hoster.set_route("/quota_only.bin", ChaosRouteSpec(body=payload))
            proxy_a.retry_after = 0
            t_b = service.dispatch("add_task", {"url": f"{hoster.base_url}/quota_only.bin", "destination": str(dest_dir), "display_name": "quota_only.bin"})
            service.dispatch("download_task", {"id": t_b["id"]})
            done_b = wait_task_states(service, t_b["id"], {"needs_user", "failed", "completed"}, timeout=15.0)
            test.assertEqual(done_b.state, "needs_user", done_b.error)
            test.assertEqual(done_b.user_action, "quota")
            test.assertEqual(done_b.retry_count, 0)
            test.assertEqual(len([e for e in service.events.events_since(0, 500)
                                  if e.get("task_id") == t_b["id"] and e["event_type"] == "TaskQuotaExceeded"]), 1)

            run_wg_subcase(test, service, dest_dir)
            assert_zero_orphans(dest_dir)
    finally:
        proxy_a.close()
        proxy_b.close()
        hoster.close()


def run_impermanence_holdover_resume(test: unittest.TestCase) -> None:
    """Scenario 2: Kill transfer-core at >=35%, expire v1, refresh to weak-ETag v2, holdover resume."""
    hoster = ChaosHoster()
    try:
        total_size = 6 * 1024 * 1024
        payload = deterministic_bytes(total_size, seed=202)
        expected_sha = sha256_hex(payload)
        v1_path, v2_path = "/signed-v1/tok1/payload.bin", "/signed-v2/fresh.bin"
        hoster.set_route(v1_path, ChaosRouteSpec(
            body=payload, etag='W/"signed-v1"', accept_ranges=True,
            chunk_size=131072, chunk_delay=0.055,
            drip_after_bytes=2_490_368, drip_delay=0.25, drip_chunk=8192,
        ))
        hoster.set_route(v2_path, ChaosRouteSpec(body=payload, etag='W/"signed-v2"', accept_ranges=True))

        with chaos_engine_env("mossdl_chaos_s2_") as (_wd, dest_dir, service, _cap):
            # This scenario configures the attempt before starting it explicitly.
            service.dispatch("ui_settings_update", {"settings": {"general": {"autoStart": False}}})
            service.resources.policy.max_retries = 0
            service.rust_backend.max_retries = 0
            service.rust_backend.min_segment_size = 2 * 1024 * 1024
            service.rust_backend.max_segments = 1
            set_direct_resolver(service, lambda url, *_a, **_kw: [ResolvedItem(
                "generic", url, "payload.bin", size=total_size, direct_url=f"{hoster.base_url}{v1_path}",
            )])
            service.plugins.refresh = lambda item, *_a, **_kw: [ResolvedItem(  # type: ignore[assignment]
                "generic", item.source_url, "payload.bin", size=total_size, direct_url=f"{hoster.base_url}{v2_path}",
            )]

            tid = service.dispatch("add_task", {
                "url": f"{hoster.base_url}{v1_path}", "destination": str(dest_dir), "display_name": "payload.bin",
            })["id"]
            t_obj = service.store.get(tid)
            t_obj.retry_count = 1
            service.store.save(t_obj)
            service.dispatch("download_task", {"id": tid})

            journal_path, part_path = dest_dir / "payload.bin.part.ranges.json", dest_dir / "payload.bin.part"

            def _journal_ready():
                current = service.store.get(tid)
                if current and current.state in {"completed", "failed"}:
                    test.fail(f"Transfer became {current.state} before holdover checkpoint: {current.error}")
                if not journal_path.is_file():
                    return None
                try:
                    data = json.loads(journal_path.read_text(encoding="utf-8"))
                except Exception:
                    return None
                done = sum(b - a for a, b in data.get("ranges", []))
                return data if done >= int(total_size * 0.35) else None

            journal_before = wait_until(_journal_ready, timeout=30.0, msg=".part.ranges.json never flushed >= 35%")
            journaled_ranges = [tuple(r) for r in journal_before["ranges"]]
            journaled_bytes = sum(b - a for a, b in journaled_ranges)
            test.assertGreater(journaled_bytes, 0)
            test.assertLess(journaled_bytes, total_size)

            hoster.expire_route(v1_path, status=403)
            proc = rust_session.session()._process
            test.assertIsNotNone(proc)
            proc.kill()
            proc.wait(timeout=5)
            wait_task_states(service, tid, {"failed"}, timeout=10.0)
            test.assertTrue(part_path.is_file() and journal_path.is_file())

            service.dispatch("retry_task", {"id": tid})
            done = wait_task_states(service, tid, {"completed", "failed"}, timeout=15.0)
            test.assertEqual(done.state, "completed", done.error)
            test.assertNotIn("RESUME_INVALIDATED", rust_session.session().stderr_tail())

            v2_reqs = hoster.requests_for(v2_path)
            test.assertTrue(v2_reqs)
            for req in v2_reqs:
                rng = str(req.get("range") or "")
                if rng.startswith("bytes=") and not rng.endswith("-"):
                    start_s, end_s = rng[len("bytes="):].split("-", 1)
                    req_s, req_e = int(start_s), int(end_s)
                    for ja, jb in journaled_ranges:
                        test.assertTrue(req_e < ja or req_s >= jb, f"Overlap {req_s}-{req_e} with {ja}-{jb}")

            test.assertEqual(sha256_hex((dest_dir / "payload.bin").read_bytes()), expected_sha)
            assert_zero_orphans(dest_dir)
    finally:
        hoster.close()


def run_multipart_package_chaos(test: unittest.TestCase) -> None:
    """Scenario 3: 4-part split ZIP, storage limit 2, shared CAPTCHA, part2 RST retry, rarchive 4/4."""
    hoster = ChaosHoster()
    try:
        hello_bytes = b"hello chaos multipart package\n"
        bin_bytes = deterministic_bytes(96 * 1024, seed=303)
        parts_data = build_split_zip({"extracted/hello.txt": hello_bytes, "extracted/data.bin": bin_bytes}, parts=4)
        for idx, blob in enumerate(parts_data, start=1):
            hoster.set_route(f"/pkg/ChaosPack.zip.{idx:03d}", ChaosRouteSpec(
                body=blob, chunk_size=max(2048, len(blob) // 8),
                chunk_delay=0.22 if idx in (1, 2, 3) else 0.05,
                rst_on_attempt=1 if idx == 2 else None,
            ))

        with chaos_engine_env("mossdl_chaos_s3_") as (_wd, dest_dir, service, capture):
            service.storage_concurrency.set_limit("127.0.0.1", 2, calibrated=True)
            service.dispatch("ui_settings_update", {"settings": {
                "general": {"maxConcurrent": 4, "autoExtractArchives": True, "deleteArchivesAfterExtract": True},
                "captcha": {"captchaAutoSolve": True},
            }})
            service.rust_backend.max_retries = 0
            service.resources.policy.max_retries = 2
            solve_count = 0

            async def _fake_req(challenge, _force=False):
                nonlocal solve_count
                solve_count += 1
                sol = {"token": "chaos-clear", "cf_clearance": "chaos-clear",
                       "cookies": {"cf_clearance": "chaos-clear"}, "engine": "ChaosSolver"}
                service.captcha.solve_challenge(challenge.id, sol, "chaos")
                return sol

            service.captcha.request_solution = _fake_req  # type: ignore[assignment]
            from engine.browser_solver import solver_daemon
            orig_sync = solver_daemon.solve_challenge_sync

            def _fake_sync(*_a, **_kw):
                nonlocal solve_count
                solve_count += 1
                return {"success": True, "turnstile_token": "chaos-clear",
                        "cookies": {"cf_clearance": "chaos-clear"}, "engine": "ChaosSolver"}

            solver_daemon.solve_challenge_sync = _fake_sync  # type: ignore[assignment]
            try:
                def _resolve(url: str, secrets: dict[str, Any] | None = None, *_a, **_kw):
                    session = service.get_host_session("127.0.0.1")
                    if session.get("cf_clearance") != "chaos-clear" and (secrets or {}).get("cf_clearance") != "chaos-clear":
                        raise NeedsCaptcha("cloudflare clearance required", "cloudflare", {"page_url": url, "url": url})
                    name = Path(urllib.parse.urlsplit(url).path).name
                    blob = parts_data[int(name.rsplit(".", 1)[-1]) - 1]
                    return [ResolvedItem("generic", url, name, size=len(blob),
                                         checksum=f"sha256:{sha256_hex(blob)}", direct_url=url)]

                set_direct_resolver(service, _resolve)
                def add_part(idx: int) -> str:
                    return service.dispatch("add_task", {
                        "url": f"{hoster.base_url}/pkg/ChaosPack.zip.{idx:03d}",
                        "destination": str(dest_dir), "display_name": f"ChaosPack.zip.{idx:03d}",
                        "package_part_count": 4,
                    })["id"]

                # Exercise reuse of established host clearance. Distinct parts
                # challenged while the first solve is still in flight may each
                # legitimately request a file-specific token.
                first_id = add_part(1)
                service.dispatch("download_task", {"id": first_id})
                wait_until(lambda: service.get_host_session("127.0.0.1").get("cf_clearance") == "chaos-clear",
                           msg="First part did not establish shared host clearance")
                task_ids = [first_id, *(add_part(idx) for idx in range(2, 5))]
                for tid in task_ids[1:]:
                    service.dispatch("download_task", {"id": tid})
                for tid in task_ids:
                    test.assertEqual(wait_task_states(service, tid, {"completed", "failed"}, timeout=20.0).state, "completed")

                jobs = wait_until(
                    lambda: [j for j in service.store.list_archive_jobs() if j["state"] in {"completed", "failed"}] or None,
                    timeout=15.0, msg="Archive job did not settle",
                )
                test.assertEqual(jobs[0]["state"], "completed", jobs[0].get("error"))
                test.assertEqual(solve_count, 1)
                test.assertFalse(capture.has_message("[STALL DETECTED]"))
                retries = service.store.db.execute("SELECT category FROM retry_attempts WHERE task_id=?", (task_ids[1],)).fetchall()
                test.assertTrue(any(r[0] == "transient_network" for r in retries), retries)
                events = service.events.events_since(0, 1000)
                test.assertTrue(any(
                    e["event_type"] == "TaskUpdated"
                    and isinstance(e.get("payload", {}).get("user_challenge"), dict)
                    and e["payload"]["user_challenge"].get("waiting_storage_slot")
                    for e in events
                ))
                package_dir = Path(jobs[0]["output_directory"])
                test.assertEqual(package_dir.parent.resolve(), dest_dir.resolve())
                test.assertEqual(package_dir.name.casefold(), "chaospack")
                out_dir = package_dir / "extracted"
                test.assertEqual((out_dir / "hello.txt").read_bytes(), hello_bytes)
                test.assertEqual(sha256_hex((out_dir / "data.bin").read_bytes()), sha256_hex(bin_bytes))
                for idx in range(1, 5):
                    test.assertFalse((dest_dir / f"ChaosPack.zip.{idx:03d}").exists())
                    test.assertFalse((package_dir / f"ChaosPack.zip.{idx:03d}").exists())
                assert_zero_orphans(dest_dir)
            finally:
                solver_daemon.solve_challenge_sync = orig_sync  # type: ignore[assignment]
    finally:
        hoster.close()
