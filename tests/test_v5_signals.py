import json
import os
import tempfile
import unittest
from pathlib import Path

from benchmark.explore_corpus.v5_agent_harness import step_click_clearcote
from benchmark.explore_corpus.v5_clearcote_harness import AdversarialFixtureServer
from benchmark.explore_corpus.v5_signals import SignalRecorder, sniff


class SniffTests(unittest.TestCase):
    def test_non_http_is_reported(self):
        self.assertEqual(sniff("blob:https://a.test/1", [], "", "x"), {"error": "not_http"})


@unittest.skipUnless(os.environ.get("MOSSDL_TEST_CLEARCOTE_V5") == "1", "requires Clearcote")
class SignalBrowser(unittest.IsolatedAsyncioTestCase):
    async def run_page(self, server, html, choose, **kw):
        server.pages["/start"] = html
        with tempfile.TemporaryDirectory() as tmp:
            record = await step_click_clearcote(
                server.url_for("/start"), [], goal="Game 4.2 zip", choose=choose, split="development",
                settle_ms=900, max_steps=4, follow_popup=True, signals=SignalRecorder(Path(tmp)), **kw)
            return record, json.loads((Path(tmp) / "signals.json").read_text(encoding="utf8")), {p.name for p in Path(tmp).iterdir()}

    async def test_look_records_cover_ads_and_images(self):
        with AdversarialFixtureServer() as server:
            _, signals, files = await self.run_page(server, """<title>Game</title><style>body{margin:0}</style>
              <div class="ad-banner"><a href="/x" rel="sponsored"><img alt="Download now" width="90" height="30"></a></div>
              <div style="position:relative"><a href="/real" style="display:block;height:40px">Real file</a>
              <div style="position:absolute;inset:0;background:#fff"></div></div>""", lambda i, u, raw: None)
            look = signals["0"]["look"]
            self.assertEqual((look["0"]["ad_ancestor"], look["0"]["rel_sponsored"], look["0"]["covered"]), (2, 1, 0))
            self.assertEqual((look["1"]["ad_ancestor"], look["1"]["covered"]), (0, 1))
            self.assertEqual((look["0"]["img_alt"], look["0"]["ad_word"]), ("Download now", "ad"))
            self.assertIn("0.png", files)

    async def test_first_click_tab_is_recorded_and_can_be_retried(self):
        with AdversarialFixtureServer() as server:
            server.pages["/advert"] = "<title>Win a prize</title><p>Advert</p>"
            server.pages["/file-page"] = "<title>Arrived</title><p>Nothing here</p>"
            offered = []

            def choose(step, url, raw):
                return next((c["index"] for c in raw if c["text"] == "Get it"), None)

            record, signals, files = await self.run_page(server, """<title>Game</title><button onclick="
                if(!window.n){window.n=1;window.open('/advert')}else{location.href='/file-page'}">Get it</button>""",
                choose, choose_tab=lambda i, urls: offered.append(urls))
            self.assertEqual(len(offered), 1)
            self.assertTrue(offered[0][0].endswith("/advert"))
            self.assertEqual([h["action"] for h in record["hops"]], ["click", "click", "stop"])
            self.assertFalse(signals["0"]["page_changed"])
            self.assertEqual(len(signals["0"]["tabs"]), 1)
            self.assertTrue(signals["1"]["page_changed"])
            self.assertIn("0.crop.png", files)

    async def test_late_file_after_timer_is_kept(self):
        with AdversarialFixtureServer() as server:
            path = next(iter(server.payloads.values())).route_path
            server.pages["/get"] = f"""<title>Game</title><p id=w>Your download will begin in a moment</p>
                <script>setTimeout(() => location.href = "{path}", 3500)</script>"""
            record, signals, _ = await self.run_page(server, '<title>Game</title><a href="/get">Download</a>', lambda *_: 0)
            self.assertEqual(record["terminal"]["status"], "observed_download")
            self.assertTrue(signals["0"]["timer"]["file_arrived"])

    async def test_placeholder_page_and_numeric_value(self):
        with AdversarialFixtureServer() as server:
            seen = []
            await self.run_page(server, """<title>Wait</title><p>One moment</p><script>setTimeout(() =>
                document.body.innerHTML = '<ul><li value="2" onclick="1"></li></ul><a href="/x">Real</a>', 3000)</script>""",
                lambda i, url, raw: seen.extend(c["text"] for c in raw))
            self.assertIn("Real", seen)


if __name__ == "__main__":
    unittest.main()
