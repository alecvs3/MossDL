"""Package parts must start even when part 1 cannot lead (real EngineService and gate)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from engine.host_control import HostControl, host_control
from engine.limits import ResizableSemaphore, ResourceManager, SchedulerPolicy
from engine.multipart_gate import LEADER_SETTLE_SECONDS, Member, sibling_decision
from engine.provider_widths import ServerSample, update_provider_widths
from engine.rust_session import find_transfer_core
from engine.service import EngineService


class PackageLeaderTests(unittest.TestCase):
    MODE = "python"

    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.dir.cleanup)
        self.service = EngineService(Path(self.dir.name))
        self.addCleanup(self.service.close)
        self.service._engine_paused = True
        mode = patch.object(host_control, "mode", lambda: self.MODE)
        mode.start()
        self.addCleanup(mode.stop)
        self.ids: dict[int, str] = {}
        self.now = 1_000_000.0
        clock = patch("engine.service.time.time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def add(self, *parts: int) -> None:
        for n in parts:
            name = f"Game.part{n:02d}.rar"
            self.ids[n] = self.service.dispatch("add_task", {
                "url": f"https://files.example.test/{n}/{name}", "destination": self.dir.name, "display_name": name})["id"]

    def state(self, n: int) -> str:
        return self.service.store.get(self.ids[n]).state

    def put(self, n: int, state: str) -> None:
        task = self.service.store.get(self.ids[n])
        self.service._transition(task, state, "TaskStateChanged", "test")
        self.service.store.save(task)

    def tick(self, seconds: float) -> None:
        for _ in range(int(seconds * 2)):
            self.now += 0.5
            tasks = self.service.store.list_non_terminal()
            self.service._release_multipart_probe_lanes(self.service._multipart_package_map(tasks), self.now)

    def test_parts_without_part_1_start_one_then_the_rest(self) -> None:
        self.add(2, 3, 4)
        self.tick(LEADER_SETTLE_SECONDS + 2)
        self.assertEqual([self.state(n) for n in (2, 3, 4)], ["queued", "pending_probe", "pending_probe"])
        self.assertEqual(self.service.dispatch("download_task", {"id": self.ids[2]})["state"], "queued")
        self.put(2, "downloading")
        self.tick(10)
        self.assertEqual([self.state(n) for n in (3, 4)], ["queued", "queued"])

    def test_a_single_re_added_part_starts(self) -> None:
        self.add(3)
        start = lambda: self.service.dispatch("download_task", {"id": self.ids[3]})["state"]  # noqa: E731
        self.assertEqual(start(), "pending_probe", "part 1 may still be on its way")
        self.tick(LEADER_SETTLE_SECONDS + 1)
        self.assertEqual(start(), "queued")

    def test_the_next_part_leads_when_part_1_cannot(self) -> None:
        for state in ("failed", "canceled", "paused", "deleted"):
            with self.subTest(state):
                self.add(1, 2, 3)
                if state == "deleted":
                    self.service.dispatch("delete_task", {"id": self.ids[1]})
                else:
                    self.put(1, state)
                self.tick(LEADER_SETTLE_SECONDS + 2)
                self.assertEqual([self.state(2), self.state(3)], ["queued", "pending_probe"])
                for task in self.service.store.list():
                    self.service.dispatch("delete_task", {"id": task.id})

    def test_parts_added_out_of_order_still_wait_for_part_1(self) -> None:
        self.add(3)
        self.tick(LEADER_SETTLE_SECONDS - 1)
        self.add(2)
        self.tick(LEADER_SETTLE_SECONDS - 1)
        self.add(1)
        self.tick(20)
        self.assertEqual([self.state(n) for n in (1, 2, 3)], ["queued", "pending_probe", "pending_probe"])

    def test_two_failed_parts_stop_the_package_until_the_user_starts_one(self) -> None:
        self.add(1, 2, 3)
        self.put(1, "failed")
        self.put(2, "failed")
        self.tick(30)
        self.assertEqual(self.state(3), "pending_probe")
        self.assertIn("Press Start", self.service.store.get(self.ids[3]).error)
        self.assertEqual(self.service.dispatch("download_task", {"id": self.ids[3]})["state"], "queued")

    def test_a_copied_size_does_not_skip_a_parts_shortlink(self) -> None:
        self.add(1, 2)
        task = self.service.store.get(self.ids[2])
        self.assertFalse(self.service._is_shortlink_part(task))
        with patch("engine.shortlinks.is_catalogued", return_value=True):
            self.assertTrue(self.service._is_shortlink_part(task))


@unittest.skipUnless(find_transfer_core(), "transfer-core binary not built")
class PackageLeaderRustTests(PackageLeaderTests):
    MODE = "rust"

    def test_rust_and_python_gates_agree(self) -> None:
        states = ("pending_probe", "queued", "resolving", "failed", "paused", "completed")
        control = HostControl()
        control.configure(lambda: "rust")
        for a in states:
            for b in states:
                for c in states:
                    rows = [Member("p1", 1, a), Member("p2", 2, b), Member("p3", 3, c)]
                    for lead in ("p1", "p2"):
                        for settled in (False, True):
                            args = dict(part1_proven=False, since_last_release=9.0, stagger=1.0, leader_settled=settled)
                            rust = control.package_siblings("k", rows, lead, **args)
                            self.assertEqual(rust.as_dict(), sibling_decision(rows, lead, **args).as_dict(), (a, b, c, lead, settled))


@unittest.skipUnless(find_transfer_core(), "transfer-core binary not built")
class HostRecoveryTests(unittest.TestCase):
    """Against the real core, on a clock the test controls."""

    def setUp(self) -> None:
        from engine.rust_session import session
        self.clock = 10**12
        self.host = f"{self.id().rsplit('.', 1)[-1]}.example"

        def request(method, params):
            return session().request(method, {"now_ms": self.clock, **params}, timeout=5)

        self.control = HostControl(request=request)
        self.control.configure(lambda: "rust")

    def limit(self):
        self.control._status_at = 0.0
        return self.control.admission_limit(self.host)

    def test_running_streams_reopen_a_host_after_its_cooldown(self) -> None:
        self.control._signal(self.host, "data", False, pressure=True, retry_after=5)
        self.control.transfer_progressing(self.host)
        self.assertEqual(self.limit(), 1, "still cooling down")
        self.clock += 7_000
        self.control._status_at = 0.0
        self.control.transfer_progressing(self.host)
        self.assertEqual(self.limit(), 1, "a moment of traffic is no proof")
        self.clock += 10_000
        self.control._status_at = 0.0
        self.control.transfer_progressing(self.host)
        self.assertIsNone(self.limit())

    def test_a_long_retry_after_is_honoured(self) -> None:
        self.control._signal(self.host, "data", False, pressure=True, retry_after=1800)
        self.clock += 1_790_000
        self.assertTrue(self.control.cooldown(self.host).in_cooldown)
        self.clock += 12_000
        self.control._status_at = 0.0
        self.assertFalse(self.control.cooldown(self.host).in_cooldown)

    def test_rust_has_no_width_opinion_before_a_transfer_and_starts_from_pythons(self) -> None:
        self.control.resolve_pace(self.host, 0.0)
        self.control._status_at = 0.0
        self.assertEqual(self.control.storage_limit(self.host, 1), 1)
        self.control.window_sample(self.host, ok=True, severe=False, bytes_transferred=10**7, seconds=1.0,
                                   active_width=1, ceiling=8)
        self.control._status_at = 0.0
        self.assertEqual(self.control.storage_limit(self.host, 6), 1)


class ProviderWidthTests(unittest.TestCase):
    def test_one_throttled_server_does_not_narrow_its_provider(self) -> None:
        resources = ResourceManager(SchedulerPolicy(max_active_tasks=6))
        resources.provider_slots["datanodes"] = ResizableSemaphore(4)
        seen = []

        def tick(host, **kwargs):
            seen.append((kwargs["active_items"], kwargs["aggregate_goodput_bps"]))
            return {"t1": 1, "t2": 4}[host]

        control = SimpleNamespace(pop_item_deltas=lambda host: (0, 0), item_width_tick=tick)
        for order in (("t1", "t2"), ("t2", "t1")):
            samples = [ServerSample(host, "datanodes", 2, 100.0, 0) for host in order]
            self.assertEqual(update_provider_widths(samples, resources, control), {"datanodes": 4})
            self.assertEqual(resources.provider_slots["datanodes"].limit, 4)
        self.assertEqual(set(seen), {(4, 200.0)}, "the prober sees the provider's totals")


if __name__ == "__main__":
    unittest.main()
