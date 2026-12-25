"""Open a Filecrypt container in the solver's browser.

Its check is one "I am human" box that Filecrypt's own premium advert covers. The box then does a
short calculation and the page opens. If the site asks for more than that, the visit gives up.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

from .cnl_crypto import sanitize_http_url
from .link_protectors import addresses_by_order, filecrypt_links
from .telemetry import telemetry_bus

ROWS = 'tr a.button[href*="/Link/"]'
_FOLLOW_SECONDS = 12
_BOX_OFFSET = (29, 67)  # the tick box inside the widget, which hides its contents from scripts
_NO_PROMO = "window.DuckierFCConfig = Object.assign(window.DuckierFCConfig || {}, {intro: false, gate: false});"
_UNCOVER = """([x, y]) => {
  let hidden = 0;
  for (; hidden < 5; hidden++) {
    const top = document.elementFromPoint(x, y);
    if (!top || top === document.body || top.closest('.cutcaptcha') || top.querySelector('.cutcaptcha')) break;
    top.style.setProperty('display', 'none', 'important');
  }
  return hidden;
}"""
_GO = re.compile(r"""location\.href\s*=\s*['"]([^'"]+/Go/[^'"]+)""")


def _log(reason: str, url: str, level: str = "INFO", **context: Any) -> None:
    telemetry_bus.record(level=level, subsystem="engine:explore", tier="engine",
                         message=f"[FILECRYPT_VISIT] {reason}", context={"url": url, **context})


class FilecryptVisit:
    """Passed to `render_page_sync`: `prepare` runs before the page loads, `finish` after."""

    def __init__(self, seconds: float = 40.0) -> None:
        self.seconds = seconds
        self.targets: dict[str, str] = {}  # /Link/ address -> host address
        self._ready = asyncio.Event()
        self._puzzle = asyncio.Event()
        self._automatic = False

    async def prepare(self, page: Any) -> None:
        async def challenge(response: Any) -> None:
            try:
                self._automatic = bool(((await response.json()).get("data") or {}).get("auto"))
            except Exception as exc:  # the page moved on; clicking is still the right default
                _log("challenge_unreadable", page.url, error=type(exc).__name__)
            self._ready.set()

        async def verdict(response: Any) -> None:
            try:
                if ((await response.json()).get("data") or {}).get("puzzle"):
                    self._puzzle.set()
            except Exception as exc:  # the page opened before the answer could be read
                _log("verdict_unreadable", page.url, error=type(exc).__name__)

        def on_response(response: Any) -> None:
            parts = urlsplit(response.url)
            if parts.hostname == "api.cutcaptcha.net" and response.request.method == "POST":
                if parts.path == "/v1/challenge":
                    asyncio.ensure_future(challenge(response))
                elif parts.path == "/v1/pow":
                    asyncio.ensure_future(verdict(response))

        page.on("response", on_response)
        await page.add_init_script(_NO_PROMO)

    async def finish(self, page: Any) -> None:
        start = time.monotonic()
        left = lambda: max(0.1, self.seconds - (time.monotonic() - start))  # noqa: E731
        try:
            # Cloudflare's page replaces itself with the container when it is satisfied.
            await page.wait_for_selector(f".cutcaptcha, {ROWS}", state="attached", timeout=left() * 1000)
            if not await page.locator(ROWS).count():
                await asyncio.wait_for(self._ready.wait(), left())
                if not self._automatic:
                    await self._tick(page)
                if not await self._opened_before_puzzle(page, left()):
                    _log("puzzle_left_to_user", page.url, seconds=round(time.monotonic() - start, 1))
                    return
        except (TimeoutError, asyncio.TimeoutError) as exc:
            _log("not_opened", page.url, "WARN", cause=type(exc).__name__, check_loaded=self._ready.is_set(), automatic=self._automatic)
            return
        except Exception as exc:
            _log("not_opened", page.url, "WARN", cause=type(exc).__name__, error=str(exc)[:200])
            return
        opened = time.monotonic() - start
        await self._find_addresses(page)
        _log("opened", page.url, automatic=self._automatic, seconds=round(opened, 1),
             links=await page.locator(ROWS).count(), addresses=len(self.targets))

    async def _opened_before_puzzle(self, page: Any, seconds: float) -> bool:
        """Wait for the rows. False once the site answers the click with a picture puzzle, which only a person should solve."""
        rows = asyncio.ensure_future(page.wait_for_selector(ROWS, state="attached", timeout=seconds * 1000))
        puzzle = asyncio.ensure_future(self._puzzle.wait())
        await asyncio.wait({rows, puzzle}, return_when=asyncio.FIRST_COMPLETED)
        puzzle.cancel()
        if rows.done():
            rows.result()
            return True
        rows.cancel()
        await asyncio.gather(rows, return_exceptions=True)
        return False

    async def _tick(self, page: Any) -> None:
        await asyncio.sleep(0.6)  # the widget draws its box after the answer arrives
        widget = page.locator(".cutcaptcha").first
        await widget.scroll_into_view_if_needed(timeout=3000)
        box = await widget.bounding_box()
        if not box:
            raise ValueError("the check has no visible box")
        x, y = box["x"] + _BOX_OFFSET[0], box["y"] + _BOX_OFFSET[1]
        if hidden := await page.evaluate(_UNCOVER, [x, y]):
            _log("check_uncovered", page.url, overlays=hidden)
        await page.mouse.move(x, y, steps=12)
        await page.mouse.click(x, y)

    async def _find_addresses(self, page: Any) -> None:
        """Name the host address of every row that Click'N'Load's file names do not already settle."""
        html, url = await page.content(), page.url
        rows = [row for row in filecrypt_links(html, url) if urlsplit(row.url).path.startswith("/Link/")]
        guess = addresses_by_order(html, url, rows)
        for host in {row.host for row in rows}:
            ordered = [row.url for row in rows if row.host == host and row.url in guess]
            if ordered and all([await self._follow(page, link) == guess[link] for link in dict.fromkeys((ordered[0], ordered[-1]))]):
                self.targets.update((link, guess[link]) for link in ordered)
        deadline = time.monotonic() + _FOLLOW_SECONDS
        # One at a time: Filecrypt answers only one of several links asked for together.
        for row in rows:
            if row.url in self.targets:
                continue
            if time.monotonic() > deadline:
                _log("links_left_as_redirects", url, "WARN", left=sum(r.url not in self.targets for r in rows))
                break
            await self._follow(page, row.url)

    async def _follow(self, page: Any, link: str) -> str:
        """A row leads to a page naming a /Go/ address, which redirects to the host."""
        try:
            step = _GO.search(await page.evaluate("async u => await (await fetch(u)).text()", link))
            if not step:
                raise ValueError("no /Go/ address")
            answer = await page.context.request.get(urljoin(link, step[1]), max_redirects=0, timeout=10000)
            target = sanitize_http_url(answer.headers.get("location"))
            if not target or urlsplit(target).hostname == urlsplit(link).hostname:
                raise ValueError(f"HTTP {answer.status} without a host address")
        except Exception as exc:  # the row keeps its /Link/ address
            _log("link_not_followed", link, "WARN", error=str(exc)[:200])
            return ""
        self.targets[link] = target
        return target
