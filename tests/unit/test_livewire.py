"""Unit tests for MossDL LiveWire classifier, waterfall renderer, leaderboard, and dev_logs --ix."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import dev_logs  # noqa: E402
from livewire.classifier import (  # noqa: E402
    build_leaderboard,
    classify_interaction,
    format_leaderboard,
    render_waterfall,
)


def _ev(
    ix: str,
    subsystem: str,
    msg: str,
    *,
    tier: str = "ui",
    epoch_ms: int = 1000,
    dur: float | None = None,
    req_id: str | None = None,
    ctx: dict | None = None,
) -> dict:
    return {
        "id": epoch_ms,
        "epoch_ms": epoch_ms,
        "timestamp": "2026-12-19T02:00:00Z",
        "level": "INFO",
        "tier": tier,
        "subsystem": subsystem,
        "message": msg,
        "interaction_id": ix,
        "req_id": req_id,
        "duration_ms": dur,
        "context": ctx,
    }


class TestLiveWire(unittest.TestCase):
    def test_classifier_detects_all_six_buckets(self) -> None:
        self.assertEqual(classify_interaction([
            _ev("ix-1", "ui:interaction", "click Tab", dur=160.0),
            _ev("ix-1", "shell:ipc", "IPC completed", tier="shell", dur=120.0, ctx={"python_woke": True}),
        ]), "PYTHON_LAZY_WAKE")

        self.assertEqual(classify_interaction([
            _ev("ix-2", "ui:interaction", "click Filter", dur=80.0),
            _ev("ix-2", "ui:ipc_redundant", "Duplicate IPC", dur=20.0),
        ]), "IPC_REDUNDANT_OR_FAT")

        self.assertEqual(classify_interaction([
            _ev("ix-3", "ui:interaction", "click Settings", dur=90.0),
            _ev("ix-3", "cp:store", "sqlite query", tier="control_plane", dur=45.0),
        ]), "SQLITE_OR_IO_WAIT")

        self.assertEqual(classify_interaction([
            _ev("ix-4", "ui:interaction", "click Scroll", dur=110.0),
            _ev("ix-4", "ui:jank", "long-animation-frame 95ms", dur=95.0),
        ]), "LAYOUT_OR_GLASS_JANK")

        self.assertEqual(classify_interaction([
            _ev("ix-5", "ui:interaction", "click Explore", dur=130.0),
            _ev("ix-5", "engine:provider", "probe host", tier="engine", dur=110.0),
        ]), "NETWORK_OR_PROVIDER")

        self.assertEqual(classify_interaction([
            _ev("ix-6", "ui:interaction", "click Row", dur=75.0),
        ]), "REACT_RENDER_STORM")

    def test_waterfall_and_leaderboard_ranking(self) -> None:
        events = [
            _ev("ix-10", "ui:interaction", "click Tab(Explore)", epoch_ms=1000, dur=180.0),
            _ev("ix-10", "shell:ipc", "IPC explore_sources", tier="shell", epoch_ms=1010, dur=140.0, req_id="ui-5", ctx={"python_woke": True}),
            _ev("ix-11", "ui:interaction", "click Tab(Downloads)", epoch_ms=2000, dur=8.5),
            _ev("ix-12", "ui:interaction", "click Tab(Explore)", epoch_ms=3000, dur=160.0),
        ]
        wf = render_waterfall("ix-10", events)
        self.assertIn("ix-10", wf)
        self.assertIn("PYTHON_LAZY_WAKE", wf)
        self.assertIn("[WOKE PYTHON!]", wf)

        board = build_leaderboard(events)
        self.assertEqual(len(board), 2)
        self.assertEqual(board[0]["target"], "click Tab(Explore)")
        self.assertEqual(board[0]["count"], 2)
        self.assertEqual(board[0]["bucket"], "PYTHON_LAZY_WAKE")
        text = format_leaderboard(board)
        self.assertIn("click Tab(Explore)", text)

    def test_dev_logs_filters_by_interaction_id(self) -> None:
        events = [
            _ev("ix-42", "ui:interaction", "click Add", epoch_ms=1000, dur=15.0),
            _ev("ix-99", "ui:interaction", "click Other", epoch_ms=1005, dur=10.0),
        ]
        filtered = dev_logs.filter_events(events, interaction_id="ix-42")
        self.assertEqual(len(filtered), 1)
        self.assertIn("ix=ix-42", dev_logs.format_event_line(filtered[0]))

    def test_utf8_stdio_handles_cyrillic_and_emoji_on_cp1252(self) -> None:
        import io
        import unittest.mock

        raw = io.BytesIO()
        cp1252_stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict", newline="\n")
        with unittest.mock.patch("sys.stdout", cp1252_stream), unittest.mock.patch("sys.stderr", cp1252_stream):
            dev_logs.configure_utf8_stdio()
            sys.stdout.write("Скачать 🔴\n")
            sys.stdout.flush()
        self.assertEqual(raw.getvalue().decode("utf-8"), "Скачать 🔴\n")


if __name__ == "__main__":
    unittest.main()
