"""Tests for dev-only temporary Explore lifecycle tracing and offline replay."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from engine import explore_trace
from scripts.explore_replay import replay_candidates, replay_html


class ExploreTraceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_dir = explore_trace._CONFIGURED_DATA_DIR
        self._env_patch = mock.patch.dict(os.environ, {}, clear=False)
        self._env_patch.start()
        for k in ("MOSSDL_EXPLORE_TRACE", "MOSSDL_EXPLORE_TRACE_DIR", "TRANSFER_DEV_RELOAD"):
            os.environ.pop(k, None)

    def tearDown(self) -> None:
        self._env_patch.stop()
        explore_trace._CONFIGURED_DATA_DIR = self._orig_dir

    def test_dev_only_gating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prod = Path(tmp) / "ai.transfer.manager"
            dev = Path(tmp) / "ai.transfer.manager-dev"
            explore_trace.configure(prod)
            self.assertFalse(explore_trace.is_enabled(), "must stay off in production data dir")

            explore_trace.configure(dev)
            self.assertTrue(explore_trace.is_enabled(), "must enable in -dev data dir")

            os.environ["MOSSDL_EXPLORE_TRACE"] = "0"
            self.assertFalse(explore_trace.is_enabled(), "explicit 0 disables tracing")

    def test_trace_redacts_secrets_and_replays_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dev = Path(tmp) / "ai.transfer.manager-dev"
            explore_trace.configure(dev)
            html = (
                "<html><head><title>Sample Release</title></head><body>"
                "<main>"
                "<input type='password' value='SUPER_SECRET_PW'>"
                "<a href='https://fuckingfast.co/abc#Sample_Game.part01.rar?sig=TOKEN123'>Download Sample_Game.part01.rar (2.0 GB)</a>"
                "<button id='dl-btn' class='btn primary'>Download</button>"
                "</main></body></html>"
            )
            sess = explore_trace.ExploreTraceSession("crawl", "https://example.test/post/1?auth=SECRET_QS")
            self.assertTrue(sess.enabled)
            self.assertIsNotNone(sess.trace_dir)
            sess.record_step(
                "clearcote",
                url="https://example.test/post/1?auth=SECRET_QS",
                title="Sample Release",
                html=html,
                candidates=[
                    {"index": 0, "tag": "button", "text": "Download", "href": "", "id": "dl-btn", "classes": ["btn"], "disabled": False, "visible": True, "area": 1800},
                ],
                selected={"index": 0, "tag": "button", "text": "Download", "href": "https://example.test/go?tok=SECRET_QS", "id": "dl-btn"},
                rejected=[{"tag": "a", "text": "Nav", "url": "https://example.test/home?tok=SECRET_QS", "reason": "navigation"}],
            )
            sess.finish(outcome="ok", final_url="https://example.test/post/1?auth=SECRET_QS")

            manifest = json.loads((sess.trace_dir / "trace.json").read_text(encoding="utf-8"))
            raw_manifest = json.dumps(manifest)
            self.assertNotIn("SECRET_QS", raw_manifest)
            self.assertEqual(manifest["outcome"], "ok")
            self.assertEqual(len(manifest["steps"]), 1)

            saved_html = (sess.trace_dir / manifest["steps"][0]["html_file"]).read_text(encoding="utf-8")
            self.assertNotIn("SUPER_SECRET_PW", saved_html)
            self.assertIn("[REDACTED]", saved_html)

            replayed = replay_html(saved_html, "https://example.test/post/1", use_rust=False)
            self.assertGreaterEqual(replayed["high_utility"], 1)
            self.assertIn("fuckingfast", replayed["diagnostics"]["plain_hoster_mentions"])

            cands = json.loads((sess.trace_dir / manifest["steps"][0]["candidates_file"]).read_text(encoding="utf-8"))
            freplay = replay_candidates(cands, "https://example.test/post/1")
            self.assertIsNotNone(freplay["picked"])
            self.assertEqual(freplay["picked"]["id"], "dl-btn")

    def test_stale_session_pruning_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dev = Path(tmp) / "ai.transfer.manager-dev"
            explore_trace.configure(dev)
            root = explore_trace.trace_root()
            assert root is not None
            root.mkdir(parents=True, exist_ok=True)

            old_dir = root / "20261219_000000_crawl_old_111111"
            old_dir.mkdir()
            (old_dir / "trace.json").write_text("{}", encoding="utf-8")
            old_time = time.time() - (explore_trace.STALE_SESSION_SECONDS + 120)
            os.utime(old_dir, (old_time, old_time))

            fresh_dir = root / "20261220_000000_crawl_new_222222"
            fresh_dir.mkdir()
            (fresh_dir / "trace.json").write_text("{}", encoding="utf-8")

            removed = explore_trace.prune_traces(prune_stale_sessions=True)
            self.assertEqual(removed, 1)
            self.assertFalse(old_dir.exists())
            self.assertTrue(fresh_dir.exists())

            cleared = explore_trace.clear_all_traces()
            self.assertEqual(cleared, 1)
            self.assertFalse(fresh_dir.exists())


if __name__ == "__main__":
    unittest.main()
