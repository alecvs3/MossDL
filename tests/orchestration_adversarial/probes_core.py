"""Direct unit/integration probes against MossDL's REAL core orchestration modules.

Every ``@current_flaw(...)`` test proves a real, reproducible bug in MossDL's
current production code (strict XFAIL). Every plain test verifies an invariant
that currently holds. Zero real network calls; zero real wall-clock sleeps.
"""
from __future__ import annotations

import errno
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from engine import provider_wait
from engine.concurrency_auditor import HostConcurrencyAuditor
from engine.errors import NeedsUser, ProviderMappedError
from engine.limits import AdaptiveTransferController, ResourceManager, is_local_outcome
from engine.plugins import PluginRegistry
from engine.providers import datanodes_resume
from engine.reliability import (
    FailureClass,
    RetryPolicy,
    TransportSignalError,
    classify_failure,
    classify_transport_signal,
    decide_retry,
    verify_file,
)
from engine.resolve_stagger import ResolveStaggerController
from engine.storage_concurrency import StorageHostConcurrencyManager
from engine.timer_scheduler import TimerScheduler

from . import current_flaw
from .virtual_clock import VirtualClock


class _FakeControl:
    def __init__(self) -> None:
        self.pause = threading.Event()
        self.cancel = threading.Event()


class CoreOrchestrationAdversarialProbes(unittest.TestCase):
    """Probes against real concurrency_auditor, reliability, timer_scheduler, limits, plugins."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------------
    # 1. 429 Burst Storm & Dead-Air Floor (HostConcurrencyAuditor)
    # ------------------------------------------------------------------
    def test_probe_01_auditor_honors_short_retry_after_without_5min_dead_air(self) -> None:
        clock = VirtualClock()
        auditor = HostConcurrencyAuditor(
            log_path=self.tmp_path / "audit.jsonl",
            profiles_path=self.tmp_path / "profiles.json",
        )
        with clock.patch_time():
            reason = auditor.note_pressure_failure(
                "datanodes.to", "task-1", status_code=429, retry_after=5.0
            )
            self.assertEqual(reason, "retry_after")
            in_cd, remaining, _ = auditor.is_host_in_cooldown("datanodes.to")
        self.assertTrue(in_cd)
        # Invariant: a 5s Retry-After must NOT impose a >= 300s blackout.
        self.assertLessEqual(
            remaining, 30.0,
            f"Expected bounded cooldown near Retry-After=5s, got {remaining:.1f}s dead-air freeze",
        )

    def test_probe_02_rate_limited_429_never_permanently_fails_task(self) -> None:
        policy = RetryPolicy(max_attempts=4, base_delay_seconds=1.0, max_delay_seconds=30.0)
        err = ProviderMappedError("HTTP 429 Too Many Requests", "rate_limited", status_code=429, retry_after=5.0)
        decision = decide_retry(err, attempt=4, policy=policy, status_code=429, retry_after=5.0)
        self.assertEqual(decision.failure, FailureClass.RATE_LIMITED)
        self.assertTrue(
            decision.retry,
            "HTTP 429 rate-limit must keep backing off instead of permanently failing after 4 hits",
        )

    # ------------------------------------------------------------------
    # 2. Scoped Timer Isolation & Cross-Thread ContextVar Preservation (Passing)
    # ------------------------------------------------------------------
    def test_probe_03_timer_scheduler_wait_for_sync_preserves_scoped_key_and_cancel(self) -> None:
        clock = VirtualClock()
        sched = TimerScheduler(clock=clock.monotonic)
        ctrl_a = _FakeControl()
        ctrl_b = _FakeControl()
        events_a: list[dict] = []
        try:
            with provider_wait.resolution_waits("task-dn-a", "gen-1", ctrl_a, events_a.append):
                armed_a = sched.arm("datanodes.to", "samecode", 10.0, source="provider_continuation")
                self.assertIsNotNone(armed_a)
                # Second task sharing identical file_code gets its own isolated arm key
                with provider_wait.resolution_waits("task-dn-b", "gen-2", ctrl_b, lambda _e: None):
                    armed_b = sched.arm("datanodes.to", "samecode", 25.0, source="provider_continuation")
                    self.assertIsNotNone(armed_b)
                    self.assertEqual(len(sched.armed_states()), 2)
                # wait_for_sync on task A sees task A's scoped key across the runtime thread
                # and aborts immediately when ctrl_a.cancel is set (zero real sleep).
                ctrl_a.cancel.set()
                from engine.errors import DownloadCanceled
                with self.assertRaises(DownloadCanceled):
                    sched.wait_for_sync("datanodes.to", "samecode", timeout=0.2)
        finally:
            sched.close()
        self.assertTrue(any(e.get("task_id") == "task-dn-a" for e in events_a))

    # ------------------------------------------------------------------
    # 3. Layered-Wait / NeedsUser Poisoning AdaptiveTransferController
    # ------------------------------------------------------------------
    def test_probe_04a_limits_permit_settle_treats_needs_user_as_local_outcome(self) -> None:
        ctrl = AdaptiveTransferController(global_concurrency=8, default_concurrency=4)
        ctrl.configure("datanodes:-:datanodes.to", ceiling=4, initial_concurrency=4)
        permit = ctrl.try_acquire("datanodes:-:datanodes.to")
        self.assertIsNotNone(permit)
        permit.settle(NeedsUser("Turnstile required", "turnstile"))
        snap = ctrl.snapshot()[0]
        self.assertEqual(snap["concurrency"], 4)
        self.assertEqual(snap["failures"], 0)
        self.assertEqual(snap["cooldown_remaining"], 0.0)

    def test_probe_04b_plugin_registry_needs_user_must_not_penalize_adaptive_permit(self) -> None:
        rm = ResourceManager()
        rm.configure_provider("datanodes", concurrency=4, requests_per_second=0.5)
        reg = PluginRegistry()
        reg.set_resource_manager(rm)
        reg.manifests["datanodes"] = {
            "id": "datanodes",
            "limits": {"max_concurrent_items": 4, "requests_per_second": 0.5},
        }
        fake_proc = MagicMock()
        fake_proc.call.side_effect = NeedsUser("Turnstile required", "turnstile")
        fake_pool = MagicMock()
        fake_pool.acquire.return_value = fake_proc
        reg._pool = MagicMock(return_value=fake_pool)  # type: ignore[method-assign]

        # Seed concurrency=4 before the NeedsUser challenge arrives.
        rm.adaptive.configure("datanodes:-:datanodes.to", ceiling=4, initial_concurrency=4, requests_per_second=0.5)
        with self.assertRaises(NeedsUser):
            reg._call("datanodes", "resolve", {"url": "https://datanodes.to/abc/game.part01.rar"})

        snap = next(s for s in rm.adaptive.snapshot() if s["key"] == "datanodes:-:datanodes.to")
        self.assertEqual(snap["failures"], 0, f"NeedsUser poisoned adaptive controller: {snap}")
        self.assertEqual(snap["cooldown_remaining"], 0.0, f"NeedsUser imposed cooldown: {snap}")
        self.assertEqual(snap["concurrency"], 4, f"NeedsUser halved concurrency: {snap}")

    # ------------------------------------------------------------------
    # 4. Cascading Failure — HTML Error Page & 0-Byte Truncation
    # ------------------------------------------------------------------
    def test_probe_05_verify_file_html_and_truncation_failures_are_retryable(self) -> None:
        html_file = self.tmp_path / "game.part01.rar"
        html_file.write_bytes(b"<!DOCTYPE html><html><body>503 Overloaded</body></html>")
        html_report = verify_file(html_file, expected_size=None, content_type="application/octet-stream")
        self.assertEqual(html_report.state, "provider_rejected")

        zero_file = self.tmp_path / "game.part02.rar"
        zero_file.write_bytes(b"")
        zero_report = verify_file(zero_file, expected_size=500_000_000)
        self.assertEqual(zero_report.state, "corrupt")

        policy = RetryPolicy(max_attempts=4)
        html_dec = decide_retry(RuntimeError(html_report.reason or ""), attempt=0, policy=policy)
        zero_dec = decide_retry(RuntimeError(zero_report.reason or ""), attempt=0, policy=policy)
        self.assertTrue(html_dec.retry, f"HTML error page classified as {html_dec.failure} (non-retryable)")
        self.assertTrue(zero_dec.retry, f"0-byte truncation classified as {zero_dec.failure} (non-retryable)")

    # ------------------------------------------------------------------
    # 5. Plain 403 Expired Direct Link Classification
    # ------------------------------------------------------------------
    def test_probe_06_plain_403_expired_direct_url_triggers_refresh_not_terminal_fail(self) -> None:
        sig = classify_transport_signal(403, "Forbidden", {"Content-Type": "text/plain"})
        err = TransportSignalError(sig, "HTTP 403 Forbidden")
        dec = decide_retry(err, attempt=0, policy=RetryPolicy(max_attempts=4), status_code=403)
        self.assertTrue(
            dec.retry and dec.refresh_session,
            f"Plain 403 became terminal ({dec.failure.value}, retry={dec.retry}, refresh={dec.refresh_session})",
        )

    # ------------------------------------------------------------------
    # 6. Non-Retryable vs Retryable Classification (Passing Invariants)
    # ------------------------------------------------------------------
    def test_probe_07_fatal_vs_transient_classification_invariants(self) -> None:
        policy = RetryPolicy(max_attempts=4, base_delay_seconds=1.0, max_delay_seconds=30.0)
        # Fatal errors must NEVER retry
        for err, code in (
            (RuntimeError("HTTP 404 File not found"), 404),
            (RuntimeError("File removed due to DMCA takedown"), 410),
            (OSError(errno.ENOSPC, "No space left on device"), None),
            (RuntimeError("Unsupported DRM encrypted stream"), None),
        ):
            dec = decide_retry(err, attempt=0, policy=policy, status_code=code)
            self.assertFalse(dec.retry, f"Fatal error unexpectedly marked retryable: {err} -> {dec}")

        # Transient errors MUST retry on attempt 0
        for err, code in (
            (RuntimeError("HTTP 503 Service Unavailable"), 503),
            (RuntimeError("Connection reset by peer"), None),
            (RuntimeError("Read timed out"), None),
            (RuntimeError("Signed URL expired"), 403),
        ):
            dec = decide_retry(err, attempt=0, policy=policy, status_code=code)
            self.assertTrue(dec.retry, f"Transient error unexpectedly marked terminal: {err} -> {dec}")

        # Local disk full must NOT punish host concurrency
        self.assertTrue(is_local_outcome(OSError(errno.ENOSPC, "No space left on device")))

    # ------------------------------------------------------------------
    # 7. StorageHostConcurrencyManager.set_default_limit Crash
    # ------------------------------------------------------------------
    def test_probe_08_storage_concurrency_set_default_limit_resizes_cleanly(self) -> None:
        mgr = StorageHostConcurrencyManager(self.tmp_path, default_limit=4)
        sem = mgr.get_semaphore("node42.datanodes.to")
        self.assertEqual(sem.limit, 4)
        mgr.set_default_limit(6)
        self.assertEqual(sem.limit, 6)

    # ------------------------------------------------------------------
    # 8. ResolveStaggerController & DataNodes Resume Invariants (Passing)
    # ------------------------------------------------------------------
    def test_probe_09_resolve_stagger_backs_off_on_429_and_recovers_on_success(self) -> None:
        ctrl = ResolveStaggerController(initial=1.5, floor=0.5, ceiling=8.0, recovery_successes=4)
        self.assertEqual(ctrl.delay("127.0.0.1"), 0.0)
        d0 = ctrl.delay("datanodes.to")
        d1 = ctrl.observe_rejection("datanodes.to", status_code=429, reason="rate_limited")
        self.assertGreater(d1, d0)
        # Other hosts stay completely unaffected (bulkhead isolation)
        self.assertEqual(ctrl.delay("fuckingfast.co"), 1.5)
        for _ in range(4):
            d_rec = ctrl.observe_success("datanodes.to")
        self.assertLess(d_rec, d1)

    def test_probe_10_datanodes_resume_validates_expiry_and_preserves_file_cookies(self) -> None:
        clock = VirtualClock()
        with clock.patch_time():
            state = datanodes_resume.build_continuation(
                url="https://datanodes.to/abc123/game.part01.rar",
                file_code="abc123",
                file_name="game.part01.rar",
                rand="rnd1",
                dl_token="tok1",
                cookies={"session": "s1"},
                countdown_seconds=0.0,
                site_key="0xSITEKEY",
                discovered_size=1024,
            )
            ok, reason = datanodes_resume.validate_continuation(
                state, url="https://datanodes.to/abc123/game.part01.rar", file_code="abc123"
            )
            self.assertTrue(ok, reason)

            # Advance past 5-minute continuation TTL -> must reject as expired
            clock.advance(301.0)
            ok2, reason2 = datanodes_resume.validate_continuation(
                state, url="https://datanodes.to/abc123/game.part01.rar", file_code="abc123"
            )
            self.assertFalse(ok2)
            self.assertEqual(reason2, "expired")

        # Verify 429 on step-two POST maps cleanly to ProviderMappedError("rate_limited", 429)
        # AND poisoned solver cookies cannot overwrite file_code/file_name.
        with clock.patch_time():
            fresh = datanodes_resume.build_continuation(
                url="https://datanodes.to/abc123/game.part01.rar",
                file_code="abc123",
                file_name="game.part01.rar",
                rand="rnd2",
                dl_token="tok2",
                cookies={"session": "s2"},
                countdown_seconds=0.0,
                site_key="0xSITEKEY",
                discovered_size=1024,
            )
            captured_headers: dict[str, str] = {}

            class _FakeResp:
                status = 429
                def read(self, _n: int = -1) -> bytes:
                    return b"Too Many Requests"

            def _fake_post(_url: str, *, data=None, headers=None, timeout=None, session_key=None):
                captured_headers.update(headers or {})
                return _FakeResp()

            with patch("engine.http_client.post", side_effect=_fake_post):
                with self.assertRaises(ProviderMappedError) as ctx:
                    datanodes_resume.resume(
                        url="https://datanodes.to/abc123/game.part01.rar",
                        file_code="abc123",
                        file_name="game.part01.rar",
                        secrets={"turnstile_token": "tok", "cookies": {"file_code": "SIBLING_LEAK"}},
                        state=fresh,
                        trace=lambda *_a, **_kw: None,
                    )
            self.assertEqual(ctx.exception.category, "rate_limited")
            self.assertEqual(ctx.exception.status_code, 429)
            self.assertIn("file_code=abc123", captured_headers.get("Cookie", ""))
            self.assertNotIn("SIBLING_LEAK", captured_headers.get("Cookie", ""))

    # ------------------------------------------------------------------
    # Phase 1 Live-Forensics Regression Probes
    # ------------------------------------------------------------------
    def test_regression_datanodes_90byte_robot_check_reload_discards_continuation(self) -> None:
        clock = VirtualClock()
        with clock.patch_time():
            fresh = datanodes_resume.build_continuation(
                url="https://datanodes.to/abc123/game.part01.rar",
                file_code="abc123",
                file_name="game.part01.rar",
                rand="rand99",
                dl_token="tok99",
                cookies={"session": "s99"},
                countdown_seconds=0.0,
                site_key="0xSITEKEY",
                discovered_size=2_097_152_000,
            )

            class _RobotRejectResp:
                status = 200
                def read(self, _n: int = -1) -> bytes:
                    return b'{"error":"The robot check did not go through. The page reloads for a new one.","reload":1}'

            with patch("engine.http_client.post", return_value=_RobotRejectResp()):
                with self.assertRaises(NeedsUser) as ctx:
                    datanodes_resume.resume(
                        url="https://datanodes.to/abc123/game.part01.rar",
                        file_code="abc123",
                        file_name="game.part01.rar",
                        secrets={"turnstile_token": "spent-tok"},
                        state=fresh,
                        trace=lambda *_a, **_kw: None,
                    )
        # When reload=1, the spent continuation must NOT be preserved or replayed.
        challenge = ctx.exception.challenge or {}
        self.assertNotIn(datanodes_resume.CONTINUATION_KEY, challenge)
        self.assertEqual(challenge.get("response_reason"), "robot_check_reload")

    def test_regression_datanodes_resume_refuses_empty_turnstile_token_post(self) -> None:
        clock = VirtualClock()
        with clock.patch_time():
            fresh = datanodes_resume.build_continuation(
                url="https://datanodes.to/abc123/game.part18.rar",
                file_code="abc123",
                file_name="game.part18.rar",
                rand="rand18",
                dl_token="tok18",
                cookies={"session": "s18"},
                countdown_seconds=0.0,
                site_key="0xSITEKEY",
                discovered_size=2_097_152_000,
            )
            with patch("engine.http_client.post") as mock_post:
                with self.assertRaises(NeedsUser) as ctx:
                    datanodes_resume.resume(
                        url="https://datanodes.to/abc123/game.part18.rar",
                        file_code="abc123",
                        file_name="game.part18.rar",
                        secrets={},
                        state=fresh,
                        trace=lambda *_a, **_kw: None,
                    )
            mock_post.assert_not_called()
        challenge = ctx.exception.challenge or {}
        self.assertEqual(challenge.get("response_reason"), "missing_turnstile_token")
        # Unspent continuation is preserved for the real Turnstile solve.
        self.assertIn(datanodes_resume.CONTINUATION_KEY, challenge)

    def test_regression_storage_stall_clock_ignores_pre_admission_wait(self) -> None:
        mgr = StorageHostConcurrencyManager(self.tmp_path, default_limit=4)
        host = "tunnel5.dlproxy.uk"
        mgr.register_stream(host, "active:0", expected_bytes=2_000_000_000, admitted=True)
        mgr.register_stream(host, "queued-slot:0", expected_bytes=2_000_000_000, admitted=False)
        # Simulate 120s elapsed: active stream transferring fast, queued-slot still waiting for admission.
        mgr.update_stream(host, "active:0", bytes_transferred=500_000_000, speed=25_000_000.0)
        queued_stream = mgr._active_streams[host]["queued-slot:0"]
        queued_stream.started_at -= 120.0
        queued_stream.window_started_at -= 120.0
        queued_stream.window_samples.clear()
        queued_stream.window_samples.append((queued_stream.window_started_at, 0))
        self.assertEqual(mgr.check_zero_byte_stalls(host), [])
        # Once admitted, grace clock resets cleanly.
        mgr.mark_stream_admitted(host, "queued-slot:0")
        self.assertTrue(queued_stream.admitted)
        self.assertEqual(mgr.check_zero_byte_stalls(host), [])

    def test_regression_datanodes_cookie_parser_strips_rfc_attributes(self) -> None:
        from plugins.datanodes.provider import _cookies
        parsed = _cookies("xfss=tok123; Path=/; Max-Age=3600; Domain=.datanodes.to; SameSite=Lax, lang=english; HttpOnly")
        self.assertEqual(parsed, {"xfss": "tok123", "lang": "english"})

    def test_regression_transport_fallback_skips_canceled_before_start(self) -> None:
        from engine.transport_fallback import classify_failure as fallback_classify
        dec = fallback_classify(RuntimeError("canceled before Rust transfer started"))
        self.assertFalse(dec.should_fallback)

    def test_regression_single_instance_lock_blocks_second_os_process(self) -> None:
        import subprocess
        import sys
        from engine.db import EngineInstanceLock
        lock_file = self.tmp_path / "engine.lock"
        lock = EngineInstanceLock(lock_file)
        self.assertTrue(lock.acquire())
        try:
            code = (
                "from engine.db import EngineInstanceLock, EngineInstanceLockedError\n"
                f"lock = EngineInstanceLock(r'{lock_file}')\n"
                "try:\n"
                "    lock.acquire()\n"
                "    raise SystemExit(2)\n"
                "except EngineInstanceLockedError:\n"
                "    raise SystemExit(0)\n"
            )
            proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 0, f"Second OS process was not blocked: {proc.stderr}")
        finally:
            lock.release()
