"""Unit tests for engine.stealth_installer (bounded parallel stealth browser installation)."""

from __future__ import annotations

import threading
import time
import unittest

from engine.stealth_installer import StealthInstallCoordinator


class StealthInstallCoordinatorTests(unittest.TestCase):
    def test_bounded_concurrency_and_failure_isolation(self) -> None:
        active = 0
        peak_active = 0
        lock = threading.Lock()

        def _make_installer(name: str, should_fail: bool = False):
            def _install(cb):
                nonlocal active, peak_active
                with lock:
                    active += 1
                    peak_active = max(peak_active, active)
                try:
                    cb(30, f"Downloading {name}")
                    time.sleep(0.06)
                    if should_fail:
                        raise RuntimeError(f"{name} network error")
                    cb(90, f"Verifying {name}")
                    return {"installed": True, "version": "1.0", "size_mb": 100.0, "can_run": True}
                finally:
                    with lock:
                        active -= 1
            return _install

        missing = lambda: {"installed": False, "executable": None, "version": None, "size_mb": 0.0, "can_run": False}
        coord = StealthInstallCoordinator(
            max_workers=2,
            node_status_fn=missing,
            node_install_fn=_make_installer("node"),
            clearcote_status_fn=missing,
            clearcote_install_fn=_make_installer("clearcote"),
            camoufox_status_fn=missing,
            camoufox_install_fn=_make_installer("camoufox", should_fail=True),
        )

        coord.start(["node", "clearcote", "camoufox"])
        deadline = time.monotonic() + 5.0
        snap = coord.snapshot()
        while snap["running"] and time.monotonic() < deadline:
            time.sleep(0.02)
            snap = coord.snapshot()

        self.assertFalse(snap["running"])
        self.assertLessEqual(peak_active, 2, "must cap concurrent downloads to 2")
        self.assertTrue(snap["items"]["node"]["installed"])
        self.assertTrue(snap["items"]["clearcote"]["installed"])
        self.assertFalse(snap["items"]["camoufox"]["installed"])
        self.assertIn("camoufox network error", snap["items"]["camoufox"]["error"] or "")

    def test_skips_already_installed_components(self) -> None:
        called: list[str] = []
        installed = lambda: {"installed": True, "version": "22.14.0", "size_mb": 80.0, "can_run": True}
        missing = lambda: {"installed": False, "executable": None, "version": None, "size_mb": 0.0, "can_run": False}

        def _rec(name: str):
            def _fn(cb):
                called.append(name)
                cb(100, "done")
                return {"installed": True, "version": "1.0", "size_mb": 170.0, "can_run": True}
            return _fn

        coord = StealthInstallCoordinator(
            node_status_fn=installed,
            node_install_fn=_rec("node"),
            clearcote_status_fn=installed,
            clearcote_install_fn=_rec("clearcote"),
            camoufox_status_fn=missing,
            camoufox_install_fn=_rec("camoufox"),
        )
        coord.start()
        deadline = time.monotonic() + 5.0
        snap = coord.snapshot()
        while snap["running"] and time.monotonic() < deadline:
            time.sleep(0.02)
            snap = coord.snapshot()

        self.assertEqual(called, ["camoufox"])
        self.assertEqual(snap["overall_percent"], 100)
        self.assertTrue(snap["items"]["camoufox"]["installed"])


if __name__ == "__main__":
    unittest.main()
