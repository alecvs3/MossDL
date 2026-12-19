"""Offline unit regression tests for Milestone 2 Sentinel provider & engine triage fixes."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.models import ResolvedItem
from engine.plugins import PluginRegistry
from engine.providers.cyberdrop_hosts import (
    DailyMotionProvider,
    DropboxProvider,
    GiphyProvider,
    ImgurProvider,
    OdyseeProvider,
    PCloudProvider,
    PixHostProvider,
    StreamableProvider,
    TwitchProvider,
    WordPressMediaProvider,
)
from engine.providers.hosted import CyberdropProvider
from engine.providers.page import PageProvider
from engine.providers.transferit import TransferItProvider
from engine.reliability import FailureClass, TransportSignalError, classify_failure, decide_retry
from engine.rust_backend import signal_from_core_error


class _FakeHeaders(dict):
    def get_content_charset(self) -> str | None:
        return "utf-8"


class _FakeResponse:
    def __init__(self, body: bytes, final_url: str, headers: dict[str, str] | None = None, status: int = 200) -> None:
        self._body = body
        self._final_url = final_url
        self.headers = _FakeHeaders(headers or {})
        self.status = status

    def read(self, *_args) -> bytes:
        return self._body

    def geturl(self) -> str:
        return self._final_url

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class SentinelProviderFixesTests(unittest.TestCase):
    def test_pcloud_single_file_uses_getpublinkdownload_and_refresh(self) -> None:
        calls: list[str] = []

        def fake_json(api_url: str, _secrets=None):
            calls.append(api_url)
            if "showpublink" in api_url:
                return {"result": 0, "metadata": {"name": "clip.mp4", "size": 1024, "isfolder": False, "fileid": 99}}
            return {"result": 0, "hosts": ["p-fra1.pcloud.com"], "path": "/dlZ/clip.mp4"}

        with patch("engine.providers.cyberdrop_hosts._json", side_effect=fake_json):
            items = PCloudProvider.resolve("https://u.pc.cd/abc123")
            refreshed = PCloudProvider.refresh(items[0], "expired_url")
        self.assertEqual(items[0].direct_url, "https://p-fra1.pcloud.com/dlZ/clip.mp4")
        self.assertEqual(refreshed[0].direct_url, "https://p-fra1.pcloud.com/dlZ/clip.mp4")
        self.assertTrue(any("getpublinkdownload?code=abc123" in u for u in calls))

    def test_pcloud_folder_selected_items_and_not_found_error(self) -> None:
        def fake_json(api_url: str, _secrets=None):
            if "showpublink" in api_url:
                return {
                    "result": 0,
                    "metadata": {
                        "name": "Root",
                        "isfolder": True,
                        "contents": [
                            {"name": "a.bin", "isfolder": False, "fileid": 101, "size": 10},
                            {"name": "b.bin", "isfolder": False, "fileid": 102, "size": 20},
                        ],
                    },
                }
            return {"result": 0, "hosts": ["cdn.pcloud.com"], "path": "/folder/b.bin"}

        with patch("engine.providers.cyberdrop_hosts._json", side_effect=fake_json):
            tree = PCloudProvider.enumerate("https://e.pc.cd/fold1")
            items = PCloudProvider.resolve("https://e.pc.cd/fold1", {"selected_item_ids": ["102"]})
            refreshed = PCloudProvider.refresh(items[0], "expired_url")
        self.assertEqual(len(tree), 3)
        self.assertEqual([i.item_id for i in items], ["102"])
        self.assertEqual(items[0].direct_url, "https://cdn.pcloud.com/folder/b.bin")
        self.assertEqual(refreshed[0].item_id, "102")

        with patch("engine.providers.cyberdrop_hosts._json", return_value={"result": 7001, "error": "Invalid link 'code'."}):
            with self.assertRaises(ProviderMappedError) as raised:
                PCloudProvider.resolve("https://u.pc.cd/dead")
        self.assertEqual(raised.exception.category, "not_found")
        self.assertEqual(raised.exception.status_code, 404)

    def test_streamable_strips_duplicate_scheme_prefix(self) -> None:
        for raw_url in (
            "https:https://cdn-cf-west.streamable.com/video/mp4/abc.mp4",
            "//cdn-cf-west.streamable.com/video/mp4/abc.mp4",
        ):
            payload = {"title": "demo", "files": {"mp4": {"url": raw_url, "size": 55}}}
            with patch("engine.providers.cyberdrop_hosts._json", return_value=payload):
                items = StreamableProvider.resolve("https://streamable.com/abc")
            self.assertEqual(items[0].direct_url, "https://cdn-cf-west.streamable.com/video/mp4/abc.mp4")

    def test_wordpress_media_fallbacks_on_list_payload(self) -> None:
        wp_payload = json.dumps([
            {"id": 1, "guid": {"rendered": "https://wp.example/wp-content/uploads/a.png"}},
            {"id": 2, "media_details": {"sizes": {"full": {"source_url": "https://wp.example/wp-content/uploads/b.jpg"}}}},
        ]).encode()
        with patch("engine.providers.cyberdrop_hosts._fetch", return_value=(wp_payload, "https://wp.example/", {})):
            items = WordPressMediaProvider.resolve("https://wordpress.org/showcase/")
        self.assertEqual([i.direct_url for i in items], [
            "https://wp.example/wp-content/uploads/a.png",
            "https://wp.example/wp-content/uploads/b.jpg",
        ])

    def test_pixhost_attaches_image_fetch_headers(self) -> None:
        page_html = b'<img id="image" src="https://img1.pixhost.cc/images/1/pic.jpg">'
        final_url = "https://pixhost.cc/show/1/pic.jpg"
        with patch("engine.providers.cyberdrop_hosts._fetch", return_value=(page_html, final_url, {})):
            items = PixHostProvider.resolve(final_url)
        self.assertEqual(items[0].headers, {
            "Referer": final_url,
            "Sec-Fetch-Dest": "image",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Site": "same-site",
        })

    def test_imgur_strips_fbplay_query_param(self) -> None:
        expected_headers = {
            "Accept": "image/avif,image/webp,image/png,image/jpeg,video/*,*/*;q=0.8",
            "Referer": "https://imgur.com/",
        }
        html_body = b'<meta property="og:image" content="https://i.imgur.com/abc123.jpg?fbplay">'
        with patch("engine.providers.cyberdrop_hosts._fetch", return_value=(html_body, "https://imgur.com/gallery/abc", {})):
            items = ImgurProvider.resolve("https://imgur.com/gallery/abc")
        self.assertEqual(items[0].direct_url, "https://i.imgur.com/abc123.jpg")
        self.assertEqual(items[0].headers, expected_headers)
        direct_items = ImgurProvider.resolve("https://i.imgur.com/abc123.jpg?fbplay=1&width=800")
        self.assertEqual(direct_items[0].direct_url, "https://i.imgur.com/abc123.jpg?width=800")
        self.assertEqual(direct_items[0].headers, expected_headers)

    def test_odysee_prefers_json_ld_and_skips_embed_og_video(self) -> None:
        page_with_ld = (
            b'<meta property="og:video" content="https://odysee.com/$/embed/video/123">'
            b'<script type="application/ld+json">{"contentUrl":"https://player.odycdn.com/api/v3/streams/a/b.mp4"}</script>'
        )
        with patch("engine.providers.cyberdrop_hosts._fetch", return_value=(page_with_ld, "https://odysee.com/@c/v", {})):
            items = OdyseeProvider.resolve("https://odysee.com/@c/v")
        self.assertEqual(items[0].direct_url, "https://player.odycdn.com/api/v3/streams/a/b.mp4")
        self.assertEqual(items[0].headers, {
            "Referer": "https://odysee.com/",
            "Origin": "https://odysee.com",
            "Accept": "*/*",
        })

        embed_only = b'<meta property="og:video" content="https://odysee.com/$/embed/video/123">'
        with patch("engine.providers.cyberdrop_hosts._fetch", return_value=(embed_only, "https://odysee.com/@c/v", {})):
            with self.assertRaises(ProviderUnavailable):
                OdyseeProvider.resolve("https://odysee.com/@c/v")

    def test_twitch_clip_gql_and_embed_fallback_guard(self) -> None:
        gql_resp = {
            "data": {
                "clip": {
                    "playbackAccessToken": {"signature": "sig1", "value": '{"clip":"x"}'},
                    "videoQualities": [{"sourceURL": "https://clips-media-assets2.twitch.tv/clip.mp4"}],
                }
            }
        }
        with patch("engine.providers.cyberdrop_hosts._post_json", return_value=gql_resp) as post_mock:
            items = TwitchProvider.resolve("https://www.twitch.tv/streamer/clip/AwesomeSlug")
        self.assertIn("sig=sig1", items[0].direct_url)
        self.assertIn("token=", items[0].direct_url)
        self.assertEqual(post_mock.call_args.kwargs["headers"]["Client-ID"], "kimne78kx3ncx6brgo4mv6wki5h1ko")

        embed_only = b'<meta property="og:video" content="https://clips.twitch.tv/embed?clip=AwesomeSlug">'
        with patch("engine.providers.cyberdrop_hosts._post_json", side_effect=ProviderUnavailable("gql down")), \
             patch("engine.providers.cyberdrop_hosts._fetch", return_value=(embed_only, "https://clips.twitch.tv/AwesomeSlug", {})):
            with self.assertRaises(ProviderUnavailable):
                TwitchProvider.resolve("https://clips.twitch.tv/AwesomeSlug")

    def test_giphy_dropbox_and_dailymotion_headers_and_range_flags(self) -> None:
        giphy_html = b'<meta property="og:video" content="https://media0.giphy.com/media/xyz/giphy.mp4">'
        with patch("engine.providers.cyberdrop_hosts._fetch", return_value=(giphy_html, "https://giphy.com/gifs/xyz", {})):
            g_items = GiphyProvider.resolve("https://giphy.com/gifs/xyz")
        self.assertEqual(g_items[0].headers, {"Accept": "*/*", "Referer": "https://giphy.com/gifs/xyz"})

        fo_items = DropboxProvider.resolve("https://www.dropbox.com/scl/fo/abc123/xyz?rlkey=k&dl=0")
        self.assertFalse(fo_items[0].metadata["supports_ranges"])
        file_items = DropboxProvider.resolve("https://www.dropbox.com/scl/fi/abc123/file.zip?dl=0")
        self.assertNotIn("supports_ranges", file_items[0].metadata)

        dm_meta = {"title": "clip", "qualities": {"auto": [{"url": "https://vod.dm.com/seg.m3u8?sec=1"}]}}
        with patch("engine.providers.cyberdrop_hosts._json", return_value=dm_meta):
            dm_items = DailyMotionProvider.resolve("https://www.dailymotion.com/video/x8abc")
        self.assertFalse(dm_items[0].metadata["supports_ranges"])
        self.assertEqual(dm_items[0].headers, {
            "Referer": "https://www.dailymotion.com/",
            "Origin": "https://www.dailymotion.com",
            "Accept": "*/*",
        })

    def test_page_provider_skips_navigation_and_parent_directory_links(self) -> None:
        page_html = (
            b'<html><a href="">empty</a><a href=".">dot</a><a href="./">cur</a>'
            b'<a href="..">up</a><a href="../">parent</a><a href="#">hash</a>'
            b'<a href="../escape.zip">escape</a><a href="../../root.zip">root</a>'
            b'<a href="good.zip">good</a><a href="sub/child.bin">child</a></html>'
        )
        with patch("engine.route_http.urlopen", return_value=_FakeResponse(page_html, "https://files.test/dir/sub/")):
            items = PageProvider.extract_links("https://files.test/dir/sub/")
        self.assertEqual([i.display_name for i in items], ["good.zip", "child.bin"])

    def test_transferit_maps_minus_8_to_not_found_keeping_9_and_14(self) -> None:
        with patch("engine.route_http.urlopen", return_value=_FakeResponse(b"[-8]", "https://g.api.mega.co.nz/cs")):
            with self.assertRaises(ProviderMappedError) as raised:
                TransferItProvider._api({"a": "xi", "xh": "abc"})
        self.assertEqual(raised.exception.category, "not_found")
        self.assertEqual(raised.exception.status_code, 404)
        with patch("engine.route_http.urlopen", return_value=_FakeResponse(b"[-14]", "https://g.api.mega.co.nz/cs")):
            with self.assertRaises(NeedsUser):
                TransferItProvider._api({"a": "xi", "xh": "abc"})
        with patch("engine.route_http.urlopen", return_value=_FakeResponse(b"[-9]", "https://g.api.mega.co.nz/cs")):
            with self.assertRaises(RuntimeError) as rt_err:
                TransferItProvider._api({"a": "xi", "xh": "abc"})
            self.assertNotIsInstance(rt_err.exception, ProviderMappedError)

    def test_cyberdrop_cr_supported_across_provider_and_registry(self) -> None:
        self.assertTrue(CyberdropProvider.match("https://cyberdrop.cr/a/demo"))
        with patch("engine.providers.hosted._fetch", return_value=(b'<a href="https://cyberdrop.cr/f/file1.zip">dl</a>', "https://cyberdrop.cr/f/file1", {})):
            items = CyberdropProvider.resolve("https://cyberdrop.cr/f/file1")
        self.assertEqual(items[0].direct_url, "https://cyberdrop.cr/f/file1.zip")
        registry = PluginRegistry()
        try:
            self.assertEqual(registry.provider_for("https://cyberdrop.cr/a/demo"), "cyberdrop")
        finally:
            registry.close()

    def test_rust_core_http_410_maps_to_expired_url_with_refresh(self) -> None:
        sig = signal_from_core_error("HTTP:410:0.000 link expired")
        self.assertIsNotNone(sig)
        self.assertEqual(sig.category, "terminal")
        self.assertEqual(sig.status_code, 410)
        self.assertIsNone(sig.retry_after_seconds)
        for err in ("HTTP:410:0.000", TransportSignalError(sig, "HTTP:410:0.000")):
            self.assertEqual(classify_failure(err), FailureClass.EXPIRED_URL)
            decision = decide_retry(err, attempt=0)
            self.assertTrue(decision.retry)
            self.assertTrue(decision.refresh_session)


if __name__ == "__main__":
    unittest.main()
