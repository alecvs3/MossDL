"""FileDitch: the cookie step, the browser check, and a file the server sends at once. Every answer here is made up."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from engine import http_client
from engine.errors import NeedsCaptcha, NeedsUser, ProviderMappedError
from engine.providers.cyberdrop_hosts import FileditchProvider

PATH = "/alpha1/0123456789/Some%20File.zip"
FILE = "https://itsfileditchfiles.st" + PATH
LINK = "https://files.example.net/token123"
CHECK = '<div class="verifying-overlay">Verifying your browser</div>'
HOSTS = ("fileditch.com", "fileditchfiles.me", "fileditchfiles.st", "fileditchvids.st", "itsfileditchfiles.st",
         "theditch.st")


def answer(url, status=200, headers=(), body=b""):
    raw = SimpleNamespace(status_code=status, headers=dict(headers), iter_content=lambda: iter([body]))
    return http_client.HttpStreamAdapter(raw, url)


def sends_file(url, cookie):
    return answer(url, headers=[("Content-Type", "application/zip"), ("Content-Length", "4321")])


def shows_check(url, cookie):
    return answer(url, headers=[("Content-Type", "text/html; charset=UTF-8")], body=CHECK.encode())


def cookie_step(final):
    """A file address redirects twice and needs the cookie it sets, as the real one does."""
    def first(url, cookie):
        if "fdg=abc" in cookie:
            return final(url, cookie)
        return answer(url, 302, [("Location", url + "?fdg=1"), ("Set-Cookie", "fdg=abc; Path=/; Secure; HttpOnly")])

    def second(url, cookie):
        return answer(url, 302, [("Location", url.removesuffix("?fdg=1"))])

    return {FILE: first, FILE + "?fdg=1": second}


class FileditchTests(unittest.TestCase):
    def site(self, pages):
        """Stand in for the site, keeping each address asked and the cookie sent with it."""
        seen: list[tuple[str, str]] = []

        def get(url, **kwargs):
            self.assertIs(kwargs["allow_redirects"], False)
            self.assertIs(kwargs["stream"], True)
            seen.append((url, kwargs["headers"].get("Cookie", "")))
            return pages[url](*seen[-1])

        stub = patch.object(http_client, "get", get)
        stub.start()
        self.addCleanup(stub.stop)
        return seen

    def test_recognises_each_named_host(self):
        for host in HOSTS:
            self.assertTrue(FileditchProvider.match(f"https://{host}{PATH}"), host)
            self.assertFalse(FileditchProvider.match(f"https://not{host}{PATH}"), host)

    def test_file_comes_with_its_name_size_and_the_visit_headers(self):
        seen = self.site(cookie_step(sends_file))
        [item] = FileditchProvider.resolve(FILE)
        self.assertEqual(seen, [(FILE, ""), (FILE + "?fdg=1", "fdg=abc"), (FILE, "fdg=abc")])
        self.assertEqual((item.display_name, item.size, item.direct_url), ("Some File.zip", 4321, FILE))
        self.assertEqual(item.headers["Cookie"], "fdg=abc")
        self.assertEqual(item.headers["Referer"], FILE)
        self.assertTrue(item.headers["User-Agent"].startswith("Mozilla/5.0"))

    def test_browser_check_is_reported_as_one(self):
        self.site(cookie_step(shows_check))
        with self.assertRaises(NeedsCaptcha) as stopped:
            FileditchProvider.resolve(FILE)
        self.assertEqual(stopped.exception.captcha_type, "browser_session")
        self.assertEqual(stopped.exception.params["page_url"], FILE)
        self.assertTrue(stopped.exception.params["can_show_page"])

    def test_after_the_check_the_browser_link_becomes_the_file(self):
        pages = cookie_step(shows_check)
        pages[LINK] = lambda url, cookie: answer(url, headers=[
            ("Content-Type", "application/zip"), ("Content-Length", "4321"),
            ("Content-Disposition", 'attachment; filename="Some File.zip"')])
        seen = self.site(pages)
        solved = {"direct_url": LINK, "cookies": {}}
        [item] = FileditchProvider.resolve(FILE, {"captcha_solution": solved, "cookie": "session=mine",
                                                  "user_agent": "Mozilla/5.0 (solver)"})
        self.assertEqual((item.direct_url, item.display_name, item.size), (LINK, "Some File.zip", 4321))
        self.assertEqual(item.headers, {"Referer": FILE, "User-Agent": "Mozilla/5.0 (solver)"})
        self.assertEqual(seen[-1], (LINK, ""), "the user's cookie went to the file's server")

    def test_advert_file_or_page_is_refused(self):
        for headers in ([("Content-Type", "application/octet-stream"),
                         ("Content-Disposition", 'attachment; filename="setup.exe"')],
                        [("Content-Type", "text/html")]):
            pages = cookie_step(shows_check)
            pages[LINK] = lambda url, cookie, headers=headers: answer(url, headers=headers)
            self.site(pages)
            with self.assertRaises(NeedsUser) as stopped:
                FileditchProvider.resolve(FILE, {"captcha_solution": {"direct_url": LINK}})
            self.assertEqual(stopped.exception.action, "browser_handoff")

    def test_a_link_that_stopped_working_asks_for_the_check_again(self):
        pages = cookie_step(shows_check)
        pages[LINK] = lambda url, cookie: answer(url, 403, [("Content-Type", "text/html")])
        self.site(pages)
        with self.assertRaises(NeedsCaptcha):
            FileditchProvider.resolve(FILE, {"captcha_solution": {"direct_url": LINK}})

    def test_short_link_reports_the_check_on_the_file_behind_its_button(self):
        short = "https://theditch.st/abcd1234"
        page = f'<a class="btn-main" id="fd-go" href="{FILE}">Download</a>'.encode()
        pages = cookie_step(shows_check)
        pages[short] = lambda url, cookie: answer(url, headers=[("Content-Type", "text/html")], body=page)
        seen = self.site(pages)
        with self.assertRaises(NeedsCaptcha) as stopped:
            FileditchProvider.resolve(short, {"cookie": "session=mine"})
        self.assertEqual(stopped.exception.params["page_url"], FILE)
        self.assertEqual(seen[0], (short, "session=mine"))
        self.assertFalse([cookie for _, cookie in seen[1:] if "session=mine" in cookie],
                         "one host's cookie went to another host")

    def test_missing_file_is_not_found(self):
        self.site({FILE: lambda url, cookie: answer(url, 404, [("Content-Type", "text/html")])})
        with self.assertRaises(ProviderMappedError) as stopped:
            FileditchProvider.resolve(FILE)
        self.assertEqual(stopped.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
