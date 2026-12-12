from __future__ import annotations

import unittest

from engine import intake_analysis as ia
from engine.feed_extractor import is_xml_feed_response, parse_feed_bytes
from engine.gallery_extractor import GalleryExtractor
from engine.opendir_extractor import (
    is_open_directory_html,
    is_s3_bucket_xml,
    parse_open_directory_html,
    parse_s3_bucket_xml,
)

SAMPLE_PODCAST_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>Systems Engineering FM</title>
    <itunes:author>Jane Doe</itunes:author>
    <itunes:image href="https://cdn.example.test/cover.jpg" />
    <item>
      <title>Ep 1: Zero-Copy I/O</title>
      <enclosure url="https://cdn.example.test/ep1.mp3" length="12345678" type="audio/mpeg" />
      <itunes:duration>42:15</itunes:duration>
    </item>
    <item>
      <title>Ep 2: SQLite WAL</title>
      <enclosure url="https://cdn.example.test/ep2.mp3" length="22345678" type="audio/mpeg" />
      <itunes:duration>1:05:10</itunes:duration>
    </item>
  </channel>
</rss>
"""

SAMPLE_SITEMAP_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://files.example.test/docs/guide.pdf</loc></url>
  <url><loc>https://files.example.test/releases/app-v1.zip</loc></url>
</urlset>
"""

SAMPLE_S3_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
  <Name>public-assets</Name>
  <Contents>
    <Key>2026/music/01-intro.flac</Key>
    <Size>34567890</Size>
  </Contents>
  <Contents>
    <Key>2026/music/02-outro.flac</Key>
    <Size>24567890</Size>
  </Contents>
</ListBucketResult>
"""

SAMPLE_OPENDIR_HTML = b"""<!DOCTYPE html>
<html>
<head><title>Index of /releases/</title></head>
<body>
<h1>Index of /releases/</h1>
<a href="../">Parent Directory</a>
<a href="?C=N;O=D">Name</a>
<a href="mossdl-0.3.3.exe">mossdl-0.3.3.exe</a>
<a href="SHA256SUMS.txt">SHA256SUMS.txt</a>
</body>
</html>
"""


class TestUniversalExtractors(unittest.TestCase):
    def test_rss_podcast_feed_parsing_and_html_rejection(self) -> None:
        self.assertTrue(is_xml_feed_response("application/rss+xml", SAMPLE_PODCAST_RSS))
        self.assertFalse(is_xml_feed_response("text/html", b"<html><body>Hello</body></html>"))

        res = parse_feed_bytes(SAMPLE_PODCAST_RSS, "https://podcast.example.test/feed.xml")
        self.assertIsNotNone(res)
        self.assertEqual(res["kind"], "podcast")
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["resolved_items"][0].size, 12345678)
        self.assertEqual(res["tree_items"][1]["duration"], 42 * 60 + 15)
        self.assertEqual(res["tree_items"][2]["duration"], 3600 + 5 * 60 + 10)

    def test_sitemap_xml_parsing(self) -> None:
        self.assertTrue(is_xml_feed_response("application/xml", SAMPLE_SITEMAP_XML))
        res = parse_feed_bytes(SAMPLE_SITEMAP_XML, "https://files.example.test/sitemap.xml")
        self.assertIsNotNone(res)
        self.assertEqual(res["kind"], "sitemap")
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["resolved_items"][0].display_name, "guide.pdf")

    def test_s3_bucket_xml_parsing(self) -> None:
        self.assertTrue(is_s3_bucket_xml(SAMPLE_S3_XML))
        res = parse_s3_bucket_xml(SAMPLE_S3_XML, "https://public-assets.s3.amazonaws.com/")
        self.assertIsNotNone(res)
        self.assertEqual(res["kind"], "s3")
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["resolved_items"][0].display_name, "01-intro.flac")
        self.assertEqual(res["resolved_items"][0].size, 34567890)
        # Nested folder nodes should exist (root + 2026 + music + 2 files = 5)
        self.assertEqual(len(res["tree_items"]), 5)

    def test_open_directory_html_parsing(self) -> None:
        self.assertTrue(is_open_directory_html(SAMPLE_OPENDIR_HTML))
        res = parse_open_directory_html(SAMPLE_OPENDIR_HTML, "https://dl.example.test/releases/")
        self.assertIsNotNone(res)
        self.assertEqual(res["kind"], "opendir")
        self.assertEqual(res["count"], 2)
        names = [item.display_name for item in res["resolved_items"]]
        self.assertEqual(names, ["mossdl-0.3.3.exe", "SHA256SUMS.txt"])

    def test_gallery_extractor_static_host_matching(self) -> None:
        gdl = GalleryExtractor()
        self.assertTrue(gdl.available)
        self.assertTrue(gdl.can_handle("https://www.pixiv.net/en/artworks/123456"))
        self.assertTrue(gdl.can_handle("https://danbooru.donmai.us/posts/12345"))
        self.assertFalse(gdl.can_handle("https://example.org/file.zip"))

    def test_intake_analysis_routes_collections_to_folder_kind(self) -> None:
        # Pixiv, ArtStation, and Flickr galleries -> folder without network probe
        for gal_url in (
            "https://www.pixiv.net/en/artworks/123456",
            "https://www.artstation.com/artwork/nJr6OO",
            "https://www.flickr.com/photos/nasahqphoto/",
        ):
            r_gal = ia.analyze_link(
                gal_url,
                inspect=lambda _u: {"provider_id": "generic", "display_name": "generic"},
                is_shortlink=lambda _u: False,
                unwrap_shortlink=lambda u: (u, []),
                probe=lambda _u: (_ for _ in ()).throw(AssertionError(f"should not probe gallery host: {_u}")),
                media_can_handle=lambda _u: False,
            )
            self.assertEqual((r_gal["kind"], r_gal["provider_id"]), ("folder", "gallery"))

        # S3 / Feed / OpenDir detected during single probe -> folder
        for detected in ("s3", "feed", "opendir"):
            r = ia.analyze_link(
                f"https://example.test/{detected}",
                inspect=lambda _u: {"provider_id": "generic", "display_name": "generic"},
                is_shortlink=lambda _u: False,
                unwrap_shortlink=lambda u: (u, []),
                probe=lambda u, d=detected: {"ok": True, "final_url": u, "is_page": d == "opendir", "detected_collection": d},
                media_can_handle=lambda _u: False,
            )
            self.assertEqual((r["kind"], r["provider_id"]), ("folder", detected))

    def test_resolve_chain_resolves_rss_s3_opendir_in_regular_download_flow(self) -> None:
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from pathlib import Path
        import threading
        from engine.plugins import PluginRegistry

        routes = {
            "/feed.xml": ("application/rss+xml", SAMPLE_PODCAST_RSS),
            "/bucket/": ("application/xml", SAMPLE_S3_XML),
            "/releases/": ("text/html; charset=utf-8", SAMPLE_OPENDIR_HTML),
        }

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                ct, body = routes.get(self.path, ("text/plain", b"not found"))
                self.send_response(200 if self.path in routes else 404)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            reg = PluginRegistry([Path(__file__).resolve().parents[1] / "plugins"])
            feed_items = reg.resolve_chain(f"http://127.0.0.1:{port}/feed.xml")
            self.assertEqual(len(feed_items), 2)
            self.assertEqual(feed_items[0].provider, "feed")

            s3_items = reg.resolve_chain(f"http://127.0.0.1:{port}/bucket/")
            self.assertEqual(len(s3_items), 2)
            self.assertEqual(s3_items[0].display_name, "01-intro.flac")

            od_items = reg.resolve_chain(f"http://127.0.0.1:{port}/releases/")
            self.assertEqual(len(od_items), 2)
            self.assertEqual(od_items[0].display_name, "mossdl-0.3.3.exe")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cdn_variant_names_never_hijack_filename_or_strip_extension(self) -> None:
        from email.message import Message
        from engine.gallery_extractor import _build_gallery_filename, _extract_author
        from engine.providers.generic import _filename
        from engine.title_scorer import best_title, extract_url_candidates
        import datetime

        tw_url = "https://pbs.twimg.com/media/HY0-YdSbgAAX1WE?format=jpg&name=orig"
        self.assertEqual(best_title(extract_url_candidates(tw_url)), "HY0-YdSbgAAX1WE.jpg")
        self.assertEqual(_filename(tw_url), "HY0-YdSbgAAX1WE.jpg")

        # Content-Type inference when URL has no extension and no ?format=
        hdrs = Message()
        hdrs["Content-Type"] = "image/webp"
        self.assertEqual(_filename("https://cdn.example.test/img/abc123", hdrs), "abc123.webp")

        # Twitter legacy :orig suffix
        self.assertEqual(_filename("https://pbs.twimg.com/media/HY0-YdSbgAAX1WE.jpg:orig"), "HY0-YdSbgAAX1WE.jpg")

        # Gallery naming convention with nested dict author + tweet_id + date
        kw = {
            "author": {"name": "jaywcjlove", "nick": "Dev"},
            "tweet_id": 2129427818648109316,
            "date": datetime.datetime(2026, 12, 6, 4, 8, 49),
            "num": 1,
            "count": 1,
        }
        author = _extract_author(kw)
        self.assertEqual(author, "jaywcjlove")
        self.assertEqual(
            _build_gallery_filename(kw, category="twitter", author=author, title="", idx=1, ext="jpg"),
            "jaywcjlove_2026-12-06_2129427818648109316.jpg",
        )


if __name__ == "__main__":
    unittest.main()
