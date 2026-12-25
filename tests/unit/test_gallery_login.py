from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from engine.errors import EngineError
from engine.gallery_extractor import GalleryExtractor
from engine.media_extractor import MediaExtractor
from engine.plugins import PluginRegistry

PROFILE = "https://www.instagram.com/someone/?hl=en"
POSTS = "https://www.instagram.com/someone/posts/"
REDIRECT = "HTTP redirect to login page (https://www.instagram.com/accounts/login/)"


class GalleryLoginTests(unittest.TestCase):
    def _resolve(self, gallery_error: str, seen: dict | None = None, **kwargs) -> str:
        def extract(extractor, *_args, **_kwargs):
            extractor.last_error = "ERROR: [instagram:user] someone: Unable to extract data; please report this issue"

        def enumerate_(gallery, _url, **login):
            gallery.last_error = gallery_error
            if seen is not None:
                seen.update(login)

        registry = PluginRegistry([Path(__file__).resolve().parents[2] / "plugins"])
        with patch.object(MediaExtractor, "extract", extract), patch.object(GalleryExtractor, "enumerate", enumerate_), \
                self.assertRaises(EngineError) as caught:
            registry.resolve_chain(PROFILE, **kwargs)
        return str(caught.exception)

    def test_login_redirect_is_reported_instead_of_the_extractor_error(self) -> None:
        message = self._resolve(REDIRECT)
        self.assertIn("requires login cookies", message)
        self.assertNotIn("report this issue", message)

    def test_other_failures_keep_the_extractor_error(self) -> None:
        self.assertIn("Unable to extract data", self._resolve("HTTP 500"))

    def test_gallery_gets_the_same_login_as_ytdlp(self) -> None:
        seen: dict = {}
        self._resolve(REDIRECT, seen, secrets={"cookies": {"sessionid": "s"}}, media_options={"mediaCookiesBrowser": "firefox"})
        self.assertEqual(seen, {"cookies": {"sessionid": "s"}, "browser": "firefox"})

    def _jar(self, url: str, **login):
        """Cookies present when the real gallery-dl extractor runs its own setup."""
        from gallery_dl import extractor
        extr = extractor.find(url)
        GalleryExtractor._use_login(extr, url, login.get("cookies"), login.get("browser"))
        extr.initialize()
        return extr

    def test_cookies_are_limited_to_the_site(self) -> None:
        extr = self._jar(POSTS, cookies={"sessionid": "s", "csrftoken": "old"})
        found = {c.name: (c.value, c.domain) for c in extr.cookies}
        self.assertEqual(found["sessionid"], ("s", ".instagram.com"))
        self.assertEqual(found["csrftoken"][0], extr.csrf_token, "gallery-dl's own token must win")

    def test_profile_hands_the_login_on_to_its_posts(self) -> None:
        used: list = []
        with patch.object(GalleryExtractor, "_use_login", side_effect=lambda _e, url, cookies, _b: used.append((url, cookies))), \
                patch("gallery_dl.extractor.instagram.InstagramPostsExtractor.items", return_value=iter(())):
            GalleryExtractor().enumerate(PROFILE, cookies={"sessionid": "s"})
        self.assertIn((POSTS, {"sessionid": "s"}), used)

    def test_browser_cookies_are_read_for_that_site_only(self) -> None:
        with patch("gallery_dl.cookies.load_cookies", return_value=[]) as load:
            self._jar(POSTS, browser="firefox")
        load.assert_called_once_with(["firefox", None, None, None, ".instagram.com"])

    def test_unreadable_browser_does_not_stop_the_attempt(self) -> None:
        with patch("gallery_dl.cookies.load_cookies", side_effect=OSError("locked")), \
                self.assertLogs("engine.gallery_extractor", "WARNING"):
            self._jar(POSTS, browser="chrome")


if __name__ == "__main__":
    unittest.main()
