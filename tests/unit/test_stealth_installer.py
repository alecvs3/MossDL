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

    def test_sandbox_immediately_deletes_temp_downloads_after_verification(self) -> None:
        from pathlib import Path
        from engine import node_driver_manager as ndm

        res = ndm.enter_fresh_sandbox()
        sandbox_root = Path(res["sandbox_dir"])
        try:
            missing = lambda: {"installed": False, "executable": None, "version": None, "size_mb": 0.0, "can_run": False}

            def _install_into(sub: str):
                def _fn(cb):
                    target = sandbox_root / sub
                    target.mkdir(parents=True, exist_ok=True)
                    (target / "binary.bin").write_bytes(b"simulated-download")
                    cb(100, "Verified")
                    return {"installed": True, "executable": str(target / "binary.bin"), "version": "1.0", "size_mb": 12.5, "can_run": True}
                return _fn

            coord = StealthInstallCoordinator(
                max_workers=2,
                node_status_fn=missing,
                node_install_fn=_install_into("node"),
                clearcote_status_fn=missing,
                clearcote_install_fn=_install_into("clearcote"),
                camoufox_status_fn=missing,
                camoufox_install_fn=_install_into("camoufox"),
            )
            coord.start(["node", "clearcote", "camoufox"])
            deadline = time.monotonic() + 5.0
            snap = coord.snapshot()
            while snap["running"] and time.monotonic() < deadline:
                time.sleep(0.02)
                snap = coord.snapshot()

            self.assertFalse(snap["running"])
            self.assertTrue(snap["sandbox_active"])
            self.assertTrue(snap["sandbox_cleaned"])
            self.assertEqual(snap["overall_percent"], 100)
            # Verified UI status snapshot stays intact...
            for key in ("node", "clearcote", "camoufox"):
                self.assertTrue(snap["items"][key]["installed"])
                # ...while downloaded temp files are already gone from disk.
                self.assertFalse((sandbox_root / key).exists())
        finally:
            ndm.exit_fresh_sandbox()
            self.assertFalse(sandbox_root.exists())

    def test_sandbox_reattaches_after_engine_reload_and_blocks_host_paths(self) -> None:
        from pathlib import Path
        from engine import node_driver_manager as ndm

        res = ndm.enter_fresh_sandbox()
        sandbox_root = Path(res["sandbox_dir"])
        try:
            # Simulate a dev engine restart wiping in-memory _SANDBOX_DIR.
            ndm._SANDBOX_DIR = None
            self.assertFalse(ndm.is_fresh_sandbox_active())

            # Passing sandbox_dir re-attaches the temp sandbox and blocks escaping paths.
            host_leaked = lambda cb: {"installed": True, "executable": str(Path.home() / "host_chrome.exe"), "version": "1.0", "size_mb": 300.0, "can_run": True}
            in_sandbox = lambda sub: (lambda cb: (
                (sandbox_root / sub).mkdir(parents=True, exist_ok=True),
                (sandbox_root / sub / "bin.exe").write_bytes(b"ok"),
                {"installed": True, "executable": str(sandbox_root / sub / "bin.exe"), "version": "22.14.0", "size_mb": 38.0, "can_run": True},
            )[-1])
            already_host = lambda: {"installed": True, "executable": str(Path.home() / "host"), "version": "99", "size_mb": 2000.0, "can_run": True}

            coord = StealthInstallCoordinator(
                max_workers=2,
                node_status_fn=already_host,
                node_install_fn=in_sandbox("node"),
                clearcote_status_fn=already_host,
                clearcote_install_fn=host_leaked,
                camoufox_status_fn=already_host,
                camoufox_install_fn=in_sandbox("camoufox"),
            )
            coord.start(["node", "clearcote", "camoufox"], sandbox_dir=str(sandbox_root))
            deadline = time.monotonic() + 5.0
            snap = coord.snapshot()
            while snap["running"] and time.monotonic() < deadline:
                time.sleep(0.02)
                snap = coord.snapshot()

            self.assertTrue(snap["sandbox_active"])
            self.assertTrue(snap["sandbox_cleaned"])
            self.assertTrue(snap["items"]["node"]["installed"])
            self.assertTrue(snap["items"]["camoufox"]["installed"])
            self.assertFalse(snap["items"]["clearcote"]["installed"])
            self.assertIn("Sandbox isolation violated", snap["items"]["clearcote"]["error"] or "")
        finally:
            ndm.exit_fresh_sandbox()
            self.assertFalse(sandbox_root.exists())


if __name__ == "__main__":
    unittest.main()
