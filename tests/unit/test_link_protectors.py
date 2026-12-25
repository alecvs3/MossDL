"""Filecrypt containers and Keeplinks packages open to their files, not to the adverts around them."""
from __future__ import annotations

import asyncio
import base64
import io
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from Crypto.Cipher import AES

from engine import link_protectors as lp
from engine.captcha import CaptchaManager
from engine.explore_captcha import ask_for_code, run_with_verification
from engine.explore_auth import ExploreAuth
from engine.explore_orchestrator import orchestrate_explore
from engine.filecrypt_visit import FilecryptVisit
from engine.service import EngineService

FC = "https://filecrypt.cc/Container/ABCDEF1234.html"
KL = "https://www.keeplinks.org/p55/abc123def4567"
KEY = b"4533908338385445"


def cnl_call(urls: list[str]) -> str:
    raw = "\n".join(urls).encode()
    raw += b"\0" * (-len(raw) % 16)
    data = base64.b64encode(AES.new(KEY, AES.MODE_CBC, KEY).encrypt(raw)).decode()
    return f"""<form onsubmit="try {{ CNLPOP('588A', '{KEY.hex()}', '{data}', 'x'); }} catch(e){{}}"></form>"""


def fc_row(name: str, link: str, state: str = "online") -> str:
    return (f'<tr><td class="status"><i class="{state} small"></i></td><td title="{name}">{name}<span>'
            f'<a href="http://megaup.net" class="external_link">megaup.net</a></span></td><td>1.5 GB</td>'
            f'<td><a href="/Link/{link}.html" class="button download"></a></td></tr>')


def kl_row(name: str, code: str, state: str = "lgl-on") -> str:
    return (f'<div class="lgl-r"><i class="lgl-d {state}"></i><span class="lgl-nm"><b>{name}</b><small>datanodes.to</small></span>'
            f'<span class="lgl-sz">10.00 GB</span><a class="lgl-ob" href="https://www.keeplinks.org/go/{code}.html">Open</a></div>')


AD = '<a href="https://ddownload.com/free1.html">Download</a>'
KL_OPEN = f"<title>Example Set - keeplinks.org</title>{AD}{kl_row('Example.part2.rar', 'two')}{kl_row('Example.part1.rar', 'one')}"
KL_CODE = ('<form id="frmprotect"><input type="hidden" name="captchatype" value="Cool"><input type="hidden" name="hiddenpwd" value="">'
           '<input type="submit" name="hbtncheck"><img src="/coolcaptcha/captcha.php"><input type="text" name="captcha_cool"></form>' + AD)
GO = {"one": "https://datanodes.to/aaa/Example.part1.rar", "two": "https://datanodes.to/bbb/Example.part2.rar"}


class FakeSite:
    """Stands in for keeplinks.org: `pages` are the answers to the form posts, in order."""

    def __init__(self, *pages: str) -> None:
        self.pages, self.posts = list(pages), []

    def open(self, request, timeout=None):
        headers = Message()
        path = urllib.parse.urlsplit(request.full_url).path
        if path.startswith("/go/"):
            headers["Location"] = GO.get(path[4:-5], "")
            raise urllib.error.HTTPError(request.full_url, 302, "Found", headers, None)
        body = b"jpeg"
        headers["Content-Type"] = "image/jpeg"
        if request.data is not None:
            self.posts.append(dict(urllib.parse.parse_qsl(request.data.decode(), keep_blank_values=True)))
            body, headers = self.pages.pop(0).encode(), Message()
            headers["Content-Type"] = "text/html"
        response = io.BytesIO(body)
        response.headers = headers
        return response

    def patched(self):
        return patch.object(lp.route_http, "opener", lambda *a, **k: self)


class Addresses(unittest.TestCase):
    def test_only_the_protected_pages_match(self):
        self.assertTrue(lp.is_filecrypt(FC))
        self.assertTrue(lp.is_keeplinks(KL))
        for url in ("https://filecrypt.cc/", "https://filecrypt.cc/Link/1.html", "https://filecrypt.cc.evil.example/Container/A.html",
                    "https://www.keeplinks.org/", "https://www.keeplinks.org/login", "https://example.com/p55/abc"):
            self.assertFalse(lp.is_filecrypt(url) or lp.is_keeplinks(url), url)


class Filecrypt(unittest.TestCase):
    def test_files_get_their_real_address_by_name(self):
        real = ["https://megaup.net/2/Example.part2.rar", "https://megaup.net/1/Example.part1.rar"]
        html = f"<table>{fc_row('Example.part1.rar', 'A')}{fc_row('Example.part2.rar', 'B', 'offline')}</table>{cnl_call(real)}"
        links = lp.filecrypt_links(html, FC)
        self.assertEqual([(x.url, x.size, x.online) for x in links],
                         [(real[1], "1.5 GB", True), (real[0], "1.5 GB", False)])

    def test_a_file_click_n_load_does_not_name_keeps_its_own_link(self):
        html = f"<table>{fc_row('Example.zip', 'A')}</table>{cnl_call(['https://megaup.net/1/Other.zip'])}"
        self.assertEqual(lp.filecrypt_links(html, FC)[0].url, "https://filecrypt.cc/Link/A.html")

    def test_unreadable_click_n_load_data_still_lists_the_files(self):
        html = f"<table>{fc_row('Example.zip', 'A')}</table>CNLPOP('x', '{KEY.hex()}', 'AAAA', 'n')"
        self.assertEqual(len(lp.filecrypt_links(html, FC)), 1)

    def test_the_check_page_lists_nothing(self):
        self.assertEqual(lp.filecrypt_links('<form id="cform"></form><a href="/Link/1">x</a><a href="/Link/AD.html">Get Premium</a>', FC), [])


class Keeplinks(unittest.TestCase):
    def test_proceed_gives_the_files_and_not_the_advert(self):
        site = FakeSite(KL_OPEN)
        with site.patched():
            result = orchestrate_explore(KL)
        self.assertEqual(site.posts, [{"showpageval": "1"}])
        self.assertEqual([e["target_url"] for e in result["elements"]], [GO["one"], GO["two"]])
        self.assertEqual([e["is_best"] for e in result["elements"]], [True, False])
        self.assertEqual({e["package_name"] for e in result["elements"]}, {"Example"})
        self.assertEqual((result["title"], result["gated"]), ("Example Set", False))

    def test_a_redirect_that_fails_keeps_the_keeplinks_address(self):
        with FakeSite(kl_row("Example.zip", "missing")).patched():
            self.assertEqual(lp.open_keeplinks(KL, "ua").links[0].url, "https://www.keeplinks.org/go/missing.html")

    def test_a_typed_code_opens_the_page(self):
        site = FakeSite(KL_CODE, KL_CODE, KL_OPEN)
        codes = iter(["wrong", "right"])
        with site.patched():
            page = lp.open_keeplinks(KL, "ua", lambda image, mime, check: check(next(codes)))
        self.assertEqual(len(page.links), 2)
        self.assertEqual([p.get("captcha_cool") for p in site.posts], [None, "wrong", "right"])
        self.assertNotIn("hbtncheck", site.posts[1])

    def test_a_skipped_code_is_asked_for_once(self):
        asked = []
        with FakeSite(KL_CODE).patched():
            page = lp.open_keeplinks(KL, "ua", lambda *a: bool(asked.append(1)))
        self.assertEqual((len(asked), page.links), (1, []))
        self.assertIn("not entered", page.problem)

    def test_a_code_nobody_can_type_is_a_gate_without_the_advert(self):
        calls = []
        with FakeSite(KL_CODE).patched():
            result = run_with_verification(SimpleNamespace(), KL, ExploreAuth(), lambda v: calls.append(v) or orchestrate_explore(KL))
        self.assertEqual((result["gate_type"], result["elements"], calls), ("captcha_gate", [], [""]))

    def test_a_password_page_says_so(self):
        with FakeSite(KL_CODE.replace('name="hiddenpwd" value=""', 'name="hiddenpwd" value="1"')).patched():
            self.assertIn("password", lp.open_keeplinks(KL, "ua", lambda *a: self.fail("asked for a code")).problem)


class TypedCode(unittest.TestCase):
    def ask(self, deadline: float, act) -> tuple[bool, list, CaptchaManager]:
        manager = CaptchaManager()
        service = SimpleNamespace(captcha=manager, _ui_settings=lambda: {"captcha": {}})
        seen, codes = [], []

        def person():
            for _ in range(200):
                if waiting := manager.get_active_ui_challenge():
                    seen.append(waiting)
                    return act(manager, waiting)
                time.sleep(0.02)
        threading.Thread(target=person, daemon=True).start()
        ok = ask_for_code(service, KL, time.monotonic() + deadline, b"jpeg", "image/jpeg", lambda c: codes.append(c) or c == "abc")
        return ok, codes, seen, manager

    def test_the_answer_from_the_captchas_page_is_submitted(self):
        ok, codes, seen, manager = self.ask(60, lambda m, c: m.solve_challenge(c["id"], {"text": "abc"}))
        self.assertEqual((ok, codes), (True, ["abc"]))
        self.assertTrue(seen[0]["params"]["image_data"].startswith("data:image/jpeg;base64,"))
        self.assertLessEqual(seen[0]["time_remaining"], 60)
        self.assertEqual(manager.get_challenge(seen[0]["id"]).status.value, "solved")

    def test_a_skipped_code_is_not_submitted(self):
        ok, codes, _seen, manager = self.ask(60, lambda m, c: m.skip_challenge(c["id"]))
        self.assertEqual((ok, codes, manager.list_pending_challenges()), (False, [], []))

    def test_no_time_left_asks_nobody(self):
        ok, codes, seen, _manager = self.ask(5, lambda m, c: None)
        self.assertEqual((ok, codes, seen), (False, [], []))


class FakeFilecrypt:
    """The browser page of one container: `leads` maps a row's code to where its link redirects."""

    def __init__(self, html: str, leads: dict[str, str], automatic: bool = False, puzzle: bool = False) -> None:
        self.puzzle = puzzle
        self.html, self.leads, self.automatic = html, leads, automatic
        self.url, self.clicks, self.followed, self.listeners = FC, [], [], []
        self.mouse = self.context = self.request = self.first = self
        self.opened = False

    def on(self, _event, listener):
        self.listeners.append(listener)

    async def add_init_script(self, script):
        self.script = script

    def locator(self, _selector):
        return self

    async def count(self):
        return self.html.count("/Link/") if self.opened else 0

    async def wait_for_selector(self, selector, **_kwargs):
        if ".cutcaptcha" in selector:
            async def body():
                return {"data": {"auto": self.automatic}}
            answer = SimpleNamespace(url="https://api.cutcaptcha.net/v1/challenge", json=body, request=SimpleNamespace(method="POST"))
            self.listeners[0](answer)
        elif not (self.automatic or self.clicks):
            raise TimeoutError
        elif self.puzzle:
            async def body():
                return {"data": {"puzzle": {"id": "p1"}}}
            self.listeners[0](SimpleNamespace(url="https://api.cutcaptcha.net/v1/pow", json=body, request=SimpleNamespace(method="POST")))
            await asyncio.sleep(60)
        else:
            self.opened = True

    async def scroll_into_view_if_needed(self, **_kwargs):
        pass

    async def bounding_box(self):
        return {"x": 600, "y": 400, "width": 370, "height": 150}

    async def move(self, *_args, **_kwargs):
        pass

    async def click(self, x, y):
        self.clicks.append((x, y))

    async def content(self):
        return self.html

    async def evaluate(self, script, arg):
        if "fetch" not in script:
            return 0
        self.followed.append(arg)
        return f"top.location.href='https://filecrypt.cc/Go/{arg.rsplit('/', 1)[-1]}'"

    async def get(self, url, **_kwargs):
        lead = self.leads.get(url.rsplit("/", 1)[-1][:-5])
        return SimpleNamespace(status=302 if lead else 200, headers={"location": lead} if lead else {})


class Visit(unittest.TestCase):
    NAMELESS = [f"https://megaup.net/u/{n}" for n in range(4)]

    def visit(self, order: list[int], automatic: bool = False):
        rows = "".join(fc_row(f"Example.part{n + 1}.rar", f"L{n}") for n in range(4))
        page = FakeFilecrypt(f"<table>{rows}</table>" + cnl_call([self.NAMELESS[n] for n in order]),
                             {f"L{n}": self.NAMELESS[n] for n in range(4)}, automatic)

        async def run():
            visit = FilecryptVisit(5)
            await visit.prepare(page)
            await visit.finish(page)
            return visit
        visit = asyncio.run(run())
        return page, [link.url for link in lp.filecrypt_links(page.html, FC, visit.targets)]

    def test_one_click_opens_the_page_and_the_order_is_confirmed_at_both_ends(self):
        page, urls = self.visit([0, 1, 2, 3])
        self.assertEqual((len(page.clicks), urls), (1, self.NAMELESS))
        self.assertEqual([u[-7:-5] for u in page.followed], ["L0", "L3"])

    def test_an_order_that_does_not_hold_is_not_used(self):
        page, urls = self.visit([1, 0, 3, 2])
        self.assertEqual(urls, self.NAMELESS)
        self.assertEqual({u[-7:-5] for u in page.followed}, {"L0", "L1", "L2", "L3"})

    def test_a_check_that_clears_itself_is_not_clicked(self):
        page, urls = self.visit([0, 1, 2, 3], automatic=True)
        self.assertEqual((page.clicks, urls), ([], self.NAMELESS))

    def test_a_puzzle_is_left_to_the_user_at_once(self):
        page = FakeFilecrypt("<table></table>", {}, puzzle=True)

        async def run():
            visit = FilecryptVisit(40)
            await visit.prepare(page)
            await asyncio.wait_for(visit.finish(page), 5)
            return visit
        self.assertEqual((asyncio.run(run()).targets, len(page.clicks)), ({}, 1))

    def test_a_check_that_never_clears_ends_quietly(self):
        page = FakeFilecrypt("<table></table>", {})

        async def run(visit):
            async def no_click(_page):
                pass
            visit._tick = no_click
            await visit.prepare(page)
            await visit.finish(page)
        asyncio.run(run(FilecryptVisit(5)))  # used to raise TypeError while logging
        self.assertEqual(page.followed, [])

    def explore(self, render, **kwargs):
        solver = SimpleNamespace(render_page_sync=render)
        return orchestrate_explore(FC, solver_daemon=solver, **kwargs)

    def test_explore_lists_the_opened_files_without_loading_the_page_twice(self):
        calls = []
        html = f"<table>{fc_row('Example.rar', 'L0')}</table>" + cnl_call(["https://megaup.net/a/Example.rar"])
        result = self.explore(lambda url, **kw: calls.append(url) or {"html": html, "title": "Example"}, pass_check=True)
        self.assertEqual((calls, result["gated"], [e["target_url"] for e in result["elements"]]),
                         ([FC], False, ["https://megaup.net/a/Example.rar"]))

    def test_a_check_that_stays_is_a_gate_and_is_not_retried(self):
        result = self.explore(lambda url, **kw: {"html": "<form id=cform></form>", "title": "Filecrypt"}, pass_check=True)
        self.assertEqual((result["gate_type"], result["verification_tried"], result["elements"]), ("captcha_gate", True, []))
        self.assertIn("did not clear", result["terminal_reason"])


class ImageCode(unittest.TestCase):
    """The background browser cannot read a picture: it used to answer "cleared", which Keeplinks got as the code."""

    def test_the_browser_never_answers_a_picture(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            service = EngineService(Path(folder))
            try:
                prefs = {"captcha": {"captchaMaster": True, "captchaAutoSolve": True, "captchaAutoSolveExplore": True}}
                codes = []

                def person():
                    for _ in range(200):
                        if waiting := service.captcha.get_active_ui_challenge():
                            time.sleep(0.3)  # long enough for the browser to have answered first
                            self.assertEqual(service.dispatch("captcha_solve", {"challenge_id": waiting["id"]})["outcome"], "text_required")
                            return service.dispatch("captcha_solve", {"challenge_id": waiting["id"], "solution": {"text": "abc"}})
                        time.sleep(0.02)
                with patch.object(service, "_ui_settings", lambda: prefs), \
                        patch("engine.browser_solver.solver_daemon.solve_challenge_sync", return_value={"success": True, "cookies": {}}) as browser:
                    threading.Thread(target=person, daemon=True).start()
                    ok = ask_for_code(service, KL, time.monotonic() + 30, b"jpeg", "image/jpeg", lambda c: codes.append(c) or c == "abc")
                self.assertEqual((ok, codes, browser.call_count), (True, ["abc"], 0))
            finally:
                service.close()


if __name__ == "__main__":
    unittest.main()
