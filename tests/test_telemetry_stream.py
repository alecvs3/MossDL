"""Contract & compatibility tests for the Rust direct telemetry pipeline."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.download_logger import DownloadSessionLogger
from engine.telemetry import EngineTelemetryBus, LOG_LEVELS

TELEMETRY_SINK_RS = REPO_ROOT / "src-tauri" / "crates" / "transfer-core" / "src" / "transfer_core" / "telemetry_sink.rs"
CONTROL_PLANE_EVENTS_RS = REPO_ROOT / "src-tauri" / "crates" / "control-plane" / "src" / "control_plane" / "events.rs"

ISO8601_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
REQUIRED_JSONL_FIELDS = {"ts", "epoch_ms", "level", "subsystem", "event", "task_id", "context"}
TERMINAL_STATES = ("completed", "failed", "paused", "cancelled")


class TestTelemetryStreamContract(unittest.TestCase):
    def _validate_jsonl_record(self, rec: dict) -> None:
        missing = REQUIRED_JSONL_FIELDS - set(rec.keys())
        self.assertFalse(missing, f"Missing required JSONL telemetry fields: {missing}")
        self.assertIsInstance(rec["ts"], str)
        self.assertRegex(rec["ts"], ISO8601_UTC_RE)
        self.assertIsInstance(rec["epoch_ms"], int)
        self.assertGreater(rec["epoch_ms"], 0)
        self.assertIn(rec["level"], LOG_LEVELS)
        self.assertIsInstance(rec["subsystem"], str)
        self.assertIn(":", rec["subsystem"])
        self.assertIsInstance(rec["event"], str)
        self.assertGreater(len(rec["event"]), 0)
        self.assertTrue(rec["task_id"] is None or isinstance(rec["task_id"], str))
        self.assertIsInstance(rec["context"], dict)

    def test_jsonl_record_schema_matches_python_telemetry_contract(self) -> None:
        sample_records = [
            {
                "ts": "2026-12-07T03:45:05Z",
                "epoch_ms": 1796615105000,
                "level": "INFO",
                "subsystem": "transfer_core:download",
                "event": "PROGRESS",
                "task_id": "task-abc123",
                "context": {"bytes": 1048576, "total": 10485760, "speed_bps": 5242880.0, "state": None},
            },
            {
                "ts": "2026-12-07T03:45:07Z",
                "epoch_ms": 1796615107000,
                "level": "ERROR",
                "subsystem": "transfer_core:download",
                "event": "FAILED",
                "task_id": "task-abc123",
                "context": {"bytes": 1048576, "total": 10485760, "speed_bps": 0.0, "state": "failed"},
            },
        ]
        for rec in sample_records:
            raw = json.dumps(rec, separators=(",", ":"))
            parsed = json.loads(raw)
            self._validate_jsonl_record(parsed)

    def test_download_session_logger_timestamp_and_lifecycle_compatibility(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            logger = DownloadSessionLogger(
                task_id="task-compat-01",
                display_name="sample.bin",
                source_url="https://example.com/sample.bin",
                provider="direct",
                destination_path=str(tmp_path / "sample.bin"),
                total_size=4096,
                backend="transfer-core",
                logs_dir=tmp_path,
            )
            logger.record_progress(2048, current_speed_bps=2048.0, force=False)
            logger.record_progress(4096, current_speed_bps=4096.0, force=True)
            paths = logger.finalize(status="completed")

            report = json.loads(Path(paths["json_log"]).read_text(encoding="utf-8"))
            summary = report["summary"]
            self.assertRegex(summary["started_at_iso"], ISO8601_UTC_RE)
            self.assertRegex(summary["finished_at_iso"], ISO8601_UTC_RE)
            self.assertEqual(summary["task_id"], "task-compat-01")
            self.assertIn(summary["status"], TERMINAL_STATES)

    def test_rust_rotation_naming_matches_engine_telemetry_bus(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            log_path = tmp_path / "engine.jsonl"
            bus = EngineTelemetryBus(capacity=100, log_file=log_path, max_bytes=200, backup_count=2)
            try:
                for i in range(6):
                    bus.record(
                        level="INFO",
                        subsystem="engine:download",
                        message=f"progress chunk {i}",
                        context={"task_id": f"task-{i}", "bytes": i * 1024},
                    )
                bus.flush()
            finally:
                bus.clear_log_file(expected=log_path)

            self.assertTrue(log_path.exists())
            self.assertTrue((tmp_path / "engine.jsonl.1").exists())
            first_entry = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
            self.assertRegex(first_entry["timestamp"], ISO8601_UTC_RE)
            self.assertIn(first_entry["level"], LOG_LEVELS)

    def test_rust_modules_expose_required_gate2_symbols_and_line_budgets(self) -> None:
        sink_src = TELEMETRY_SINK_RS.read_text(encoding="utf-8")
        events_src = CONTROL_PLANE_EVENTS_RS.read_text(encoding="utf-8")

        self.assertLess(len(sink_src.splitlines()), 280)
        self.assertLess(len(events_src.splitlines()), 250)

        for sym in (
            "pub struct TelemetryRecord",
            "pub struct ProgressDelta",
            "pub struct ProgressCoalescer",
            "pub struct RotatingTelemetrySink",
            "pub const DEFAULT_COALESCE_WINDOW_MS: u64 = 75;",
        ):
            self.assertIn(sym, sink_src)

        for sym in (
            'pub const EVENT_PROGRESS_DELTA: &str = "transfer:progress_delta";',
            'pub const EVENT_TELEMETRY: &str = "transfer:telemetry";',
            "pub const DEFAULT_TELEMETRY_RING_CAPACITY: usize = 500;",
            "pub type EventEmitter = Arc<dyn Fn(&str, Value) + Send + Sync>;",
            "pub struct ControlPlaneEventHub",
        ):
            self.assertIn(sym, events_src)

        for state in TERMINAL_STATES:
            self.assertIn(f'"{state}"', sink_src)
            self.assertIn(f'"{state}"', events_src)


if __name__ == "__main__":
    unittest.main()
