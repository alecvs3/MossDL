"""Direct probes against EngineService, FairAsyncScheduler, ChallengeScheduler, ResourceManager.

Exercises real multi-host isolation, captcha storm queuing, pre-resolution TTL
refresh, thundering herd on cooldown release, multi-part grouping, restart
reconciliation, and flapping-task starvation. Zero real network calls or sleeps.
"""
from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from engine.captcha import CaptchaChallenge, CaptchaType
from engine.challenge_scheduler import ChallengeScheduler
from engine.concurrency_auditor import concurrency_auditor
from engine.errors import ProviderMappedError
from engine.limits import CircuitOpenError
from engine.models import DownloadTask, ResolvedItem, TransferLease
from engine.reliability import TransportSignal, TransportSignalError
from engine.scheduler import FairAsyncScheduler
from engine.service import EngineService

from . import current_flaw
from .virtual_clock import VirtualClock


class ServiceAndSchedulerAdversarialProbes(unittest.TestCase):
    """Probes against real EngineService, FairAsyncScheduler, and ChallengeScheduler."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._service: EngineService | None = None

    def tearDown(self) -> None:
        if self._service is not None:
            self._service.close()
            self._service = None
        self._tmp.cleanup()

    @property
    def service(self) -> EngineService:
        if self._service is None:
            self._service = EngineService(self.root)
            # Pause the background pump so unit probes control dispatch deterministically.
            self._service._engine_paused = True
        return self._service

    @service.setter
    def service(self, svc: EngineService | None) -> None:
        self._service = svc

    # ------------------------------------------------------------------
    # 9. Multi-Host Isolation Breach — Global reset_circuits()
    # ------------------------------------------------------------------
    def test_probe_11_starting_task_on_host_b_must_not_reset_host_a_circuit_breaker(self) -> None:
        async def _scenario() -> None:
            # Trip circuit breaker on Host A (datanodes.to)
            cb_a = await self.service.resources.circuit_for("https://datanodes.to/part1.rar")
            for _ in range(cb_a.threshold):
                await cb_a.record(False)
            with self.assertRaises(CircuitOpenError):
                await cb_a.before()

            # Start a completely unrelated task on Host B (fuckingfast.co)
            task_b = DownloadTask(
                "https://fuckingfast.co/ok.bin", str(self.root), id="task-host-b", state="queued"
            )
            self.service.store.save(task_b)
            # Fail resolution immediately after _run_task_async's startup phase so no network runs.
            with patch.object(
                self.service.resolution_broker, "resolve", side_effect=RuntimeError("stop-fast")
            ):
                from engine.service import _TaskControl
                await self.service._run_task_async(task_b.id, {}, _TaskControl(), "custom")

            # Invariant: Host A's circuit MUST still be open!
            with self.assertRaises(
                CircuitOpenError,
                msg="Starting a task on fuckingfast.co wiped datanodes.to's open circuit breaker!",
            ):
                await cb_a.before()

        asyncio.run(_scenario())

    # ------------------------------------------------------------------
    # 10. Captcha Storm Head-of-Line Blocking in ChallengeScheduler
    # ------------------------------------------------------------------
    def test_probe_12_captcha_scheduler_isolates_host_b_from_host_a_storm(self) -> None:
        clock = VirtualClock()
        cs = ChallengeScheduler(limit=2)
        order: list[str] = []

        async def _scenario() -> None:
            c_a1 = CaptchaChallenge("ca1", "t1", "datanodes", CaptchaType.TURNSTILE, {"host": "datanodes.to"})
            c_a2 = CaptchaChallenge("ca2", "t2", "datanodes", CaptchaType.TURNSTILE, {"host": "datanodes.to"})
            c_b1 = CaptchaChallenge("cb1", "t3", "otherhost", CaptchaType.TURNSTILE, {"host": "otherhost.test"})

            async def slow_a(name: str) -> str:
                await clock.sleep(60.0)
                order.append(name)
                return "tok-a"

            async def fast_b() -> str:
                await clock.sleep(1.0)
                order.append("cb1")
                return "tok-b"

            t1 = asyncio.create_task(cs.run(c_a1, lambda: slow_a("ca1")))
            t2 = asyncio.create_task(cs.run(c_a2, lambda: slow_a("ca2")))
            await asyncio.sleep(0)
            t3 = asyncio.create_task(cs.run(c_b1, fast_b))
            await asyncio.gather(t1, t2, t3)

        asyncio.run(clock.run_until_complete(_scenario()))
        self.assertEqual(
            order[0], "cb1",
            f"Host B's 1s captcha was head-of-line blocked behind Host A's 60s storm: order={order}",
        )

    # ------------------------------------------------------------------
    # 11. Pre-Resolution TTL Expiry — Missing status_code in _download_item_with_refresh
    # ------------------------------------------------------------------
    def test_probe_13_download_item_with_refresh_refreshes_on_status_code_403(self) -> None:
        task = DownloadTask("https://datanodes.to/x/part01.rar", str(self.root), id="ttl-task")
        item = ResolvedItem(
            "datanodes", task.source_url, "part01.rar", direct_url="https://node1.datanodes.to/expired"
        )
        fresh = ResolvedItem(
            "datanodes", task.source_url, "part01.rar", direct_url="https://node1.datanodes.to/fresh"
        )
        task.resolved = [item]

        calls = {"transfer": 0, "refresh": 0}

        async def fake_transfer(_task, cur_item, *_args, **_kw):
            calls["transfer"] += 1
            if "expired" in (cur_item.direct_url or ""):
                sig = TransportSignal("terminal", status_code=403, evidence="HTTP 403 link expired")
                raise TransportSignalError(sig, "HTTP 403 link expired")
            return self.root / "part01.rar"

        def fake_refresh(*_args, **_kw):
            calls["refresh"] += 1
            return [fresh]

        from engine.service import _TaskControl

        with (
            patch.object(self.service, "_transfer_with_fallback", side_effect=fake_transfer),
            patch.object(self.service.plugins, "refresh", side_effect=fake_refresh),
        ):
            out = asyncio.run(
                self.service._download_item_with_refresh(
                    task, 0, item, str(self.root), lambda _n: None, _TaskControl(),
                    {"id": "direct"}, "custom", {},
                )
            )
        self.assertEqual(calls["refresh"], 1, "Expired 403 with .status_code did not invoke plugins.refresh()")
        self.assertEqual(out, self.root / "part01.rar")

    # ------------------------------------------------------------------
    # 12. Thundering Herd on Cooldown Release in _pump()
    # ------------------------------------------------------------------
    def test_probe_14_pump_cooldown_release_does_not_fire_25_task_thundering_herd(self) -> None:
        for i in range(1, 26):
            t = DownloadTask(
                f"https://herdhost.example/file_{i:02d}.bin",
                str(self.root),
                id=f"herd-{i:02d}",
                state="queued",
            )
            self.service.store.save(t)

        dispatched: list[str] = []

        def capture_dispatch(method: str, params: dict):
            if method == "download_task":
                dispatched.append(params["id"])
                return {"ok": True}
            return {}

        async def _run_one_pump_tick() -> None:
            self.service._engine_paused = False
            with (
                patch.object(self.service, "dispatch", side_effect=capture_dispatch),
                patch("engine.service.asyncio.sleep", side_effect=asyncio.CancelledError),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await self.service._pump()

        asyncio.run(_run_one_pump_tick())
        self.assertLessEqual(
            len(dispatched), 3,
            f"Thundering herd! _pump fired {len(dispatched)}/25 tasks in a single tick on cooldown release",
        )

    # ------------------------------------------------------------------
    # 13. Stale needs_user Blocks Already-Resolved Sibling Tasks on Same Host
    # ------------------------------------------------------------------
    def test_probe_15_pump_does_not_block_already_resolved_task_behind_needs_user(self) -> None:
        stuck = DownloadTask(
            "https://captchahost.example/stuck.bin", str(self.root), id="t-stuck", state="needs_user"
        )
        ready = DownloadTask(
            "https://captchahost.example/ready.bin", str(self.root), id="t-ready", state="queued"
        )
        ready.resolved = [
            ResolvedItem("generic", ready.source_url, "ready.bin", direct_url="https://cdn.example/ready.bin")
        ]
        self.service.store.save(stuck)
        self.service.store.save(ready)

        dispatched: list[str] = []

        def capture_dispatch(method: str, params: dict):
            if method == "download_task":
                dispatched.append(params["id"])
            return {}

        async def _tick() -> None:
            self.service._engine_paused = False
            with (
                patch.object(self.service, "dispatch", side_effect=capture_dispatch),
                patch("engine.service.asyncio.sleep", side_effect=asyncio.CancelledError),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await self.service._pump()

        asyncio.run(_tick())
        self.assertIn(
            "t-ready", dispatched,
            "Pre-resolved task with valid direct_url was head-of-line blocked by unrelated needs_user task",
        )

    # ------------------------------------------------------------------
    # 14. Multi-Part Grouping & Host-Subfolder Integrity
    # ------------------------------------------------------------------
    def test_probe_16a_multipart_keys_isolate_mixed_hosts_by_default(self) -> None:
        dn = DownloadTask(
            "https://datanodes.to/a/FitGirl_Pack.part01.rar", str(self.root),
            id="mp-dn-1", display_name="FitGirl_Pack.part01.rar",
        )
        ff = DownloadTask(
            "https://fuckingfast.co/b/FitGirl_Pack.part02.rar", str(self.root),
            id="mp-ff-2", display_name="FitGirl_Pack.part02.rar",
        )
        is_mp1, key1, p1 = EngineService._task_multipart_info(dn)
        is_mp2, key2, p2 = EngineService._task_multipart_info(ff)
        self.assertTrue(is_mp1 and is_mp2)
        self.assertEqual((p1, p2), (1, 2))
        self.assertNotEqual(key1, key2)
        self.assertTrue(key1.startswith("datanodes.to:"))
        self.assertTrue(key2.startswith("fuckingfast.co:"))

    def test_probe_16b_multipart_shared_game_folder_still_isolates_hosts(self) -> None:
        shared_folder = str(self.root / "FitGirl_Pack")
        dn = DownloadTask(
            "https://datanodes.to/a/FitGirl_Pack.part01.rar", shared_folder,
            id="mp-dn-f1", display_name="FitGirl_Pack.part01.rar", folder_path=shared_folder,
        )
        ff = DownloadTask(
            "https://fuckingfast.co/b/FitGirl_Pack.part02.rar", shared_folder,
            id="mp-ff-f2", display_name="FitGirl_Pack.part02.rar", folder_path=shared_folder,
        )
        _, key_dn, _ = EngineService._task_multipart_info(dn)
        _, key_ff, _ = EngineService._task_multipart_info(ff)
        self.assertNotEqual(
            key_dn, key_ff,
            f"Mixed-host parts collided onto identical package_key={key_dn!r}!",
        )

    # ------------------------------------------------------------------
    # 15. Crash / Restart Mid-Batch Reconciliation
    # ------------------------------------------------------------------
    def test_probe_17a_restart_reconciles_active_transfer_states_to_paused(self) -> None:
        for state in ("downloading", "resolving", "retrying", "pending_probe"):
            t = DownloadTask(f"https://example.test/{state}.bin", str(self.root), id=f"rec-{state}", state=state)
            self.service.store.save(t)
        self.service.close()
        self.service = EngineService(self.root)
        self.service._engine_paused = True
        for state in ("downloading", "resolving", "retrying", "pending_probe"):
            rec = self.service.store.get(f"rec-{state}")
            self.assertIsNotNone(rec)
            self.assertEqual(rec.state, "paused")
            self.assertEqual(rec.recovery_reason, "application_restart")

    def test_probe_17b_restart_clears_orphaned_leases_and_stale_captcha_solver_flags(self) -> None:
        dl = DownloadTask("https://datanodes.to/c/part1.rar", str(self.root), id="crash-dl", state="downloading")
        cap = DownloadTask(
            "https://datanodes.to/c/part2.rar", str(self.root), id="crash-cap", state="needs_user",
            user_action="turnstile",
            user_challenge={"solver_active": True, "provider_resume": True, "challenge_id": "ch-1"},
        )
        self.service.store.save(dl)
        self.service.store.save(cap)
        self.service.store.create_lease(
            TransferLease("lease-orphan-1", dl.id, "datanodes.to", "datanodes", None, 1, time.time() + 3600)
        )
        self.service.close()
        self.service = EngineService(self.root)
        self.service._engine_paused = True

        active_leases = self.service.store.list_leases(active_only=True)
        rec_cap = self.service.store.get("crash-cap")
        self.assertEqual(len(active_leases), 0, f"Orphaned active leases survived restart: {active_leases}")
        self.assertFalse(
            bool((rec_cap.user_challenge or {}).get("solver_active")),
            "Stale solver_active=True survived restart with no running solver thread",
        )
        self.assertFalse(
            bool((rec_cap.user_challenge or {}).get("provider_resume")),
            "Stale provider_resume=True survived restart after _provider_continuations was wiped",
        )

    # ------------------------------------------------------------------
    # 16. FairAsyncScheduler Round-Robin & Flapping-Task Starvation
    # ------------------------------------------------------------------
    def test_probe_18a_fair_scheduler_rotates_between_hosts(self) -> None:
        async def _scenario() -> list[str]:
            sched = FairAsyncScheduler(workers=1)
            await sched.start()
            ran: list[str] = []
            gate = asyncio.Event()

            async def job(label: str) -> None:
                await gate.wait()
                ran.append(label)

            tasks = [
                asyncio.create_task(sched.submit("datanodes.to", lambda i=i: job(f"dn-{i}")))
                for i in range(4)
            ]
            tasks.append(asyncio.create_task(sched.submit("fuckingfast.co", lambda: job("ff-0"))))
            await asyncio.sleep(0)
            gate.set()
            await asyncio.gather(*tasks)
            await sched.close()
            return ran

        ran = asyncio.run(_scenario())
        # Host B must run on slot 2 (right after the first Host A job), NOT behind all 4 Host A jobs.
        self.assertLessEqual(ran.index("ff-0"), 1, f"Host B starved behind Host A batch: {ran}")

    def test_probe_18b_flapping_high_priority_task_does_not_starve_healthy_siblings(self) -> None:
        async def _scenario() -> list[str]:
            sched = FairAsyncScheduler(workers=1)
            await sched.start()
            completed: list[str] = []
            flapper_runs = 0
            flapper_prio = -5  # EngineService passes -(task.priority) unchanged on retry

            async def run_flapper() -> None:
                nonlocal flapper_runs
                flapper_runs += 1
                completed.append(f"flapper-try-{flapper_runs}")
                if flapper_runs < 5:
                    # Re-enqueue immediately with unchanged priority, mimicking EngineService retry
                    asyncio.create_task(sched.submit("datanodes.to", run_flapper, priority=flapper_prio))

            async def run_healthy(idx: int) -> None:
                completed.append(f"healthy-{idx}")

            t_f = asyncio.create_task(sched.submit("datanodes.to", run_flapper, priority=flapper_prio))
            t_h1 = asyncio.create_task(sched.submit("datanodes.to", lambda: run_healthy(1), priority=0))
            t_h2 = asyncio.create_task(sched.submit("datanodes.to", lambda: run_healthy(2), priority=0))
            await asyncio.gather(t_f, t_h1, t_h2)
            # Let remaining flapper re-submissions drain
            for _ in range(10):
                await asyncio.sleep(0)
            await sched.close()
            return completed

        order = asyncio.run(_scenario())
        first_healthy_idx = order.index("healthy-1")
        self.assertLess(
            first_healthy_idx, 3,
            f"Healthy sibling starved behind all 5 retries of flapping task: {order}",
        )
