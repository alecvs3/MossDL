"""Unit tests for Explore Phase 3 (live DOM / Shadow DOM / structured data / network sniffer)
and Phase 4 (structural SPA detection, visible-only button_follower CAPTCHA check).
"""

from __future__ import annotations

import asyncio
import io
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.button_follower import _has_captcha  # noqa: E402
from engine.dom_cleaner import DomCleaner  # noqa: E402
from engine.explore_orchestrator import detect_bot_protection, orchestrate_explore  # noqa: E402
from engine.host_capability import host_capability_cache  # noqa: E402
from engine.live_dom_extractor import (  # noqa: E402
    extract_structured_media,
    merge_live_elements,
    network_response_to_element,
)


class _StubSolver:
    def __init__(self, response: dict) -> None:
        self.response = response

    def render_page_sync(self, url: str, **kwargs) -> dict:
        return self.response


class _FakeElement:
    def __init__(self, box: dict | None) -> None:
        self._box = box

    async def bounding_box(self):
        return self._box


class _FakeFrame:
    def __init__(self, url: str, box: dict | None) -> None:
        self.url = url
        self._box = box

    async def frame_element(self):
        return _FakeElement(self._box)


class _FakePage:
    def __init__(self, frames: list[_FakeFrame]) -> None:
        self.frames = frames


class ExplorePhase3And4Tests(unittest.TestCase):
    def setUp(self) -> None:
        host_capability_cache.clear()

    def test_extract_structured_media_parses_opengraph_and_jsonld(self) -> None:
        html = """
        <html><head>
          <meta property="og:image" content="https://cdn.example.org/photos/hero.jpg" />
          <meta content="https://cdn.example.org/videos/clip.mp4" property="og:video" />
          <script type="application/ld+json">
            {"@context":"https://schema.org","@type":"Article",
             "image":[{"@type":"ImageObject","contentUrl":"https://cdn.example.org/photos/gallery1.webp","name":"Slide 1"},
                      "https://cdn.example.org/photos/gallery2.png"]}
          </script>
        </head><body></body></html>
        """
        elems = extract_structured_media(html, "https://site.example.org/post/1")
        urls = [e.target_url for e in elems]
        self.assertIn("https://cdn.example.org/photos/hero.jpg", urls)
        self.assertIn("https://cdn.example.org/videos/clip.mp4", urls)
        self.assertIn("https://cdn.example.org/photos/gallery1.webp", urls)
        self.assertIn("https://cdn.example.org/photos/gallery2.png", urls)

    def test_network_response_sniffer_captures_media_and_skips_tiny_icons(self) -> None:
        hls = network_response_to_element(
            "https://video.example.org/hls/master.m3u8",
            {"content-type": "application/vnd.apple.mpegurl"},
        )
        self.assertIsNotNone(hls)
        big_img = network_response_to_element(
            "https://img.example.org/render/photo-id-999",
            {"content-type": "image/jpeg", "content-length": "250000"},
        )
        self.assertIsNotNone(big_img)
        tiny_img = network_response_to_element(
            "https://img.example.org/render/thumb-1",
            {"content-type": "image/png", "content-length": "4096"},
        )
        self.assertIsNone(tiny_img)
        attachment = network_response_to_element(
            "https://dl.example.org/blob/42",
            {"content-type": "application/octet-stream", "content-disposition": 'attachment; filename="bundle.7z"'},
        )
        self.assertIsNotNone(attachment)
        self.assertEqual(attachment.text, "bundle.7z")

    def test_orchestrate_merges_shadow_dom_gallery_and_network_media(self) -> None:
        # Simulate a Web-Component gallery whose light DOM has zero <img> tags,
        # while live_elements (from open shadowRoot) and network_media have the photos!
        light_html = "<html><head><title>Photo Gallery Post</title></head><body><custom-gallery></custom-gallery></body></html>"
        solver = _StubSolver({
            "html": light_html,
            "status": 200,
            "headers": {},
            "final_url": "https://gallery.example.org/post/1",
            "title": "Photo Gallery Post",
            "engine": "camoufox",
            "cookies": {},
            "live_elements": [
                {"kind": "image", "url": "https://cdn.example.org/media/pic1.jpg", "text": "Photo 1", "in_shadow": True},
                {"kind": "image", "url": "https://cdn.example.org/media/pic2.jpg", "text": "Photo 2", "in_shadow": True},
            ],
            "network_media": [
                {"url": "https://cdn.example.org/media/pic3.webp", "status": 200, "headers": {"content-type": "image/webp", "content-length": "180000"}},
            ],
        })

        def _http_403(*args, **kwargs):
            raise urllib.error.HTTPError(
                url="https://gallery.example.org/post/1",
                code=403,
                msg="Forbidden",
                hdrs={},
                fp=io.BytesIO(b"<html><body>blocked</body></html>"),
            )

        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=_http_403):
            res = orchestrate_explore("https://gallery.example.org/post/1", solver_daemon=solver)

        self.assertEqual(res["outcome"], "ok")
        self.assertFalse(res.get("gated", False))
        urls = [el["target_url"] for el in res["elements"]]
        self.assertIn("https://cdn.example.org/media/pic1.jpg", urls)
        self.assertIn("https://cdn.example.org/media/pic2.jpg", urls)
        self.assertIn("https://cdn.example.org/media/pic3.webp", urls)

    def test_structural_spa_detection_without_framework_id(self) -> None:
        spa_html = (
            "<html><head><title>Gallery</title></head><body>"
            "<div id='custom-mount'></div>"
            "<script src='/a.js'></script><script src='/b.js'></script><script src='/c.js'></script>"
            "</body></html>"
        )
        cleaner = DomCleaner(base_url="https://spa.example.org/")
        cleaner.feed(spa_html)
        cleaner.close()
        signals = detect_bot_protection(200, {}, spa_html, cleaner)
        self.assertIn("spa_empty_shell", signals)

    def test_button_follower_ignores_hidden_captcha_and_catches_visible_captcha(self) -> None:
        hidden_page = _FakePage([_FakeFrame("https://challenges.cloudflare.com/turnstile", {"width": 0, "height": 0})])
        visible_page = _FakePage([_FakeFrame("https://challenges.cloudflare.com/turnstile", {"width": 300, "height": 65})])
        self.assertFalse(asyncio.run(_has_captcha(hidden_page)))
        self.assertTrue(asyncio.run(_has_captcha(visible_page)))


if __name__ == "__main__":
    unittest.main()
