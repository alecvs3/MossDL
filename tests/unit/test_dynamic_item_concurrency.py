from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from engine.captcha import BrowserLoopbackSolver, CaptchaChallenge, CaptchaManager, CaptchaStatus, CaptchaType
from engine.concurrency_auditor import HostConcurrencyAuditor, HostPressureBreaker
from engine.db import CURRENT_SCHEMA_VERSION, TaskStore
from engine.host_control import HostControl
from engine.limits import ResourceManager, SchedulerPolicy, item_admission_limit


class ResizableItemSlotTests(unittest.IsolatedAsyncioTestCase):
    async def test_resize_item_slot_shrinks_and_reports_waiters(self) -> None:
        policy = SchedulerPolicy()
        policy.provider_limits["fuckingfast"] = 2
        manager = ResourceManager(policy)
        permit = MagicMock()
        permit.settle = MagicMock()
        manager.adaptive.acquire = MagicMock(return_value=permit)
        manager.adaptive.try_acquire = MagicMock(return_value=permit)

        item = SimpleNamespace(provider="fuckingfast", direct_url="", source_url="", metadata={})
        s1 = manager.item_slot(item)
        s2 = manager.item_slot(item)
        await s1.__aenter__()
        await s2.__aenter__()

        s3 = manager.item_slot(item)
        waiter = asyncio.create_task(s3.__aenter__())
        await asyncio.sleep(0.05)
        self.assertFalse(waiter.done())
        self.assertEqual(manager.provider_slot_waiters("fuckingfast"), 1)

        manager.resize_item_slot("fuckingfast", 3)
        await asyncio.wait_for(waiter, timeout=0.5)
        self.assertEqual(manager.provider_slot_widths["fuckingfast"], 3)
        self.assertEqual(manager.provider_slot_waiters("fuckingfast"), 0)

        # Shrink 3 -> 2 while 3 holders are active: none are stranded, 4th blocks.
        manager.resize_item_slot("fuckingfast", 2)
        self.assertEqual(manager.provider_slot_widths["fuckingfast"], 2)
        s4 = manager.item_slot(item)
        w4 = asyncio.create_task(s4.__aenter__())
        await asyncio.sleep(0.05)
        self.assertFalse(w4.done())

        # Releasing one drops in_use from 3 -> 2 (still full); releasing second lets w4 in.
        await s1.__aexit__(None, None, None)
        await asyncio.sleep(0.05)
        self.assertFalse(w4.done())
        await s2.__aexit__(None, None, None)
        await asyncio.wait_for(w4, timeout=0.5)

        await s3.__aexit__(None, None, None)
        await s4.__aexit__(None, None, None)

    def test_item_admission_limit_respects_learned_ceiling_cap_and_breaker(self) -> None:
        self.assertEqual(item_admission_limit(2, 1, None, learned_item_ceiling=4, global_cap=3), 3)
        self.assertEqual(item_admission_limit(2, 1, 1, learned_item_ceiling=4, global_cap=6), 1)
        self.assertEqual(item_admission_limit(2, None, None, learned_item_ceiling=None, global_cap=6), 2)


class DynamicConcurrencyPersistenceAndHydrationTests(unittest.TestCase):
    def test_breaker_marker_roundtrip_keeps_schema_v8(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="mossdl_item_ceil_"))
        store = TaskStore(root / "downloads.sqlite3")
        try:
            self.assertEqual(CURRENT_SCHEMA_VERSION, 8)
            auditor = HostConcurrencyAuditor(log_path=root / "audit.jsonl", store=store, profiles_path=root / "profiles.json")
            now = time.time()
            auditor.record_learned_item_ceiling("fuckingfast.co", 3, now, cooldown_until=now + 600.0)
            auditor.record_learned_item_ceiling("expired.test", 4, now, cooldown_until=now - 5.0)
            rows = store.list_host_concurrency_profiles()
            ff_row = next(r for r in rows if r["host"] == "fuckingfast.co")
            marker = next(x for x in ff_row["rejection_reasons"] if str(x).startswith("__breaker__:"))
            payload = json.loads(marker.split("__breaker__:", 1)[1])
            self.assertEqual(payload["learned_item_ceiling"], 3)

            reloaded = HostConcurrencyAuditor(log_path=root / "audit.jsonl", store=store, profiles_path=root / "profiles.json")
            reloaded.load_persisted_profiles()
            prof = reloaded.get_profile("fuckingfast.co")
            self.assertEqual(prof.learned_item_ceiling, 3)
            self.assertGreater(prof.item_probe_cooldown_until, now)
            self.assertEqual(reloaded.get_profile("expired.test").item_probe_cooldown_until, 0.0)
        finally:
            store.close()
            shutil.rmtree(root, ignore_errors=True)

    def test_restart_triggers_rehydration_into_rust(self) -> None:
        calls: list[tuple[str, dict]] = []
        gen = [1]

        def fake_req(method: str, params: dict):
            calls.append((method, dict(params)))
            if method == "orchestrator_item_width_tick":
                return {"width": 3, "state": "idle", "event": None, "persist": False}, gen[0]
            return {"ok": True}, gen[0]

        hc = HostControl(request=fake_req)
        hc.configure(lambda: "rust")
        fake_prof = SimpleNamespace(breaker=HostPressureBreaker(), host="cdn.example",
            learned_item_ceiling=3,
            learned_item_set_at=time.time(),
            item_probe_cooldown_until=time.time() + 120.0,
        )
        with patch("engine.host_control.concurrency_auditor.list_profiles", return_value=[fake_prof]):
            hc.item_width_tick("cdn.example", base_floor=2, global_cap=5, active_items=2, waiting_items=1, aggregate_goodput_bps=10.0)
            # Simulate transfer-core restart (generation bumps 1 -> 2).
            gen[0] = 2
            hc.item_width_tick("cdn.example", base_floor=2, global_cap=5, active_items=2, waiting_items=1, aggregate_goodput_bps=10.0)
            hc.item_width_tick("cdn.example", base_floor=2, global_cap=5, active_items=2, waiting_items=1, aggregate_goodput_bps=10.0)
        methods = [m for m, _ in calls]
        self.assertIn("orchestrator_hydrate_item_ceiling", methods)
        hyd = next(p for m, p in calls if m == "orchestrator_hydrate_item_ceiling")
        self.assertEqual(hyd["host"], "cdn.example")
        self.assertEqual(hyd["learned_ceiling"], 3)

    def test_real_transfer_core_item_width_rpc_roundtrip(self) -> None:
        from engine.rust_session import session as rust_session
        sess = rust_session()
        if not sess.available():
            self.skipTest("transfer-core binary not available")
        hc = HostControl()
        hc.configure(lambda: "rust")
        now_ms = int(time.time() * 1000)
        res = hc._rpc("orchestrator_hydrate_item_ceiling", {
            "host": "ff-rpc.example",
            "learned_ceiling": 3,
            "learned_set_at_ms": now_ms,
            "cooldown_until_ms": 0,
            "now_ms": now_ms,
        })
        self.assertIsNotNone(res)
        self.assertEqual(res["learned_ceiling"], 3)
        width = hc.item_width_tick(
            "ff-rpc.example",
            base_floor=2,
            global_cap=5,
            active_items=3,
            waiting_items=0,
            aggregate_goodput_bps=25_000_000.0,
            now_ms=now_ms + 1_000,
        )
        self.assertEqual(width, 3)


class CaptchaTelemetryTaskIdTests(unittest.IsolatedAsyncioTestCase):
    async def test_loopback_and_cascade_telemetry_include_task_id(self) -> None:
        events: list[dict] = []

        def capture(**kwargs):
            events.append(kwargs)

        ch = CaptchaChallenge(
            provider_id="fuckingfast",
            captcha_type=CaptchaType.TURNSTILE,
            task_id="task-xyz-123",
            params={},
            timeout_seconds=1.0,
        )
        mgr = CaptchaManager()
        mgr.interactive_ui.enabled = False
        solver = BrowserLoopbackSolver(mgr, auto_open=False)
        solver.start = MagicMock()
        solver.port = 9999
        with patch("engine.telemetry.telemetry_bus.record", side_effect=capture):
            await solver.solve(ch)
            with self.assertRaises(RuntimeError):
                await mgr.request_solution(ch)
        captcha_events = [e for e in events if e.get("subsystem") == "engine:captcha" and e.get("context", {}).get("challenge_id") == ch.id]
        self.assertGreaterEqual(len(captcha_events), 3)
        for ev in captcha_events:
            self.assertEqual(ev["context"].get("task_id"), "task-xyz-123", ev["message"])


if __name__ == "__main__":
    unittest.main()
