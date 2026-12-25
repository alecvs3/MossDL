"""A link opened from a page names that page to the site, as a browser does by default, in every way MossDL opens links."""
import asyncio
import email.message
import http.server
import io
import tempfile
import threading
import time
import unittest
import urllib.request
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from engine import archive_preview, button_follower
from engine.browser_solver import solver_daemon
from engine.explore_orchestrator import orchestrate_explore
from engine.explore_session import HopSession
from engine.host_refusal import refusal
from engine.route_http import _CredentialSafeRedirects, source_referer
from engine.service import EngineService
from engine.shortlink_resolver import RecursiveShortlinkResolver

PAGE = "https://games.test/among-us/?token=secret#links"
LINK = "https://host.test/abc123"
ORIGIN = "https://games.test/"
REFUSED = "https://host.test/error?e=Referrer+not+allowed.+The+domain++does+not+have+approval+to+link+to+this+file."


class Policy(unittest.TestCase):
    def test_policy(self):
        for source, target, sent in (
            (PAGE, "https://games.test/file", "https://games.test/among-us/?token=secret"),
            (PAGE, "https://games.test:443/file", "https://games.test/among-us/?token=secret"),
            (PAGE, LINK, ORIGIN),
            (PAGE, "https://cdn.games.test/file", ORIGIN),
            (PAGE, "https://games.test:8443/file", ORIGIN),
            ("https://me:pass@games.test/a?key=1", LINK, ORIGIN),
            ("https://me:pass@games.test/a", "https://games.test/b", "https://games.test/a"),
            ("https://games.test:8443/a", LINK, "https://games.test:8443/"),
            ("http://games.test/a", LINK, "http://games.test/"),
            ("https://games.test/a", "http://host.test/b", ""),
            ("https://games.test/a", "http://games.test/b", ""),
            ("https://games.test", "https://games.test/b", ORIGIN),
            ("https://games.test/jeu gratuit é", "https://games.test/b", "https://games.test/jeu%20gratuit%20%C3%A9"),
            ("", LINK, ""), (PAGE, "", ""), ("file:///C:/a.html", LINK, ""), ("about:blank", LINK, ""),
            ("https://games.test:bad/a", LINK, ""), (PAGE, "ftp://host.test/a", ""),
        ):
            with self.subTest(source=source, target=target):
                self.assertEqual(source_referer(source, target), sent)

    def test_a_redirect_gets_the_referrer_cut_down_for_the_next_host(self):
        def after(first, then):
            request = urllib.request.Request(first, headers={"Referer": source_referer(PAGE, first)})
            sent = _CredentialSafeRedirects().redirect_request(request, io.BytesIO(), 302, "", email.message.Message(), then)
            return sent.get_header("Referer")
        self.assertEqual(after("https://games.test/go", LINK), ORIGIN)
        self.assertEqual(after("https://games.test/go", "https://games.test/b"), "https://games.test/among-us/?token=secret")
        self.assertIsNone(after(LINK, "http://host.test/plain"))


class Explore(unittest.TestCase):
    def crawl(self, landed=LINK, source=PAGE, url=LINK):
        """The plain request finds nothing, so the browser is used too."""
        browser = MagicMock()
        browser.render_page_sync.return_value = {"html": "<html><body><p>Nothing</p></body></html>", "final_url": landed,
                                                 "engine": "clearcote", "status": 200, "cookies": {}}
        with patch("engine.route_http.urlopen") as fetch, \
                patch("engine.explore_orchestrator.host_capability_cache.get", return_value=None), \
                patch("engine.explore_orchestrator.host_capability_cache.remember"):
            response = fetch.return_value.__enter__.return_value
            response.headers, response.status = {"Content-Type": "text/html"}, 200
            response.geturl.return_value = landed
            response.read.return_value = b"<html><body></body></html>"
            result = orchestrate_explore(url, source_url=source, solver_daemon=browser)
        return result, fetch, browser

    def test_the_plain_request_and_the_browser_name_the_page(self):
        _, fetch, browser = self.crawl()
        self.assertEqual(fetch.call_args_list[0].args[0].get_header("Referer"), ORIGIN)
        self.assertTrue(browser.render_page_sync.call_args_list)
        for call in browser.render_page_sync.call_args_list:
            self.assertEqual(call.kwargs["referer"], ORIGIN)

    def test_an_address_typed_by_the_user_has_no_referrer(self):
        _, fetch, browser = self.crawl(source="")
        self.assertIsNone(fetch.call_args_list[0].args[0].get_header("Referer"))
        self.assertEqual(browser.render_page_sync.call_args.kwargs["referer"], "")

    def test_an_outgoing_link_passes_the_page_on(self):
        _, fetch, _ = self.crawl(url="https://games.test/go.php?url=" + LINK)
        self.assertEqual(fetch.call_args_list[0].args[0].full_url, LINK)
        self.assertEqual(fetch.call_args_list[0].args[0].get_header("Referer"), ORIGIN)

    def test_a_refusal_is_shown_with_the_hosts_reason(self):
        result, _, _ = self.crawl(landed=REFUSED)
        self.assertTrue(result["terminal"])
        self.assertEqual(result["terminal_reason"], "host.test refused this link: Referrer not allowed. "
                                                    "The domain does not have approval to link to this file.")

    def test_refusal_reads_only_error_pages(self):
        self.assertIn("gave no reason", refusal("https://host.test/error"))
        self.assertIn("gave no reason", refusal("https://host.test/error.html?e=404"))
        self.assertLess(len(refusal("https://host.test/error?msg=" + "word+" * 300)), 240)
        for url in (LINK, "https://host.test/error-correction.zip", "https://host.test/blog?message=hello+there", "", "about:blank"):
            self.assertIsNone(refusal(url), url)


class Browser(unittest.IsolatedAsyncioTestCase):
    def browser(self, page):
        context = MagicMock(new_page=AsyncMock(return_value=page), add_cookies=AsyncMock(), close=AsyncMock())
        return AsyncMock(return_value=(MagicMock(new_context=AsyncMock(return_value=context)), "clearcote"))

    async def test_the_first_page_is_opened_with_the_referrer(self):
        page = MagicMock(goto=AsyncMock(side_effect=RuntimeError("stop here")), route=AsyncMock())
        daemon = type(solver_daemon)()
        with patch.object(daemon, "_ensure_browser", self.browser(page)), patch("engine.browser_solver._ad_blocker", return_value=None):
            for referer, sent in ((ORIGIN, ORIGIN), ("", None)):
                with self.assertRaisesRegex(RuntimeError, "stop here"):
                    await daemon._async_render_page(LINK, None, referer=referer)
                self.assertEqual(page.goto.call_args.kwargs.get("referer"), sent)

    async def test_following_a_link_hands_the_referrer_to_the_follower(self):
        daemon = type(solver_daemon)()
        with patch.object(daemon, "_ensure_browser", self.browser(MagicMock())), \
                patch("engine.browser_solver._ad_blocker", return_value=None), \
                patch.object(button_follower, "follow", AsyncMock(return_value=MagicMock())) as follow:
            await daemon._async_follow(LINK, None, referer=ORIGIN)
        self.assertEqual(follow.call_args.kwargs["referer"], ORIGIN)


class Resolver(unittest.TestCase):
    def test_the_first_hop_names_the_page_and_never_its_address(self):
        sent = []

        def answer(**call):
            sent.append((call["url"], call["headers"].get("Referer")))
            hop = "https://other.test/x" if call["url"] == LINK else ""
            return SimpleNamespace(status=302 if hop else 200, headers={"Location": hop} if hop else {"Content-Type": "text/plain"},
                                   geturl=lambda: call["url"], read=lambda *_: b"", close=lambda: None)

        with patch("engine.http_client.request", side_effect=answer):
            asyncio.run(RecursiveShortlinkResolver().resolve_chain(LINK, source_url=PAGE))
        self.assertEqual(sent[0], (LINK, ORIGIN))
        self.assertNotIn("secret", str(sent))

    def test_a_session_never_sends_a_page_address_to_another_site(self):
        session = HopSession(referer=PAGE)
        self.assertEqual(session.headers_for(LINK)["Referer"], ORIGIN)
        self.assertNotIn("Referer", session.headers_for("http://host.test/plain"))


class PickyHost(http.server.BaseHTTPRequestHandler):
    """Sends its file only to visitors from games.test, and everyone else to its error page."""
    seen: list[tuple[str, str | None]] = []

    def log_message(self, *_args):
        pass

    def do_GET(self):
        PickyHost.seen.append((self.path, self.headers.get("Referer")))
        if self.path.startswith("/abc") and self.headers.get("Referer") != "http://games.test/":
            self.send_response(302)
            self.send_header("Location", "/error?e=Referrer+not+allowed.")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html" if self.path.startswith("/error") else "application/octet-stream")
        self.send_header("Content-Length", "64")
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(b"x" * 64)

    do_HEAD = do_GET


class Downloads(unittest.TestCase):
    def test_a_download_names_the_page_it_was_added_from(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), PickyHost)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for page, state in (("http://games.test/among-us?token=secret", "completed"), (None, "failed")):
            with self.subTest(page=page), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, \
                    patch("engine.shortlink_resolver.is_safe_external_url", return_value=True):
                PickyHost.seen = []
                service = EngineService(folder)
                try:
                    task = service.dispatch("add_task", {"url": f"http://127.0.0.1:{server.server_port}/abc", "referrer": page,
                                                         "destination": folder, "folder_path": folder})
                    service.dispatch("resume_engine")
                    deadline = time.monotonic() + 20
                    while (done := service.store.get(task["id"])).state not in {"completed", "failed", "needs_user"} and time.monotonic() < deadline:
                        time.sleep(0.05)
                finally:
                    service.close()
                self.assertEqual(done.state, state, (done.error, PickyHost.seen))
                self.assertNotIn("secret", str(PickyHost.seen))
                if page:
                    self.assertEqual({sent for _, sent in PickyHost.seen}, {"http://games.test/"})
                else:
                    self.assertIn("127.0.0.1 refused this link: Referrer not allowed.", done.error)


class Preview(unittest.TestCase):
    def test_an_archive_preview_sends_the_origin(self):
        service = MagicMock()
        service.get_browser_login_cookies.return_value = ({}, None)
        service.plugins.provider_for.return_value = "generic"
        with patch.object(archive_preview, "_Remote") as remote:
            archive_preview._open(service, {"url": "https://host.test/a.zip", "referrer": PAGE}, MagicMock())
        self.assertEqual(remote.call_args.args[1], {"Referer": ORIGIN})


if __name__ == "__main__":
    unittest.main()
