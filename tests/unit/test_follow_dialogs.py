"""Following a Download button through the dialogs, source lists and adverts a site puts around it (host.test)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from engine import button_follower
from engine.button_follower import _match_hint, _probe, follow, pick
from engine.page_dialog import _ADVERT_BOX, _CLOSE, _LOOK, dismiss_interruption
from tests.unit.test_button_follower_v2 import _MockContext, _MockDownload, _MockPage, _cand

PAGE = "https://games.test/game/star-kart"
HOST = "https://filehost.test/f/abc"
NOTICE = {"text": "We are moving to ChatApp", "control": "Dismiss"}


def button(index, text, **extra):
    return {**_cand(index, text, tag="button", classes=[f"c{index}"]), **extra}


def source(index, text, checked=False, **extra):
    return button(index, text, role="radio", aria_checked=str(checked).lower(), **extra)


def controls(*, chosen="host.test", behind=False):
    return [button(1, "Download · 670 MB First press is an ad!", behind=behind),
            *(source(i, name, name == chosen, behind=behind) for i, name in enumerate(("host.test", "VikingFile", "Mocha"), 2))]


def dialog(download):
    """The dialog as the site draws it: the download, the arrow beside it that lists sources, and other links."""
    return [button(20, "Close"), _cand(21, "Install with Desktop", "https://games.test/desktop"), download,
            button(23, "Download from", aria_haspopup="listbox", aria_expanded="false", area=900.0),
            button(24, "Other versions (1)")]


class _Site(_MockPage):
    """A page whose dialogs, advert boxes and notices are set by the test."""

    def __init__(self, cands, click, **kwargs):
        super().__init__(PAGE, pages_map={PAGE: cands}, click_handler=click, **kwargs)
        self.notice, self.advert, self.said = None, False, []

    def show(self, *cands):
        self._pages_map[self.url] = list(cands)

    async def evaluate(self, script, arg=None):
        if script == _CLOSE:
            state = self.notice
            if arg and state:
                self.notice = None
                self.show(*({**c, "behind": False} for c in self._pages_map[PAGE] if c["index"] < 90))
            return state
        if script == _LOOK:
            return self.said.pop(0) if self.said else {"dialog_text": "", "has_link": False}
        return await super().evaluate(script, arg)

    def locator(self, selector):
        page, found = self, super().locator(selector)
        press = found.evaluate

        async def evaluate(script, *args):
            return ("<div></div>" if page.advert else "") if script == _ADVERT_BOX else await press(script, *args)

        found.evaluate = evaluate
        return found


def run(page, hint, plugins=None):
    page._load_event = asyncio.Event()
    with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
        return asyncio.run(follow(page, PAGE, button_hint=hint, plugins=plugins))


def plugins():
    known = Mock()
    known.provider_for.side_effect = lambda url: "filehost" if "filehost.test" in url else "generic"
    return known


class PickTests(unittest.TestCase):
    def test_the_download_beats_the_arrow_beside_it_and_the_page_behind(self):
        cands = [*controls(behind=True), *dialog(button(22, "Download First press is an ad!"))]
        best, rejected = pick(cands, PAGE, set(), set())
        self.assertEqual(best["index"], 22)
        reasons = {r["text"]: r["reason"] for r in rejected}
        self.assertEqual(reasons["VikingFile"], "behind an open dialog")
        self.assertIn("only chooses a source", reasons["Download from"])

    def test_a_source_list_is_still_opened_when_it_is_the_only_way(self):
        only = button(1, "Download", aria_haspopup="menu", aria_expanded="false")
        self.assertIs(pick([only, button(2, "Back")], PAGE, set(), set())[0], only)

    def test_a_chosen_source_is_not_pressed_again(self):
        rejected = pick([source(1, "VikingFile", True)], PAGE, set(), set())[1]
        self.assertEqual(rejected[0]["reason"], "source already chosen")

    def test_the_chosen_control_does_not_match_behind_a_dialog(self):
        self.assertIsNone(_match_hint(controls(behind=True), {"tag": "button", "text": "VikingFile"}, set(), set()))


class FollowTests(unittest.TestCase):
    def test_choosing_a_source_then_downloads_from_it(self):
        async def click(page, index):
            if index == 3:
                page.show(*controls(chosen="VikingFile"))
            elif index == 1:
                page.show(*({**c, "behind": True} for c in controls(chosen="VikingFile")),
                          *dialog(_cand(22, "Download from VikingFile", "https://games.test/api/go/2580/1")))
            elif index == 22:
                # The host forwards to another domain of its own, which no plugin knows.
                for url in ("https://games.test/api/go/2580/1", HOST, "https://f1lehost.test/f/abc"):
                    page.emit("request", Mock(url=url, frame=page.main_frame, is_navigation_request=lambda: True))
                page.url = "https://f1lehost.test/f/abc"

        page = _Site(controls(), click)
        result = run(page, {"tag": "button", "text": "VikingFile"}, plugins())
        self.assertEqual((result.plugin_provider, result.final_url), ("filehost", HOST))
        self.assertEqual(len(page.locator_clicked_selectors), 3)

    def test_a_source_drawn_after_loading_is_waited_for(self):
        page = _Site([button(0, "Back")], None)
        asyncio.run(self._late(page))

    async def _late(self, page):
        asyncio.get_running_loop().call_later(0.3, lambda: page.show(*controls()))
        cands = await button_follower._wait_for_hint(page, [button(0, "Back")], {"tag": "button", "text": "VikingFile"},
                                                     button_follower._CANDIDATES, poll=0.05)
        self.assertEqual(len(cands), 4)

    def test_a_notice_over_the_control_is_closed_and_the_control_pressed(self):
        async def click(page, index):
            page.pressed = index
            page.emit("download", _MockDownload("https://games.test/a.7z", "a.7z"))

        page = _Site([*controls(behind=True), button(90, "Dismiss"), button(91, "Join ChatApp")], click)
        page.notice = dict(NOTICE)
        result = run(page, {"tag": "button", "text": "Download · 670 MB First press is an ad!"})
        self.assertEqual((page.pressed, result.filename), (1, "a.7z"))

    def test_a_press_that_never_landed_is_repeated_once_the_way_is_clear(self):
        presses = []

        async def click(page, index):
            presses.append(index)
            if len(presses) == 1:
                page.notice = dict(NOTICE)
                page.show(*controls(behind=True), button(90, "Dismiss"))
                raise RuntimeError("Timeout 2000ms exceeded.\n - <div class=backdrop></div> intercepts pointer events")
            page.emit("download", _MockDownload("https://games.test/a.7z", "a.7z"))

        result = run(_Site(controls(), click), {"tag": "button", "text": "Download · 670 MB First press is an ad!"})
        self.assertEqual((presses, result.filename), ([1, 1], "a.7z"))

    def test_the_tab_an_advert_box_opens_is_never_followed_even_when_it_is_late(self):
        presses, context = [], _MockContext()
        fake = "https://prize.test/landing"
        advert = _MockPage(fake, context=context, pages_map={fake: [_cand(0, "Download Your File", fake + "/setup.zip")]})

        async def click(page, index):
            presses.append(index)
            if len(presses) == 1:
                page.show(*controls(), button(30, "Something wrong?"))
                page.advert = False
            else:
                context.emit("page", advert)
                await asyncio.sleep(0.1)
                page.emit("download", _MockDownload("https://games.test/a.7z", "a.7z"))

        page = _Site(controls(), click, context=context)
        page.advert = True
        result = run(page, {"tag": "button", "text": "Download · 670 MB First press is an ad!"})
        self.assertEqual((presses, result.direct_url), ([1, 1], "https://games.test/a.7z"))
        self.assertTrue(advert.closed)

    def test_a_dialog_that_checks_the_browser_itself_is_given_time(self):
        async def click(page, _index):
            page._shadow_captcha = True
            page.said = [{"dialog_text": "Checking this browser before the download starts.", "has_link": False}] * 3
            asyncio.get_running_loop().call_later(
                2.5, lambda: page.emit("download", _MockDownload("https://games.test/a.7z", "a.7z")))

        result = run(_Site(controls(), click), {"tag": "button", "text": "Download · 670 MB First press is an ad!"})
        self.assertEqual((result.captcha, result.filename), (False, "a.7z"))

    def test_a_failed_check_of_an_address_leaves_it_to_the_browser(self):
        page = _MockPage(PAGE)
        with patch("engine.http_client.request", side_effect=OSError("refused")):
            self.assertIsNone(asyncio.run(_probe(page, Mock(url=PAGE, headers={}))))


class DismissTests(unittest.TestCase):
    def close(self, state, unasked=False):
        page = _Site(controls(), None)
        page.notice = state
        return asyncio.run(dismiss_interruption(page, unasked=unasked, poll=0.01, max_wait=0.05)), page.notice

    def test_only_unrelated_dialogs_are_closed(self):
        self.assertEqual(self.close(dict(NOTICE)), (True, None))
        for text in ("Download Star Kart", "Preparing...", "Choose a mirror", "Verify you are human"):
            self.assertFalse(self.close({"text": text, "control": "Close"})[0], text)
        self.assertTrue(self.close({"text": "Download our new app!", "control": "No thanks"}, unasked=True)[0])
        self.assertFalse(self.close({"text": "Subscribe", "control": ""}, unasked=True)[0])


if __name__ == "__main__":
    unittest.main()
