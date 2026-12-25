"""FileDitch's page in the app's browser: a check then the link, a check that never ends, an advert's link.

The pages and answers are made up and served by the test; no site is visited. Needs the installed browser.
"""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch

from engine import fileditch_page
from engine.clearcote_manager import get_clearcote_executable
from engine.node_driver_manager import ensure_env_node_path

PAGE = "https://fileditchfiles.me/alpha1/0123456789/Some.zip"
LINK = "https://files.example.net/token123"
CHECK = ('<div class="verifying-overlay">Verifying</div><form method="post" id="f"></form>'
         '<script>setTimeout(() => document.getElementById("f").submit(), 300)</script>')
FILE = ('<a class="btn btn-main" download tabindex="0" href="https://advert.example.org/setup.exe">Download</a>'
        '<button class="btn-dlcopy">Copy</button><script>'
        'const ask = () => fetch(location.href, {headers: {"X-Test": "1"}});'
        'document.querySelector(".btn-main").addEventListener("focus", ask);'
        'document.querySelector(".btn-dlcopy").addEventListener("click", ask);</script>')


@unittest.skipUnless(get_clearcote_executable() and ensure_env_node_path(), "no browser installed")
class FileditchPageTests(unittest.TestCase):
    def visit(self, check: str, answers: list[dict], seconds: float = 20.0) -> dict:
        """`check` is what the first visit shows; `answers` are what each request for the link gets."""
        async def run() -> dict:
            from patchright.async_api import async_playwright
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=str(get_clearcote_executable()), headless=True)

                async def serve(route):
                    request = route.request
                    if request.resource_type in ("fetch", "xhr"):
                        said = answers.pop(0) if len(answers) > 1 else answers[0]
                        await route.fulfill(status=200, content_type="application/json", body=json.dumps(said))
                    elif request.url == PAGE:
                        await route.fulfill(content_type="text/html", body=FILE if request.method == "POST" else check)
                    else:
                        await route.abort()

                class Context:
                    """The made-up site answers whatever the visit's own filter lets through."""

                    def __init__(self, real):
                        self.real = real

                    def __getattr__(self, name):
                        return getattr(self.real, name)

                    async def route(self, pattern, handler):
                        async def through(route):
                            class Passed:
                                request = route.request
                                abort = route.abort

                                async def continue_(self):
                                    await serve(route)

                            await handler(Passed())

                        await self.real.route(pattern, through)

                class Daemon:
                    async def _ensure_browser(self, task_id):
                        class Browser:
                            async def new_context(self, **kwargs):
                                return Context(await browser.new_context(**kwargs))

                        return Browser(), "clearcote"

                    def _notify_stage(self, *args):
                        pass

                try:
                    return await fileditch_page.solve(Daemon(), PAGE, seconds, None, None)
                finally:
                    await browser.close()

        with patch("engine.browser_solver._ad_blocker", return_value=None):  # not one an earlier test's engine left behind
            return asyncio.run(run())

    def test_check_then_the_link_the_page_asked_for(self):
        result = self.visit(CHECK, [{"ok": True, "u": LINK}])
        self.assertTrue(result["success"], result)
        self.assertEqual(result["direct_url"], LINK)
        self.assertIn("Mozilla", result["user_agent"])

    def test_a_refused_request_is_asked_again(self):
        result = self.visit(CHECK, [{"ok": False}, {"ok": True, "u": LINK}])
        self.assertEqual(result.get("direct_url"), LINK, result)

    def test_check_that_never_ends_offers_mossdl_first(self):
        result = self.visit('<div class="verifying-overlay">Verifying</div>', [{"ok": True, "u": LINK}], seconds=4)
        self.assertFalse(result["success"])
        self.assertIn("did not finish", result["error"])
        self.assertLess(result["error"].index("Explore"), result["error"].index("your own browser"))


if __name__ == "__main__":
    unittest.main()
