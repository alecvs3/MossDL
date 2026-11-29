"""Unit tests for the hang-proof verification runner (scripts/_proc.py)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

from scripts._proc import Heartbeat, python_watchdog_command, run_managed


class ManagedProcTests(unittest.TestCase):
    def test_timeout_terminates_process_and_grandchild_without_pipe_hang(self) -> None:
        # Spawns a grandchild that inherits stdout/stderr and sleeps 60s.
        # On Windows, plain subprocess.run(..., capture_output=True, timeout=2)
        # blocks for 60s in communicate(); run_managed must return promptly.
        child_script = (
            "import subprocess, sys, time; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            "print('spawned', flush=True); "
            "time.sleep(60)"
        )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as raw:
            log_path = Path(raw) / "hang.log"
            result = run_managed(
                [sys.executable, "-c", child_script],
                cwd=raw,
                env=os.environ,
                timeout=2,
                log_path=log_path,
            )
            self.assertTrue(result.timed_out)
            self.assertLess(result.seconds, 10.0)
            self.assertIn("spawned", result.output)

    def test_python_watchdog_command_executes_unittest_cleanly(self) -> None:
        cmd = python_watchdog_command(["--help"], timeout=15)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as raw:
            result = run_managed(
                cmd,
                cwd=raw,
                env=os.environ,
                timeout=15,
                log_path=Path(raw) / "watchdog.log",
            )
            self.assertFalse(result.timed_out)
            self.assertEqual(result.returncode, 0)
            self.assertIn("usage:", result.output.lower())

    def test_heartbeat_starts_and_stops_cleanly(self) -> None:
        with Heartbeat(interval=0.05, label="test") as hb:
            hb.start_job("sample-job")
            hb.finish_job("sample-job")


if __name__ == "__main__":
    unittest.main()
