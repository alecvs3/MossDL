"""A check no solver knows is shown to the user, and their click is pressed at the same place on the page."""
import asyncio
import concurrent.futures
import contextlib
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from engine import live_challenge as lc
from engine.captcha import CaptchaManager

BOX = {"x": 100, "y": 50, "width": 400, "height": 140}


class Site:
    """A page and its check. `frames` are what the picture shows; a click calls `on_click`."""

    def __init__(self, on_click=lambda site: site.solve()):
        self.url = "https://site.invalid/file"
        self.picture, self.text, self.visible, self.box = b"one", "Tap inside the yellow circle 30", True, dict(BOX)
        self.clicks, self.on_click = [], on_click
        self.mouse = SimpleNamespace(click=self._click)

    def solve(self):
        self.visible = False

    async def _click(self, x, y):
        self.clicks.append((round(x), round(y)))
        self.on_click(self)

    async def is_visible(self): return self.visible
    async def screenshot(self, **_): return self.picture
    async def bounding_box(self, **_kwargs): return dict(self.box)
    async def inner_text(self, **_): return self.text
    async def evaluate(self, _script, args): return args[0] != args[1]


class LiveChallengeTests(unittest.TestCase):
    def setUp(self):
        self.manager = CaptchaManager()
        self.shown = []
        for name, value in (("POLL", 0.01), ("REACT_SECONDS", 0.2)):
            patcher = mock.patch.object(lc, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, site, *answers, seconds=60.0, **kwargs):
        """Run the check; each answer is a click share, or a function given the manager and the challenge."""
        stop = threading.Event()

        def user():
            left = list(answers)
            while not stop.is_set() and left:
                active = self.manager.get_active_ui_challenge()
                if active and active["id"] not in [c["id"] for c in self.shown]:
                    self.shown.append(active)
                    answer = left.pop(0)
                    if callable(answer):
                        answer(active)
                    else:
                        self.manager.solve_challenge(active["id"], {"click": {"x": answer[0], "y": answer[1]}})
                stop.wait(0.01)

        thread = threading.Thread(target=user, daemon=True)
        with lc.person_present(self.manager, seconds) as person:
            self.person = person
            thread.start()
            try:
                return asyncio.run(asyncio.wait_for(lc.answer_on_page(site, site, **kwargs), 20))
            finally:
                stop.set()
                thread.join(2)
                self.assertFalse(lc._waiting.locked())
                self.assertEqual(self.manager.list_pending_challenges(), [], "a picture stayed on the screen")

    def skip(self, active):
        self.manager.skip_challenge(active["id"])

    def test_a_click_lands_on_the_same_place_whatever_size_the_picture_had(self):
        for box, share, expected in ((BOX, (0.5, 0.5), (300, 120)), (BOX, (0.25, 0.1), (200, 64)),
                                     ({"x": 10, "y": 20, "width": 200, "height": 70}, (0.25, 0.1), (60, 27)),
                                     (BOX, (0, 0), (101, 51)), (BOX, (1, 1), (499, 189))):
            with self.subTest(box=box, share=share):
                site = Site()
                site.box = dict(box)
                self.assertEqual(self.ask(site, share), "answered")
                self.assertEqual(site.clicks, [expected])

    def test_the_picture_says_what_the_site_asks(self):
        self.ask(Site(), (0.5, 0.5))
        self.assertEqual(self.shown[0]["captcha_type"], "positional_click")
        self.assertEqual(self.shown[0]["params"]["instruction"], "Tap inside the yellow circle 30")
        self.assertTrue(self.shown[0]["params"]["image_data"].startswith("data:image/png;base64,"))

    def test_a_click_outside_the_picture_or_without_a_place_is_not_pressed(self):
        for answer in ((1.2, 0.5), (float("nan"), 0.5)):
            site = Site()
            self.assertEqual(self.ask(site, answer), "cancelled")
            self.assertEqual(site.clicks, [])

    def test_a_click_on_an_old_picture_is_refused_and_the_new_one_is_shown(self):
        for change in ({"picture": b"two"}, {"text": "Tap inside the red circle"}, {"box": {**BOX, "width": 300}}):
            with self.subTest(change):
                self.shown.clear()
                site = Site()

                def late(active):
                    vars(site).update(change)
                    self.manager.solve_challenge(active["id"], {"click": {"x": 0.1, "y": 0.1}})

                self.assertEqual(self.ask(site, late, (0.5, 0.5)), "answered")
                self.assertEqual(len(site.clicks), 1)
                self.assertEqual([c["params"]["notice"] for c in self.shown], [None, "changed"])
                self.assertEqual(self.manager.get_challenge(self.shown[0]["id"]).status, "skipped")

    def test_a_countdown_beside_the_picture_does_not_refuse_the_click(self):
        site = Site()

        def late(active):
            site.text = "Tap inside the yellow circle 12"
            self.manager.solve_challenge(active["id"], {"click": {"x": 0.5, "y": 0.5}})

        self.assertEqual(self.ask(site, late), "answered")
        self.assertEqual(len(self.shown), 1)

    def test_a_check_that_never_keeps_still_ends(self):
        site = Site()

        def late(active):
            site.picture += b"x"
            self.manager.solve_challenge(active["id"], {"click": {"x": 0.1, "y": 0.1}})

        self.assertEqual(self.ask(site, late, late, late), "unavailable")
        self.assertEqual(site.clicks, [])

    def test_when_the_site_asks_again_the_next_picture_is_shown(self):
        def again(site):
            if len(site.clicks) == 1:
                site.picture = b"two"
            else:
                site.solve()

        self.assertEqual(self.ask(Site(again), (0.1, 0.1), (0.9, 0.9)), "answered")
        self.assertEqual([c["params"]["notice"] for c in self.shown], [None, "again"])
        self.assertEqual([str(getattr(self.manager.get_challenge(c["id"]).status, "value", "")) for c in self.shown], ["failed", "solved"])

    def test_the_callers_own_sign_decides_when_it_is_cleared(self):
        site = Site(on_click=lambda site: setattr(site, "done", True))

        async def cleared():
            return getattr(site, "done", False)

        self.assertEqual(self.ask(site, (0.5, 0.5), cleared=cleared), "answered")

    def test_skipping_ends_it_and_is_not_asked_again(self):
        site = Site()
        self.assertEqual(self.ask(site, self.skip), "cancelled")
        self.assertEqual((site.clicks, self.person.gave_up), ([], "cancelled"))

    def test_the_users_time_is_limited(self):
        with mock.patch.object(lc, "MIN_SECONDS", 0.1):
            self.assertEqual(self.ask(Site(), seconds=1.0), "timed_out")

    def test_the_general_auto_skip_does_not_cut_the_shown_time_short(self):
        saved = {"captcha_ui_preferences": {"captchaAutoSkip": True, "captchaAutoSkipSecs": 1}}
        self.manager.store = SimpleNamespace(get_setting=lambda key, default=None: saved.get(key, default))

        def slowly(active):
            time.sleep(1.5)
            self.manager.solve_challenge(active["id"], {"click": {"x": 0.5, "y": 0.5}})

        self.assertEqual(self.ask(Site(), slowly), "answered")

    def test_a_request_that_ends_takes_the_picture_away(self):
        async def ended():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(lc.answer_on_page(Site(), page), 0.4)

        page = Site()
        with lc.person_present(self.manager):
            asyncio.run(ended())
        self.assertEqual(self.manager.list_pending_challenges(), [])
        self.assertFalse(lc._waiting.locked())

    def test_nobody_is_asked_without_an_app_or_while_another_check_waits(self):
        self.assertFalse(lc.can_ask())
        self.assertEqual(asyncio.run(lc.answer_on_page(Site(), Site())), "unavailable")
        with lc.person_present(self.manager), lc._waiting:
            self.assertFalse(lc.can_ask())
            self.assertEqual(asyncio.run(lc.answer_on_page(Site(), Site())), "unavailable")

    def test_thinking_does_not_count_against_the_limit_of_the_request(self):
        with lc.person_present(self.manager) as person, concurrent.futures.ThreadPoolExecutor(1) as pool:
            def work():
                with person.thinking():
                    time.sleep(0.5)
                return "file"

            self.assertEqual(lc.result_within(pool.submit(work), 0.2), "file")
            started = time.monotonic()
            with self.assertRaises(concurrent.futures.TimeoutError):
                lc.result_within(pool.submit(time.sleep, 0.8), 0.2)
            self.assertLess(time.monotonic() - started, 0.6)


if __name__ == "__main__":
    unittest.main()
