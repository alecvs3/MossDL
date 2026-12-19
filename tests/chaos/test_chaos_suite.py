"""Layer 2 Local Chaos & Lifecycle Lab suite runner."""

from __future__ import annotations

import os
import time
import unittest
from pathlib import Path

from engine import rust_session
from engine.archive_backend import find_archive_worker
from tests.chaos.scenarios_a import (
    run_impermanence_holdover_resume,
    run_multipart_package_chaos,
    run_vpn_quota_failover,
)
from tests.chaos.scenarios_b import (
    run_active_delete_cleanup,
    run_captcha_csp_and_loop_guard,
    run_dash_concurrent_pause,
)


def _prefer_fresh_transfer_core() -> str | None:
    """If release binary is stale vs main.rs while debug is fresh, select debug."""
    if os.environ.get("TRANSFER_CORE_PATH"):
        return None
    root = Path(__file__).resolve().parents[2]
    name = "transfer-core.exe" if os.name == "nt" else "transfer-core"
    rel = root / "src-tauri" / "target" / "release" / name
    dbg = root / "src-tauri" / "target" / "debug" / name
    src = root / "src-tauri" / "crates" / "transfer-core" / "src" / "main.rs"
    if rel.is_file() and dbg.is_file() and src.is_file():
        if rel.stat().st_mtime < src.stat().st_mtime <= dbg.stat().st_mtime:
            os.environ["TRANSFER_CORE_PATH"] = str(dbg)
            rust_session._CORE_PATH_CACHE = None
            return str(dbg)
    return None


@unittest.skipIf(rust_session.find_transfer_core() is None, "transfer-core binary not built")
class ChaosLabTests(unittest.TestCase):
    _suite_started_at: float = 0.0
    _passed: int = 0
    _selected_override: str | None = None

    @classmethod
    def setUpClass(cls) -> None:
        cls._selected_override = _prefer_fresh_transfer_core()
        cls._suite_started_at = time.monotonic()
        cls._passed = 0

    @classmethod
    def tearDownClass(cls) -> None:
        elapsed = time.monotonic() - cls._suite_started_at
        if cls._selected_override is not None:
            os.environ.pop("TRANSFER_CORE_PATH", None)
            rust_session._CORE_PATH_CACHE = None
        print(f"CHAOS_BENCHMARK: {cls._passed}/6 scenarios passed in {elapsed:.2f}s (budget: 20.00s)", flush=True)

    def test_01_vpn_quota_failover(self) -> None:
        run_vpn_quota_failover(self)
        type(self)._passed += 1

    def test_02_impermanence_holdover_resume(self) -> None:
        run_impermanence_holdover_resume(self)
        type(self)._passed += 1

    @unittest.skipIf(find_archive_worker() is None, "archive-worker binary not built")
    def test_03_multipart_package_chaos(self) -> None:
        run_multipart_package_chaos(self)
        type(self)._passed += 1

    def test_04_dash_concurrent_pause(self) -> None:
        run_dash_concurrent_pause(self)
        type(self)._passed += 1

    def test_05_active_delete_cleanup(self) -> None:
        run_active_delete_cleanup(self)
        type(self)._passed += 1

    def test_06_captcha_csp_and_loop_guard(self) -> None:
        run_captcha_csp_and_loop_guard(self)
        type(self)._passed += 1


if __name__ == "__main__":
    unittest.main()
