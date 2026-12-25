"""Choices whose links appear only when pressed, and choices behind those, on an invented site in the real browser."""
from __future__ import annotations

import sys
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.choice_presses import MAX_PRESSES, ChoicePresses, press_choices  # noqa: E402
from engine.clearcote_manager import get_clearcote_executable  # noqa: E402
from engine.explore_orchestrator import _parse_html, rank_page_links  # noqa: E402
from engine.choice_presses import pressed_elements  # noqa: E402
from tests.local_site import serve  # noqa: E402

# menu(label, inside): a button that draws what is behind it a moment later, in place of its neighbour's.
SCRIPT = """<div id="root"></div><script>
const told = (what) => fetch('/pressed?' + encodeURIComponent(what));
const el = (tag, text, more) => Object.assign(document.createElement(tag), {textContent: text}, more || {});
function menu(into, label, inside, late) {
  const b = el('button', label); b.setAttribute('aria-expanded', 'false'); into.append(b);
  b.onclick = () => { told(label); into.querySelectorAll(':scope > .open').forEach((o) => o.remove());
    const box = el('div', '', {className: 'open'}); into.append(box); setTimeout(() => inside(box), late || 200); };
}
const link = (into, url, text) => into.append(el('a', text, {href: url}));
const root = document.getElementById('root');
"""
PAGES = {
    "/nested": SCRIPT + """
for (const v of ['2.1', '2.0']) menu(root, 'Versión ' + v, (box) => {
  for (const host of ['Gofile', 'Mega']) menu(box, host, (inner) =>
    link(inner, host === 'Mega' ? 'https://mega.nz/file/v' + v.replace('.', '') + '#k' : 'https://gofile.io/d/v' + v.replace('.', ''), 'Enlace'));
  for (const bad of ['Gofile Premium', 'Iniciar sesión']) menu(box, bad, () => {});
  const off = el('button', 'Mediafire', {disabled: true, onclick: () => told('disabled')}); box.append(off); });
menu(root, 'Donadores 9.9', () => {}); </script>""",
    "/leaves": """<button onclick="location.href='https://gofile.io/d/left1'">Gofile</button>
      <button onclick="window.open('https://www.mediafire.com/file/left2/a.zip/file'); ">MediaFire</button>
      <button onclick="window.open('https://ads.example.test/win')">Mega</button>""",
    "/deep": SCRIPT + """menu(root, 'バージョン 1.1', (a) => menu(a, '日本語', (b) => menu(b, 'ミラー', (c) => {
      link(c, 'https://gofile.io/d/deep3', 'Gofile'); menu(c, 'さらに', (d) => link(d, 'https://gofile.io/d/deep4', 'Gofile')); })));</script>""",
    "/endless": SCRIPT + "for (let i = 0; i < 40; i++) menu(root, 'v1.' + i, (box) => {}, 1);</script>",
}


class _Site(BaseHTTPRequestHandler):
    asked: list[str] = []

    def do_GET(self):  # noqa: N802
        type(self).asked.append(self.path)
        body = PAGES.get(self.path, "").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<html><title>Some Game</title><body>" + body + b"</body></html>")

    def log_message(self, *_args):
        pass


@unittest.skipIf(get_clearcote_executable() is None or not get_clearcote_executable().exists(), "Clearcote is needed")
class PressTests(unittest.TestCase):
    def setUp(self):
        from engine.browser_solver import set_ad_blocker
        set_ad_blocker(lambda: None)
        _Site.asked = []
        self.site = serve(self, _Site)

    def press(self, path):
        from engine.browser_solver import solver_daemon
        return {c.url: c for c in press_choices(solver_daemon.render_page_sync, self.site + path)}

    def test_versions_with_hosts_behind_them(self):
        got = self.press("/nested")
        self.assertEqual({"https://gofile.io/d/v21", "https://gofile.io/d/v20", "https://mega.nz/file/v21#k", "https://mega.nz/file/v20#k"}, set(got))
        self.assertEqual(("Versión 2.0", "Mega"), got["https://mega.nz/file/v20#k"].path)
        pressed = " ".join(path for path in _Site.asked if path.startswith("/pressed"))
        for never in ("Premium", "Iniciar", "Donadores", "disabled"):
            self.assertNotIn(never, pressed)
        html = "<html><title>Some Game</title><body><button>Versión 2.1</button></body></html>"
        cleaner = _parse_html(html, self.site)
        cleaner.elements.extend(pressed_elements(list(got.values())))
        items = rank_page_links(cleaner, html, self.site, contextual=True, pressed=list(got.values()))[0]
        self.assertEqual(4, sum(item.score >= 70 and "Versión" in item.text for item in items), [(i.text, i.score) for i in items])
        self.assertTrue(items[0].is_best and "v21" in items[0].target_url)

    def test_explore_lists_what_the_presses_brought(self):
        from engine.browser_solver import solver_daemon
        from engine.explore_orchestrator import orchestrate_explore
        got = orchestrate_explore(self.site + "/nested", solver_daemon=solver_daemon)
        first = got["elements"][0]
        self.assertEqual(("https://gofile.io/d/v21", True), (first["target_url"], first["is_best"]), got["elements"][:4])
        self.assertEqual(4, sum(e["score"] >= 70 for e in got["elements"]))

    def test_addresses_are_noted_and_not_visited(self):
        got = self.press("/leaves")
        self.assertEqual({"https://gofile.io/d/left1", "https://www.mediafire.com/file/left2/a.zip/file"}, set(got))

    def test_three_levels_and_no_more(self):
        got = self.press("/deep")
        self.assertEqual(["https://gofile.io/d/deep3"], list(got))

    def test_presses_and_time_are_limited(self):
        from engine.browser_solver import solver_daemon
        for seconds, most in ((20.0, MAX_PRESSES), (2.0, 6)):
            visit, started = ChoicePresses(seconds), time.monotonic()
            solver_daemon.render_page_sync(self.site + "/endless", visit=visit)
            self.assertGreater(visit.recorded["presses"], 0)
            self.assertLessEqual(visit.recorded["presses"], most)
            self.assertLess(time.monotonic() - started, seconds + 25)


if __name__ == "__main__":
    unittest.main()
