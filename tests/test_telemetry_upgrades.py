"""Tests for unified telemetry redaction, context propagation, and LiveWire analysis."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import dev_logs  # noqa: E402
from engine.telemetry import (  # noqa: E402
    EngineTelemetryBus,
    bind_log_context,
    extract_correlation_task_id,
    redact_telemetry_data,
    redact_text_secrets,
    spawn_thread_with_context,
)
from livewire.classifier import build_leaderboard, classify_interaction  # noqa: E402


class TelemetryUpgradesTest(unittest.TestCase):
    def test_redaction_strips_userinfo_headers_bearer_and_amz_params(self) -> None:
        raw = (
            'failed url="https://user:s3cr3t@cdn.example.com/a.bin?X-Amz-Signature=amzsig&sig=xyz&expires=123" '
            '(https://api.example.com/v1?token=tok999&ok=1) '
            'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc.def; '
            'Cookie: session=sess888'
        )
        out = redact_text_secrets(raw)
        for secret in ("s3cr3t", "amzsig", "xyz", "tok999", "eyJhbGciOiJIUzI1NiJ9", "sess888"):
            self.assertNotIn(secret, out)
        self.assertIn("cdn.example.com/a.bin", out)
        self.assertIn("ok=1", out)
        nested = redact_telemetry_data({"nested": {"sig": "abc", "x-amz-security-token": "zzz", "ok": 42}})
        self.assertEqual(nested["nested"]["sig"], "[REDACTED]")
        self.assertEqual(nested["nested"]["x-amz-security-token"], "[REDACTED]")
        self.assertEqual(nested["nested"]["ok"], 42)

    def test_trace_and_debug_suppressed_from_disk_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "engine.jsonl"
            bus = EngineTelemetryBus(log_file=log_path)
            bus.record("TRACE", "engine:test", "trace line")
            bus.record("DEBUG", "engine:test", "debug line")
            bus.record("INFO", "engine:test", "info line")
            bus.flush(close=True)
            lines = log_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn("info line", lines[0])

    def test_extract_correlation_task_id_variants(self) -> None:
        self.assertEqual(extract_correlation_task_id({"task_id": "t1"}), "t1")
        self.assertEqual(extract_correlation_task_id({"id": "t2"}), "t2")
        self.assertEqual(extract_correlation_task_id({"ids": ["t3", "t4"]}), "t3")
        self.assertEqual(extract_correlation_task_id({"job_id": "j1"}), "j1")
        self.assertEqual(extract_correlation_task_id({"batch_id": "b1"}), "b1")
        self.assertEqual(extract_correlation_task_id({"challenge_id": "c1"}), "c1")
        self.assertIsNone(extract_correlation_task_id({}))

    def test_spawn_thread_inherits_log_context(self) -> None:
        captured: dict[str, object] = {}
        bus = EngineTelemetryBus()
        done = threading.Event()

        def worker() -> None:
            bus.record("INFO", "engine:worker", "inside thread")
            ev = bus.query(limit=1)[0]
            captured.update(ev)
            done.set()

        with bind_log_context(req_id="ui-77", task_id="tsk-7", interaction_id="ix-9"):
            spawn_thread_with_context(worker, name="ctx-test")
        self.assertTrue(done.wait(timeout=3.0))
        self.assertEqual(captured.get("req_id"), "ui-77")
        self.assertEqual(captured.get("task_id"), "tsk-7")
        self.assertEqual(captured.get("interaction_id"), "ix-9")

    def test_classifier_distinguishes_react_and_fast_ui_with_slow_network(self) -> None:
        react_spans = [
            {"subsystem": "ui:interaction", "message": "click btn", "duration_ms": 80.0},
            {"subsystem": "ui:react_commit", "message": "React update page:downloads", "duration_ms": 65.0},
        ]
        self.assertEqual(classify_interaction(react_spans), "REACT_RENDER_STORM")
        net_events = [
            {"interaction_id": "ix-1", "subsystem": "ui:interaction", "message": "click add", "duration_ms": 12.0},
            {"interaction_id": "ix-1", "subsystem": "shell:ipc", "message": "add_task", "duration_ms": 400.0},
        ]
        rows = build_leaderboard(net_events)
        self.assertEqual(rows[0]["bucket"], "FAST")
        self.assertEqual(rows[0]["p95_ms"], 12.0)

    def test_dev_logs_window_reader_handles_tail_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            now_ms = int(time.time() * 1000)
            lines = [
                json.dumps({"id": i, "epoch_ms": now_ms - (50 - i) * 1000, "level": "INFO", "tier": "engine", "subsystem": "engine:test", "message": f"ev-{i}"})
                for i in range(1, 51)
            ]
            (logs / "engine.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            window = dev_logs.load_merged_events_window(
                logs,
                min_epoch_ms=now_ms - 5000,
                max_epoch_ms=now_ms + 1000,
                tail_bytes=2048,
            )
            self.assertTrue(len(window) > 0)
            self.assertTrue(all(ev["epoch_ms"] >= now_ms - 5000 for ev in window))


if __name__ == "__main__":
    unittest.main()
