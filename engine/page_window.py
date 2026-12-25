"""Show a site's page inside MossDL so the user can press its download button themselves.

The page runs in the app's browser. The app draws pictures of it and sends back where the
user clicked or scrolled; nothing can be typed, so no password ever passes through here.
Adverts and tabs the user did not ask for stay blocked. Once a press leads to a file, or to
a link a plugin knows, the page closes and the app gets that address as a normal result.
"""
from __future__ import annotations

import asyncio
import base64
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from . import route_http
from .telemetry import telemetry_bus

VIEWPORT = {"width": 1100, "height": 720}
OPENING, OPEN, FOUND, CLOSED, FAILED = "opening", "open", "found", "closed", "failed"
LOOK_SECONDS = 0.15         # how long one look waits for a new picture; the app asks again and again
UNWATCHED_SECONDS = 45.0    # the dialog is gone: close the page
LONGEST_SECONDS = 15 * 60.0
REDRAW, REDRAW_IDLE = 0.4, 1.5
RECENT = 12                 # pictures kept to compare a press with the one the user saw
FIND_SECONDS = 10 * 60.0    # links from such pages rarely live longer

# Whether what lies around the click still looks as it did in the user's picture. Both pictures are ours.
_MOVED = r"""async ([before, after, x, y]) => {
  const read = async (b64) => createImageBitmap(new Blob([Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))], {type: 'image/jpeg'}));
  const reach = 30, size = 2 * reach;
  const pixels = async (b64) => {
    const canvas = document.createElement('canvas'); canvas.width = canvas.height = size;
    const ctx = canvas.getContext('2d', {willReadFrequently: true});
    ctx.drawImage(await read(b64), reach - x, reach - y); return ctx.getImageData(0, 0, size, size).data; };
  const [p, q] = [await pixels(before), await pixels(after)];
  let moved = 0;
  for (let i = 0; i < p.length; i += 4)
    if (Math.max(Math.abs(p[i] - q[i]), Math.abs(p[i + 1] - q[i + 1]), Math.abs(p[i + 2] - q[i + 2])) > 10) moved++;
  return moved / (size * size) > 0.12;
}"""
_LINK_AT = """([x, y]) => { const a = document.elementFromPoint(x, y)?.closest('a[href]'); return a ? a.href : ''; }"""


@dataclass(frozen=True)
class Find:
    """Where the user's presses led."""

    address: str
    page: str
    cookies: dict[str, str] = field(default_factory=dict)
    user_agent: str = ""
    at: float = field(default_factory=time.monotonic)


def _site(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    return ".".join(host.split(".")[-2:])


def _web(url: str) -> bool:
    return urllib.parse.urlsplit(url or "").scheme in {"http", "https"}


class PageWindow:
    """One page the user looks at. Everything but `view` and `do` runs on the browser's loop."""

    def __init__(self, url: str, *, plugins: Any = None, on_find: Callable[[Find], None] | None = None, referer: str = "") -> None:
        self.id, self.url, self.referer = uuid.uuid4().hex, url, referer
        self.plugins, self.on_find = plugins, on_find
        self.state, self.reason, self.notice = OPENING, "", None
        self.version, self.picture = 0, b""
        self._recent: dict[int, bytes] = {}
        self.pages: list[Any] = []
        self.host = urllib.parse.urlsplit(url).hostname or ""
        self._changed = threading.Condition()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._actions: asyncio.Queue | None = None
        self._opened = self._seen = time.monotonic()
        self._find: Find | None = None
        self._ending: asyncio.Event | None = None
        self._agent = ""
        self._visited: set[str] = set()  # where the user's own tabs and their frames have been
        self._expected = ""  # where the link under the last press goes; its tab is wanted
        self._jobs: set[asyncio.Task] = set()

    # --- the app's side ---------------------------------------------------------------

    def view(self, known: int = 0, wait: float = LOOK_SECONDS) -> dict[str, Any]:
        """The page as it looks now; waits until there is something newer than `known`."""
        self._seen = time.monotonic()
        with self._changed:
            self._changed.wait_for(lambda: self.version > known or self.state in {FOUND, CLOSED, FAILED}, timeout=max(0.0, wait))
            fresh = self.version > known and self.picture
            self._seen = time.monotonic()
            return {"session": self.id, "state": self.state, "version": self.version, "host": self.host,
                    "notice": self.notice, "reason": self.reason, "can_go_back": len(self.pages) > 1 or self._moved_on(),
                    **VIEWPORT, "found": {"url": self._find.address, "page": self._find.page} if self._find and self.state == FOUND else None,
                    "image": "data:image/jpeg;base64," + base64.b64encode(self.picture).decode() if fresh else None}

    def remembered(self, version: int) -> bytes:
        """The picture the user saw as `version` (a notice adds a version without a new picture)."""
        with self._changed:
            seen = [number for number in self._recent if number <= version]
            return self._recent[max(seen)] if seen else b""

    def do(self, action: str, **details: Any) -> bool:
        """Pass on a press, a scroll, "back" or "close". False when the page is no longer open."""
        if action == "close":
            self.end(CLOSED, "closed by the user")
            return True
        if self.state != OPEN or self._loop is None or self._actions is None:
            return False
        self._loop.call_soon_threadsafe(self._actions.put_nowait, (action, details))
        return True

    def end(self, state: str, reason: str) -> None:
        with self._changed:
            if self.state in {FOUND, CLOSED, FAILED}:
                return
            self.state, self.reason = state, reason
            self.version += 1
            self._changed.notify_all()
        if self._loop is not None and self._ending is not None:
            self._loop.call_soon_threadsafe(self._ending.set)
        telemetry_bus.record(level="INFO", subsystem="engine:page_window", tier="engine", message=f"[PAGE_WINDOW] {state}",
                             context={"host": self.host, "reason": reason,
                                      "seconds": round(time.monotonic() - self._opened, 1)})

    # --- the browser's side -------------------------------------------------------------

    def _moved_on(self) -> bool:
        return bool(self.pages) and getattr(self.pages[-1], "url", self.url).split("#")[0] != self.url.split("#")[0]

    def _spawn(self, work: Any) -> None:
        job = asyncio.ensure_future(work)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    async def _found(self, address: str) -> None:
        if self._find is not None or not _web(address):
            return
        page = self.pages[-1]
        came_from = page.url
        cookies = {c["name"]: c["value"] for c in await page.context.cookies(address)}
        if self._find is not None or self.state != OPEN:
            return
        self._find = Find(address, came_from if _web(came_from) else self.url, cookies, self._agent)
        if self.on_find is not None:
            self.on_find(self._find)
        self.end(FOUND, "")

    def _known_link(self, url: str) -> bool:
        """A link one of our plugins downloads, other than the page this started on."""
        from .explore_session import match_dedicated_plugin
        return url.split("#")[0] != self.url.split("#")[0] and bool(match_dedicated_plugin(self.plugins, url))

    def _asked_for(self, page: Any, url: str) -> bool:
        """A new tab is the user's only when it goes where the pressed link goes, or stays on the site."""
        return page in self.pages or _web(url) and (
            _site(url) == _site(self.pages[-1].url) or bool(self._expected) and _site(url) == _site(self._expected))

    async def _guard(self, context: Any, blocker: Any) -> None:
        """Look at every request before it leaves, also the first one of a new tab."""
        from .browser_solver import list_verdicts
        from .button_follower import _probe, is_file_response, is_verification_resource
        from .dom_cleaner import is_ad_domain
        may_send, verdicts = route_http.request_check(), {}

        async def on_route(route: Any) -> None:
            request = route.request
            try:
                page = request.frame.page
                moves = request.is_navigation_request() and request.frame == page.main_frame
            except Exception:  # the first request of a new tab has no frame yet
                page, moves = None, True
            if not await may_send() or is_ad_domain(request.url):
                await route.abort("blockedbyclient")
                return
            if page is not None:
                blocked = verdicts.setdefault(page, list_verdicts(page, blocker, self.url))
                if await blocked(request):
                    await route.abort("blockedbyclient")
                    return
            if self.state != OPEN or not moves or is_verification_resource(request.url):
                await route.continue_()
                return
            if self._known_link(request.url):
                await route.abort("aborted")
                await self._found(request.url)
            elif not self._asked_for(page, request.url):
                await route.abort("blockedbyclient")  # an advert may well offer a file; `_tab` closes it
            elif request.method == "GET":
                if await _probe(self.pages[-1], request) is None:
                    await route.continue_()
                else:
                    await route.abort("aborted")
                    await self._found(request.url)
            else:
                # The answer to a form, without following it: a file must never be pulled into memory.
                answer = await route.fetch(max_redirects=0)
                if 200 <= answer.status < 300 and is_file_response({k.lower(): v for k, v in answer.headers.items()}) is not None:
                    await route.abort("aborted")
                    self.end(FAILED, "own_browser_only")  # only a form can ask for it, not a download
                else:
                    await route.fulfill(response=answer)

        async def on_download(download: Any) -> None:
            address = str(getattr(download, "url", "") or "")
            await download.cancel()
            if not _web(address):
                self.end(FAILED, "own_browser_only")  # the page builds the file itself
            elif address in self._visited or self._asked_for(None, address):
                await self._found(address)
            else:  # an advert tab's file is reported on the page that opened the tab
                self._tell("advert_closed")

        def on_page(page: Any) -> None:
            page.on("download", lambda download: self._spawn(on_download(download)))
            page.on("request", lambda request: self._visited.add(request.url)
                    if page in self.pages and request.is_navigation_request() else None)
            page.on("close", lambda *_: self.pages.remove(page) if page in self.pages and len(self.pages) > 1 else None)
            if self.pages:
                self._spawn(self._tab(page))
            else:
                self.pages.append(page)

        await context.route("**/*", on_route)
        context.on("page", on_page)

    async def _tab(self, page: Any) -> None:
        """Keep a new tab only if it is where the pressed link goes, or the same site; the rest are adverts."""
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception as exc:
            telemetry_bus.record(level="DEBUG", subsystem="engine:page_window", tier="engine",
                                 message="[PAGE_WINDOW] a tab did not load", context={"error": type(exc).__name__})
        if self._find is not None or page.is_closed():
            return
        url = page.url or ""
        if self._asked_for(page, url):
            self.pages.append(page)
            return
        telemetry_bus.record(level="INFO", subsystem="engine:page_window", tier="engine", message="[PAGE_WINDOW] advert tab closed",
                             context={"host": urllib.parse.urlsplit(url).hostname})
        await page.close()
        self._tell("advert_closed")

    def _tell(self, notice: str | None) -> None:
        with self._changed:
            if self.notice != notice:
                self.notice = notice
                self.version += 1
                self._changed.notify_all()

    async def _draw(self) -> None:
        page = self.pages[-1]
        picture = await page.screenshot(type="jpeg", quality=70, scale="css", timeout=10000)
        host = urllib.parse.urlsplit(page.url).hostname or self.host
        with self._changed:
            if picture != self.picture or host != self.host:
                self.picture, self.host = picture, host
                self.version += 1
                self._recent[self.version] = picture
                for old in sorted(self._recent)[:-RECENT]:
                    del self._recent[old]
                self._changed.notify_all()

    async def _press(self, x: float, y: float, picture: bytes) -> None:
        page = self.pages[-1]
        now = await page.screenshot(type="jpeg", quality=70, scale="css", timeout=10000)
        if now != picture and await page.evaluate(_MOVED, [base64.b64encode(picture).decode(), base64.b64encode(now).decode(), x, y]):
            self._tell("changed")
            return
        self._tell(None)
        self._expected = str(await page.evaluate(_LINK_AT, [x, y]) or "")
        await page.mouse.click(x, y)

    async def _act(self, action: str, details: dict[str, Any]) -> None:
        page = self.pages[-1]
        if action == "press":
            await self._press(details["x"], details["y"], details["picture"])
        elif action == "scroll":
            await page.mouse.move(details["x"], details["y"])  # the part under the pointer scrolls
            await page.mouse.wheel(0, details["by"])
        elif action == "back":
            self._tell(None)
            if len(self.pages) > 1:
                self.pages.pop()
                await page.close()
            elif self._moved_on():
                await page.go_back(wait_until="commit", timeout=10000)

    async def run(self, context: Any, blocker: Any = None) -> None:
        """Keep the page open until it led somewhere, was closed, or nobody looks any more."""
        from .browser_solver import hide_ads
        self._loop, self._actions, self._ending = asyncio.get_running_loop(), asyncio.Queue(), asyncio.Event()
        if self.state != OPENING:
            return  # closed before the browser was ready
        await self._guard(context, blocker)
        page = await context.new_page()
        await page.goto(self.url, wait_until="domcontentloaded", timeout=30000, **({"referer": self.referer} if self.referer else {}))
        if blocker is not None:
            await hide_ads(page, blocker)
        self._agent = str(await page.evaluate("navigator.userAgent") or "")
        with self._changed:
            if self.state != OPENING:
                return
            self.state = OPEN
        lively = time.monotonic() + 5.0
        while self.state == OPEN:
            now = time.monotonic()
            if now - self._seen > UNWATCHED_SECONDS or now - self._opened > LONGEST_SECONDS:
                self.end(CLOSED, "nobody is looking" if now - self._seen > UNWATCHED_SECONDS else "open for too long")
                return
            try:
                await self._draw()
            except Exception as exc:  # between two pages there is nothing to draw
                telemetry_bus.record(level="DEBUG", subsystem="engine:page_window", tier="engine",
                                     message="[PAGE_WINDOW] no picture", context={"error": type(exc).__name__})
            action = await self._next(REDRAW if now < lively else REDRAW_IDLE)
            if action is None:
                continue
            lively = time.monotonic() + 5.0
            try:
                await self._act(*action)
            except Exception as exc:
                telemetry_bus.record(level="WARN", subsystem="engine:page_window", tier="engine", message="[PAGE_WINDOW] action failed",
                                     context={"action": action[0], "host": self.host, "error": f"{type(exc).__name__}: {exc}"[:200]})

    async def _next(self, seconds: float) -> tuple[str, dict[str, Any]] | None:
        """The next action, or None after `seconds` or when the page is ending."""
        action, ending = asyncio.ensure_future(self._actions.get()), asyncio.ensure_future(self._ending.wait())
        done, waiting = await asyncio.wait({action, ending}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        for job in waiting:
            job.cancel()
        return action.result() if action in done and ending not in done else None


class PageWindows:
    """The app's side: at most one page at a time, and what such pages led to until a download asks for it."""

    def __init__(self, plugins: Any, solver: Any = None) -> None:
        self.plugins, self._solver = plugins, solver
        self._lock = threading.Lock()
        self._current: PageWindow | None = None
        self._finds: dict[str, Find] = {}

    def open(self, url: str, *, referer: str = "", cookies: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Returns at once; the page appears in `look`."""
        if not _web(url):
            raise ValueError("only a web page can be shown")
        solver = self._solver
        if solver is None:
            from .browser_solver import solver_daemon as solver
        window = PageWindow(url, plugins=self.plugins, on_find=self._keep, referer=referer)
        with self._lock:
            before, self._current = self._current, window
        if before is not None:
            before.end(CLOSED, "another page was opened")
        job = solver.start_visit(window.run, cookies=cookies, viewport=VIEWPORT)

        def done(finished: Any) -> None:
            error = None if finished.cancelled() else finished.exception()
            if error is not None:
                telemetry_bus.record(level="WARN", subsystem="engine:page_window", tier="engine", message="[PAGE_WINDOW] page not shown",
                                     context={"host": window.host, "error": f"{type(error).__name__}: {error}"[:300]})
            window.end(FAILED if error is not None else CLOSED, "not_loaded" if error is not None else "the browser closed")

        job.add_done_callback(done)
        return {"session": window.id}

    def _window(self, session: str) -> PageWindow | None:
        window = self._current
        return window if window is not None and window.id == session else None

    def look(self, session: str, known: int = 0) -> dict[str, Any]:
        window = self._window(session)
        return window.view(known) if window else {"session": session, "state": CLOSED, "version": known, "reason": "replaced"}

    def do(self, session: str, action: str, *, version: int = 0, x: float = 0.0, y: float = 0.0, by: float = 0.0) -> dict[str, Any]:
        window = self._window(session)
        if window is None or action not in {"press", "scroll", "back", "close"}:
            return {"done": False}
        x, y = float(x), float(y)
        if not (0 <= x <= 1 and 0 <= y <= 1):
            return {"done": False}
        if action != "press":
            return {"done": window.do(action, by=max(-3000.0, min(3000.0, float(by))),
                                      x=x * VIEWPORT["width"], y=y * VIEWPORT["height"])}
        picture = window.remembered(int(version))
        if not picture:
            window._tell("changed")
            return {"done": False}
        return {"done": window.do("press", x=x * VIEWPORT["width"], y=y * VIEWPORT["height"], picture=picture)}

    @staticmethod
    def _norm_key(address: str) -> str:
        from .rpc.tasks import _normalize_input_url
        return _normalize_input_url(str(address or "").strip())

    def _keep(self, find: Find) -> None:
        now = time.monotonic()
        self._finds = {address: old for address, old in self._finds.items() if now - old.at < FIND_SECONDS}
        self._finds[find.address] = find
        norm = self._norm_key(find.address)
        if norm and norm != find.address:
            self._finds[norm] = find

    def visit_of(self, address: str) -> Find | None:
        """The visit in which the user reached this address, while its link can still be good."""
        find = self._finds.get(address) or self._finds.get(self._norm_key(address))
        return find if find is not None and time.monotonic() - find.at < FIND_SECONDS else None

    def close(self) -> None:
        if self._current is not None:
            self._current.end(CLOSED, "MossDL is closing")
