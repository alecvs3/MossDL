"""The follower clicks through a file host the way a person would.

A local site stands in for one: a post with a fake ad "download" button and a
real mirror link, a mirror page with a "Free Download" button, a countdown
page whose link appears after a few seconds, and the file itself.
"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.adblock import AdBlocker  # noqa: E402
from engine.button_follower import _adverts_announced, is_file_response, pick  # noqa: E402
from engine.clearcote_manager import get_clearcote_executable  # noqa: E402
from engine.rust_session import find_transfer_core  # noqa: E402
from tests.local_site import serve  # noqa: E402

PAGES = {
    "/post": """<html><body><h1>Some Game v1.2</h1>
        <a href="/">Home</a> <a href="/category/games">Games</a>
        <a class="big-green" href="https://ads.adhost.test/go?z=9"><b>DOWNLOAD NOW (Fast &amp; Secure)</b></a>
        <p>Mirrors:</p><a href="/mirror">Download from Mirror 1</a></body></html>""",
    "/mirror": """<html><body><div class="zq-slot-7"><a href="https://ads.adhost.test/x">Start Download</a></div>
        <p>game.zip · 1.2 GB</p><button id="free" onclick="location.href='/wait'">Free Download</button></body></html>""",
    "/wait": """<html><body><p id="msg">Please wait 3 seconds...</p>
        <a id="get" href="/file/game.zip" style="display:none">Download game.zip</a>
        <script>setTimeout(() => { document.getElementById('msg').textContent = 'Your link is ready';
          document.getElementById('get').style.display = 'inline'; }, 2500);</script></body></html>""",
    "/numbered": """<html><body><ul><li role="menuitem" value="3" style="width:20px;height:20px"></li></ul>
        <a href="/file/game.zip">Download</a></body></html>""",
    # A game page as host.test draws it: sources and controls come from a script, a notice lands on top a moment later,
    # an advert box lies over the first Download, and the dialog's link depends on the chosen source.
    "/sources": """<html><body><main id="app"><button>Back</button></main><script>
      const layer = (inner) => { const el = document.createElement('div');
        el.style.cssText = 'position:fixed;inset:0;z-index:300;display:flex;align-items:center;justify-content:center;background:#0008';
        el.innerHTML = '<div role="dialog" aria-modal="true" style="background:#fff;padding:20px;width:500px">' + inner + '</div>';
        document.body.append(el); return el; };
      let chosen = 'Local';
      const draw = () => { document.getElementById('app').innerHTML = '<h1>Some Game</h1><button id="dl">Download \u00b7 670 MB</button>' +
        ['Local', 'Other host'].map((n) => `<button role="radio" aria-checked="${n === chosen}" class="opt">${n}</button>`).join('');
        document.querySelectorAll('.opt').forEach((el) => el.onclick = () => { chosen = el.textContent; draw(); });
        document.getElementById('dl').onclick = () => layer('<h2>Download Some Game</h2><button aria-label="Close">x</button>' +
          (chosen === 'Local' ? '<button>Copy the checksum</button>' : '<a target="_blank" href="/file/other.zip">Download from Other host</a>') +
          '<button aria-label="Download from" aria-haspopup="listbox" aria-expanded="false">v</button>'); };
      setTimeout(() => { draw();
        const r = document.getElementById('dl').getBoundingClientRect(), box = document.createElement('div');
        box.style.cssText = `position:fixed;z-index:2147483647;left:${r.left}px;top:${r.top}px;width:${r.width}px;height:${r.height}px`;
        box.onclick = () => { box.remove(); window.open('/advert'); };
        document.body.append(box); }, 700);
      setTimeout(() => { const el = layer('<h2>We are moving</h2><button>Dismiss</button><a href="https://chat.test/">Join us</a>');
        el.querySelector('button').onclick = () => el.remove(); }, 1000);
      </script></body></html>""",
    "/advert": """<html><body><h1>You won</h1><a href="/file/advert.zip">Download now</a></body></html>""",
    "/drawing": """<html><body><svg width=200 height=60><a href="/file/game.zip"><text x=5 y=30>Download</text></a></svg></body></html>""",
}


# Two timed steps and a check that fills itself in, with an advert box over each button and an advert card over the page.
PAGES["/steps"] = """<html><body><main><h1>Get Your Link</h1><p>Fast servers and a large collection of films, updated daily.</p>
<div id="count" style="display:none"><b id="n">3</b> <span>seconds</span></div>
<div id="check" style="display:none"><div class="WIDGET">
<input type="hidden" name="cf-turnstile-response"></div></div>
<button id="make">Generate Link</button><button id="next" style="display:none">Continue to Step 2</button>
<button id="go" style="display:none" disabled>Go to Link</button></main><script>
  const $ = (id) => document.getElementById(id), show = (id) => $(id).style.display = '', hide = (id) => $(id).style.display = 'none';
  const count = (then) => { show('count'); let n = 3; const t = setInterval(() => { $('n').textContent = --n; if (!n) { clearInterval(t); then(); } }, 500); };
  $('make').onclick = () => { $('make').disabled = true; $('make').textContent = 'Loading...';
    setTimeout(() => { hide('make'); count(() => show('next')); }, 2500); };
  $('next').onclick = () => location.href = '/steps?step=2';
  $('go').onclick = () => location.href = '/file/steps.zip';
  if (location.search) { hide('make'); count(() => { show('go'); show('check');
    setTimeout(() => { document.querySelector('[name=cf-turnstile-response]').value = 'token'; $('go').disabled = false; }, 2000); }); }
  setInterval(() => { document.querySelectorAll('.zz').forEach((el) => el.remove()); for (const id of ['make', 'next', 'go']) {
    const r = $(id).getBoundingClientRect(); if (!r.width) continue; const box = document.createElement('div'); box.className = 'zz';
    box.style.cssText = `position:fixed;z-index:2147483647;left:${r.left}px;top:${r.top}px;width:${r.width}px;height:${r.height}px`;
    box.onclick = () => window.open('/advert'); document.body.append(box); } }, 4000);
  const host = document.createElement('div'); document.body.append(host);
  host.attachShadow({mode: 'closed'}).innerHTML = '<div style="position:fixed;inset:0;z-index:2147483646;background:#0005">Ad <b>Finish download?</b> <button>Close</button><button>Continue</button></div>';
  const card = document.createElement('div'); document.body.append(card);
  card.attachShadow({mode: 'open'}).innerHTML = '<div style="position:fixed;left:300px;top:300px;z-index:2147483647;background:#fff">Ad <button>Continue</button></div>';
  card.shadowRoot.querySelector('button').onclick = () => window.open('/advert');
</script></body></html>"""
PAGES["/steps-seen"] = PAGES["/steps"].replace('class="WIDGET"', 'class="cf-turnstile" data-sitekey="x" style="width:300px;height:65px"').replace("/steps?", "/steps-seen?")
# The first time, the check is answered before the page listens for it, so the button stays off until the page is loaded again.
PAGES["/steps-missed"] = PAGES["/steps"].replace("/steps?", "/steps-missed?").replace(
    "$('go').disabled = false;", "$('go').disabled = !sessionStorage.seen; sessionStorage.seen = 1;")
PAGES["/check"] = (ROOT / "tests" / "fixtures" / "challenges" / "site_drawn_check.html").read_text(encoding="utf-8")
PAGES["/check-answered"] = PAGES["/check"].replace("</body>", """<script>document.getElementById('captchaImage').onclick = () => setTimeout(() => {
  document.getElementById('captcha_links').innerHTML = [1, 2].map((n) => `<p><a href="https://ddownload.com/abcdefghijk${n}">Part ${n}</a></p>`).join(''); }, 400);
</script></body>""")

# A file host's download form. The first press only serves adverts: a new tab, and another site for this one.
PAGES["/hosted"] = """<html><body><form method="post" action=""><input type="hidden" name="op" value="download1">
<input type="hidden" name="id" value="abcdefgh1234"><button name="method_premium">Go Premium Download</button>
<button id="free" name="method_free" value="Free Download">Click Here To Continue Download</button></form><script>
  let pressed = 0;
  document.getElementById('free').onclick = () => { if (pressed++) return true;
    const away = location.origin.replace('127.0.0.1', 'localhost') + '/advert';
    window.open(away); location.href = away; return false; };
</script></body></html>"""


# A share page whose button opens ?adverts= advert tabs, one a press, before it does its work: a check in a dialog, which
# is answered by itself and put away, and then the file. ?says=1 has the page announce the adverts.
PAGES["/counted"] = """<html><body><h1>game.zip</h1><p id="says"></p><button id="dl">Download file</button><button>Report</button><script>
  const ask = new URLSearchParams(location.search), adverts = Number(ask.get('adverts')), kind = ask.get('kind') || 'advert';
  if (ask.get('says')) document.getElementById('says').textContent = 'Heads up: your first two clicks open ads. Click again to get your file.';
  let pressed = 0;
  document.getElementById('dl').onclick = () => {
    if (pressed++ < adverts) {
      const host = kind === 'empty' && pressed % 2 ? '127.0.0.1' : 'localhost';
      window.open(`http://${host}:${location.port}/${kind}`, '_blank', 'noopener'); return; }
    if (ask.get('down')) { location.href = '/down'; return; }
    const layer = document.createElement('div');
    layer.innerHTML = '<div role="dialog" aria-modal="true">We confirm that you are not a bot.<button>Close</button>' +
      '<div class="cf-turnstile" data-sitekey="x" style="width:300px;height:65px"><input type="hidden" name="cf-turnstile-response"></div></div>';
    layer.style.cssText = 'position:fixed;inset:0;z-index:60;background:#888';
    document.body.append(layer);
    setTimeout(() => { layer.remove(); setTimeout(() => location.href = '/file/game.zip', 2500); }, 3000); };
</script></body></html>"""
PAGES["/empty"] = "<html><body><h1>Play our new game</h1></body></html>"


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/file/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", 'attachment; filename="game.zip"')
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"PK\x03\x04")
            return
        if self.path == "/down":
            self.send_response(503)
            self.send_header("Content-Type", "text/html")
            self.send_header("Retry-After", "30")
            self.end_headers()
            self.wfile.write(b"<html><body><p>This node is offline, try again in a bit!</p><b>503</b></body></html>")
            return
        body = PAGES.get(self.path.split("?")[0], "<html><body>nothing here</body></html>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.path = "/file/game.zip" if b"method_free" in sent else "/nothing"
        self.do_GET()

    def log_message(self, *_args):
        pass


class PickTests(unittest.TestCase):
    def test_file_responses(self):
        self.assertEqual(is_file_response({"content-disposition": 'attachment; filename="a b.zip"'}), "a b.zip")
        self.assertEqual(is_file_response({"content-type": "application/octet-stream"}), "")
        self.assertIsNone(is_file_response({"content-type": "text/html; charset=utf-8"}))

    def test_a_page_may_say_how_many_presses_go_to_adverts(self):
        for text, presses in (("Your first two clicks open ads. Click again.", 2), ("First press is an ad!", 1),
                              ("The first 9 clicks will open an advert", 4), ("On your first click we add it to the cart", 0),
                              ("Please press Download", 0)):
            self.assertEqual(_adverts_announced(text), presses, text)

    def test_ads_hidden_and_navigation_are_passed_over_with_reasons(self):
        cands = [
            {"index": 0, "tag": "a", "text": "Home", "href": "https://site.test/", "id": "", "classes": [], "disabled": False, "visible": True, "area": 500},
            {"index": 1, "tag": "a", "text": "DOWNLOAD NOW", "href": "https://ads.test/go", "id": "", "classes": [], "disabled": False, "visible": True, "area": 9000},
            {"index": 2, "tag": "a", "text": "Download from Mirror 1", "href": "https://site.test/mirror", "id": "", "classes": [], "disabled": False, "visible": True, "area": 800},
            {"index": 3, "tag": "button", "text": "Download", "href": "", "id": "", "classes": [], "disabled": False, "visible": False, "area": 0},
        ]
        best, rejected = pick(cands, "https://site.test/post", set(), {"https://ads.test/go"})
        self.assertEqual(best["index"], 2)
        reasons = {r["text"]: r["reason"] for r in rejected}
        self.assertEqual(reasons["DOWNLOAD NOW"], "ad (filter lists)")
        self.assertEqual(reasons["Download"], "hidden")
        self.assertTrue(reasons["Home"].startswith("score"))


@unittest.skipIf(get_clearcote_executable() is None or not get_clearcote_executable().exists() or find_transfer_core() is None,
                 "Clearcote and transfer-core are needed")
class FollowInBrowserTests(unittest.TestCase):
    def setUp(self):
        from engine.browser_solver import set_ad_blocker
        set_ad_blocker(lambda: None)  # an engine from another test module may have left its own, already closed

    def test_clicks_through_mirror_and_countdown_to_the_file(self):
        from engine.browser_solver import set_ad_blocker, solver_daemon
        site = serve(self, _Site)
        with TemporaryDirectory() as data_dir:
            blocker = AdBlocker(Path(data_dir))
            blocker.dir.mkdir(parents=True)
            (blocker.dir / "easylist.txt").write_text("||adhost.test^\n##.zq-slot-7\n", encoding="utf-8")
            set_ad_blocker(lambda: blocker)
            self.addCleanup(set_ad_blocker, lambda: None)
            result = solver_daemon.follow_download_sync(f"{site}/post", timeout_seconds=120)
        self.assertIsNone(result["error"], result)
        self.assertTrue(result["direct_url"].endswith("/file/game.zip"), result)
        self.assertEqual(result["filename"], "game.zip")
        self.assertGreaterEqual(len(result["hops"]), 3, result["hops"])
        self.assertIn("ad (filter lists)", {r["reason"] for r in result["rejected"]})

    def test_numbered_list_items_and_drawn_buttons_do_not_stop_the_search(self):
        from engine.browser_solver import solver_daemon
        site = serve(self, _Site)
        for path in ("/numbered", "/drawing"):
            with self.subTest(path):
                result = solver_daemon.follow_download_sync(f"{site}{path}", timeout_seconds=60)
                self.assertTrue((result["direct_url"] or "").endswith("/file/game.zip"), result)

    def test_a_chosen_source_is_followed_past_a_notice_and_an_advert(self):
        from engine.browser_solver import solver_daemon
        site = serve(self, _Site)
        result = solver_daemon.follow_download_sync(f"{site}/sources", timeout_seconds=60,
                                                    button_hint={"tag": "button", "text": "Other host", "classes": ["opt"]})
        self.assertTrue((result["direct_url"] or "").endswith("/file/other.zip"), result)

    def test_a_check_the_site_draws_itself_is_named_and_no_other_release_is_opened(self):
        from engine.browser_solver import solver_daemon
        site = serve(self, _Site)
        result = solver_daemon.follow_download_sync(f"{site}/check", timeout_seconds=60,
                                                    button_hint={"tag": "button", "text": "ddownload"})
        self.assertEqual((result["captcha"], result["outcome"]), (True, "picture_captcha"), result)
        self.assertIn("Click inside the orange circle with a gap", result["error"])
        self.assertTrue(result["final_url"].endswith("/check"), result)

    def test_timed_steps_under_adverts_are_walked_to_the_end(self):
        from engine.browser_solver import solver_daemon
        site = serve(self, _Site)
        for path in ("/steps", "/steps-seen", "/steps-missed"):  # the check hidden from us, in plain sight, its answer missed
            with self.subTest(path):
                result = solver_daemon.follow_download_sync(f"{site}{path}", timeout_seconds=60,
                                                            button_hint={"tag": "button", "text": "Generate Link"})
                self.assertTrue((result["direct_url"] or "").endswith("/file/steps.zip"), result)
                self.assertNotIn("clicked “Continue”", [hop["strategy"] for hop in result["hops"]])

    def test_a_file_hosts_free_button_is_pressed_again_after_it_served_adverts(self):
        from engine.browser_solver import solver_daemon
        site = serve(self, _Site)
        result = solver_daemon.follow_download_sync(f"{site}/hosted", timeout_seconds=60)
        self.assertTrue((result["direct_url"] or "").endswith("/hosted"), result)  # the form's answer is the file
        self.assertEqual(result["filename"], "game.zip", result)
        self.assertIn("paid option", {r["reason"] for r in result["rejected"]})

    def _follow_counted(self, query, listed=False):
        from engine.browser_solver import set_ad_blocker, solver_daemon
        site = serve(self, _Site)
        with TemporaryDirectory() as data_dir:
            if listed:
                blocker = AdBlocker(Path(data_dir))
                blocker.dir.mkdir(parents=True)
                (blocker.dir / "easylist.txt").write_text("||localhost^\n", encoding="utf-8")
                set_ad_blocker(lambda: blocker)
                self.addCleanup(set_ad_blocker, lambda: None)
            started = time.monotonic()
            result = solver_daemon.follow_download_sync(f"{site}/counted?{query}", timeout_seconds=90,
                                                        button_hint={"tag": "button", "text": "Download file"})
        presses = sum("Download file" in hop["strategy"] for hop in result["hops"])
        return result, presses, time.monotonic() - started

    def test_a_button_that_serves_adverts_first_is_pressed_until_it_works(self):
        for query, listed in (("adverts=2", True), ("adverts=2&says=1", False), ("adverts=2&kind=empty", False)):
            with self.subTest(query, listed=listed):  # known by the lists, announced by the page, or a tab with no way on
                result, presses, _ = self._follow_counted(query, listed)
                self.assertTrue((result["direct_url"] or "").endswith("/file/game.zip"), result)
                self.assertEqual(presses, 3, result["hops"])

    def test_a_button_that_only_serves_adverts_is_given_up_quickly(self):
        result, presses, seconds = self._follow_counted("adverts=99", True)
        self.assertIsNone(result["direct_url"], result)
        self.assertIn("only opened adverts", result["error"])
        self.assertEqual(presses, 5, result["hops"])
        self.assertLess(seconds, 25)
        self.assertNotIn("Report", " ".join(hop["strategy"] for hop in result["hops"]))

    def test_a_tab_that_stays_the_same_is_no_advert_to_press_past(self):
        result, presses, _ = self._follow_counted("adverts=99&kind=nothing", False)
        self.assertIsNone(result["direct_url"], result)
        self.assertEqual(presses, 2, result["hops"])

    def test_a_file_server_that_is_down_is_named_as_the_reason(self):
        result, _, _ = self._follow_counted("adverts=0&down=1")
        self.assertEqual((result["gated"], result["outcome"]), (True, "site_wait"), result)
        self.assertIn("This node is offline, try again in a bit! (error 503)", result["error"])
        self.assertIn("30 seconds", result["error"])

    def test_answering_the_check_leads_to_every_part(self):
        from engine.browser_solver import solver_daemon
        from engine.captcha import CaptchaManager
        from engine.live_challenge import person_present
        site = serve(self, _Site)
        manager, done, clicks = CaptchaManager(), threading.Event(), []

        def person():
            while not done.wait(0.1):
                if (shown := manager.get_active_ui_challenge()) and shown["id"] not in clicks:
                    clicks.append(shown["id"])
                    manager.solve_challenge(shown["id"], {"click": {"x": 0.5, "y": 0.6}})

        threading.Thread(target=person, daemon=True).start()
        self.addCleanup(done.set)
        with person_present(manager):
            result = solver_daemon.follow_download_sync(f"{site}/check-answered", timeout_seconds=60,
                                                        button_hint={"tag": "button", "text": "ddownload"})
        self.assertEqual(len(clicks), 1)
        self.assertFalse(result["captcha"], result)
        self.assertEqual(result["plugin_provider"], "ddownload", result)
        self.assertEqual(result["links"], [f"https://ddownload.com/abcdefghijk{n}" for n in (1, 2)], result)


if __name__ == "__main__":
    unittest.main()
