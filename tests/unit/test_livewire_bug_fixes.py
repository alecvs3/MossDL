"""Regression tests for LiveWire Sprint #2 bug fixes (Bandcamp CSP, staging cleanup, pause states)."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.browser_solver import _is_challenge_interstitial_title, hide_ads
from engine.service import DownloadTask, EngineService


class _StrictCspPage:
    url = "https://swans.bandcamp.com/album/birthing"

    async def evaluate(self, _script: str):
        return (["ad-banner"], ["promo"])

    async def add_style_tag(self, *, content: str):
        raise RuntimeError(
            "Page.add_style_tag: Applying inline style violates Content Security Policy directive 'style-src'"
        )


class _DummyBlocker:
    def cosmetic(self, _url: str, _classes: list[str], _ids: list[str]):
        return {"hide_selectors": [".ad-banner"]}


class TestLiveWireBugFixes(unittest.TestCase):
    def test_hide_ads_swallows_strict_csp_error(self) -> None:
        count = asyncio.run(hide_ads(_StrictCspPage(), _DummyBlocker()))
        self.assertEqual(count, 0)

    def test_interstitial_title_detects_fastly_client_challenge(self) -> None:
        self.assertTrue(_is_challenge_interstitial_title("Client Challenge"))
        self.assertTrue(_is_challenge_interstitial_title("Just a moment..."))
        self.assertFalse(_is_challenge_interstitial_title("Birthing | Swans"))

    def test_delete_task_files_cleans_dash_staging_and_muxing_temp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            dest = tmp_path / "downloads"
            dest.mkdir()
            task_id = "a1df5d01-e3e9-4d94-9957-e53890bceb82"
            staging = dest / ".mossdl-staging" / task_id[:12]
            staging.mkdir(parents=True)
            (staging / "track_1_audio.m4a").write_bytes(b"audio")
            (staging / "track_0_video.mp4.part").write_bytes(b"video")
            mux_tmp = dest / ".My Video.muxing.mp4"
            mux_tmp.write_bytes(b"partial-mux")
            final_file = dest / "My Video.mp4"
            final_file.write_bytes(b"keep-when-include-final-false")

            svc = SimpleNamespace(
                data_dir=tmp_path / "data",
                store=SimpleNamespace(get_setting=lambda _k: str(dest), task_files=lambda _id: {}),
                _safe_unlink=EngineService._safe_unlink,
            )
            task = DownloadTask(
                id=task_id,
                source_url="https://www.youtube.com/watch?v=-sGBeJfB8MU",
                destination=str(dest),
                display_name="My Video.mp4",
            )

            EngineService._delete_task_files(svc, task, include_final=False)
            self.assertFalse(staging.exists())
            self.assertFalse((dest / ".mossdl-staging").exists())
            self.assertFalse(mux_tmp.exists())
            self.assertTrue(final_file.exists())

    def test_reqwest_winerror_10054_classifies_as_retryable_transient_network(self) -> None:
        from engine.reliability import FailureClass, classify_failure, decide_retry

        err = RuntimeError(
            "error sending request for url (http://gfs214n141.userstorage.mega.co.nz/dl/abc): "
            "client error (SendRequest): connection error: An existing connection was forcibly closed by the remote host. (os error 10054)"
        )
        self.assertEqual(classify_failure(err), FailureClass.TRANSIENT_NETWORK)
        decision = decide_retry(err, attempt=0)
        self.assertTrue(decision.retry)

    def test_mega_download_request_uses_https_ssl_2(self) -> None:
        from engine.providers.mega import MegaProvider

        payload, ctx = MegaProvider._download_request("node123", "folderABC")
        self.assertEqual(payload, {"a": "g", "n": "node123", "g": 1, "ssl": 2})
        self.assertEqual(ctx, "folderABC")


if __name__ == "__main__":
    unittest.main()


