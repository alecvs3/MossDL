"""Tests for cross-tier telemetry correlation and scripts/dev_logs.py."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.telemetry import EngineTelemetryBus, bind_log_context
import scripts.dev_logs as dev_logs


class TestDevLogs(unittest.TestCase):
    def test_telemetry_bind_log_context_propagates_and_resets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with patch.dict(os.environ, {"MOSSDL_SESSION_ID": "s-test-123"}):
                log_file = tmp_path / "engine.jsonl"
                bus = EngineTelemetryBus(log_file=log_file)

                with bind_log_context(req_id="ui-42", task_id="tsk_abc"):
                    bus.record("INFO", "engine:rpc", "started download", context={"url": "https://example.com"})

                bus.record("INFO", "engine:rpc", "outside context")
                bus.flush(close=True)

            lines = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(lines), 2)
            self.assertEqual(lines[0]["session_id"], "s-test-123")
            self.assertEqual(lines[0]["req_id"], "ui-42")
            self.assertEqual(lines[0]["task_id"], "tsk_abc")
            self.assertEqual(lines[1]["session_id"], "s-test-123")
            self.assertNotIn("req_id", lines[1])
            self.assertNotIn("task_id", lines[1])

    def test_dev_logs_merges_filters_and_handles_corrupt_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            logs_dir = tmp_path / "logs"
            logs_dir.mkdir()
            (logs_dir / "session.json").write_text(
                json.dumps({"session_id": "s-cur", "started_at": "2026-12-11T19:00:00Z", "pid": 100, "build_mode": "debug"}),
                encoding="utf-8",
            )
            shell_records = [
                {"id": 1, "timestamp": "2026-12-11T19:00:01Z", "epoch_ms": 1000, "level": "INFO", "tier": "shell", "subsystem": "shell:ipc", "message": "old session", "session_id": "s-old"},
                {"id": 2, "timestamp": "2026-12-11T19:00:02Z", "epoch_ms": 2000, "level": "INFO", "tier": "shell", "subsystem": "shell:ipc", "message": "IPC 'add_url' started", "session_id": "s-cur", "req_id": "ui-5", "task_id": "tsk_1", "duration_ms": 15.0},
                {"id": 3, "timestamp": "2026-12-11T19:00:04Z", "epoch_ms": 4000, "level": "ERROR", "tier": "ui", "subsystem": "ui:error", "message": "UI blew up", "session_id": "s-cur", "req_id": "ui-5", "error": {"type": "TypeError", "message": "undefined"}},
            ]
            engine_records = [
                {"id": 1, "timestamp": "2026-12-11T19:00:03Z", "epoch_ms": 3000, "level": "WARN", "tier": "engine", "subsystem": "engine:resolver", "message": "Mirror retry", "session_id": "s-cur", "req_id": "ui-5", "task_id": "tsk_1", "duration_ms": 310.5},
            ]
            (logs_dir / "shell.jsonl").write_text(
                "\n".join(json.dumps(r) for r in shell_records) + "\n{partial corrupt line",
                encoding="utf-8",
            )
            (logs_dir / "engine.jsonl").write_text(
                "\n".join(json.dumps(r) for r in engine_records) + "\n",
                encoding="utf-8",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = dev_logs.main(["--dir", str(tmp_path), "--req", "ui-5", "--json"])
            self.assertEqual(rc, 0)
            out_lines = [json.loads(l) for l in buf.getvalue().splitlines() if l.strip()]
            self.assertEqual([e["epoch_ms"] for e in out_lines], [2000, 3000, 4000])
            self.assertEqual([e["tier"] for e in out_lines], ["shell", "engine", "ui"])

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = dev_logs.main(["--dir", str(tmp_path), "--errors", "--summary"])
            self.assertEqual(rc2, 0)
            summary = buf2.getvalue()
            self.assertIn("Events:   2", summary)
            self.assertIn("Mirror retry", summary)
            self.assertIn("UI blew up", summary)


if __name__ == "__main__":
    unittest.main()
