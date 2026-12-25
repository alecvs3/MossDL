"""Sections of a page that open after their own check or password."""
import asyncio
import unittest
from unittest import mock

from engine import explore_locked, locked_section
from engine.element_scorer import MatrixElement
from engine.explore_locked import locked_rows, open_section
from engine.locked_section import SectionVisit, address_of, locked_sections, new_links_only, split_address

PAGE = "https://films.example/movies/one/"
CHECK = '<div class="cf-turnstile" data-sitekey="0xKEY"><input type="hidden" name="cf-turnstile-response"></div>'
LOCK = ('<div class="{box}" id="ps-1"><form class="turnstile-form" method="post"><h4>Hidden links</h4>'
        '<p>Solve the captcha/enter password to unlock the links.</p>{field}<button type="submit">Click to unlock links.</button></form></div>')


def body(inner: str) -> str:
    return f"<html><body><main><p>About the film</p>{inner}<a href='/other'>Other</a></main></body></html>"


class Detection(unittest.TestCase):
    def test_a_section_behind_a_check(self):
        for box, known in (("passster-form", True), ("locker", False)):
            section, = locked_sections(body(LOCK.format(box=box, field=CHECK)))
            self.assertEqual((section.key, section.heading, section.password, section.known), ("1:Hidden links", "Hidden links", False, known))

    def test_the_row_says_what_it_needs(self):
        row, = locked_rows(body(LOCK.format(box="passster-form", field=CHECK)), PAGE)
        self.assertEqual((row.text, row.followable, split_address(row.target_url)), ("Hidden links (locked, opens after a check)", True, (PAGE, "1:Hidden links")))
        row, = locked_rows(body(LOCK.format(box="passster-form", field='<input type="password" name="pw">')), PAGE)
        self.assertEqual((row.text, row.followable), ("Hidden links (locked, needs a password)", False))
        self.assertIn("needs a password", row.unfollowable_reason)

    def test_two_sections_with_one_heading_keep_apart(self):
        twice = LOCK.format(box="passster-form", field=CHECK) * 2
        self.assertEqual([s.key for s in locked_sections(body(twice))], ["1:Hidden links", "2:Hidden links"])

    def test_a_protected_post(self):
        form = ('<form action="https://films.example/wp-login.php?action=postpass" class="post-password-form" method="post"><p>This content is password '
                'protected.</p><input name="post_password" id="pwbox-1" type="password"><input type="submit" value="Enter"></form>')
        section, = locked_sections(body(form))
        self.assertTrue(section.password and section.known)

    def test_other_forms(self):
        unlock = "<p>Unlock hidden links and downloads</p>"
        cases = {
            "newsletter": f'<form>{unlock}<input type="email" name="email">{CHECK}</form>',
            "newsletter with a text field": f'<form>{unlock}<input name="your-mail">{CHECK}</form>',
            "sign-in": f'<form action="/login">{unlock}<input name="username"><input type="password" name="pw"></form>',
            "comment": f'<form id="commentform">{unlock}<textarea name="comment"></textarea>{CHECK}</form>',
            "search": f'<form>{unlock}<input type="search" name="s">{CHECK}</form>',
            "a check that unlocks nothing": f"<form><p>Are you human?</p>{CHECK}<button>Continue</button></form>",
            "no check": f"<form>{unlock}<button>Show</button></form>",
        }
        for what, form in cases.items():
            with self.subTest(what):
                self.assertEqual(locked_sections(body(form)), [])

    def test_ordinary_addresses_are_not_sections(self):
        for url in (PAGE, PAGE + "#top", PAGE + "#locked=", PAGE + "#locked=me"):
            self.assertEqual(split_address(url), ("", ""))


class FakePage:
    """The page as the visit's script sees it, one state per look."""
    url = PAGE

    def __init__(self, states):
        self.states, self.pressed = states, []

    async def evaluate(self, _script, _args):
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    def locator(self, what):
        page = self

        class Found:
            first = property(lambda self: self)

            async def scroll_into_view_if_needed(self, **_):
                return None

            async def click(self, **_):
                page.pressed.append(what)
        return Found()


def state(form=True, token=False, links=("a",), inside=(), ready=True):
    return {"ready": ready, "form": form, "token": token, "links": list(links), "inside": list(inside)}


class Visit(unittest.TestCase):
    def run_visit(self, states, seconds=3.0):
        page, visit = FakePage(states), SectionVisit("1:Hidden links", seconds)

        async def no_wait(_seconds):
            return None

        with mock.patch.object(locked_section.asyncio, "sleep", no_wait), \
                mock.patch("engine.browser_solver.try_turnstile_checkbox", mock.AsyncMock(return_value=False)):
            asyncio.run(visit.finish(page))
        return visit.recorded, page.pressed

    def test_waits_for_the_answer_then_presses_its_own_button_once(self):
        seen, pressed = self.run_visit([state(), state(), state(token=True), state(token=True), state(form=False, links=("a", "b"))])
        self.assertTrue(seen["opened"])
        self.assertEqual((seen["before"], pressed), (["a"], [locked_section._BUTTON]))

    def test_nothing_is_pressed_without_an_answer(self):
        seen, pressed = self.run_visit([state()], 0.05)
        self.assertEqual((seen["found"], seen["opened"], pressed), (True, False, []))

    def test_an_advert_elsewhere_is_not_the_section_opening(self):
        seen, _ = self.run_visit([state(token=True), state(token=True, links=("a", "advert"))], 0.05)
        self.assertFalse(seen["opened"])
        seen, _ = self.run_visit([state(token=True), state(token=True, links=("a", "b"), inside=("b",))], 0.5)
        self.assertTrue(seen["opened"])


class Opening(unittest.TestCase):
    def open(self, opened, html="", may_pass=True):
        class Solver:
            def render_page_sync(self, url, *, visit, **_):
                self.url = url
                visit.recorded.update(before=["https://films.example/other"], found=True, opened=opened)
                return {"html": html, "final_url": url, "title": "One"}

        def rank(html, _url):
            return [MatrixElement(id="1", tag="a", text="Part 1", target_url="https://host.example/f/1", host="host.example", score=90, category="high_utility")] if "host.example" in html else []
        self.solver = Solver()
        return open_section(PAGE + "#locked=1%3AHidden%20links", self.solver, may_pass, rank)

    def test_lists_only_what_appeared(self):
        html = body('<a href="https://host.example/f/1">Part 1</a><a href="#cast">Cast</a>')
        self.assertNotIn("Cast", new_links_only(html, PAGE, []))
        self.assertNotIn("/other", new_links_only(html, PAGE, ["https://films.example/other"]))
        result = self.open(True, html)
        self.assertEqual((result["outcome"], result["gated"], [e["text"] for e in result["elements"]], self.solver.url), ("ok", False, ["Part 1"], PAGE))

    def test_says_why_it_stays_closed(self):
        for args, reason, gated in (((False,), locked_section.NOT_PASSED, True), ((True, body("")), locked_section.NOTHING_NEW, False),
                                    ((True, "", False), locked_section.CHECKS_OFF, True)):
            with self.subTest(reason):
                result = self.open(*args)
                self.assertEqual((result["terminal_reason"], result["gated"], result["elements"]), (reason, gated, []))
        self.assertTrue(result["verification_tried"])  # Explore must not repeat it


if __name__ == "__main__":
    unittest.main()
