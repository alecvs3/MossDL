"""Tests for scripts/dev_logs.py rich diagnostic views (--card, --timeline, --leaks, --sql)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV_LOGS = ROOT / "scripts" / "dev_logs.py"


class DevLogsViewsTests(unittest.TestCase):
    def _seed_logs(self, root: Path) -> tuple[Path, Path]:
        logs = root / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "session.json").write_text(
            json.dumps({"session_id": "s1", "pid": 42, "build_mode": "debug"}),
            encoding="utf-8",
        )
        engine_rows = [
            {"epoch_ms": 1000, "level": "INFO", "tier": "engine", "subsystem": "task", "task_id": "t1", "session_id": "s1",
             "message": "open part", "context": {"resource_op": "open", "resource_kind": "part", "resource_id": "a.part"}},
            {"epoch_ms": 1050, "level": "WARN", "tier": "engine", "subsystem": "transfer", "task_id": "t1", "session_id": "s1",
             "message": "injected reset", "context": {"injected_fault": True}},
            {"epoch_ms": 1100, "level": "INFO", "tier": "engine", "subsystem": "transfer", "task_id": "t1", "session_id": "s1",
             "message": "[MARK:SKIP_PROBE_FALLBACK] triggered"},
            {"epoch_ms": 1200, "level": "ERROR", "tier": "engine", "subsystem": "transfer", "task_id": "t1", "session_id": "s1",
             "message": "checksum mismatch on chunk 99999", "error": {"type": "IntegrityError", "message": "sha256 mismatch"}},
            {"epoch_ms": 1250, "level": "INFO", "tier": "engine", "subsystem": "task", "task_id": "t2", "session_id": "s1",
             "message": "unrelated task"},
        ]
        (logs / "engine.jsonl").write_text("\n".join(json.dumps(r) for r in engine_rows) + "\n", encoding="utf-8")
        extra = root / "server.jsonl"
        extra.write_text(
            json.dumps({"epoch_ms": 1040, "level": "WARN", "tier": "nemesis", "subsystem": "gauntlet:nemesis",
                        "message": "TCP RST injected"}) + "\n",
            encoding="utf-8",
        )
        return logs, extra

    def test_card_timeline_leaks_and_sql_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            logs, extra = self._seed_logs(root)

            card = subprocess.run(
                [sys.executable, str(DEV_LOGS), "--dir", str(logs), "--extra", str(extra),
                 "--task", "t1", "--include-global", "--card"],
                capture_output=True, text=True, check=True,
            ).stdout
            self.assertIn("MOSSDL FAILURE CARD", card)
            self.assertIn("FailReason:", card)
            self.assertIn("sha256 mismatch", card)
            self.assertIn("1 expected/injected fault event(s) filtered", card)
            self.assertIn("SKIP_PROBE_FALLBACK=1", card)
            self.assertIn("leaked=1", card)

            tl_out = root / "timeline.html"
            subprocess.run(
                [sys.executable, str(DEV_LOGS), "--dir", str(logs), "--extra", str(extra),
                 "--task", "t1", "--include-global", "--timeline", str(tl_out)],
                capture_output=True, text=True, check=True,
            )
            html_text = tl_out.read_text(encoding="utf-8")
            self.assertIn("nemesis", html_text)
            self.assertIn("TCP RST injected", html_text)
            self.assertNotIn("unrelated task", html_text)

            leaks_proc = subprocess.run(
                [sys.executable, str(DEV_LOGS), "--dir", str(logs), "--leaks"],
                capture_output=True, text=True,
            )
            self.assertEqual(leaks_proc.returncode, 1)
            self.assertIn("a.part", leaks_proc.stdout)

            sql_out = subprocess.run(
                [sys.executable, str(DEV_LOGS), "--dir", str(logs), "--extra", str(extra),
                 "--sql", "SELECT tier, COUNT(*) AS c FROM events GROUP BY tier ORDER BY tier", "--json"],
                capture_output=True, text=True, check=True,
            ).stdout
            rows = json.loads(sql_out)
            self.assertEqual({r["tier"]: r["c"] for r in rows}, {"engine": 5, "nemesis": 1})


if __name__ == "__main__":
    unittest.main()
