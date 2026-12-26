"""Download choices whose links are not in the page until they are pressed: press them, and the choices behind them.

Runs only when the page has a choice like that and no good link. What to press follows from how a control is built
(it opens something) and what it names (a file host, a version, a size), never from a site or a language. Limits: three
levels, twelve presses, twenty seconds. The page is never left: an address a press would open is noted, not visited.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from .button_follower import _CANDIDATES, _click_candidate, _control_key, _get_dom_signature, _is_placeholder_href, _wait_dom_settle
from .choice_panels import MAX_CONTROLS, MAX_DEPTH, NOT_A_CHOICE, Choice, _half, _off, _Page, _same_site, _words, is_file_host, named_host
from .dom_cleaner import CleanedElement, is_ad_domain
from .element_scorer import _MULTILINGUAL_DOWNLOAD_VERBS, _PREMIUM_UPSELL_RE, _SIZE_RE, ElementScorer, MatrixElement
from .explore_mirror_choice import log

MAX_PRESSES = 12
MAX_SECONDS = 20.0
GOOD_LINK = 70
_VERSION = re.compile(r"(?<![\w.])v?\d+(?:\.\d+)+\w*|(?<!\w)v\d+", re.I)
_OPENS = ("aria-controls", "aria-expanded", "aria-haspopup")

# The follower's list of controls, each with a number that stays with the element while the page changes around it.
_LOOK = """() => {
  const known = window.__mossdlChoices || (window.__mossdlChoices = {ids: new WeakMap(), next: 1});
  const at = {};
  const found = (""" + _CANDIDATES + """)(null, '', (index, el) => {
    if (!known.ids.has(el)) known.ids.set(el, known.next++);
    at[index] = known.ids.get(el);
  });
  return found.map((c) => ({...c, uid: at[c.index]}));
}"""


def _host_in(text: str, data_host: str = "") -> str:
    return named_host(text) or named_host(_half(text)) or named_host(data_host)


def _names_a_file(text: str) -> bool:
    return bool(_VERSION.search(text) or _SIZE_RE.search(text) or any(verb in text.lower() for verb in _MULTILINGUAL_DOWNLOAD_VERBS))


def _refused(text: str) -> bool:
    return bool(NOT_A_CHOICE.search(text) or _PREMIUM_UPSELL_RE.search(text))


def needs_presses(html: str, title: str, items: list[MatrixElement]) -> bool:
    """Whether the page has download choices without links, and nothing good to offer instead.

    A button that names a file host is something to offer: it is a row of its own, and Follow presses it.
    """
    if any(item.score >= GOOD_LINK and item.target_url and not item.is_chrome and item.payload_role != "page_media"
           or item.tag == "button" and item.followable and item.score >= 50 and _host_in(item.text) for item in items):
        return False
    if not any(mark in html for mark in (*_OPENS, 'role="tab"', "<summary")):
        return False
    page = _Page(BeautifulSoup(html, "html.parser"))
    if len(page.controls) > MAX_CONTROLS:
        log("choices not pressed: too many controls", count=len(page.controls))
        return False
    about_a_download = any(verb in title.lower() for verb in _MULTILINGUAL_DOWNLOAD_VERBS)
    for control in page.controls:
        text = " ".join(_words(control))
        panel = page.panel(control)
        if not text or _off(control) or _refused(text) or (panel is not None and panel.find("a", href=True)):
            continue
        opens = control.name == "summary" or control.get("role") == "tab" or any(control.has_attr(name) for name in _OPENS)
        # A page about a download may have a menu called "Mirrors" in any language. A question or a sentence is no menu's name.
        if opens and (_host_in(text, str(control.get("data-host") or "")) or _names_a_file(text) or about_a_download and len(text.split()) <= 2):
            log("a choice has no link in the page: pressing", choice=text[:60])
            return True
    return False


class ChoicePresses:
    """Passed to `render_page_sync`. `recorded` is all it learns, so a recorded visit can be played back."""

    def __init__(self, seconds: float = MAX_SECONDS) -> None:
        self.seconds, self.end, self.presses = seconds, 0.0, 0
        self.recorded: dict[str, Any] = {"links": [], "presses": 0}
        self._left: list[str] = []

    async def prepare(self, page: Any) -> None:
        return None

    async def finish(self, page: Any) -> None:
        from .late_content import (
            POST_GATE_STABILITY_MAX_WAIT,
            wait_for_late_content,
            wait_for_link_stability,
        )
        pre_wait_url = str(getattr(page, "url", "") or "")
        try:
            await wait_for_link_stability(page)
        except Exception as exc:  # adverts can keep a page busy for good
            log("page still loading when its choices are pressed", error=type(exc).__name__)
        late_waited = await wait_for_late_content(page)
        post_wait_url = str(getattr(page, "url", "") or "")
        if late_waited > 0 or (pre_wait_url and post_wait_url and post_wait_url != pre_wait_url):
            try:
                await wait_for_link_stability(page, max_wait=POST_GATE_STABILITY_MAX_WAIT)
            except Exception as exc:
                log("page still settling after late content", error=type(exc).__name__)

        async def stay(route: Any) -> None:
            request = route.request
            if not request.is_navigation_request():
                return await route.fallback()
            try:
                ours = request.frame.page == page
                inner = ours and request.frame != page.main_frame
            except Exception:  # a window that is only just opening has no frame yet
                inner = False
            if inner:
                return await route.fallback()
            self._left.append(request.url)
            # The browser stays where it is. An empty 204 answer does too, but Patchright 1.64 then
            # takes the page for still loading and every later press times out.
            await route.abort("aborted")

        opened: list[Any] = []

        def note(window: Any) -> None:
            opened.append(window)

        await page.route("**/*", stay)
        await page.context.route("**/*", stay)  # windows the page opens
        page.context.on("page", note)
        self.end = time.monotonic() + self.seconds
        try:
            await self._level(page, (), await self._look(page), set())
        finally:
            page.context.remove_listener("page", note)
            for window in opened:
                try:
                    await window.close()
                except Exception as exc:
                    log("a window was gone before it was closed", error=type(exc).__name__)
            self.recorded["presses"] = self.presses
            log("pressed the page's choices", presses=self.presses, links=len(self.recorded["links"]))

    async def _look(self, page: Any) -> list[dict[str, Any]]:
        try:
            return await page.evaluate(_LOOK)
        except Exception as exc:
            log("the page could not be read while pressing", error=type(exc).__name__, detail=str(exc)[:200])
            return []

    def _over(self) -> str:
        return "press_limit" if self.presses >= MAX_PRESSES else "time_limit" if time.monotonic() >= self.end else ""

    def _why_not(self, cand: dict[str, Any], nested: bool) -> str | None:
        """Why a control is not pressed; None when it is; "" when it is nothing to do with choices."""
        text = cand["text"]
        host = _host_in(text, cand["data_host"])
        opens = bool(cand["aria_controls"] or cand["aria_expanded"] or cand["aria_haspopup"] or cand["role"] == "tab" or cand["tag"] == "summary")
        if not text or not (host or opens or nested and _names_a_file(text)) or cand["tag"] == "input" or cand["dom_region"] in {"nav", "header", "footer"}:
            return ""
        if _refused(text):
            return "account_or_payment"
        if cand["disabled"]:
            return "switched_off"
        if cand["advert_layer"]:
            return "advert"
        if cand["open_attr"] or cand["controls_open"] or cand["aria_expanded"] == "true" or cand["aria_selected"] == "true":
            return "already_open"
        return None

    async def _level(self, page: Any, way: tuple[dict[str, Any], ...], cands: list[dict[str, Any]], siblings: set[str]) -> None:
        chosen = []
        for cand in cands:
            if not cand["visible"] or not _is_control_cand(cand, page.url):
                continue
            why = self._why_not(cand, bool(way))
            if why is None:
                chosen.append(cand)
            elif why:
                log(f"choice not pressed: {why}", choice=cand["text"][:60])
        # File hosts, versions and sizes first: the limits must not be spent on a page's questions and answers.
        chosen.sort(key=lambda c: not (_host_in(c["text"], c["data_host"]) or _names_a_file(c["text"])))
        siblings = siblings | {_control_key(cand) for cand in chosen}
        for at, cand in enumerate(chosen):
            if why := self._over():
                log(f"choices not pressed: {why}", count=len(chosen) - at, choices=[c["text"][:40] for c in chosen[at:at + 6]])
                return
            await self._open(page, way, cand, siblings)

    async def _reach(self, page: Any, way: tuple[dict[str, Any], ...], cand: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """The control as the page shows it now, its parents opened again if pressing something else closed them."""
        look = await self._look(page)
        found = _find(look, cand)
        if found is not None and found["behind"]:
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.3)
            look = await self._look(page)
            found = _find(look, cand)
        if found is None and way and not self._over():
            parent, _ = await self._reach(page, way[:-1], way[-1])
            if parent is not None and not self._over() and await self._press(page, parent):
                look = await self._look(page)
                found = _find(look, cand)
        return (found if found is not None and not found["behind"] else None), look

    async def _press(self, page: Any, cand: dict[str, Any]) -> bool:
        self.presses += 1
        before = await _get_dom_signature(page)
        try:
            await _click_candidate(page, cand, timeout=2000)
        except Exception as exc:
            log("choice not pressed: click_failed", choice=cand["text"][:60], error=type(exc).__name__)
            return False
        await _wait_dom_settle(page, page.url, before, poll_interval=0.15, stable_required=0.3, timeout=min(2.0, max(0.3, self.end - time.monotonic())))
        return True

    async def _open(self, page: Any, way: tuple[dict[str, Any], ...], cand: dict[str, Any], siblings: set[str]) -> None:
        here = page.url
        control, before = await self._reach(page, way, cand)
        if control is None:
            log("choice not pressed: not_reachable", choice=cand["text"][:60])
            return
        if self._over():
            return  # the loop above says so for this one's neighbours; its parents used up the limit
        self._left.clear()
        if not await self._press(page, control):
            return
        after = await self._look(page)
        path = (*way, cand)
        names = [_half(step["text"])[:60] for step in path]
        for address in self._left:
            self.recorded["links"].append({"path": names, "url": address, "text": "", "left": True})
        if urlsplit(page.url)[:3] != urlsplit(here)[:3]:
            log("stopped pressing: the page changed to another", choice=cand["text"][:60])
            self.presses = MAX_PRESSES
            return
        shown = {c["uid"] for c in before if c["visible"]}
        hidden = {c["uid"] for c in before if not c["visible"]}
        old_links = {c["href"] for c in before if c["visible"]}
        fresh = []
        for new in after:
            if not new["visible"] or new["uid"] in shown:
                continue
            if not _is_control_cand(new, here):
                if new["href"].startswith("http") and new["href"] not in old_links:
                    self.recorded["links"].append({"path": names, "url": new["href"], "text": _half(new["text"])[:80], "left": False})
            elif new["uid"] in hidden or _control_key(new) not in siblings:  # else the page drew the same choices anew
                fresh.append(new)
        if fresh and len(path) >= MAX_DEPTH:
            log("choices not pressed: too_deep", count=len(fresh), choices=[c["text"][:40] for c in fresh[:6]])
        elif fresh:
            await self._level(page, path, fresh, siblings)


def _is_control_cand(cand: dict[str, Any], page_url: str) -> bool:
    href = cand["href"]
    return cand["tag"] != "a" or _is_placeholder_href(href) or ("#" in href and href.split("#")[0] == page_url.split("#")[0])


def _find(look: list[dict[str, Any]], cand: dict[str, Any]) -> dict[str, Any] | None:
    seen = [c for c in look if c["visible"]]
    return next((c for c in seen if c["uid"] == cand["uid"]), None) or next((c for c in seen if _control_key(c) == _control_key(cand)), None)


def pressed_choices(recorded: dict[str, Any], url: str) -> list[Choice]:
    """The links that appeared, as the page's choices. An address is kept when it or its label is a file host's."""
    here, found, orders = ElementScorer.extract_host(url), {}, {}
    for link in recorded["links"]:
        address, path, text = str(link["url"]), tuple(link["path"]), str(link["text"])
        own, wanted = ElementScorer.extract_host(address), _host_in(path[-1])
        why, host = "", own if is_file_host(own) else _host_in(text)
        if is_ad_domain(address):
            why = "advert"
        elif _refused(text):
            why = "account_or_payment"
        elif is_file_host(own) and not (urlsplit(address).path.strip("/") or urlsplit(address).query or urlsplit(address).fragment):
            why = "front_page"
        elif not host and wanted and _same_site(own, here):
            host = wanted  # "/go/123" behind the button that says which host
        if why or not host:
            log(f"pressed link left out: {why or 'unknown_host'}", url=address.split("?")[0][:160], text=(text or path[-1])[:60])
        elif address not in found:
            label = text if text else path[-1]
            order = orders.setdefault(path[0], len(orders))
            size = next((m[0] for part in (text, *reversed(path)) if (m := _SIZE_RE.search(part))), "")
            found[address] = Choice(path if text else path[:-1] or path, order, address, label, host, size)
    return list(found.values())


def pressed_elements(choices: list[Choice]) -> list[CleanedElement]:
    return [CleanedElement(tag="a", text=choice.text, target_url=choice.url) for choice in choices]


def press_choices(render: Callable[..., dict[str, Any]], url: str, **render_kwargs: Any) -> list[Choice]:
    """Open the page once more in a browser and press its choices. Empty when that brings no link to a file host."""
    visit = ChoicePresses()
    try:
        render(url, visit=visit, timeout_seconds=MAX_SECONDS + 35.0, **render_kwargs)
    except Exception as exc:  # the page as it was read stays the answer
        log("choices not pressed: no browser", url=url[:160], error=type(exc).__name__, detail=str(exc)[:200])
        return []
    return pressed_choices(visit.recorded, url)
