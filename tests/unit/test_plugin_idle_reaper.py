from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import plugins


class _FakePopen:
    def __init__(self) -> None:
        self.terminated = False
        self.killed = False
        self.stdin = None
        self.stdout = None
        self.stderr = None

    def poll(self) -> int | None:
        return 0 if (self.terminated or self.killed) else None

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        return 0


class _FakePluginProcess:
    instances: list[_FakePluginProcess] = []

    def __init__(self, plugin_dir: Path | str, timeout: float = 120.0) -> None:
        self.plugin_dir = Path(plugin_dir)
        self.provider_id = self.plugin_dir.name
        self.timeout = timeout
        self.process = _FakePopen()
        self._last_used = time.monotonic()
        self.closed = False
        self.instances.append(self)

    def close(self) -> None:
        self.closed = True
        self.process.terminate()


class PluginIdleReaperTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)

    def test_plugin_pool_reaps_idle_worker_and_respawns_cleanly(self) -> None:
        _FakePluginProcess.instances.clear()
        with patch.object(plugins, "PluginProcess", _FakePluginProcess):
            pool = plugins.PluginProcessPool(self.tmp_path, max_workers=2, idle_reap_seconds=0.12)
            try:
                worker1 = pool.acquire()
                pool.release(worker1)
                self.assertFalse(worker1.closed)

                time.sleep(0.30)
                self.assertTrue(worker1.closed)
                self.assertEqual(len(pool._all_processes), 0)

                worker2 = pool.acquire()
                self.assertIsNot(worker2, worker1)
                self.assertFalse(worker2.closed)
                pool.release(worker2)
            finally:
                pool.close()

    def test_plugin_pool_does_not_reap_borrowed_worker(self) -> None:
        _FakePluginProcess.instances.clear()
        with patch.object(plugins, "PluginProcess", _FakePluginProcess):
            pool = plugins.PluginProcessPool(self.tmp_path, max_workers=2, idle_reap_seconds=0.1)
            try:
                worker = pool.acquire()
                time.sleep(0.25)
                self.assertFalse(worker.closed)
                pool.release(worker)
                time.sleep(0.25)
                self.assertTrue(worker.closed)
            finally:
                pool.close()

    def test_plugin_pool_reap_is_thread_safe_on_close(self) -> None:
        _FakePluginProcess.instances.clear()
        with patch.object(plugins, "PluginProcess", _FakePluginProcess):
            pool = plugins.PluginProcessPool(self.tmp_path, max_workers=2, idle_reap_seconds=0.15)
            w = pool.acquire()
            pool.release(w)
            barrier = threading.Barrier(2)

            def _closer() -> None:
                barrier.wait()
                pool.close()

            t = threading.Thread(target=_closer)
            t.start()
            barrier.wait()
            pool._reap_idle()
            t.join(timeout=2.0)
            self.assertTrue(w.closed)


if __name__ == "__main__":
    unittest.main()
