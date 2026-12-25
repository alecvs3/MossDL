"""Recognising the picture check a site draws itself, and nothing that merely looks like one."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from engine import button_follower, dialog_challenge
from engine.button_follower import _match_wait_kind, _wait_countdown, pick
from engine.dialog_challenge import find_picture_challenge
from engine.page_dialog import check_passes_itself
from tests.unit.test_button_follower_v2 import _MockPage, _cand
from tests.unit.test_follow_dialogs import PAGE, button, run

CHECK = {"picture": True, "named": True, "instruction": "Click inside the orange circle with a gap.", "link": False,
       "typed": False, "service": False, "area": "#captcha_links > div:nth-of-type(1)"}
_SITE = "/".join(PAGE.split("/")[:3])
PARTS = [f"https://ddownload.com/part{n}abcdefgh" for n in (1, 2, 3)]


class SignTests(unittest.TestCase):
    def find(self, asked=True, **changes):
        page = Mock(url=PAGE)
        page.evaluate = AsyncMock(return_value={**CHECK, **changes})
        with patch.object(dialog_challenge.telemetry_bus, "record") as record:
            return asyncio.run(find_picture_challenge(page, asked=asked)), [c.kwargs for c in record.call_args_list]

    def test_the_real_one_is_found_with_its_signs_logged(self):
        found, logs = self.find()
        self.assertEqual((found.area, found.instruction), (CHECK["area"], CHECK["instruction"]))
        self.assertEqual(len(logs[0]["context"]["signs"]), 6)
        self.assertIsNotNone(self.find(named=False)[0], "the wording alone, with every other sign")
        self.assertIsNotNone(self.find(instruction="")[0], "the names alone, with every other sign")

    def test_any_missing_sign_means_no_and_is_logged(self):
        for label, asked, changes in (
            ("opened by our press", False, {}), ("a picture that can be clicked", True, {"picture": False}),
            ("no link yet", True, {"link": True}), ("no code to type", True, {"typed": True}),
            ("not a known service", True, {"service": True}),
            ("asks for a click in it, or is named a check", True, {"named": False, "instruction": ""}),
        ):
            found, logs = self.find(asked, **changes)
            self.assertIsNone(found, label)
            self.assertEqual(logs[0]["context"]["missing"], [label])

    def test_no_dialog_is_silent(self):
        page = Mock(url=PAGE)
        page.evaluate = AsyncMock(return_value=None)
        self.assertIsNone(asyncio.run(find_picture_challenge(page, asked=True)))


class FollowTests(unittest.TestCase):
    def follow(self, outcome):
        other = _cand(1, "Moon.Miner.Deluxe.Edition Download", _SITE + "/en/game/24643-moon-miner")
        close = button(9, "Close window")
        state = {"open": False}

        async def click(page, index):
            page.pressed.append(index)
            state["open"] = True
            page._pages_map[PAGE] = [{**other, "behind": True}, close]

        async def signs(script, *args):
            return (dict(CHECK) if state["open"] else None) if script == dialog_challenge._SIGNS else await evaluate(script, *args)

        async def answer(page, _challenge):
            if outcome == "answered":
                state["open"] = False
                page._pages_map[PAGE] = [{**other, "behind": True}, close,
                                         *(_cand(20 + n, f"Download part {n}", url) for n, url in enumerate(PARTS, 1))]
            return outcome

        page = _MockPage(PAGE, pages_map={PAGE: [other, button(2, "ddownload")]}, click_handler=click)
        page.pressed, evaluate = [], page.evaluate
        page.evaluate = signs
        with patch.object(button_follower, "answer_picture_challenge", answer):
            known = Mock()
            known.provider_for.side_effect = lambda url: "ddownload" if "ddownload.com" in url else "generic"
            return run(page, {"tag": "button", "text": "ddownload"}, known), page.pressed

    def test_unanswered_it_stops_and_says_which_kind(self):
        result, pressed = self.follow("unavailable")
        self.assertEqual((result.captcha, result.outcome, pressed), (True, "picture_captcha", [2]))
        self.assertTrue(result.to_dict()["verification_tried"], "no solver knows this check")
        self.assertIn("orange circle with a gap", result.error)
        self.assertIn("skipped", self.follow("cancelled")[0].error)

    def test_answered_it_hands_every_part_to_the_plugin(self):
        result, pressed = self.follow("answered")
        self.assertEqual((result.plugin_provider, result.links, pressed), ("ddownload", PARTS, [2]))
        self.assertFalse(result.captcha)


class SelfPassingCheckTests(unittest.TestCase):
    def passes(self, *seen):
        page = Mock(url=PAGE)
        page.evaluate = AsyncMock(side_effect=[*seen, *["empty"] * 50])
        return asyncio.run(check_passes_itself(page, max_wait=0.05, poll=0.01))

    def test_only_a_filled_in_answer_counts(self):
        self.assertTrue(self.passes("empty", "empty", "filled"))
        self.assertFalse(self.passes("empty"), "nobody answered in time")
        self.assertFalse(self.passes(""), "another kind of CAPTCHA is left to its own path")


class PageTests(unittest.TestCase):
    def test_another_release_is_never_the_answer_to_a_press(self):
        other = _cand(1, "Moon.Miner Download", _SITE + "/en/game/24643-moon-miner")
        host = _cand(2, "Download", _SITE + "/files/a.zip")
        there = button_follower._other_pages([other, host], PAGE)
        self.assertEqual(there, {other["href"]})
        self.assertIsNone(pick([other], PAGE, set(), set(), there_before=there)[0])
        self.assertIsNotNone(pick([other], PAGE, set(), set())[0])

    def test_how_fast_the_page_loaded_is_not_a_countdown(self):
        self.assertIsNone(_match_wait_kind("games.test | load 0.009s | alpha v4"))
        self.assertEqual(_match_wait_kind("Your link appears in 10 seconds"), "countdown")

    def waited(self, texts):
        page = _MockPage(PAGE, pages_map={PAGE: [button(1, "Back")]})
        texts, evaluate = iter(texts), page.evaluate

        async def read(script, *args):
            return next(texts) if "slice(0, 20000)" in script else await evaluate(script, *args)

        page.evaluate = read
        with patch.object(button_follower, "COUNTING_GRACE", 0.03):
            asyncio.run(_wait_countdown(page, poll_interval=0.02, max_wait=5))
        return len(list(texts))

    def test_a_number_that_never_moves_is_not_waited_for(self):
        self.assertGreater(self.waited(["Record: 45 seconds"] * 50), 40)

    def test_a_number_that_moves_is(self):
        self.assertEqual(self.waited([*(f"Ready in {n} seconds" for n in range(10, 0, -1)), "Ready"]), 0)


if __name__ == "__main__":
    unittest.main()
