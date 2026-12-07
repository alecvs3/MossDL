"""Step 1 of the Rust scheduler migration: who decides a host cooldown (engine/host_control.py)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from engine.host_control import HostControl
from engine.rust_session import find_transfer_core
from tests.e2e.faults import isolated_auditor

HOST = "pressure.example"


class FakeRust:
    """Stands in for transfer-core: records calls and answers host status."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.cooling: dict[str, int] = {}
        self.data_state: dict[str, str] = {}
        self.width: dict[str, int] = {}
        self.pace_wait_ms = 0
        self.generation = 1
        self.fail = False

    def __call__(self, method: str, params: dict[str, Any]) -> tuple[Any, int]:
        if self.fail:
            raise RuntimeError("core offline")
        self.calls.append((method, params))
        if method == "orchestrator_host_status":
            hosts = set(self.cooling) | set(self.data_state) | set(self.width)
            return {"hosts": [{
                "host": h, "cooling_down": self.cooling.get(h, 0) > 0, "remaining_ms": self.cooling.get(h, 0),
                "ctrl_state": "closed",
                "data_state": self.data_state.get(h, "open" if self.cooling.get(h, 0) > 0 else "closed"),
                **({"data_width": self.width[h]} if h in self.width else {}),
            } for h in hosts]}, self.generation
        if method == "orchestrator_host_pace":
            return {"wait_ms": self.pace_wait_ms}, self.generation
        return {"ok": True}, self.generation

    def methods(self) -> list[str]:
        return [m for m, _ in self.calls]


class HostControlModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._auditor_cm = isolated_auditor(Path(self._tmp.name), HOST)
        self.auditor = self._auditor_cm.__enter__()
        self.rust = FakeRust()
        self.control = HostControl(request=self.rust)
        self.events: list[str] = []
        self._rec = patch("engine.host_control._record", lambda level, message, context: self.events.append(message))
        self._rec.start()

    def tearDown(self) -> None:
        self._rec.stop()
        self._auditor_cm.__exit__(None, None, None)
        self._tmp.cleanup()

    def use(self, mode: str) -> None:
        self.control.configure(lambda: mode)

    def trip_python(self) -> None:
        self.control.pressure_failure(HOST, "t1", stage="data", status_code=429, retry_after=30.0)

    def test_python_mode_never_calls_rust(self) -> None:
        self.use("python")
        self.trip_python()
        self.assertTrue(self.control.cooldown(HOST)[0])
        self.control.resolve_success(HOST)
        self.control.reset(HOST)
        self.assertEqual(self.rust.calls, [])

    def test_shadow_feeds_rust_but_python_decides(self) -> None:
        self.use("shadow")
        self.trip_python()
        signal = next(p for m, p in self.rust.calls if m == "orchestrator_host_signal")
        self.assertEqual(signal, {"host": HOST, "stage": "data", "ok": False, "pressure": True, "retry_after_s": 30.0})
        # Rust disagrees (host open): Python's verdict still wins, and the disagreement is logged once.
        self.assertTrue(self.control.cooldown(HOST)[0])
        self.control._status_at = 0.0
        self.assertTrue(self.control.cooldown(HOST)[0])
        divergences = [e for e in self.events if "HOST_CONTROL_DIVERGENCE" in e]
        self.assertEqual(len(divergences), 1, divergences)
        self.assertIn("python=cooling rust=open", divergences[0])

    def test_rust_mode_takes_the_rust_verdict(self) -> None:
        self.use("rust")
        self.rust.cooling[HOST] = 12_000
        verdict = self.control.cooldown(HOST)
        self.assertTrue(verdict[0])
        self.assertAlmostEqual(verdict[1], 12.0)
        self.assertIn("Rust host breaker", verdict[2])
        self.rust.cooling[HOST] = 0
        self.control._status_at = 0.0
        self.assertFalse(self.control.cooldown(HOST)[0], "Rust says open, so the host is open in rust mode")

    def test_rust_unavailable_falls_back_to_python_and_says_so(self) -> None:
        self.use("rust")
        self.trip_python()
        self.rust.fail = True
        self.control._unavailable_until = 0.0
        self.control._status_at = 0.0
        self.assertTrue(self.control.cooldown(HOST)[0], "Python breaker is the fallback")
        self.assertTrue(any("HOST_CONTROL_RUST_UNAVAILABLE" in e for e in self.events))
        self.rust.fail = False
        calls_before = len(self.rust.calls)
        self.control._status_at = 0.0
        self.control.cooldown(HOST)
        self.assertEqual(len(self.rust.calls), calls_before, "an unavailable core is not asked again right away")

    def test_non_pressure_failures_are_not_held_against_the_host(self) -> None:
        self.use("shadow")
        self.control.pressure_failure(HOST, "t1", stage="resolve", status_code=200,
                                      error_text="The robot check did not go through")
        self.assertNotIn("orchestrator_host_signal", self.rust.methods())

    def test_status_is_fetched_once_per_tick_not_per_task(self) -> None:
        self.use("rust")
        for _ in range(50):
            self.control.cooldown(HOST)
        self.assertEqual(self.rust.methods().count("orchestrator_host_status"), 1)

    def test_loopback_hosts_never_reach_rust(self) -> None:
        self.use("rust")
        self.control.cooldown("127.0.0.1")
        self.control.transfer_finished("127.0.0.1", "t:0", ok=True)
        self.assertEqual(self.rust.calls, [])

    def test_transfer_core_restart_is_reported(self) -> None:
        self.use("rust")
        self.control.cooldown(HOST)
        self.rust.generation = 2
        self.control._status_at = 0.0
        self.control.cooldown(HOST)
        self.assertTrue(any("HOST_CONTROL_RUST_RESTARTED" in e for e in self.events))

    # -- step 2: the breaker's cap on parallel downloads -----------------------

    def test_python_mode_cap_comes_from_python_only(self) -> None:
        self.use("python")
        self.trip_python()
        self.assertIsNotNone(self.control.admission_limit(HOST))
        self.assertEqual(self.rust.calls, [])

    def test_rust_cap_is_one_while_cooling_or_probing_and_none_when_closed(self) -> None:
        self.use("rust")
        self.rust.cooling[HOST] = 5_000
        self.assertEqual(self.control.admission_limit(HOST), 1)
        self.rust.cooling[HOST] = 0
        self.rust.data_state[HOST] = "half_open"
        self.control._status_at = 0.0
        self.assertEqual(self.control.admission_limit(HOST), 1, "a recovering host gets a single canary stream")
        self.rust.data_state[HOST] = "closed"
        self.control._status_at = 0.0
        self.assertIsNone(self.control.admission_limit(HOST))

    def test_shadow_cap_divergence_is_logged_and_python_decides(self) -> None:
        self.use("shadow")
        self.trip_python()
        python_cap = self.control.admission_limit(HOST)
        self.assertIsNotNone(python_cap)
        self.assertTrue(any("HOST_CONTROL_DIVERGENCE] limit" in e for e in self.events), self.events)

    def test_adaptive_window_follows_host_control(self) -> None:
        from engine.limits import AdaptiveHostWindow
        self.use("rust")
        self.rust.cooling[HOST] = 5_000
        with patch("engine.host_control.host_control", self.control):
            window = AdaptiveHostWindow(8, initial_window=6, host=HOST)
            self.assertEqual(window.effective_window(), 1)

    # -- step 3: throughput-based width ----------------------------------------

    def test_python_mode_width_is_the_aimd_window(self) -> None:
        self.use("python")
        self.rust.width[HOST] = 2
        self.assertEqual(self.control.window_width(HOST, 5), 5)
        self.control.window_sample(HOST, ok=True, severe=False, bytes_transferred=10, seconds=1, active_width=1, ceiling=8)
        self.assertEqual(self.rust.calls, [])

    def test_rust_width_is_used_in_rust_mode_and_compared_in_shadow(self) -> None:
        self.rust.width[HOST] = 3
        self.use("rust")
        self.assertEqual(self.control.window_width(HOST, 6), 3)
        self.use("shadow")
        self.control._status_at = 0.0
        self.assertEqual(self.control.window_width(HOST, 6), 6)
        self.assertTrue(any("HOST_CONTROL_DIVERGENCE] width" in e for e in self.events))

    def test_rust_without_samples_has_no_opinion(self) -> None:
        self.use("rust")
        self.assertEqual(self.control.window_width(HOST, 4), 4)

    def test_width_divergence_is_summarised_not_logged_per_change(self) -> None:
        self.use("shadow")
        self.rust.width[HOST] = 2
        for python_window in (3, 4, 5, 6):
            self.control._status_at = 0.0
            self.control.window_width(HOST, python_window)
        self.assertEqual(sum("DIVERGENCE] width" in e for e in self.events), 1)

    def test_sample_reports_throughput_across_active_streams(self) -> None:
        self.use("shadow")
        self.control.window_sample(HOST, ok=True, severe=False, bytes_transferred=8_000_000, seconds=2.0,
                                   active_width=3, ceiling=6)
        params = next(p for m, p in self.rust.calls if m == "orchestrator_host_width_sample")
        self.assertEqual(params["goodput_bps"], 12_000_000)
        self.assertEqual(params["ceiling"], 6)
        self.control.window_sample(HOST, ok=False, severe=True, bytes_transferred=0, seconds=1.0,
                                   active_width=3, ceiling=6)
        failed = [p for m, p in self.rust.calls if m == "orchestrator_host_width_sample"][-1]
        self.assertNotIn("goodput_bps", failed)
        self.assertTrue(failed["severe"])

    def test_adaptive_window_release_feeds_rust_and_reads_its_width(self) -> None:
        import asyncio
        from engine.limits import AdaptiveHostWindow
        self.use("rust")
        self.rust.width[HOST] = 2
        with patch("engine.host_control.host_control", self.control):
            window = AdaptiveHostWindow(8, initial_window=6, host=HOST)

            async def one_slot() -> None:
                await window.acquire()
                await window.release(True, bytes_transferred=1_000, seconds=0.5)

            asyncio.run(one_slot())
            self.assertEqual(window.effective_window(), 2)
        sample = next(p for m, p in self.rust.calls if m == "orchestrator_host_width_sample")
        self.assertEqual((sample["active_width"], sample["goodput_bps"]), (1, 2_000))

    # -- step 4: link-grab pacing ----------------------------------------------

    def pace_calls(self) -> list[dict[str, Any]]:
        return [p for m, p in self.rust.calls if m == "orchestrator_host_pace"]

    def test_python_mode_pacing_is_untouched(self) -> None:
        self.use("python")
        self.assertEqual(self.control.resolve_pace(HOST, 1.5), 1.5)
        self.control.resolve_started(HOST)
        self.control.resolve_rejected(HOST, status_code=429)
        self.assertEqual(self.rust.calls, [])

    def test_rust_mode_reserves_with_rust(self) -> None:
        self.use("rust")
        self.rust.pace_wait_ms = 2_400
        self.assertEqual(self.control.resolve_pace(HOST, 0.0), 2.4)
        self.rust.pace_wait_ms = 0
        self.assertEqual(self.control.resolve_pace(HOST, 5.0), 0.0, "Rust decides; Python's gap is ignored")
        self.assertEqual({p["action"] for p in self.pace_calls()}, {"reserve"})
        self.control.resolve_started(HOST)
        self.assertNotIn("record", {p["action"] for p in self.pace_calls()}, "reserve already counted the grab")

    def test_shadow_peeks_records_and_compares(self) -> None:
        self.use("shadow")
        self.rust.pace_wait_ms = 3_000
        self.assertEqual(self.control.resolve_pace(HOST, 1.0), 1.0, "Python decides in shadow")
        self.control.resolve_started(HOST)
        self.assertEqual([p["action"] for p in self.pace_calls()], ["peek", "record"])
        self.assertTrue(any("HOST_CONTROL_DIVERGENCE] pace" in e for e in self.events))

    def test_only_attributable_rejections_widen_rust(self) -> None:
        self.use("shadow")
        self.control.resolve_rejected(HOST, status_code=500, reason="server error")
        self.assertEqual(self.pace_calls(), [], "an unrelated failure says nothing about pacing")
        self.control.resolve_rejected(HOST, status_code=429, retry_after=7.0)
        self.control.resolve_rejected(HOST, reason="continuation_rejected")
        self.assertEqual([(p["kind"], p.get("retry_after_s")) for p in self.pace_calls()],
                         [("rate", 7.0), ("challenge", None)])

    # -- step 5: storage-server stream limits -----------------------------------

    def storage(self) -> Any:
        from engine.storage_concurrency import StorageHostConcurrencyManager
        return StorageHostConcurrencyManager(Path(self._tmp.name) / "storage", default_limit=2)

    def test_storage_limit_modes(self) -> None:
        self.rust.width[HOST] = 5
        self.use("python")
        self.assertEqual(self.control.storage_limit(HOST, 2), 2)
        self.use("shadow")
        self.control._status_at = 0.0
        self.assertEqual(self.control.storage_limit(HOST, 2), 2)
        self.assertTrue(any("HOST_CONTROL_DIVERGENCE] storage" in e for e in self.events))
        self.use("rust")
        self.control._status_at = 0.0
        self.assertEqual(self.control.storage_limit(HOST, 2), 5)
        self.assertEqual(self.control.storage_limit("unsampled.example", 2), 2, "no samples, no Rust opinion")

    def test_storage_manager_follows_rust_and_keeps_the_breaker_cap(self) -> None:
        self.rust.width[HOST] = 5
        self.use("rust")
        with patch("engine.host_control.host_control", self.control):
            manager = self.storage()
            self.assertEqual(manager.get_limit(HOST), 5)
            sem = manager.get_semaphore(HOST)
            self.assertEqual(sem.limit, 5)
            self.rust.width[HOST] = 3
            self.control._status_at = 0.0
            manager.reconsider_limits()
            self.assertEqual(sem.limit, 3, "the periodic pass carries Rust's new width into the semaphore")
            self.rust.cooling[HOST] = 4_000
            self.control._status_at = 0.0
            self.assertEqual(manager.get_limit(HOST), 1, "the breaker cap still clamps Rust's width")

    def test_python_probe_ladder_only_runs_outside_rust_mode(self) -> None:
        from engine.storage_concurrency import ResizableSemaphore
        self.rust.width[HOST] = 3
        calls: dict[str, int] = {}
        for mode in ("shadow", "rust"):
            self.use(mode)
            self.control._status_at = 0.0
            with patch("engine.host_control.host_control", self.control),                     patch.object(ResizableSemaphore, "waiters", new=property(lambda _sem: 3)),                     patch("engine.concurrency_auditor.concurrency_auditor.probe_allowance", return_value=1) as probe:
                manager = self.storage()
                manager.get_semaphore(HOST)
                manager.reconsider_limits()
                calls[mode] = probe.call_count
        self.assertEqual(calls, {"shadow": 1, "rust": 0}, "with work queued, only Python's mode probes upward")

    def test_unknown_mode_uses_the_default(self) -> None:
        from engine.host_control import DEFAULT_MODE
        self.assertEqual(DEFAULT_MODE, "rust")
        self.assertEqual(HostControl(request=self.rust).mode(), "rust")
        self.use("turbo")
        self.assertEqual(self.control.mode(), "rust")

    def test_rust_mode_skips_redundant_python_shadow_checks_and_divergence_logging(self) -> None:
        from engine.multipart_gate import Member
        self.use("rust")
        self.rust.cooling[HOST] = 5_000
        self.rust.width[HOST] = 3
        with patch.object(self.auditor, "is_host_in_cooldown", side_effect=AssertionError("redundant python cooldown")), \
                patch.object(self.auditor, "breaker_admission_limit", side_effect=AssertionError("redundant python limit")), \
                patch("engine.multipart_gate.sibling_decision", side_effect=AssertionError("redundant python siblings")), \
                patch("engine.multipart_gate.payload_decision", side_effect=AssertionError("redundant python payload")):
            self.assertTrue(self.control.cooldown(HOST)[0])
            self.assertEqual(self.control.admission_limit(HOST), 1)
            self.assertEqual(self.control.window_width(HOST, 6), 3)
            self.assertEqual(self.control.storage_limit(HOST, 2), 3)
            self.assertEqual(self.control.resolve_pace(HOST, 1.0), 0.0)
            self.control.package_siblings(
                "pkg", [Member("p1", 1, "preflight"), Member("p2", 2, "pending_probe")],
                "p1", part1_proven=True, since_last_release=5.0, stagger=2.0,
            )
            self.control.package_payload(
                "pkg", "p1", [Member("p1", 1, "preflight"), Member("p2", 2, "downloading")],
                timed_out=False,
            )
        self.assertEqual([e for e in self.events if "HOST_CONTROL_DIVERGENCE" in e], [])
        self.assertEqual(self.control._divergence, {})

    def test_rust_unavailable_falls_back_across_all_limiters(self) -> None:
        from engine.multipart_gate import Member
        self.use("rust")
        self.trip_python()
        self.rust.fail = True
        self.control._unavailable_until = 0.0
        self.control._status_at = 0.0
        self.assertTrue(self.control.cooldown(HOST)[0])
        self.assertIsNotNone(self.control.admission_limit(HOST))
        self.assertEqual(self.control.window_width(HOST, 4), 4)
        self.assertEqual(self.control.storage_limit(HOST, 2), 2)
        self.assertEqual(self.control.resolve_pace(HOST, 1.5), 1.5)
        sib = self.control.package_siblings(
            "pkg", [Member("p1", 1, "preflight"), Member("p2", 2, "pending_probe")],
            "p1", part1_proven=True, since_last_release=5.0, stagger=2.0,
        )
        self.assertEqual(sib.release, "p2")
        pay = self.control.package_payload(
            "pkg", "p1", [Member("p1", 1, "preflight"), Member("p2", 2, "downloading")],
            timed_out=False,
        )
        self.assertTrue(pay.release)
        self.assertTrue(any("HOST_CONTROL_RUST_UNAVAILABLE" in e for e in self.events))


@unittest.skipUnless(find_transfer_core(), "transfer-core binary not built")
class HostControlRealCoreTests(unittest.TestCase):
    """The same path against the real transfer-core process."""

    def test_pressure_cools_the_host_in_rust_and_reset_reopens_it(self) -> None:
        host = "real-core.pressure.example"
        events: list[str] = []
        with tempfile.TemporaryDirectory() as tmp, isolated_auditor(Path(tmp), host),                 patch("engine.host_control._record", lambda level, message, context: events.append(message)):
            control = HostControl()
            control.configure(lambda: "rust")
            control.pressure_failure(host, "t1", stage="data", status_code=429, retry_after=20.0)
            cooling, remaining, reason = control.cooldown(host)
            # Python answers the same here, so prove the answer came from Rust: a stale
            # transfer-core build without these RPCs would silently fall back.
            self.assertFalse([e for e in events if "RUST_UNAVAILABLE" in e],
                             f"transfer-core did not answer; rebuild it (cargo build --release --features helper-bins): {events}")
            self.assertIn("Rust host breaker", reason)
            self.assertTrue(cooling, reason)
            self.assertTrue(18.0 <= remaining <= 22.0, remaining)
            self.assertEqual(control.admission_limit(host), 1, "one stream while the Rust breaker is open")
            control.reset(host)
            self.assertFalse(control.cooldown(host)[0])
            self.assertIsNone(control.admission_limit(host), "no cap once reset")
            for _ in range(2):
                control.window_sample(host, ok=True, severe=False, bytes_transferred=4_000_000, seconds=1.0,
                                      active_width=4, ceiling=6)
            control._status_at = 0.0
            self.assertEqual(control.window_width(host, 1), 5, "Rust grew from 4 after two clean completions")
            self.assertEqual(control.storage_limit(host, 2), 5, "storage limit uses the same Rust width")
            self.assertFalse([e for e in events if "RUST_UNAVAILABLE" in e], events)
            control.resolve_rejected(host, status_code=429, retry_after=5.0)
            wait = control.resolve_pace(host, 0.0)
            self.assertFalse([e for e in events if "RUST_UNAVAILABLE" in e],
                             f"transfer-core did not answer; rebuild it: {events}")
            self.assertGreaterEqual(wait, 4.0, "Rust honours Retry-After when pacing")


    def test_all_six_limiters_real_core_zero_divergences(self) -> None:
        from engine.multipart_gate import Member
        host = "real-core.all-six.example"
        events: list[str] = []
        with tempfile.TemporaryDirectory() as tmp, isolated_auditor(Path(tmp), host), \
                patch("engine.host_control._record", lambda level, message, context: events.append(message)):
            control = HostControl()
            self.assertEqual(control.mode(), "rust")
            # Shadow check across all 6 limiters on aligned signals: 0 divergences expected.
            control.configure(lambda: "shadow")
            # 1 & 2: cooldown + admission_limit (open -> pressure -> reset -> open)
            control.reset(host)
            self.assertFalse(control.cooldown(host)[0])
            self.assertIsNone(control.admission_limit(host))
            control.pressure_failure(host, "t1", stage="data", status_code=429, retry_after=15.0)
            self.assertTrue(control.cooldown(host)[0])
            control.reset(host)
            self.assertFalse(control.cooldown(host)[0])
            self.assertIsNone(control.admission_limit(host))
            # 3 & 5: window_width + storage_limit (after samples, Rust width = 5; compare against 5)
            for _ in range(2):
                control.window_sample(host, ok=True, severe=False, bytes_transferred=4_000_000, seconds=1.0,
                                      active_width=4, ceiling=6)
            control._status_at = 0.0
            self.assertEqual(control.window_width(host, 5), 5)
            self.assertEqual(control.storage_limit(host, 5), 5)
            # 4: resolve_pace (fresh host, 0s wait)
            self.assertEqual(control.resolve_pace(host, 0.0), 0.0)
            # 6a & 6b: package_siblings + package_payload
            control.package_siblings(
                "real-pkg", [Member("p1", 1, "preflight"), Member("p2", 2, "pending_probe")],
                "p1", part1_proven=True, since_last_release=5.0, stagger=2.0,
            )
            control.package_payload(
                "real-pkg", "p1", [Member("p1", 1, "preflight"), Member("p2", 2, "downloading")],
                timed_out=False,
            )
            self.assertFalse([e for e in events if "RUST_UNAVAILABLE" in e], events)
            self.assertEqual([e for e in events if "HOST_CONTROL_DIVERGENCE" in e], [], events)


class HostControlSettingTests(unittest.TestCase):
    def test_setting_accepts_only_known_modes(self) -> None:
        from engine.service import EngineService
        with tempfile.TemporaryDirectory() as tmp:
            service = EngineService(Path(tmp))
            try:
                self.assertEqual(service._ui_settings()["general"]["hostControl"], "rust")
                service.dispatch("ui_settings_update", {"settings": {"general": {"hostControl": "shadow"}}})
                self.assertEqual(service._ui_settings()["general"]["hostControl"], "shadow")
                service.dispatch("ui_settings_update", {"settings": {"general": {"hostControl": "python"}}})
                self.assertEqual(service._ui_settings()["general"]["hostControl"], "python")
                with self.assertRaises(Exception):
                    service.dispatch("ui_settings_update", {"settings": {"general": {"hostControl": "turbo"}}})
            finally:
                service.close()


if __name__ == "__main__":
    unittest.main()
