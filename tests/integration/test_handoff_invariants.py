"""Phase 0–1 Explore -> Download handoff seam invariants.

Exercises real EngineService, real scheduler/multipart gates, real http_client,
real plugin_worker clearance seeding, and a local HTTP server — zero mocked
gates, zero fabricated SQLite rows, and explicit telemetry-invariant checks.
"""
from __future__ import annotations

import contextlib
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from engine import http_client, route_http
from engine.errors import QuotaExceeded
from engine.http_client import clearance_cache
from engine.models import DownloadTask, ResolvedItem
from engine.plugin_worker import _seed_clearance
from engine.plugins import PluginRegistry
from engine.providers.generic import GenericProvider
from engine.service import EngineService
from engine.telemetry import telemetry_bus
from tests.chaos.helpers import set_direct_resolver, wait_task_states


CLEARCOTE_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)


class _TelemetryCapture:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def __call__(self, event) -> None:
        self.events.append((
            str(getattr(event, "level", "")),
            str(getattr(event, "message", "")),
            dict(getattr(event, "context", None) or {}),
        ))

    def matching(self, substring: str) -> list[tuple[str, str, dict]]:
        return [e for e in self.events if substring in e[1]]


class HandoffInvariantsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._stack = contextlib.ExitStack()
        self.addCleanup(self._stack.close)
        clearance_cache.clear()
        self._stack.callback(clearance_cache.clear)
        self._stack.callback(route_http.set_active_route, "direct", None)
        self.telemetry = _TelemetryCapture()
        telemetry_bus.add_listener(self.telemetry)
        self._stack.callback(telemetry_bus.remove_listener, self.telemetry)

        self.received: list[dict[str, str]] = []
        received = self.received
        payload_b = b"MIRROR_B_OK" * 2048

        class StubHandler(BaseHTTPRequestHandler):
            def _record(self) -> None:
                received.append({
                    "method": self.command,
                    "path": self.path,
                    "ua": self.headers.get("User-Agent", ""),
                    "cookie": self.headers.get("Cookie", ""),
                    "referer": self.headers.get("Referer", ""),
                })

            def do_HEAD(self) -> None:
                self._record()
                if self.path == "/mirror_b.bin":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload_b)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    return
                if self.path == "/protected.bin":
                    self.send_response(200)
                    self.send_header("Content-Length", "1024")
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self) -> None:
                self._record()
                if self.path == "/mirror_b.bin":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload_b)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    self.wfile.write(payload_b)
                    return
                if self.path == "/protected.bin":
                    self.send_response(200)
                    self.send_header("Content-Length", "1024")
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    self.wfile.write(b"Z" * 1024)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, *_args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StubHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self._stack.callback(self.server.server_close)
        self._stack.callback(self.server.shutdown)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.root = self._stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))

    def _make_service(self) -> EngineService:
        svc = EngineService(self.root)
        self._stack.callback(svc.close)
        return svc

    def test_multipart_limited_host_holds_siblings_while_part1_needs_user(self) -> None:
        svc = self._make_service()
        pkey = "ddownload.com:resevireq-ela"
        tasks: list[DownloadTask] = []
        for idx in range(1, 5):
            t = DownloadTask(
                f"https://ddownload.com/abcde123450{idx}/ResEviReq-ElA.part0{idx}.rar",
                self.root,
                display_name=f"ResEviReq-ElA.part0{idx}.rar",
                state="needs_user" if idx == 1 else "pending_probe",
                package_key=pkey,
                package_part_number=idx,
                package_part_count=4,
                user_challenge={"solver_active": True, "challenge_id": "ch-1"} if idx == 1 else None,
            )
            svc.store.save(t)
            tasks.append(t)
        svc._armed_packages().add(pkey)

        pkg_map = svc._multipart_package_map(tasks)
        svc._release_multipart_probe_lanes(pkg_map, time.monotonic() + 30.0)

        for sibling in tasks[1:]:
            reloaded = svc.store.get(sibling.id)
            self.assertEqual(
                reloaded.state,
                "pending_probe",
                f"ddownload part {sibling.package_part_number} leaked to {reloaded.state} while Part 1 was in needs_user",
            )

    def test_clearance_ua_survives_plugin_worker_and_generic_provider(self) -> None:
        url = f"{self.base_url}/protected.bin"
        clearance_cache.set_clearance(url, {"cf_clearance": "tok-1"}, CLEARCOTE_UA)
        snap1 = PluginRegistry._clearance_for({"url": url})
        self.assertIsNotNone(snap1)

        # Simulate worker process boundary: cold cache -> seed -> refresh -> quarantine
        clearance_cache.clear()
        _seed_clearance(snap1)
        entry1 = clearance_cache.get_clearance(url, user_agent=CLEARCOTE_UA)
        self.assertIsNotNone(entry1)
        self.assertEqual(entry1.cookies.get("cf_clearance"), "tok-1")

        # Warm worker must refresh when a newer clearance snapshot arrives
        snap2 = {**snap1, "cookies": {"cf_clearance": "tok-2"}, "created_at": time.monotonic() + 5.0}
        _seed_clearance(snap2)
        entry2 = clearance_cache.get_clearance(url, user_agent=CLEARCOTE_UA)
        self.assertIsNotNone(entry2)
        self.assertEqual(entry2.cookies.get("cf_clearance"), "tok-2")

        # GenericProvider must adopt cached clearance UA + cookies with zero mismatch telemetry
        self.received.clear()
        items = GenericProvider.resolve(url, secrets={})
        self.assertEqual(len(items), 1)
        self.assertGreaterEqual(len(self.received), 1)
        last_req = self.received[-1]
        self.assertEqual(last_req["ua"], CLEARCOTE_UA)
        self.assertIn("cf_clearance=tok-2", last_req["cookie"])
        self.assertEqual(
            self.telemetry.matching("[CLEARANCE_NOT_REUSED]"),
            [],
            "Clearance was dropped due to UA/route mismatch",
        )

    def test_vpn_off_quota_never_rotates_to_direct_on_same_ip(self) -> None:
        self._stack.enter_context(mock.patch("engine.routes.detect_system_vpn_adapters", return_value=[]))
        svc = self._make_service()
        vpn_id = "sys-expressvpn-usa-anchorage"
        svc.routes.save({"id": vpn_id, "kind": "system_vpn", "region": "ExpressVPN · USA"})
        svc.dispatch("ui_settings_update", {"settings": {"routes": {"allowDirectFallback": True}}})

        def fake_health(route_id: str, force: bool = False):
            if route_id == "direct":
                return {"id": "direct", "healthy": True, "public_ip": "24.64.142.12"}
            return {"id": route_id, "healthy": False, "public_ip": None, "error": "disconnected"}

        self._stack.enter_context(mock.patch.object(svc.routes, "health", side_effect=fake_health))
        set_direct_resolver(svc, lambda *_a, **_kw: (_ for _ in ()).throw(
            QuotaExceeded("DDownload quota used up", retry_after=3600)
        ))

        task = DownloadTask(f"{self.base_url}/protected.bin", self.root, state="paused", route_profile_id=vpn_id)
        svc.store.save(task)
        svc.dispatch("resume_task", {"id": task.id})

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            t = svc.store.get(task.id)
            if t and (t.state in {"failed", "needs_user"} or (t.state == "queued" and t.scheduled_at)):
                break
            time.sleep(0.05)

        rotated = [e for e in svc.events.events_since(0, 1000) if e["event_type"] == "TaskRouteRotated"]
        self.assertEqual(rotated, [], f"Fake VPN rotation fired while VPN was off: {rotated}")
        self.assertEqual(svc.store.get(task.id).route_profile_id, vpn_id)

    def test_hoster_wait_timer_is_exempt_from_stall_watchdog(self) -> None:
        svc = self._make_service()
        task = DownloadTask(
            "https://rapidgator.net/file/abc123/test.rar.html",
            self.root,
            display_name="test.rar",
            state="resolving",
            stage="hoster_wait_timer",
            stage_detail={"countdown_seconds": 60, "timer_ends_at": time.time() + 40},
        )
        svc.store.save(task)
        now = time.monotonic()
        svc._stall_watchdog_state[task.id] = ("resolving", now - 25.0, 0.0)
        svc._check_stall_watchdog([task], now)
        self.assertEqual(
            self.telemetry.matching("[STALL DETECTED]"),
            [],
            "Active hoster_wait_timer should never trigger [STALL DETECTED]",
        )

    def test_quota_failover_clears_stale_resolved_and_switches_to_mirror_b(self) -> None:
        svc = self._make_service()
        mirror_a = f"{self.base_url}/mirror_a.bin"
        mirror_a_stale = f"{self.base_url}/mirror_a_stale.bin"
        mirror_b = f"{self.base_url}/mirror_b.bin"
        mirror_b_ref = "https://mirror-b-source.example/release"

        calls: list[str] = []

        def fake_resolve(url: str, *_a, **_kw):
            calls.append(url)
            if url == mirror_a:
                raise QuotaExceeded("Mirror A quota exhausted", retry_after=3600)
            return [ResolvedItem("generic", url, "mirror_b.bin", size=len(b"MIRROR_B_OK" * 2048), direct_url=url)]

        set_direct_resolver(svc, fake_resolve)
        task = DownloadTask(
            mirror_a,
            self.root,
            display_name="mirror_b.bin",
            state="paused",
            referrer="https://mirror-a-source.example/release",
            resolved=[ResolvedItem("generic", mirror_a, "mirror_b.bin", direct_url=mirror_a_stale)],
            alternate_urls=[{"url": mirror_b, "found_on": mirror_b_ref}],
        )
        svc.store.save(task)
        svc.dispatch("resume_task", {"id": task.id})

        final = wait_task_states(svc, task.id, {"completed", "failed", "needs_user"}, timeout=10.0)
        self.assertEqual(final.state, "completed", f"Failover did not complete cleanly: {final.error}")
        self.assertEqual(final.source_url, mirror_b)
        self.assertEqual(final.referrer, mirror_b_ref)
        stale_hits = [r for r in self.received if r["path"] == "/mirror_a_stale.bin"]
        self.assertEqual(stale_hits, [], "Quota failover re-fetched stale task.resolved direct_url!")


if __name__ == "__main__":
    unittest.main()
