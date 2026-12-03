"""End-to-end virtual-clock Chaos Harness scenarios (30-part FitGirl Datanodes + mixed hosts).

Covers all 12 adversarial orchestration scenarios deterministically in virtual time
(< 1s total real CPU, zero network calls, zero real wall-clock sleeps).
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from . import current_flaw
from .chaos_harness import ChaosSimulator, HostProfile, SimTask


def _fitgirl_30_parts(
    host: str = "datanodes.to",
    package: str = "fitgirl_cyberpunk",
    *,
    count: int = 30,
    pre_resolved_at: float | None = None,
) -> list[SimTask]:
    return [
        SimTask(
            task_id=f"{host}:p{i:02d}",
            host=host,
            package=package,
            part=i,
            direct_url_minted_at=pre_resolved_at,
        )
        for i in range(1, count + 1)
    ]


class OrchestrationChaosHarnessTests(unittest.TestCase):
    """12 deterministic virtual-clock chaos scenarios against 30-part FitGirl + mixed-host batches."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------------
    # Scenario 1: 429 Burst Storm & Dynamic AIMD Recovery
    # ------------------------------------------------------------------
    def test_chaos_01a_429_burst_storm_and_dynamic_aimd_recovery(self) -> None:
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to",
                concurrency_limit=2,
                true_cooldown_s=5.0,
                countdown_s=0.0,
                transfer_duration_s=6.0,
                limit_timeline=[(45.0, 4)],  # Host pressure subsides at t=45s
            )
        }
        sim = ChaosSimulator(hosts, _fitgirl_30_parts(), mode="resilient_target", global_workers=6, tmp_dir=self.tmp)
        m = sim.run(max_virtual_seconds=1200.0)
        self.assertEqual(m.completed, 30)
        self.assertEqual(m.failed, 0)
        self.assertGreater(m.rate_limit_429s, 0, "Expected initial burst to trigger 429 storm")
        self.assertLessEqual(m.max_dead_air_s, 10.0, f"Dead air spiked to {m.max_dead_air_s}s")
        self.assertGreaterEqual(
            m.recovered_concurrency_after_storm, 3,
            f"AIMD failed to recover concurrency after storm: {m.recovered_concurrency_after_storm}",
        )

    def test_chaos_01b_current_mossdl_survives_429_storm_without_dead_air_or_failures(self) -> None:
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to",
                concurrency_limit=2,
                true_cooldown_s=5.0,
                countdown_s=0.0,
                transfer_duration_s=6.0,
            )
        }
        sim = ChaosSimulator(hosts, _fitgirl_30_parts(), mode="current_mossdl", global_workers=6, tmp_dir=self.tmp)
        m = sim.run(max_virtual_seconds=2000.0)
        self.assertEqual(m.failed, 0, f"Current policy permanently failed {m.failed} tasks on 429")
        self.assertLessEqual(m.max_dead_air_s, 30.0, f"Current policy suffered {m.max_dead_air_s:.1f}s dead-air")

    # ------------------------------------------------------------------
    # Scenario 2: Double-Timer Trap (Datanodes Countdown + Stagger + Backoff)
    # ------------------------------------------------------------------
    def test_chaos_02a_single_authoritative_countdown_avoids_double_timer_trap(self) -> None:
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=3, countdown_s=10.0,
                transfer_duration_s=4.0, requires_captcha=True, captcha_solve_s=2.0,
            )
        }
        sim = ChaosSimulator(hosts, _fitgirl_30_parts(count=6), mode="resilient_target", tmp_dir=self.tmp)
        m = sim.run()
        self.assertEqual(m.completed, 6)
        self.assertLessEqual(m.max_wait_layers_s, 10.5, f"Double-timer wait detected: {m.max_wait_layers_s}s")

    def test_chaos_02b_current_mossdl_avoids_redundant_stacked_waits(self) -> None:
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=3, countdown_s=10.0,
                transfer_duration_s=4.0, requires_captcha=True, captcha_solve_s=2.0,
            )
        }
        sim = ChaosSimulator(hosts, _fitgirl_30_parts(count=6), mode="current_mossdl", tmp_dir=self.tmp)
        m = sim.run()
        self.assertLessEqual(m.max_wait_layers_s, 11.0, f"Layered waits inflated to {m.max_wait_layers_s:.1f}s")

    # ------------------------------------------------------------------
    # Scenario 3: Cascading Failure & Auto-Restart (Zero Manual Intervention)
    # ------------------------------------------------------------------
    def test_chaos_03a_cascading_mid_batch_failures_auto_recover_zero_manual(self) -> None:
        faults = {
            "datanodes.to:p01": ["403_expired", "503"],
            "datanodes.to:p02": ["tcp_reset", "tcp_reset"],
            "datanodes.to:p03": ["html_error_page"],
            "datanodes.to:p04": ["zero_byte_truncated"],
            "datanodes.to:p05": ["503", "403_expired", "html_error_page"],
        }
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=3, countdown_s=0.0,
                transfer_duration_s=5.0, fault_schedule=faults,
            )
        }
        sim = ChaosSimulator(hosts, _fitgirl_30_parts(), mode="resilient_target", tmp_dir=self.tmp)
        m = sim.run()
        self.assertEqual(m.completed, 30)
        self.assertEqual(m.failed, 0)
        self.assertGreaterEqual(m.total_retries, 8)

    def test_chaos_03b_current_mossdl_auto_recovers_mid_batch_html_403_and_truncation(self) -> None:
        faults = {
            "datanodes.to:p01": ["403_expired"],
            "datanodes.to:p02": ["html_error_page"],
            "datanodes.to:p03": ["zero_byte_truncated"],
        }
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=3, countdown_s=0.0,
                transfer_duration_s=5.0, fault_schedule=faults,
            )
        }
        sim = ChaosSimulator(hosts, _fitgirl_30_parts(count=6), mode="current_mossdl", tmp_dir=self.tmp)
        m = sim.run()
        self.assertEqual(m.failed, 0, f"{m.failed} parts stuck in terminal failed")

    # ------------------------------------------------------------------
    # Scenario 4: Dead-Air / Liveness Invariant
    # ------------------------------------------------------------------
    def test_chaos_04_dead_air_liveness_bounded_by_host_min_cooldown(self) -> None:
        true_cd = 4.0
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=2, true_cooldown_s=true_cd,
                countdown_s=0.0, transfer_duration_s=5.0,
                fault_schedule={"datanodes.to:p05": ["429"], "datanodes.to:p12": ["503"]},
            )
        }
        sim = ChaosSimulator(hosts, _fitgirl_30_parts(count=15), mode="resilient_target", tmp_dir=self.tmp)
        m = sim.run()
        self.assertEqual(m.completed, 15)
        self.assertLessEqual(
            m.max_dead_air_s, true_cd + 2.0,
            f"Liveness violation: dead-air gap {m.max_dead_air_s:.2f}s exceeded host cooldown {true_cd}s",
        )

    # ------------------------------------------------------------------
    # Scenario 5: Late-Arriving & Expiring Captcha Storm
    # ------------------------------------------------------------------
    def test_chaos_05_late_arriving_and_expiring_captcha_storm_no_hol_block(self) -> None:
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=3, countdown_s=12.0,
                transfer_duration_s=4.0, requires_captcha=True,
                captcha_solve_s=5.0, captcha_token_ttl_s=15.0, captcha_fail_rate=0.25,
            ),
            "direct-cdn.example": HostProfile(
                name="direct-cdn.example", concurrency_limit=4, countdown_s=0.0,
                transfer_duration_s=3.0, requires_captcha=False,
            ),
        }
        tasks = _fitgirl_30_parts("datanodes.to", count=8) + _fitgirl_30_parts("direct-cdn.example", "direct", count=6)
        # Mark one datanodes part already pre-resolved (must not wait for captcha storm!)
        tasks[0].direct_url_minted_at = 0.0
        sim = ChaosSimulator(hosts, tasks, mode="resilient_target", global_workers=6, seed=7, tmp_dir=self.tmp)
        m = sim.run()
        self.assertEqual(m.completed, 14)
        self.assertEqual(m.failed, 0)
        # Non-captcha host must finish quickly without being head-of-line blocked by Datanodes captchas
        self.assertLess(
            m.host_completion_times["direct-cdn.example"], 15.0,
            f"Direct host was HOL-blocked by Datanodes captcha storm: {m.host_completion_times}",
        )

    # ------------------------------------------------------------------
    # Scenario 6: Pre-Resolution TTL Expiry (60s TTL Queued 120s)
    # ------------------------------------------------------------------
    def test_chaos_06_pre_resolution_ttl_expiry_transparent_reresolve(self) -> None:
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=1, countdown_s=1.0,
                direct_url_ttl_s=60.0, transfer_duration_s=50.0,
            )
        }
        # All 5 parts pre-resolved at t=0, but with concurrency=1 and 50s transfers,
        # parts 3..5 sit in queue for 100s..200s (> 60s TTL!).
        tasks = _fitgirl_30_parts("datanodes.to", count=5, pre_resolved_at=0.0)
        sim = ChaosSimulator(hosts, tasks, mode="resilient_target", global_workers=4, tmp_dir=self.tmp)
        sim._aimd_window["datanodes.to"] = 1
        m = sim.run()
        self.assertEqual(m.completed, 5)
        self.assertEqual(m.failed, 0)
        self.assertGreaterEqual(m.ttl_refreshes, 2, "Expected queued parts past 60s TTL to re-resolve cleanly")

    # ------------------------------------------------------------------
    # Scenario 7: Multi-Host Isolation (Bulkhead)
    # ------------------------------------------------------------------
    def test_chaos_07_multi_host_bulkhead_isolation(self) -> None:
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=1, true_cooldown_s=15.0,
                countdown_s=5.0, transfer_duration_s=8.0, requires_captcha=True,
                captcha_solve_s=10.0, fault_schedule={"*": ["429", "429", "429"]},
            ),
            "fuckingfast.co": HostProfile(
                name="fuckingfast.co", concurrency_limit=4, countdown_s=0.0,
                transfer_duration_s=2.0, requires_captcha=False,
            ),
        }
        tasks = _fitgirl_30_parts("datanodes.to", count=10) + _fitgirl_30_parts("fuckingfast.co", "ff_pkg", count=8)
        sim = ChaosSimulator(hosts, tasks, mode="resilient_target", global_workers=6, tmp_dir=self.tmp)
        m = sim.run()
        self.assertEqual(m.completed_by_host["fuckingfast.co"], 8)
        self.assertEqual(m.completed_by_host["datanodes.to"], 10)
        # FuckingFast completes at full speed while Datanodes is still battling 429s + captchas
        self.assertLess(
            m.host_completion_times["fuckingfast.co"],
            m.host_completion_times["datanodes.to"] * 0.25,
        )

    # ------------------------------------------------------------------
    # Scenario 8: Multi-Part Grouping & Host-Subfolder Integrity
    # ------------------------------------------------------------------
    def test_chaos_08_multipart_mixed_host_outage_does_not_corrupt_sibling_host(self) -> None:
        # Host A suffers permanent 404/outage on its parts; Host B holds sibling parts for same game title.
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=2, countdown_s=0.0, transfer_duration_s=3.0,
                fault_schedule={f"datanodes.to:p{i:02d}": ["404_not_found"] for i in range(1, 6)},
            ),
            "fuckingfast.co": HostProfile(
                name="fuckingfast.co", concurrency_limit=3, countdown_s=0.0, transfer_duration_s=3.0,
            ),
        }
        tasks = (
            _fitgirl_30_parts("datanodes.to", "FitGirl_Game", count=5)
            + _fitgirl_30_parts("fuckingfast.co", "FitGirl_Game", count=5)
        )
        sim = ChaosSimulator(hosts, tasks, mode="resilient_target", tmp_dir=self.tmp)
        m = sim.run()
        self.assertEqual(m.failed_by_host.get("datanodes.to"), 5)
        self.assertEqual(m.completed_by_host.get("fuckingfast.co"), 5)
        self.assertEqual(m.failed_by_host.get("fuckingfast.co", 0), 0)

    # ------------------------------------------------------------------
    # Scenario 9: Crash / Restart Mid-Batch Reconciliation
    # ------------------------------------------------------------------
    def test_chaos_09_crash_restart_mid_batch_reconciles_and_finishes(self) -> None:
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=3, countdown_s=2.0,
                transfer_duration_s=6.0, requires_captcha=True, captcha_solve_s=3.0,
            )
        }
        sim = ChaosSimulator(hosts, _fitgirl_30_parts(count=12), mode="resilient_target", tmp_dir=self.tmp)
        sim.inject_crash_and_restart(at_time=14.0)
        m = sim.run()
        self.assertGreater(m.reconciled_after_crash, 0)
        self.assertEqual(m.completed, 12)
        self.assertEqual(m.failed, 0)

    # ------------------------------------------------------------------
    # Scenario 10: Thundering Herd on Cooldown Release
    # ------------------------------------------------------------------
    def test_chaos_10_thundering_herd_paced_on_cooldown_release(self) -> None:
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=3, true_cooldown_s=5.0,
                countdown_s=0.0, transfer_duration_s=6.0,
                fault_schedule={"datanodes.to:p01": ["429"]},
            )
        }
        tasks = _fitgirl_30_parts("datanodes.to", count=25)
        sim = ChaosSimulator(hosts, tasks, mode="resilient_target", global_workers=25, tmp_dir=self.tmp)
        m = sim.run()
        self.assertEqual(m.completed, 25)
        self.assertEqual(m.failed, 0)
        # Release must pace launches cleanly rather than firing 25 simultaneous requests
        self.assertLessEqual(m.peak_release_burst, 4, f"Thundering herd burst of {m.peak_release_burst}")

    # ------------------------------------------------------------------
    # Scenario 11: Non-Retryable vs Retryable Classification
    # ------------------------------------------------------------------
    def test_chaos_11_fatal_errors_stop_cleanly_while_transient_recover(self) -> None:
        faults = {
            "datanodes.to:p01": ["404_not_found"],
            "datanodes.to:p02": ["dmca_deleted"],
            "datanodes.to:p03": ["enospc_disk_full"],
            "datanodes.to:p04": ["503", "tcp_reset"],
            "datanodes.to:p05": ["429", "429", "403_expired"],
        }
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=3, countdown_s=0.0,
                transfer_duration_s=3.0, fault_schedule=faults,
            )
        }
        sim = ChaosSimulator(hosts, _fitgirl_30_parts("datanodes.to", count=8), mode="resilient_target", tmp_dir=self.tmp)
        m = sim.run()
        self.assertEqual(m.failed, 3)
        self.assertEqual(m.completed, 5)
        # Fatal tasks must fail immediately with 0 retries (no infinite spin)
        for tid in ("datanodes.to:p01", "datanodes.to:p02", "datanodes.to:p03"):
            self.assertEqual(sim.tasks[tid].retry_count, 0, f"Fatal task {tid} spun retries!")
            self.assertEqual(sim.tasks[tid].state, "failed")

    # ------------------------------------------------------------------
    # Scenario 12: Starvation & Priority Fairness
    # ------------------------------------------------------------------
    def test_chaos_12_flapping_task_cannot_starve_healthy_siblings(self) -> None:
        tasks = _fitgirl_30_parts("datanodes.to", count=10)
        tasks[0].priority = 10  # High-priority flapping Part 1
        tasks[0].is_flapping = True
        hosts = {
            "datanodes.to": HostProfile(
                name="datanodes.to", concurrency_limit=1, countdown_s=0.0, transfer_duration_s=4.0,
                fault_schedule={"datanodes.to:p01": ["503", "503", "503", "503", "503"]},
            )
        }
        sim = ChaosSimulator(hosts, tasks, mode="resilient_target", global_workers=1, tmp_dir=self.tmp)
        sim._aimd_window["datanodes.to"] = 1
        m = sim.run()
        self.assertEqual(m.completed, 10)
        self.assertIsNotNone(m.first_sibling_completed_at)
        # Healthy siblings MUST finish well before the flapping task finishes its 6th attempt
        self.assertLess(
            m.first_sibling_completed_at,
            sim.tasks["datanodes.to:p01"].completed_at,
            "Healthy siblings were starved behind flapping high-priority Part 1",
        )
