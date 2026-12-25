"""LiveWire --follow: event selection, reconnects and safe triage state."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from livewire import follow as follow_mod  # noqa: E402
from livewire import triage  # noqa: E402


def _event(ident: int, level: str = "ERROR", message: str = "boom", **extra):
    return {"id": ident, "tier": "ui", "level": level, "subsystem": "ui:x", "message": message,
            "epoch_ms": 1_000 + ident, "session_id": "s", **extra}


class ReporterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.lines: list[str] = []
        self.now = 0.0

    def reporter(self, **kw):
        return follow_mod.EventReporter(1_000, emit=self.lines.append, clock=lambda: self.now, **kw)

    def test_only_errors_unless_warnings_requested(self) -> None:
        for ev in (_event(1, "INFO"), _event(2, "WARN")):
            self.reporter().event(ev)
        self.assertEqual(self.lines, [])
        self.reporter(include_warnings=True).event(_event(2, "WARN"))
        self.assertEqual(len(self.lines), 1)

    def test_replayed_and_old_events_are_not_repeated(self) -> None:
        rep = self.reporter()
        rep.event(_event(1, message="a"))
        self.now = 500.0
        rep.event(_event(1, message="a"))
        rep.event(_event(-5, message="before start"))
        self.assertEqual(len(self.lines), 1)

    def test_similar_errors_collapse_and_report_the_count(self) -> None:
        rep = self.reporter()
        for i in range(1, 5):
            rep.event(_event(i, message=f"task {i} failed"))
        self.assertEqual(len(self.lines), 1)
        self.now = 61.0
        rep.event(_event(9, message="task 9 failed"))
        self.assertIn("+3 similar", self.lines[-1])

    def test_pending_bundle_is_announced_once(self) -> None:
        rep = self.reporter()
        rep.bundle("bundle-1", "note", "manual", pending=True)
        rep.event(_event(1, "WARN", subsystem="livewire:bundle", context={"bundle_id": "bundle-1"}))
        rep.event(_event(2, "WARN", subsystem="livewire:bundle", context={"bundle_id": "bundle-2"}))
        self.assertEqual(["PENDING" in x for x in self.lines], [True, False])


class TailTests(unittest.TestCase):
    def test_half_written_line_is_kept_for_the_next_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engine.jsonl"
            path.write_bytes(b'{"id": 0}\n')
            tail = follow_mod.JsonlTail(path)
            with path.open("ab") as fh:
                fh.write(b'{"id": 1}\n{"id"')
            self.assertEqual(tail.read(), [{"id": 1}])
            with path.open("ab") as fh:
                fh.write(b": 2}\n")
            self.assertEqual(tail.read(), [{"id": 2}])
            path.write_bytes(b'{"id": 3}\n')
            self.assertEqual(tail.read(), [{"id": 3}])


class TriageStateTests(unittest.TestCase):
    def test_damaged_state_is_refused_not_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            triage.save_triage_state(logs, {"bundles": {"b": {"status": "fixed"}}})
            self.assertEqual(triage.load_triage_state(logs)["bundles"]["b"]["status"], "fixed")
            self.assertEqual([p.name for p in (logs / "bundles").iterdir()], ["triage.json"])
            path = logs / "bundles" / "triage.json"
            path.write_text('{"bundles": {"b"', encoding="utf-8")
            with self.assertRaises(SystemExit):
                triage.sync_bundles(logs)
            self.assertEqual(path.read_text(encoding="utf-8"), '{"bundles": {"b"')


class ReconnectTests(unittest.TestCase):
    def test_follow_reconnects_to_a_restarted_app(self) -> None:
        def serve(ident: int) -> HTTPServer:
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:
                    ev = _event(ident, message=f"from app {'one' if ident == 1 else 'two'}",
                                epoch_ms=int(time.time() * 1000) + 1000, session_id=f"s{ident}")
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())

                def log_message(self, *args) -> None:
                    pass

            server = HTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return server

        servers = [serve(1), serve(2)]
        calls = iter([0, None, 1])

        def load_meta(_logs: Path):
            idx = next(calls, "done")
            if idx == "done":
                raise KeyboardInterrupt
            return None if idx is None else {"port": servers[idx].server_port, "token": "t", "session_id": f"s{idx + 1}"}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(follow_mod, "RECONNECT_SECS", 0.01), \
                mock.patch("builtins.print") as out:
            self.assertEqual(follow_mod.follow(Path(tmp), load_meta), 0)
        for server in servers:
            server.shutdown()
            server.server_close()
        text = "\n".join(str(c.args[0]) for c in out.call_args_list)
        for expected in ("session s1", "from app one", "Waiting for it to start", "session s2", "from app two"):
            self.assertIn(expected, text)


if __name__ == "__main__":
    unittest.main()
