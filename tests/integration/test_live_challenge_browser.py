"""In a real browser: the picture the user sees and the place the app clicks are the same place."""
from __future__ import annotations

import asyncio
import unittest

from engine import live_challenge as lc
from engine.browser_solver import BrowserSolver
from engine.captcha import CaptchaManager
from engine.clearcote_manager import get_clearcote_executable

# an instruction, a picture drawn by the site and shown smaller than it is,
# a wrong click that loads another picture after a dimmed moment, and links once it is right.
PAGE = """<html><body style="margin:0;height:2400px"><div style="height:1100px"></div>
<div id="modal"><div id="check" style="width:420px;margin-left:37px"><p>Click inside the orange circle with a gap.</p>
<img id="picture" style="width:300px;height:105px;display:block"></div></div>
<p id="clock"></p><script>
  const spots = [[60, 40], [330, 90], [200, 70]]; let turn = 0; window.presses = [];
  const picture = document.getElementById('picture');
  function draw() {
    const c = document.createElement('canvas'); c.width = 400; c.height = 140; const x = c.getContext('2d');
    x.fillStyle = '#dde'; x.fillRect(0, 0, 400, 140); x.strokeStyle = 'orange'; x.lineWidth = 6;
    x.beginPath(); x.arc(...spots[turn % 3], 18, 0.6, 6.2); x.stroke(); picture.src = c.toDataURL(); }
  picture.onclick = (e) => {
    const r = picture.getBoundingClientRect(), X = (e.clientX - r.left) * 400 / r.width, Y = (e.clientY - r.top) * 140 / r.height;
    const [cx, cy] = spots[turn % 3]; presses.push([Math.round(X), Math.round(Y), e.isTrusted]); picture.style.opacity = 0.6;
    setTimeout(() => { picture.style.opacity = 1;
      if (Math.hypot(X - cx, Y - cy) < 12) document.getElementById('modal').innerHTML = '<a href="/file.zip">Download</a>';
      else { turn++; draw(); } }, 500); };
  window.next = () => { turn++; draw(); }; draw();
</script></body></html>"""

# Finds the circle in the picture the app shows, the way an eye would.
FIND = """async (data) => { const b = await createImageBitmap(await (await fetch(data)).blob());
  const c = new OffscreenCanvas(b.width, b.height), x = c.getContext('2d'); x.drawImage(b, 0, 0);
  const d = x.getImageData(0, 0, b.width, b.height).data; let n = 0, sx = 0, sy = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i] > 230 && d[i + 1] > 140 && d[i + 1] < 190 && d[i + 2] < 60) {
    n++; sx += (i / 4) % b.width; sy += Math.floor(i / 4 / b.width); }
  return {x: sx / n / b.width, y: sy / n / b.height}; }"""


@unittest.skipUnless(get_clearcote_executable(), "Clearcote is not installed")
class LiveChallengeBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.solver = BrowserSolver()
        cls.solver._ensure_actor_started()

    @classmethod
    def tearDownClass(cls):
        cls.solver.close()

    def visit(self, user):
        """Open the page and let `user(page, shown)` give each click; returns the outcome, the presses and the pictures."""
        manager, shown = CaptchaManager(), []

        async def answer(page):
            while True:
                await asyncio.sleep(0.05)
                active = manager.get_active_ui_challenge()
                if active and active["id"] not in [c["id"] for c in shown]:
                    shown.append(active)
                    click = await user(page, active)
                    await asyncio.to_thread(manager.solve_challenge, active["id"], {"click": click})

        async def work():
            browser, _ = await self.solver._ensure_browser()
            context = await browser.new_context(viewport={"width": 1280, "height": 720})
            try:
                page = await context.new_page()
                await page.set_content(PAGE)
                helper = asyncio.ensure_future(answer(page))
                try:
                    outcome = await lc.answer_on_page(page, page.locator("#check"))
                finally:
                    helper.cancel()
                return outcome, await page.evaluate("window.presses", isolated_context=False), shown
            finally:
                await context.close()

        with lc.person_present(manager):
            future = asyncio.run_coroutine_threadsafe(work(), self.solver._loop)
        return future.result(timeout=60)

    @staticmethod
    async def right(page, active):
        return await page.evaluate(FIND, active["params"]["image_data"])

    def test_the_click_lands_in_the_circle(self):
        outcome, presses, shown = self.visit(self.right)
        self.assertEqual((outcome, len(presses), len(shown)), ("answered", 1, 1))
        self.assertLess(abs(presses[0][0] - 60) + abs(presses[0][1] - 40), 6, presses)
        self.assertTrue(presses[0][2], "the page saw a scripted click, not a mouse")

    def test_a_wrong_click_brings_the_next_picture(self):
        # On the picture (300 of the 420 px are the picture), but not in the circle.
        async def wrong_first(page, active):
            return {"x": 0.6, "y": 0.9} if active["params"]["notice"] is None else await self.right(page, active)

        outcome, presses, shown = self.visit(wrong_first)
        self.assertEqual((outcome, len(presses), [c["params"]["notice"] for c in shown]), ("answered", 2, [None, "again"]))

    def test_a_picture_that_changed_meanwhile_is_not_clicked(self):
        async def slow_first(page, active):
            click = await self.right(page, active)
            if active["params"]["notice"] is None:
                await page.evaluate("window.next()", isolated_context=False)
                await asyncio.sleep(0.3)
            return click

        outcome, presses, shown = self.visit(slow_first)
        self.assertEqual((outcome, len(presses), [c["params"]["notice"] for c in shown]), ("answered", 1, [None, "changed"]))


if __name__ == "__main__":
    unittest.main()
