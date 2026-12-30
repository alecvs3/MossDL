import unittest
from email.message import Message

from engine import intake_analysis as ia


def _inspect(mapping):
    def inspect(url):
        provider = next((pid for host, pid in mapping.items() if host in url), "generic")
        return {"provider_id": provider, "display_name": provider.title(),
                "ui_mode": "tree_picker" if provider == "gofile" else "download"}
    return inspect


def _fail(*_args):
    raise AssertionError("should not be called")


def analyze(url, *, providers=None, shortlinks=(), unwrap=None, probe=None, videos=()):
    providers = providers or {"datanodes.to": "datanodes", "gofile.io": "gofile"}
    inspect = _inspect(providers)
    return ia.analyze_link(
        url,
        inspect=inspect,
        is_shortlink=lambda target: any(host in target for host in shortlinks),
        unwrap_shortlink=unwrap or _fail,
        probe=probe or _fail,
        media_can_handle=lambda target: any(host in target for host in videos),
        # Still passed by the engine; page links must never be annotated here.
        provider_for=_fail,
    )


class TestAnalyzeLink(unittest.TestCase):
    def test_known_hosts_skip_the_network(self):
        self.assertEqual(analyze("https://datanodes.to/abc/file.rar")["kind"], "hoster")
        self.assertEqual(analyze("https://gofile.io/d/abc")["kind"], "folder")

    def test_magnets_are_explained_not_attempted(self):
        result = analyze("magnet:?xt=urn:btih:abc")
        self.assertEqual(result["kind"], "unsupported")
        self.assertIn("Magnet", result["message"])

    def test_direct_file_reports_name_and_size(self):
        result = analyze("https://cdn.example/f.zip", probe=lambda url: {
            "ok": True, "final_url": url, "is_page": False, "filename": "f.zip",
            "size": 42, "content_type": "application/zip"})
        self.assertEqual(result["kind"], "file")
        self.assertEqual(result["file"], {"name": "f.zip", "size": 42, "mime": "application/zip"})

    def test_page_is_offered_as_html_without_crawling(self):
        result = analyze("https://site.example/game/", probe=lambda url: {
            "ok": True, "final_url": url, "is_page": True, "content_type": "text/html",
            "title": "Game: Deluxe?"})
        self.assertEqual(result["kind"], "page")
        self.assertEqual(result["page"]["elements"], [])
        self.assertEqual(result["page"]["title"], "Game: Deluxe?")
        # Page titles become safe file names for "save the page itself".
        self.assertEqual(result["page"]["save_as"], "Game  Deluxe.html")

    def test_ytdlp_video_pages_download_as_video(self):
        result = analyze("https://www.youtube.com/watch?v=abc", videos=("youtube.com",))
        self.assertEqual(result["kind"], "hoster")
        self.assertEqual(result["provider_id"], "media")

    def test_ytdlp_takes_priority_over_shortlink_collision(self):
        result = analyze(
            "https://www.youtube.com/watch?v=2Caj62oHJmg",
            videos=("youtube.com",),
            shortlinks=("youtube.com",),
        )
        self.assertEqual(result["kind"], "hoster")
        self.assertEqual(result["provider_id"], "media")

    def test_real_shortlink_catalog_and_media_extractor_do_not_collide(self):
        from engine.media_extractor import MediaExtractor
        from engine.shortlinks import is_catalogued, load_catalog

        catalog = load_catalog()
        extractor = MediaExtractor()
        self.assertFalse(is_catalogued("https://www.youtube.com/watch?v=2Caj62oHJmg", catalog))
        self.assertTrue(is_catalogued("https://www.youtube.com/redirect?q=https%3A%2F%2Fexample.com", catalog))
        self.assertFalse(is_catalogued("https://steamcommunity.com/sharedfiles/filedetails/?id=123", catalog))
        self.assertTrue(is_catalogued("https://steamcommunity.com/linkfilter/?u=https%3A%2F%2Fexample.com", catalog))
        self.assertFalse(is_catalogued("https://workupload.com/file/abc", catalog))
        self.assertFalse(is_catalogued("https://datanodes.to/abc/file.rar", catalog))
        # removeprefix("www.") must not strip leading "w" from non-www hosts like wadooo.com
        self.assertTrue(is_catalogued("https://wadooo.com/abc", catalog))
        if extractor.available:
            self.assertTrue(extractor.can_handle("https://www.youtube.com/watch?v=2Caj62oHJmg"))
            self.assertFalse(extractor.can_handle("https://www.youtube.com/redirect?q=https%3A%2F%2Fexample.com"))
            self.assertFalse(extractor.can_handle("https://t.co/abc123"))

    def test_redirect_onto_a_ytdlp_page_downloads_the_video(self):
        result = analyze("https://go.example/v", videos=("vimeo.com",), probe=lambda url: {
            "ok": True, "final_url": "https://vimeo.com/123", "is_page": True})
        self.assertEqual((result["kind"], result["url"]), ("hoster", "https://vimeo.com/123"))
        self.assertEqual(result["redirected_from"], "https://go.example/v")

    def test_redirect_onto_a_file_host_uses_its_provider(self):
        result = analyze("https://redirect.example/go", probe=lambda url: {
            "ok": True, "final_url": "https://datanodes.to/x/file.rar", "is_page": True})
        self.assertEqual(result["kind"], "hoster")
        self.assertEqual(result["url"], "https://datanodes.to/x/file.rar")
        self.assertEqual(result["redirected_from"], "https://redirect.example/go")

    def test_shortlinks_are_unwrapped_then_classified(self):
        result = analyze("https://ouo.io/abc", shortlinks=("ouo.io",),
                         unwrap=lambda url: ("https://datanodes.to/x/file.rar", [{}, {}]))
        self.assertEqual(result["kind"], "hoster")
        self.assertEqual(result["via_shortlink"], {"url": "https://ouo.io/abc", "hops": 2})

    def test_ordinary_pages_of_listed_sites_are_pages_not_shortlinks(self):
        from engine.shortlinks import is_catalogued, load_catalog, reads_like_page
        catalog = load_catalog()
        for url, page in (("https://ryuugames.com/", True), ("https://ryuugames.com/some-long-article-title/", True),
                          ("https://ouo.io/", True), ("https://ouo.io/AbC123", False), ("https://bit.ly/3xYz", False),
                          ("https://linkvertise.com/12345/my-long-file-name", False), ("https://ryuugames.com/?go=aHR0", False)):
            with self.subTest(url):
                self.assertTrue(is_catalogued(url, catalog))
                self.assertEqual(reads_like_page(url, catalog), page)

    def test_a_site_that_refuses_the_check_is_still_a_page(self):
        def refused(url):
            return {"ok": True, "status": 403, "final_url": url, "is_page": False, "content_type": "text/plain"}
        self.assertEqual(analyze("https://site.example/downloads", probe=refused)["kind"], "page")
        self.assertEqual(analyze("https://site.example/a.zip", probe=refused)["kind"], "file")

    def test_a_dead_file_link_keeps_the_files_name(self):
        def answers(status):
            return lambda url: {"ok": True, "status": status, "final_url": url, "is_page": True,
                                "content_type": "text/html", "title": "Error response", "filename": "a.html", "size": 335}
        gone = analyze("https://site.example/my%20film.mkv", probe=answers(404))
        self.assertEqual((gone["kind"], gone["file"]), ("file", {"name": "my film.mkv", "size": None, "mime": None}))
        self.assertEqual(analyze("https://site.example/news", probe=answers(404))["kind"], "page")
        self.assertEqual(analyze("https://site.example/a.zip", probe=answers(403))["kind"], "page", "a bot check opens in Explore")
        self.assertEqual(analyze("https://site.example/my%20a.zip", probe=answers(403))["page"]["save_as"], "my a.zip")

    def test_shortlink_failure_can_still_be_added(self):
        def unwrap(_url):
            raise TimeoutError("captcha wall")
        result = analyze("https://ouo.io/abc", shortlinks=("ouo.io",), unwrap=unwrap)
        self.assertEqual(result["kind"], "shortlink")
        self.assertIn("unwrapped when the download starts", result["message"])

    def test_unreachable_link_is_unknown(self):
        result = analyze("https://gone.example/x", probe=lambda url: {"ok": False, "error": "no route"})
        self.assertEqual(result["kind"], "unknown")
        self.assertIn("no route", result["message"])

    def test_untitled_page_is_named_after_its_host(self):
        result = analyze("https://site.example/", probe=lambda url: {
            "ok": True, "final_url": url, "is_page": True, "title": None})
        self.assertEqual(result["page"]["title"], "site.example")
        self.assertEqual(result["page"]["save_as"], "site.example.html")


class TestHeaderParsing(unittest.TestCase):
    def test_title_is_read_and_unescaped(self):
        body = b"<html><head><TITLE lang=en>\n  Tom &amp; Jerry\n</TITLE></head>"
        self.assertEqual(ia._title_from(body, None), "Tom & Jerry")
        self.assertIsNone(ia._title_from(b"<html><body>no title</body>", "utf-8"))

    def test_content_disposition_wins_over_url(self):
        headers = Message()
        headers["Content-Disposition"] = 'attachment; filename="Real Name.zip"'
        self.assertEqual(ia._filename_from_headers(headers, "https://x/download.php?id=5"), "Real Name.zip")

    def test_url_without_extension_gives_no_name(self):
        self.assertIsNone(ia._filename_from_headers(Message(), "https://x/download"))
        self.assertEqual(ia._filename_from_headers(Message(), "https://x/files/a%20b.bin"), "a b.bin")


if __name__ == "__main__":
    unittest.main()
