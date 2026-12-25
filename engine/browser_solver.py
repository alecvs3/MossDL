"""High-speed automated multi-tab browser solver daemon (Clearcote + Camoufox/Patchright fallback).

Features:
- Multi-Tab Parallel Pre-Resolution: Coordinates up to max_lanes (default 3) concurrent tabs, each in its own browser context
- Staggered Launch: 1.2s minimum interval between concurrent tab creations to prevent WAF bot triggers
- Primary Tier: Clearcote Chromium via async Patchright
- Secondary Tier: Async Camoufox (Gecko engine) or System Chrome fallback
- On-Demand Warm Context: Stays warm during active queue processing, auto-reaped to 0 MB RAM after 60s idle
- Ad & Media Interception: Native route blocking for ad networks and useless media
- Clearance Harvesting: Automatic injection of cf_clearance cookies into engine.http_client
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
import importlib
import logging
import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, List, Optional

from .camoufox_manager import camoufox_launch_env, ensure_playwright_node_path, get_camoufox_executable
from .clearcote_manager import get_clearcote_executable, get_clearcote_status
from .dom_cleaner import is_ad_domain, is_solver_blocked_embed
from . import route_http, server_down
from .http_client import clearance_cache
from .telemetry import telemetry_bus
from .timer_detector import TimerDetector
from . import critical_trace
from .browser_step import advance_and_wait, step2_click_ready

logger = logging.getLogger(__name__)


def _url_filename(url: str) -> str:
    """The decoded basename of a URL path, ignoring any query string."""
    if not url:
        return ""
    path = urllib.parse.urlsplit(url).path
    name = urllib.parse.unquote(path.rsplit("/", 1)[-1])
    return name.strip().lower()


def direct_url_matches_request(requested_url: str, direct_url: str) -> bool:
    """Reject a captured link that belongs to a different file than was asked for.

    A solve that reads another lane's page yields a perfectly valid direct link
    -- for the wrong part. Handing it back writes one part's bytes into another
    part's file, which no later size or checksum check can catch, because the
    bytes really are a complete, correct volume. Only the name disagrees.

    Links whose request side carries no filename (shortlinks, id-only hoster
    pages) cannot be compared and are allowed through.
    """
    wanted = _url_filename(requested_url)
    if not wanted or "." not in wanted:
        return True
    got = _url_filename(direct_url)
    if not got or "." not in got:
        return True
    return wanted == got


IDLE_REAP_SECONDS = 30.0
DEFAULT_MAX_LANES = 3
DEFAULT_STAGGER_INTERVAL = 1.2
DATANODES_STEP_ADVANCE_ACK_SECONDS = 2.0

# Fingerprint-safe Clearcote launch flags: disable web-invisible desktop/background
# services, spare renderers, and disk/shader caches without altering any web-observable
# API (WebGL/ANGLE, plugins, PDFium, WebRTC, codecs, window.chrome, or --headless=new).
CLEARCOTE_LAUNCH_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-background-networking",
    "--disable-sync",
    "--disable-default-apps",
    "--disable-component-extensions-with-background-pages",
    "--metrics-recording-only",
    "--no-first-run",
    "--no-default-browser-check",
    "--disk-cache-size=1",
    "--media-cache-size=1",
    "--disable-gpu-shader-disk-cache",
    "--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider,InterestFeedContentSuggestions,SpareRendererForSitePerProcess,BackForwardCache",
]


# Playwright resource types in the filter lists' vocabulary.
_REQUEST_TYPES = {"xhr": "xmlhttprequest", "fetch": "xmlhttprequest", "document": "sub_frame", "eventsource": "other",
                  "manifest": "other", "texttrack": "other"}

_ad_blocker_provider: Optional[Callable[[], Any]] = None


def set_ad_blocker(provider: Callable[[], Any]) -> None:
    """The engine's AdBlocker (or None while blocking is off), asked per solve."""
    global _ad_blocker_provider
    _ad_blocker_provider = provider


def _ad_blocker() -> Any:
    return _ad_blocker_provider() if _ad_blocker_provider else None


def list_verdicts(page: Any, blocker: Any, start_url: str) -> Callable[[Any], Any]:
    """An async check of one request against the filter lists, cached per URL.

    The page's own top-level navigations are never blocked: the user chose them.
    """
    verdicts: dict[str, bool] = {}

    async def blocked(request: Any) -> bool:
        if blocker is None or request.is_navigation_request() and request.frame == page.main_frame:
            return False
        if request.url not in verdicts:
            kind = _REQUEST_TYPES.get(request.resource_type, request.resource_type)
            result = await asyncio.to_thread(blocker.check, [{"url": request.url, "source_url": page.url or start_url, "type": kind}])
            verdicts[request.url] = bool(result and result[0])
        return verdicts[request.url]

    return blocked


_PAGE_CLASSES_AND_IDS = """() => {
  const classes = new Set(), ids = new Set();
  for (const el of document.querySelectorAll('[class],[id]')) {
    el.classList.forEach((c) => classes.add(c));
    if (el.id) ids.add(el.id);
  }
  return [[...classes].slice(0, 4000), [...ids].slice(0, 4000)];
}"""


_INTERSTITIAL_TITLE_MARKERS = (
    "just a moment",
    "cloudflare",
    "checking your browser",
    "client challenge",
)


def _is_challenge_interstitial_title(title: str) -> bool:
    low = (title or "").strip().lower()
    return any(marker in low for marker in _INTERSTITIAL_TITLE_MARKERS)


def interstitial_cleared(
    *,
    saw_interstitial: bool,
    is_interstitial_now: bool,
    has_widget_now: bool,
    saw_step_advance: bool,
    title: str,
) -> bool:
    """Return True once the page has left a challenge interstitial and shows no active widget."""
    cleaned = (title or "").strip()
    if not saw_interstitial or is_interstitial_now or has_widget_now or saw_step_advance:
        return False
    if not cleaned or cleaned.lower().startswith("loading "):
        return False
    return True


async def hide_ads(page: Any, blocker: Any) -> int:
    """Hide the elements the filter lists' cosmetic rules match on this page.

    One rule per selector: a selector the browser does not support would
    otherwise void every selector grouped with it. Swallows strict-CSP /
    mid-navigation errors so cosmetic ad-hiding never aborts a solver.
    """
    try:
        classes, ids = await page.evaluate(_PAGE_CLASSES_AND_IDS)
        rules = await asyncio.to_thread(blocker.cosmetic, page.url, classes, ids)
        selectors = (rules or {}).get("hide_selectors") or []
        if selectors:
            await page.add_style_tag(content="\n".join(f"{sel}{{display:none!important}}" for sel in selectors[:5000]))
        return len(selectors)
    except Exception as exc:
        telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:captcha",
            message=f"[HIDE_ADS_SKIPPED] Cosmetic ad-hide skipped: {exc}",
            context={"url": getattr(page, "url", None), "error": str(exc)},
            tier="engine",
        )
        return 0


_TURNSTILE_HOST = "challenges.cloudflare.com"


async def try_turnstile_checkbox(page) -> bool:
    """Try the existing browser interaction without moving the session."""
    for frame in page.frames:
        if frame != page.main_frame and urllib.parse.urlsplit(frame.url).hostname == _TURNSTILE_HOST:
            try:
                box = await frame.query_selector("input[type=checkbox], #challenge-stage, .ctp-checkbox-label")
                if box:
                    await box.click()
                    return True
            except Exception as exc:
                telemetry_bus.record(level="INFO", subsystem="engine:browser_solver", tier="engine",
                                     message="[TURNSTILE_INTERACTION_FAILED]", context={"error": type(exc).__name__})
    return False


class BrowserSolverDaemon:
    """Daemon managing on-demand warm browser sessions with multi-tab concurrency on an actor thread."""

    def __init__(self, max_lanes: int = DEFAULT_MAX_LANES) -> None:
        self.max_lanes = max(1, int(max_lanes))
        self._actor_thread: Optional[threading.Thread] = None
        self._actor_lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_ready = threading.Event()
        self._stop_event: Optional[asyncio.Event] = None
        self._pw: Any = None
        self._browser: Any = None
        self._active_engine: Optional[str] = None
        self._camoufox_pw: Any = None
        self._camoufox_browser: Any = None
        self._camoufox_fallback = False
        self._last_used: float = 0.0
        self._last_tab_launch: float = 0.0
        self._primary_launch = asyncio.Lock()
        self._camoufox_launch = asyncio.Lock()
        self._stagger_lock: Optional[asyncio.Lock] = None
        self._lane_semaphore: Optional[asyncio.Semaphore] = None
        self._active_solves = 0
        self._package_solve_demand: dict[str, int] = {}
        from .solver_lane_policy import SolverLanePolicy
        self._lane_policy = SolverLanePolicy()
        self._stage_callback: Optional[Callable[[str, str, dict[str, Any]], None]] = None
        self._stopped_callback: Optional[Callable[[str], Optional[str]]] = None
        self._jobs_lock = threading.Lock()
        self._jobs: dict[str, set[concurrent.futures.Future]] = {}
        # Bounded warm-tab handoff pool (Solve/Render -> Follow): key = (urldefrag_url, route)
        self._warm_tabs: dict[tuple[str, str], tuple[Any, Any, float]] = {}
        self._warm_tab_max = 2
        self._warm_tab_ttl = 25.0

    @staticmethod
    def _warm_tab_key(url: str, route_proxy: str | None) -> tuple[str, str]:
        return (urllib.parse.urldefrag(str(url or "")).url, route_proxy or "direct")

    async def _reap_warm_tabs(self, *, force_all: bool = False) -> None:
        now = time.monotonic()
        stale_keys = [
            k for k, (_ctx, _page, exp) in list(self._warm_tabs.items())
            if force_all or exp <= now
        ]
        for k in stale_keys:
            entry = self._warm_tabs.pop(k, None)
            if entry is not None:
                c, p, _exp = entry
                for obj in (p, c):
                    try:
                        await obj.close()
                    except Exception:
                        pass

    async def _stash_warm_tab(self, url: str, route_proxy: str | None, ctx: Any, page: Any) -> bool:
        if ctx is None or page is None or not url:
            return False
        await self._reap_warm_tabs()
        key = self._warm_tab_key(url, route_proxy)
        old = self._warm_tabs.pop(key, None)
        if old is not None:
            for obj in (old[1], old[0]):
                try:
                    await obj.close()
                except Exception:
                    pass
        while len(self._warm_tabs) >= self._warm_tab_max:
            oldest_key = min(self._warm_tabs, key=lambda k: self._warm_tabs[k][2])
            evicted = self._warm_tabs.pop(oldest_key, None)
            if evicted is not None:
                for obj in (evicted[1], evicted[0]):
                    try:
                        await obj.close()
                    except Exception:
                        pass
        self._warm_tabs[key] = (ctx, page, time.monotonic() + self._warm_tab_ttl)
        telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:browser_solver",
            message=f"[WARM_TAB_STASHED] {key[0]} (ttl={self._warm_tab_ttl:.0f}s, pool={len(self._warm_tabs)})",
            context={"url": key[0], "pool": len(self._warm_tabs)},
            tier="engine",
        )
        return True

    async def _pop_warm_tab(self, url: str, route_proxy: str | None) -> tuple[Any, Any] | None:
        await self._reap_warm_tabs()
        key = self._warm_tab_key(url, route_proxy)
        entry = self._warm_tabs.pop(key, None)
        if entry is None:
            return None
        ctx, page, _exp = entry
        is_closed = getattr(page, "is_closed", None)
        if callable(is_closed) and is_closed():
            try:
                await ctx.close()
            except Exception:
                pass
            return None
        # Clear any narrow solver route handler before handing the live tab to button_follower.
        unroute = getattr(page, "unroute", None)
        if callable(unroute):
            try:
                await unroute("**/*")
            except Exception:
                pass
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:browser_solver",
            message=f"[WARM_TAB_REUSED] {key[0]}",
            context={"url": key[0]},
            tier="engine",
        )
        return ctx, page

    def set_stage_callback(self, cb: Optional[Callable[[str, str, dict[str, Any]], None]]) -> None:
        """Register a callback to receive real-time solver stage updates: (task_id, stage, data)."""
        self._stage_callback = cb

    def set_stopped_callback(self, cb: Optional[Callable[[str], Optional[str]]]) -> None:
        """Ask the engine whether a download was stopped; returns why, or None."""
        self._stopped_callback = cb

    @contextlib.contextmanager
    def _job(self, task_id: Optional[str], job: concurrent.futures.Future) -> Iterator[None]:
        """Let cancel_task stop this browser work while the caller waits for it."""
        if not task_id:
            yield
            return
        with self._jobs_lock:
            self._jobs.setdefault(task_id, set()).add(job)
        try:
            # A stop just before the line above found nothing to cancel, so ask now.
            if self._stopped_callback is not None and self._stopped_callback(task_id):
                job.cancel()
            yield
        finally:
            with self._jobs_lock:
                jobs = self._jobs.get(task_id, set())
                jobs.discard(job)
                if not jobs:
                    self._jobs.pop(task_id, None)

    def cancel_task(self, task_id: str) -> int:
        """Stop the browser work of a paused, canceled or deleted download."""
        with self._jobs_lock:
            jobs = list(self._jobs.get(task_id, ()))
        return sum(job.cancel() for job in jobs)

    def _notify_stage(self, task_id: Optional[str], stage: str, data: dict[str, Any]) -> None:
        """Notify registered listener of solver stage transitions."""
        try:
            if not task_id:
                from .explore_captcha import progress_sink
                if sink := progress_sink.get():
                    sink(stage, data)
            elif self._stage_callback:
                self._stage_callback(task_id, stage, data)
        except Exception as err:
            logger.warning("solver stage callback failed for %s stage %s: %s", task_id, stage, err)

    def _ensure_actor_started(self) -> None:
        with self._actor_lock:
            if self._actor_thread is None or not self._actor_thread.is_alive():
                self._loop_ready.clear()
                self._actor_thread = threading.Thread(target=self._actor_loop, name="BrowserSolverActor", daemon=True)
                self._actor_thread.start()
                if not self._loop_ready.wait(timeout=10.0):
                    raise RuntimeError("BrowserSolver actor loop failed to start within 10s")

    def _actor_loop(self) -> None:
        """Dedicated thread running asyncio loop owning async Playwright, browser, and contexts."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._primary_launch = asyncio.Lock()
        self._camoufox_launch = asyncio.Lock()
        self._stagger_lock = asyncio.Lock()
        self._lane_semaphore = asyncio.Semaphore(self.max_lanes)
        self._stop_event = asyncio.Event()
        self._loop_ready.set()
        try:
            loop.run_until_complete(self._idle_reaper_task())
        except Exception as exc:
            logger.error("BrowserSolverActor loop terminated unexpectedly: %s", exc)
        finally:
            try:
                loop.run_until_complete(self._async_reap_browser())
            except Exception:
                pass
            loop.close()
            self._loop = None

    async def _idle_reaper_task(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=10.0)
                break
            except asyncio.TimeoutError:
                pass
            if self._active_solves == 0 and (self._browser or self._camoufox_browser or self._pw or self._camoufox_pw):
                if (time.time() - self._last_used) >= IDLE_REAP_SECONDS:
                    await self._async_reap_browser()

    async def _async_reap_browser(self) -> None:
        await self._reap_warm_tabs(force_all=True)
        if not (self._browser or self._camoufox_browser or self._pw or self._camoufox_pw):
            return
        reaped: list[str] = []
        if self._browser or self._pw:
            reaped.append(self._active_engine or "browser")
            try:
                # Per-solve contexts close with their solve; closing the browser
                # disposes of any that outlived an error path.
                if self._browser:
                    await self._browser.close()
            except Exception:
                pass
            if self._pw:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
            self._browser = None
            self._pw = None
            self._active_engine = None
        if self._camoufox_browser or self._camoufox_pw:
            reaped.append("camoufox")
            if self._camoufox_browser:
                try:
                    await self._camoufox_browser.close()
                except Exception:
                    pass
            if self._camoufox_pw:
                try:
                    await self._camoufox_pw.stop()
                except Exception:
                    pass
            self._camoufox_browser = None
            self._camoufox_fallback = False
            self._camoufox_pw = None
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:captcha",
            message=f"[SOLVER_REAPED] {', '.join(reaped)} shut down on actor thread (0 MB RAM)",
            tier="engine",
        )

    async def _wait_stagger(self, min_interval: float = DEFAULT_STAGGER_INTERVAL) -> None:
        """Enforces spacing between concurrent tab launches to prevent WAF bot triggers."""
        if not self._stagger_lock:
            return
        async with self._stagger_lock:
            now = time.monotonic()
            elapsed = now - self._last_tab_launch
            if elapsed < min_interval:
                delay = min_interval - elapsed
                critical_trace.mark(
                    "solver.stagger", event="state", resource="solver_launch",
                    wait_seconds=delay,
                )
                await asyncio.sleep(delay)
            self._last_tab_launch = time.monotonic()

    async def _ensure_chromium_driver(self) -> None:
        if self._pw:
            return
        from .node_driver_manager import ensure_env_node_path
        if not ensure_env_node_path():
            raise RuntimeError("Install the browser Node driver in Setup or Captchas â†’ Solvers")
        from patchright.async_api import async_playwright
        self._pw = await async_playwright().start()

    async def _ensure_browser(self, task_id: str | None = None) -> tuple[Any, str]:
        if self._primary_launch.locked():
            self._notify_stage(task_id, "browser_wait", {})
        async with self._primary_launch:
            return await self._select_browser(task_id)

    async def _select_browser(self, task_id: str | None) -> tuple[Any, str]:
        """Return the shared browser; each solve opens its own context.

        Contexts are deliberately NOT shared. Hosters like DataNodes register a
        pending download server-side against the session cookie and then serve it
        from one shared URL (``/download``), so concurrent solves in a single
        cookie jar overwrite each other: the last step-one POST wins and the
        other lanes read a sibling's page. Turnstile still passes -- clearance is
        domain-wide -- so the solve reports success while the per-file link is
        silently lost, and the task re-resolves forever.
        """
        self._last_used = time.time()
        if self._browser:
            if self._browser.is_connected():
                engine = self._active_engine or "unknown"
                self._notify_stage(task_id, "browser_reuse", {"engine": engine})
                return self._browser, engine
            logger.info("Discarding disconnected %s browser", self._active_engine)
            self._browser = self._active_engine = None

        # After a failed primary launch, reuse the working fallback for the
        # lifetime of this warm browser. A direct Explore render doesn't pin it.
        if self._camoufox_fallback and self._camoufox_browser and self._camoufox_browser.is_connected():
            return await self._ensure_camoufox_browser(task_id)
        self._camoufox_fallback = False

        # 1. Try Clearcote (Primary)
        clearcote_exe = get_clearcote_executable()
        if clearcote_exe and clearcote_exe.exists():
            try:
                t0 = time.perf_counter()
                self._notify_stage(task_id, "browser_start", {"engine": "clearcote"})
                await self._ensure_chromium_driver()
                browser = await self._pw.chromium.launch(
                    executable_path=str(clearcote_exe),
                    headless=True,
                    args=list(CLEARCOTE_LAUNCH_ARGS),
                )
                self._browser = browser
                self._active_engine = "clearcote"
                dur = (time.perf_counter() - t0) * 1000.0
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:captcha",
                    message=f"[SOLVER_LAUNCHED] Clearcote Chromium active in {dur:.1f}ms",
                    context={"engine": "clearcote", "duration_ms": dur},
                    tier="engine",
                )
                return self._browser, "clearcote"
            except Exception as exc:
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:captcha",
                    message=f"[SOLVER_FALLBACK] Clearcote launch failed ({exc}); falling back to secondary",
                    context={"error": str(exc)},
                    tier="engine",
                )

        else:
            telemetry_bus.record(level="INFO", subsystem="engine:captcha", tier="engine",
                                 message="[SOLVER_FALLBACK] Clearcote is not installed",
                                 context={"engine": "clearcote", "reason": "missing"})

        # 2. Try Camoufox (Secondary Gecko Fallback)
        self._notify_stage(task_id, "browser_fallback", {"engine": "camoufox"})
        try:
            fallback = await self._ensure_camoufox_browser(task_id)
            self._camoufox_fallback = True
            return fallback
        except Exception as exc_camou:
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:captcha",
                message=f"[SOLVER_FALLBACK] Camoufox secondary unavailable ({exc_camou})",
                context={"error": str(exc_camou)},
                tier="engine",
            )

        # 3. Try System Google Chrome / Chromium via Patchright
        from .clearcote_manager import get_system_chrome_candidates
        chrome_candidates = get_system_chrome_candidates()
        chrome_failures: list[str] = []
        for chrome_path in chrome_candidates:
            if os.path.exists(chrome_path):
                try:
                    t0 = time.perf_counter()
                    self._notify_stage(task_id, "browser_fallback", {"engine": "system_chrome"})
                    await self._ensure_chromium_driver()
                    browser = await self._pw.chromium.launch(executable_path=chrome_path, headless=True)
                    self._browser = browser
                    self._active_engine = "system_chrome"
                    dur = (time.perf_counter() - t0) * 1000.0
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:captcha",
                        message=f"[SOLVER_LAUNCHED] System Chrome active in {dur:.1f}ms (fallback)",
                        context={"engine": "system_chrome", "duration_ms": dur},
                        tier="engine",
                    )
                    return self._browser, "system_chrome"
                except Exception as err:
                    chrome_failures.append(f"{Path(chrome_path).name}: {err}")
                    logger.warning("System Chrome launch failed for %s: %s", chrome_path, err)

        detail = f"; chrome candidates: {' | '.join(chrome_failures)}" if chrome_failures else ""
        raise RuntimeError(
            f"No automated browser solver available (Clearcote, Camoufox, or Chrome required){detail}")

    async def _async_execute_solve(
        self,
        url: str,
        timeout_seconds: float = 90.0,
        initial_cookies: Optional[dict[str, str]] = None,
        task_id: Optional[str] = None,
        completion_mode: str = "direct_or_token_wait",
    ) -> dict[str, Any]:
        """Navigate to URL, bypass Turnstile/Cloudflare, extract clearance cookies and direct links."""
        browser, engine_name = await self._ensure_browser(task_id)
        self._notify_stage(task_id, "browser_context", {"engine": engine_name})
        t0 = time.perf_counter()
        pfx = f"[{task_id[:8]}] " if task_id else ""
        t_ctx = {"task_id": task_id} if task_id else {}

        if not url:
            telemetry_bus.record(
                level="ERROR",
                subsystem="engine:captcha",
                message=f"{pfx}[SOLVER_INVALID_URL] Cannot execute solve: url is empty or None",
                context={**t_ctx, "url": str(url), "engine": engine_name},
                tier="engine",
            )
            return {"success": False, "engine": engine_name, "error": "Invalid or empty URL provided for solving"}

        # A private cookie jar per solve: the hoster's pending-download state is
        # keyed to the session, so sharing one would let concurrent lanes clobber
        # each other's link. Cached clearance is re-injected below, which is what
        # keeps a package at one user click despite the isolation.
        # The solve's route, per context: one shared browser serves every route.
        ctx = await browser.new_context(viewport={"width": 1280, "height": 720},
                                        accept_downloads=True,
                                        proxy=route_http.playwright_proxy())
        stashed_warm = False

        if initial_cookies:
            try:
                host = urllib.parse.urlsplit(url).hostname or ""
                cookie_list = [{"name": str(k), "value": str(v), "domain": host, "path": "/"} for k, v in initial_cookies.items()]
                await ctx.add_cookies(cookie_list)
            except Exception:
                pass

        target_host = (urllib.parse.urlsplit(url).hostname or "").lower()
        allowed_nav_hosts = {target_host, "challenges.cloudflare.com", "cloudflare.com", "dlproxy.uk", "mediafire.com"}

        await self._wait_stagger(DEFAULT_STAGGER_INTERVAL)
        page: Any = None
        try:
            page = await ctx.new_page()
            main_document = server_down.MainDocument(page)
            step_request_event = asyncio.Event()

            def _on_request(request: Any) -> None:
                try:
                    request_host = (urllib.parse.urlsplit(request.url).hostname or "").lower()
                    if request_host == target_host and str(request.method).upper() == "POST":
                        step_request_event.set()
                        critical_trace.mark(
                            "solver.step_advance.request", event="state",
                            method="POST", host=request_host,
                        )
                except Exception:
                    pass

            blocker = _ad_blocker()
            blocked_by_lists = list_verdicts(page, blocker, url)

            async def route_handler(route: Any) -> None:
                r = route.request
                r_url = r.url.lower()
                if r.is_navigation_request():
                    r_host = (urllib.parse.urlsplit(r_url).hostname or "").lower()
                    if not any(a in r_host for a in allowed_nav_hosts):
                        await route.abort()
                        return
                if "cloudflare" in r_url:
                    await route.continue_()
                elif is_ad_domain(r_url) or is_solver_blocked_embed(r_url) or any(ad in r_url for ad in ("dearthsongman", "monster", "cfd", "qpon", "popads", "adsterra", "monetag")):
                    await route.abort()
                elif await blocked_by_lists(r):
                    await route.abort("blockedbyclient")
                else:
                    await route.continue_()

            may_send = route_http.request_check()

            async def on_route(route: Any) -> None:
                await (route_handler(route) if await may_send() else route.abort())

            await page.route("**/*", on_route)
            page.on("dialog", lambda d: asyncio.create_task(d.dismiss()))
            page.on("popup", lambda p: asyncio.create_task(p.close()))
            page.on("request", _on_request)

            telemetry_bus.record(
                level="INFO",
                subsystem="engine:captcha",
                message=f"{pfx}[CHALLENGE_NAVIGATE] Navigating to {url} with {engine_name}...",
                context={**t_ctx, "url": url, "engine": engine_name},
                tier="engine",
            )
            self._notify_stage(task_id, "navigating", {"engine": engine_name})

            captured_direct_url: Optional[str] = None

            def _is_valid_direct_link(cand: str) -> bool:
                if not cand or not isinstance(cand, str) or not cand.startswith("http"):
                    return False
                cand_clean = cand.strip()
                cand_split = urllib.parse.urlsplit(cand_clean)
                cand_path = cand_split.path.rstrip("/")
                if cand_clean == url.strip() or cand_path in ("", "/download", "/f", "/file"):
                    return False
                cand_host = (cand_split.hostname or "").lower()
                if is_ad_domain(cand_clean) or any(ad in cand_host for ad in ("shop", "monster", "cyou", "top", "buzz", "click")):
                    return False
                return True

            async def _on_response(response: Any) -> None:
                nonlocal captured_direct_url
                if captured_direct_url:
                    return
                try:
                    resp_url_l = response.url.lower()
                    if is_ad_domain(resp_url_l):
                        return
                    ct = (response.headers.get("content-type") or "").lower()
                    if response.status == 200 and ("application/json" in ct or "text/json" in ct or "text/plain" in ct or "/download" in resp_url_l):
                        host_target = (urllib.parse.urlsplit(url).hostname or "").lower()
                        if not any(trusted in resp_url_l for trusted in (host_target, "datanodes.to", "dlproxy.uk", "mediafire.com")):
                            return
                        body = None
                        try:
                            body = await response.json()
                        except Exception:
                            body = None
                        if isinstance(body, dict):
                            link = body.get("link") or body.get("direct-link") or body.get("url") or body.get("direct")
                            if link and isinstance(link, str):
                                link = urllib.parse.unquote(link)
                                if _is_valid_direct_link(link):
                                    captured_direct_url = link
                                    self._notify_stage(task_id, "primed", {"direct_url": link})
                                    telemetry_bus.record(
                                        level="INFO",
                                        subsystem="engine:captcha",
                                        message=f"{pfx}[SOLVER_INTERCEPT] Captured direct URL via response interception",
                                        context={**t_ctx, "direct_url": link[:120], "engine": engine_name},
                                        tier="engine",
                                    )
                    elif response.status in (301, 302, 303, 307, 308):
                        loc = response.headers.get("location") or ""
                        if _is_valid_direct_link(loc):
                            loc_host = (urllib.parse.urlsplit(loc).hostname or "").lower()
                            if any(trusted in loc_host for trusted in ("dlproxy.uk", "mediafire.com")):
                                captured_direct_url = loc
                                self._notify_stage(task_id, "primed", {"direct_url": loc})
                except Exception:
                    pass

            async def _on_download(download: Any) -> None:
                nonlocal captured_direct_url
                try:
                    d_url = download.url
                    if d_url and _is_valid_direct_link(d_url):
                        captured_direct_url = d_url
                        self._notify_stage(task_id, "primed", {"direct_url": d_url})
                except Exception:
                    pass

            page.on("response", lambda r: asyncio.create_task(_on_response(r)))
            page.on("download", lambda d: asyncio.create_task(_on_download(d)))

            try:
                with critical_trace.span(
                    "solver.navigation", resource="browser", resource_id=engine_name,
                    host=target_host,
                ):
                    await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_seconds * 1000))
                    self._notify_stage(task_id, "browser_check", {"engine": engine_name})
            except Exception as exc:
                telemetry_bus.record(
                    level="ERROR",
                    subsystem="engine:captcha",
                    message=f"{pfx}[SOLVER_NAVIGATION_FAILED] Browser navigation failed: {exc}",
                    context={**t_ctx, "url": url, "engine": engine_name, "page_type": type(page).__name__},
                    tier="engine",
                )
                return {"success": False, "engine": engine_name, "error": f"Browser navigation failed: {exc}"}

            if blocker is not None:
                await hide_ads(page, blocker)

            # Step advance: If page has an advance button (e.g. #method_free on DataNodes), click it
            saw_step_advance = False
            clicked_step2_button = False
            try:
                btn_free = await page.query_selector("#method_free")
                if btn_free:
                    saw_step_advance = True
                    self._notify_stage(task_id, "step_advance", {})
                    try:
                        await page.evaluate("() => { const b = document.getElementById('method_free'); if (b) b.disabled = false; }")
                    except Exception:
                        pass
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:captcha",
                        message=f"{pfx}[SOLVER_STEP_ADVANCE] Clicking #method_free to advance to download step...",
                        context={**t_ctx, "url": url, "engine": engine_name},
                        tier="engine",
                    )
                    with critical_trace.span(
                        "solver.step_advance", resource="browser", resource_id=engine_name,
                        acknowledgement="readiness_union",
                    ):
                        step_request_event.clear()
                        await advance_and_wait(
                            page,
                            btn_free,
                            step_selector="#method_free",
                            readiness_selectors=(
                                "download-countdown",
                                ".cf-turnstile",
                                "[data-sitekey]",
                                "[name='cf-turnstile-response']",
                                "#download-link",
                            ),
                            request_event=step_request_event,
                            click_script="() => document.getElementById('method_free')?.click()",
                            # Live traces show DataNodes' first synthetic click
                            # occasionally dispatches nothing. Waiting 12 seconds
                            # before the evidence-gated retry dominated the whole
                            # solve; two seconds is ample to observe a POST, DOM,
                            # URL, timer, widget, or response on this host.
                            timeout_seconds=(
                                DATANODES_STEP_ADVANCE_ACK_SECONDS
                                if target_host == "datanodes.to"
                                else 12.0
                            ),
                        )
            except Exception:
                pass

            t_poll_start = time.perf_counter()
            resolved = False
            final_title = ""
            harvested_cookies: dict[str, str] = {}
            turnstile_token: Optional[str] = None
            token_acquired_at: Optional[float] = None
            saw_turnstile = False
            saw_cloudflare_interstitial = False
            last_heartbeat = t_poll_start
            timer_detected = False
            timer_start_time: Optional[float] = None
            timer_initial_seconds: int = 0
            timer_source: str = "none"
            last_notified_sec: Optional[int] = None
            timer_baseline_url = ""
            timer_baseline_title = ""
            timer_parse_miss_url = ""

            while (time.perf_counter() - t_poll_start) < timeout_seconds:
                elapsed = time.perf_counter() - t_poll_start
                try:
                    cookies_list = await ctx.cookies()
                    cookies = {c["name"]: c["value"] for c in cookies_list}
                except Exception:
                    cookies = {}
                try:
                    title = await page.title() or ""
                except Exception:
                    title = ""
                final_title = title
                try:
                    current_url = page.url or url
                except Exception:
                    current_url = url

                # Re-baseline countdown tracking whenever the page navigates or the
                # document title changes: a new page means a new (or absent) countdown.
                title_changed = bool(title) and bool(timer_baseline_title) and title != timer_baseline_title
                if current_url != timer_baseline_url or title_changed:
                    if timer_detected or last_notified_sec is not None:
                        telemetry_bus.record(
                            level="INFO",
                            subsystem="engine:captcha",
                            message=f"{pfx}[TIMER_REBASELINE] Page changed ({current_url!r}, title={title!r}) â€” resetting countdown tracking",
                            context={
                                **t_ctx,
                                "url": current_url,
                                "title": title,
                                "previous_title": timer_baseline_title,
                                "timer_source": timer_source,
                                "previous_seconds": timer_initial_seconds,
                                "previous_remaining": last_notified_sec,
                            },
                            tier="engine",
                        )
                    timer_baseline_url = current_url
                    timer_baseline_title = title
                    timer_detected = False
                    timer_start_time = None
                    timer_initial_seconds = 0
                    timer_source = "none"
                    last_notified_sec = None

                if time.perf_counter() - last_heartbeat >= 3.0:
                    last_heartbeat = time.perf_counter()
                    telemetry_bus.record(
                        level="DEBUG",
                        subsystem="engine:captcha",
                        message=f"{pfx}[SOLVER_HEARTBEAT] Solving in progress ({elapsed:.1f}s elapsed, engine={engine_name}, saw_turnstile={saw_turnstile})",
                        context={**t_ctx, "elapsed_s": round(elapsed, 1), "engine": engine_name, "saw_turnstile": saw_turnstile,
                                 "has_token": bool(turnstile_token), "has_direct_url": bool(captured_direct_url)},
                        tier="engine",
                    )

                if captured_direct_url:
                    resolved = True
                    harvested_cookies = cookies
                    break

                # Timer detection and second-by-second countdown tracking (runs in parallel with Turnstile solve)
                try:
                    dom_timer = await page.evaluate(TimerDetector.extract_dom_script())
                    live_html = ""
                    if not (dom_timer and dom_timer.get("has_timer")):
                        # Fallback: parse the live DOM with the server-side ranked detector,
                        # which is robust to Vue attribute/prop variations the JS snippet
                        # can miss (e.g. <download-countdown :countdown="10">).
                        try:
                            live_html = await page.content()
                            fallback_candidates = TimerDetector.detect_candidates(live_html)
                            fallback_best = TimerDetector.best_candidate(fallback_candidates)
                            if fallback_best is not None:
                                dom_timer = {
                                    "has_timer": True,
                                    "seconds": fallback_best.seconds,
                                    "source": f"html:{fallback_best.source}",
                                }
                        except Exception as fallback_exc:
                            telemetry_bus.record(
                                level="DEBUG",
                                subsystem="engine:captcha",
                                message=f"{pfx}[TIMER_HTML_FALLBACK_FAILED] {fallback_exc}",
                                context={**t_ctx, "url": url},
                                tier="engine",
                            )
                    if not (dom_timer and dom_timer.get("has_timer")):
                        # Loud parse-miss diagnostic (once per page) with a DOM snippet.
                        if current_url != timer_parse_miss_url:
                            timer_parse_miss_url = current_url
                            snippet = re.sub(r"\s+", " ", live_html or "")[:240]
                            telemetry_bus.record(
                                level="WARN",
                                subsystem="engine:captcha",
                                message=f"{pfx}[TIMER_PARSE_MISS] No countdown timer parsed on page (url={current_url!r}, title={title!r})",
                                context={**t_ctx, "url": current_url, "title": title, "dom_snippet": snippet},
                                tier="engine",
                            )
                    if dom_timer and dom_timer.get("has_timer"):
                        curr_secs = int(dom_timer.get("seconds", 0))
                        if not timer_detected:
                            timer_detected = True
                            timer_start_time = time.perf_counter()
                            timer_initial_seconds = curr_secs
                            timer_source = str(dom_timer.get("source", "dom"))
                            critical_trace.mark(
                                "solver.timer.detected", event="state",
                                seconds=timer_initial_seconds, source=timer_source,
                            )
                            telemetry_bus.record(
                                level="INFO",
                                subsystem="engine:captcha",
                                message=f"{pfx}[TIMER_DETECTED] Countdown timer detected: {timer_initial_seconds}s (source: {timer_source})",
                                context={**t_ctx, "seconds": timer_initial_seconds, "source": timer_source},
                                tier="engine",
                            )

                        if timer_start_time is not None:
                            elapsed_timer = time.perf_counter() - timer_start_time
                            computed_remaining = max(0, timer_initial_seconds - int(elapsed_timer))
                            remaining = min(computed_remaining, curr_secs) if curr_secs > 0 else computed_remaining
                        else:
                            remaining = curr_secs

                        if remaining != last_notified_sec:
                            last_notified_sec = remaining
                            self._notify_stage(task_id, "countdown", {"countdown_seconds": remaining})
                            telemetry_bus.record(
                                level="DEBUG",
                                subsystem="engine:captcha",
                                message=f"{pfx}[TIMER_TICK] Countdown: {remaining}s remaining",
                                context={**t_ctx, "countdown_seconds": remaining},
                                tier="engine",
                            )
                            if remaining == 0:
                                critical_trace.mark(
                                    "solver.timer.satisfied", event="state", source=timer_source,
                                )
                                telemetry_bus.record(
                                    level="INFO",
                                    subsystem="engine:captcha",
                                    message=f"{pfx}[TIMER_COMPLETED] Countdown reached 0s",
                                    context={**t_ctx},
                                    tier="engine",
                                )
                except Exception as timer_exc:
                    telemetry_bus.record(
                        level="WARN",
                        subsystem="engine:captcha",
                        message=f"{pfx}[TIMER_DETECT_FAILED] {timer_exc}",
                        context={**t_ctx, "url": url},
                        tier="engine",
                    )
                try:
                    val = await page.evaluate("""() => {
                        let el = document.querySelector('input[name=cf-turnstile-response], [name=cf-turnstile-response]');
                        return el ? el.value : null;
                    }""")
                    if val and len(val.strip()) > 10:
                        turnstile_token = val.strip()
                except Exception:
                    pass

                # If Turnstile token not yet acquired, attempt to click challenge checkbox in iframe
                if not turnstile_token:
                    await try_turnstile_checkbox(page)

                has_turnstile_widget = False
                try:
                    has_turnstile_widget = bool(await page.query_selector(".cf-turnstile, [name=cf-turnstile-response], iframe[src*='challenges.cloudflare.com']"))
                except Exception:
                    pass

                if has_turnstile_widget and not saw_turnstile:
                    saw_turnstile = True
                    critical_trace.mark("solver.turnstile.detected", event="state")
                    self._notify_stage(task_id, "turnstile_detected", {})
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:captcha",
                        message=f"{pfx}[SOLVER_WIDGET_FOUND] Turnstile widget detected on page ({elapsed:.1f}s)",
                        context={**t_ctx, "url": url, "engine": engine_name, "elapsed_s": round(elapsed, 1)},
                        tier="engine",
                    )

                if turnstile_token and token_acquired_at is None:
                    token_acquired_at = elapsed
                    critical_trace.mark(
                        "solver.turnstile.solved", event="state", elapsed_seconds=elapsed,
                    )
                    self._notify_stage(task_id, "turnstile_solved", {})
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:captcha",
                        message=(
                            f"{pfx}[SOLVER_TOKEN_ACQUIRED] Turnstile token acquired"
                            + ("; provider continuation will submit it" if completion_mode == "token" else ", awaiting direct URL/countdown...")
                        ),
                        context={
                            **t_ctx,
                            "elapsed_s": round(elapsed, 1),
                            "engine": engine_name,
                            "completion_mode": completion_mode,
                        },
                        tier="engine",
                    )

                # A resumable provider already owns the original step-two form,
                # cookies and countdown deadline. Its browser lane exists only to
                # acquire a fresh challenge token; waiting here for the browser to
                # rediscover a direct URL duplicates the provider operation and
                # serialized multipart packages by another 15-30 seconds.
                if turnstile_token and completion_mode == "token":
                    resolved = True
                    harvested_cookies = cookies
                    critical_trace.mark(
                        "solver.token_completion", event="state",
                        elapsed_seconds=elapsed,
                    )
                    break

                if saw_turnstile and not captured_direct_url:
                    try:
                        dl_el = await page.query_selector("#download-link[href], a[id='download-link'][href]")
                        if dl_el:
                            href = await dl_el.get_attribute("href")
                            if href and href.startswith("http") and not is_ad_domain(href):
                                captured_direct_url = urllib.parse.unquote(href)
                                self._notify_stage(task_id, "primed", {"direct_url": captured_direct_url})
                                telemetry_bus.record(
                                    level="INFO",
                                    subsystem="engine:captcha",
                                    message=f"{pfx}[SOLVER_DOM_LINK] Captured direct URL via DOM #download-link",
                                    context={**t_ctx, "direct_url": captured_direct_url[:120], "engine": engine_name},
                                    tier="engine",
                                )
                                resolved = True
                                harvested_cookies = cookies
                                break
                    except Exception:
                        pass

                # If on Step 2, click download/start button once conditions are met:
                # - If Turnstile challenge present: token must be acquired AND countdown reached 0 (or no timer)
                # - If no Turnstile challenge: countdown reached 0 (or no timer)
                can_click_button = False
                if not clicked_step2_button:
                    can_click_button = step2_click_ready(
                        has_token=bool(turnstile_token),
                        timer_detected=timer_detected,
                        timer_remaining=last_notified_sec,
                        saw_step_advance=saw_step_advance,
                        has_widget=has_turnstile_widget or saw_turnstile,
                    )

                if can_click_button:
                    # Strip invisible ad overlay traps before clicking
                    try:
                        await page.evaluate("""() => {
                            document.querySelectorAll('div[style*="position: fixed"], div[style*="z-index: 2147483647"]').forEach(el => {
                                if (!el.querySelector('download-countdown, button, form')) el.remove();
                            });
                        }""")
                    except Exception:
                        pass
                    try:
                        btn_ready = await page.evaluate("""() => {
                            let b = Array.from(document.querySelectorAll('button')).find(
                                x => (x.innerText || '').includes('Download') || (x.innerText || '').includes('Start')
                            );
                            if (b && !b.disabled) {
                                b.click();
                                return true;
                            }
                            return false;
                        }""")
                        if btn_ready:
                            clicked_step2_button = True
                            critical_trace.mark(
                                "solver.step2.click", event="state",
                                timer_detected=timer_detected,
                                timer_remaining=last_notified_sec,
                                has_turnstile_token=bool(turnstile_token),
                            )
                            self._notify_stage(task_id, "step2_clicked", {})
                            telemetry_bus.record(
                                level="INFO",
                                subsystem="engine:captcha",
                                message=f"{pfx}[SOLVER_STEP2_CLICK] Clicked active download button on Step 2 (Turnstile={bool(turnstile_token)}, Timer={last_notified_sec if last_notified_sec is not None else 'none'})",
                                context={
                                    **t_ctx,
                                    "url": url,
                                    "engine": engine_name,
                                    "timer_detected": timer_detected,
                                    "timer_source": timer_source,
                                    "timer_remaining": last_notified_sec,
                                },
                                tier="engine",
                            )
                    except Exception:
                        pass

                is_interstitial_now = _is_challenge_interstitial_title(title)
                if not saw_cloudflare_interstitial and is_interstitial_now:
                    saw_cloudflare_interstitial = True

                if turnstile_token:
                    if captured_direct_url:
                        resolved = True
                        harvested_cookies = cookies
                        break
                    # Check if page has countdown or step-advance form in progress
                    has_countdown = timer_detected and (last_notified_sec is not None and last_notified_sec > 0)
                    wait_limit = 15.0 if (has_countdown or saw_step_advance) else 3.5
                    if (elapsed - token_acquired_at) >= wait_limit or elapsed >= (timeout_seconds - 1.0):
                        resolved = True
                        harvested_cookies = cookies
                        break
                elif interstitial_cleared(
                    saw_interstitial=saw_cloudflare_interstitial,
                    is_interstitial_now=is_interstitial_now,
                    has_widget_now=has_turnstile_widget,
                    saw_step_advance=saw_step_advance,
                    title=title,
                ):
                    resolved = True
                    harvested_cookies = cookies
                    break
                elif ("cf_clearance" in cookies and not has_turnstile_widget and not is_interstitial_now and not saw_step_advance
                      and not (title.lower().startswith("loading ") and elapsed < timeout_seconds / 2)):  # the page behind it is still opening
                    resolved = True
                    harvested_cookies = cookies
                    break
                elif has_turnstile_widget or saw_turnstile or saw_step_advance:
                    await asyncio.sleep(0.3)
                    continue
                elif elapsed >= 5.0 and not saw_turnstile and not saw_step_advance and not has_turnstile_widget and not is_interstitial_now:
                    resolved = True
                    harvested_cookies = cookies
                    break

                await asyncio.sleep(0.35)

            dur = (time.perf_counter() - t0) * 1000.0

            down = None
            if not captured_direct_url and not turnstile_token:
                try:
                    title_now = await page.title() or ""
                    on_check = _is_challenge_interstitial_title(title_now) or bool(await page.query_selector(
                        ".cf-turnstile, [name=cf-turnstile-response], iframe[src*='challenges.cloudflare.com']"))
                    down = None if on_check else main_document.server_error(title_now)
                except Exception:
                    pass  # an unreadable page is judged by the rules below
            if down:
                ua_val = ""
                try:
                    ua_val = await page.evaluate("navigator.userAgent")
                    harvested_cookies = {c["name"]: c["value"] for c in await ctx.cookies()}
                except Exception:
                    pass
                if harvested_cookies:  # a check that was passed stays passed
                    clearance_cache.set_clearance(url, harvested_cookies, user_agent=ua_val)
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:captcha",
                    message=f"{pfx}[SOLVER_SITE_DOWN] The page behind {url} is a server error ({down})",
                    context={**t_ctx, "url": url, "engine": engine_name, "status": down, "title": final_title},
                    duration_ms=dur,
                    tier="engine",
                )
                return {"success": False, "engine": engine_name, "server_status": down,
                        "error": server_down.message(down), "cookies": harvested_cookies, "user_agent": ua_val}

            if resolved:
                ua_val = ""
                try:
                    ua_val = await page.evaluate("navigator.userAgent")
                except Exception:
                    pass
                try:
                    solved_html = await page.content()
                    if solved_html:
                        from .media_hydrator import cache_solved_html
                        cache_solved_html(url, solved_html)
                except Exception:
                    pass
                if harvested_cookies:
                    clearance_cache.set_clearance(
                        url,
                        harvested_cookies,
                        user_agent=ua_val,
                    )
                if captured_direct_url and not direct_url_matches_request(url, captured_direct_url):
                    telemetry_bus.record(
                        level="ERROR",
                        subsystem="engine:captcha",
                        message=f"{pfx}[SOLVER_LINK_MISMATCH] Captured a direct URL for a different file; "
                                f"discarding (wanted '{_url_filename(url)}', got '{_url_filename(captured_direct_url)}')",
                        context={**t_ctx, "url": url, "direct_url": captured_direct_url[:160],
                                 "engine": engine_name},
                        tier="engine",
                    )
                    return {
                        "success": False,
                        "engine": engine_name,
                        "cookies": harvested_cookies,
                        "user_agent": ua_val,
                        "error": "Solver captured a direct URL belonging to a different file",
                    }
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:captcha",
                    message=f"{pfx}[CHALLENGE_SOLVED] Passed challenge on {url} in {dur:.1f}ms ({engine_name})"
                           + (f" â€” direct URL captured" if captured_direct_url else ""),
                    context={
                        **t_ctx,
                        "url": url,
                        "engine": engine_name,
                        "title": final_title,
                        "cookies": list(harvested_cookies.keys()),
                        "has_turnstile_token": bool(turnstile_token),
                        "has_direct_url": bool(captured_direct_url),
                        "saw_turnstile": saw_turnstile,
                    },
                    duration_ms=dur,
                    tier="engine",
                )
                final_html = ""
                try:
                    final_html = await page.content()
                except Exception:
                    pass
                final_page_url = page.url or url
                if not captured_direct_url and final_page_url:
                    try:
                        stashed_warm = await self._stash_warm_tab(final_page_url, route_http.active_proxy(), ctx, page)
                    except Exception:
                        stashed_warm = False
                return {
                    "success": True,
                    "engine": engine_name,
                    "cookies": harvested_cookies,
                    "user_agent": ua_val,
                    "title": final_title,
                    "url": final_page_url,
                    "html": final_html,
                    "turnstile_token": turnstile_token,
                    "direct_url": captured_direct_url,
                    "duration_ms": dur,
                    "warm_tab_stashed": stashed_warm,
                    "timer": {
                        "detected": timer_detected,
                        "seconds": timer_initial_seconds,
                        "source": timer_source,
                        "remaining": last_notified_sec if last_notified_sec is not None else 0,
                    },
                }
            else:
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:captcha",
                    message=f"{pfx}[CHALLENGE_TIMEOUT] Solver {engine_name} timed out on {url} ({final_title})",
                    context={**t_ctx, "url": url, "engine": engine_name, "title": final_title, "saw_turnstile": saw_turnstile},
                    tier="engine",
                )
                return {
                    "success": False,
                    "engine": engine_name,
                    "error": f"Challenge resolution timed out ({final_title})",
                    "timer": {
                        "detected": timer_detected,
                        "seconds": timer_initial_seconds,
                        "source": timer_source,
                        "remaining": last_notified_sec if last_notified_sec is not None else 0,
                    },
                }

        finally:
            if not stashed_warm:
                try:
                    await page.close()
                except Exception:
                    pass
                try:
                    await ctx.close()
                except Exception:
                    pass
            self._last_used = time.time()

    async def _execute_solve_on_actor(
        self,
        url: str,
        timeout_seconds: float = 90.0,
        initial_cookies: Optional[dict[str, str]] = None,
        task_id: Optional[str] = None,
        completion_mode: str = "direct_or_token_wait",
    ) -> dict[str, Any]:
        """Actor thread execution hook for challenge resolution."""
        from . import fileditch_page
        if fileditch_page.handles(url):
            return await fileditch_page.solve(self, url, timeout_seconds, initial_cookies, task_id)
        return await self._async_execute_solve(
            url, timeout_seconds, initial_cookies, task_id, completion_mode,
        )

    async def _dispatch_solve(
        self,
        url: str,
        timeout_seconds: float,
        initial_cookies: Optional[dict[str, str]],
        task_id: Optional[str],
        completion_mode: str,
        future: concurrent.futures.Future,
        trace_identity: critical_trace.TraceIdentity,
        route_proxy: str | None = None,
    ) -> None:
        self._active_solves += 1
        self._last_used = time.time()
        # This coroutine runs as its own Task on the actor loop: binding here
        # scopes the caller's route to this one solve.
        route_http.bind_task_route(route_proxy)
        try:
            with critical_trace.bind(
                package_id=trace_identity.package_id,
                task_id=trace_identity.task_id or task_id,
                part_number=trace_identity.part_number,
                attempt_id=trace_identity.attempt_id,
                span_id=trace_identity.span_id,
                parent_span_id=trace_identity.parent_span_id,
            ):
                if not self._lane_semaphore:
                    self._lane_semaphore = asyncio.Semaphore(self.max_lanes)
                critical_trace.mark(
                    "solver.lane.queued", event="state", resource="solver_lane",
                    max_lanes=self.max_lanes,
                )
                package_id = trace_identity.package_id or ""
                if package_id:
                    self._package_solve_demand[package_id] = self._package_solve_demand.get(package_id, 0) + 1
                self._notify_stage(task_id, "solver_queued", {})
                queued_at_ns = time.perf_counter_ns()
                async with self._lane_semaphore:
                    queue_wait_seconds = (time.perf_counter_ns() - queued_at_ns) / 1_000_000_000
                    demand = self._package_solve_demand.get(package_id, 1) if package_id else 1
                    recommended = self._lane_policy.recommended_limit(
                        current_limit=self.max_lanes,
                        package_demand=demand,
                        queue_wait_seconds=queue_wait_seconds,
                    )
                    if recommended > self.max_lanes:
                        added = recommended - self.max_lanes
                        self.max_lanes = recommended
                        for _ in range(added):
                            self._lane_semaphore.release()
                        critical_trace.mark(
                            "solver.lane.expanded", event="state", resource="solver_lane",
                            max_lanes=self.max_lanes, package_demand=demand,
                            queue_wait_seconds=queue_wait_seconds,
                        )
                    with critical_trace.span("solver.solve", resource="solver_lane"):
                        res_coro_or_val = self._execute_solve_on_actor(
                            url, timeout_seconds, initial_cookies, task_id, completion_mode,
                        )
                        if asyncio.iscoroutine(res_coro_or_val):
                            res = await res_coro_or_val
                        else:
                            res = res_coro_or_val
                        critical_trace.mark(
                            "solver.result", event="state", success=bool(res.get("success")),
                            engine=res.get("engine"), has_direct_url=bool(res.get("direct_url")),
                        )
                        if not future.done():
                            future.set_result(res)
        except Exception as exc:
            if not future.done():
                future.set_exception(exc)
        finally:
            package_id = trace_identity.package_id or ""
            if package_id:
                remaining = self._package_solve_demand.get(package_id, 1) - 1
                if remaining > 0:
                    self._package_solve_demand[package_id] = remaining
                else:
                    self._package_solve_demand.pop(package_id, None)
            self._active_solves -= 1
            self._last_used = time.time()

    def solve_challenge_sync(
        self,
        url: str,
        timeout_seconds: float = 90.0,
        initial_cookies: Optional[dict[str, str]] = None,
        task_id: Optional[str] = None,
        completion_mode: str = "direct_or_token_wait",
        route_proxy: Any = route_http.ACTIVE,
    ) -> dict[str, Any]:
        """Submit challenge job to pinned actor queue and wait on future."""
        # Captured on the caller's thread, where the task's route is bound;
        # clearance cookies are tied to the IP that earned them.
        if route_proxy is route_http.ACTIVE:
            route_proxy = route_http.active_proxy()
        self._ensure_actor_started()
        if not self._loop or not self._loop.is_running():
            raise RuntimeError("BrowserSolver actor event loop is not running")

        future = concurrent.futures.Future()
        trace_identity = critical_trace.current_identity()
        critical_trace.mark("solver.submitted", event="state", resource="solver_lane")
        job = asyncio.run_coroutine_threadsafe(
            self._dispatch_solve(
                url, timeout_seconds, initial_cookies, task_id, completion_mode,
                future, trace_identity, route_proxy,
            ),
            self._loop,
        )

        def _on_stop(stopped: concurrent.futures.Future) -> None:
            if stopped.cancelled() and not future.done():
                future.set_result({"success": False, "cancelled": True, "engine": self._active_engine or "actor_queue",
                                   "error": "The download was stopped"})

        job.add_done_callback(_on_stop)
        try:
            with self._job(task_id, job):
                return future.result(timeout=timeout_seconds + 15.0)
        except concurrent.futures.TimeoutError:
            return {
                "success": False,
                "engine": self._active_engine or "actor_queue",
                "error": f"Solver actor queue wait timed out after {timeout_seconds + 15.0:.1f}s",
            }

    async def solve_challenge_async(
        self,
        url: str,
        timeout_seconds: float = 90.0,
        initial_cookies: Optional[dict[str, str]] = None,
        task_id: Optional[str] = None,
        completion_mode: str = "direct_or_token_wait",
    ) -> dict[str, Any]:
        """Asynchronously await challenge resolution from the pinned actor queue."""
        self._ensure_actor_started()
        loop = asyncio.get_running_loop()
        # run_in_executor does not carry context: the copy brings the route's id, the proxy goes explicitly.
        return await loop.run_in_executor(
            None,
            contextvars.copy_context().run,
            self.solve_challenge_sync,
            url,
            timeout_seconds,
            initial_cookies,
            task_id,
            completion_mode,
            route_http.active_proxy(),
        )

    def follow_download_sync(
        self,
        url: str,
        timeout_seconds: float = 150.0,
        initial_cookies: list[dict[str, Any]] | None = None,
        http_credentials: dict[str, str] | None = None,
        button_hint: dict[str, Any] | None = None,
        referer: str = "",
        disable_adblock: bool = False,
    ) -> dict[str, Any]:
        """Click through from `url` to the file it leads to (see button_follower)."""
        route_proxy = route_http.active_proxy()  # captured here, where the caller's route is bound
        self._ensure_actor_started()
        if not self._loop or not self._loop.is_running():
            raise RuntimeError("BrowserSolver actor event loop is not running")
        future = asyncio.run_coroutine_threadsafe(
            self._async_follow(
                url,
                route_proxy,
                initial_cookies=initial_cookies,
                http_credentials=http_credentials,
                button_hint=button_hint,
                referer=referer,
                disable_adblock=disable_adblock,
            ),
            self._loop,
        )
        try:
            from .live_challenge import result_within
            with self._job(critical_trace.current_identity().task_id, future):
                return result_within(future, timeout_seconds)
        except concurrent.futures.TimeoutError:
            future.cancel()
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:button_follower",
                message=f"[FOLLOW_TIMEOUT] follow_download timed out after {timeout_seconds:.0f}s",
                context={"url": url, "timeout_seconds": timeout_seconds, "has_hint": bool(button_hint)},
                tier="engine",
            )
            return {"start_url": url, "final_url": url, "direct_url": None, "hops": [], "rejected": [],
                    "captcha": False, "error": f"gave up after {timeout_seconds:.0f}s"}

    async def _async_follow(
        self,
        url: str,
        route_proxy: str | None,
        initial_cookies: list[dict[str, Any]] | None = None,
        http_credentials: dict[str, str] | None = None,
        button_hint: dict[str, Any] | None = None,
        referer: str = "",
        disable_adblock: bool = False,
    ) -> dict[str, Any]:
        self._active_solves += 1
        try:
            return await self._follow_in_browser(
                url, route_proxy, initial_cookies, http_credentials, button_hint, referer,
                disable_adblock=disable_adblock,
            )
        finally:
            self._active_solves -= 1
            self._last_used = time.time()

    async def _follow_in_browser(
        self, url: str, route_proxy: str | None, initial_cookies: list[dict[str, Any]] | None,
        http_credentials: dict[str, str] | None, button_hint: dict[str, Any] | None, referer: str = "",
        *, disable_adblock: bool = False,
    ) -> dict[str, Any]:
        from .button_follower import follow
        from .host_capability import host_capability_cache
        route_http.bind_task_route(route_proxy)
        reused = None if disable_adblock else await self._pop_warm_tab(url, route_proxy)
        if reused is not None:
            ctx, page = reused
            already_loaded = True
        else:
            already_loaded = False
            cap = host_capability_cache.get(url)
            if cap and cap.preferred_engine == "camoufox":
                try:
                    browser, _engine = await self._ensure_camoufox_browser()
                except Exception as exc:
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:button_follower",
                        message=f"[FOLLOW_FALLBACK] Camoufox preferred for {cap.host} but unavailable ({exc}); using primary",
                        tier="engine",
                    )
                    browser, _engine = await self._ensure_browser()
            else:
                browser, _engine = await self._ensure_browser()
            ctx_kwargs: dict[str, Any] = {
                "viewport": {"width": 1280, "height": 900},
                "accept_downloads": True,
                "proxy": route_http.playwright_proxy(),
            }
            if http_credentials:
                ctx_kwargs["http_credentials"] = http_credentials
            ctx = await browser.new_context(**ctx_kwargs)
            if initial_cookies:
                try:
                    await ctx.add_cookies(initial_cookies)
                except Exception:
                    pass
            page = await ctx.new_page()
        follow_result: dict[str, Any] | None = None
        try:
            blocker = None if disable_adblock else _ad_blocker()
            try:
                from .plugins import PluginRegistry
                _plugins = PluginRegistry()
            except Exception:
                _plugins = None
            follow_result = (await follow(
                page, url, blocker, button_hint=button_hint, plugins=_plugins,
                referer=referer, already_loaded=already_loaded,
            )).to_dict()
            return follow_result
        finally:
            # H12: Guaranteed cookie sync-back to clearance_cache from active tab + direct/final target hosts.
            try:
                active_page = ctx.pages[-1] if getattr(ctx, "pages", None) else page
                ctx_cookies = await ctx.cookies()
                if ctx_cookies:
                    ua_now = ""
                    try:
                        ua_now = str(await active_page.evaluate("() => navigator.userAgent") or "")
                    except Exception:
                        try:
                            ua_now = str(await page.evaluate("() => navigator.userAgent") or "")
                        except Exception:
                            pass
                    candidate_urls: list[str] = []
                    for u in (
                        (follow_result or {}).get("direct_url"),
                        (follow_result or {}).get("final_url"),
                        getattr(active_page, "url", ""),
                        getattr(page, "url", ""),
                        url,
                    ):
                        su = str(u or "").strip()
                        if su.startswith(("http://", "https://")) and su not in candidate_urls:
                            candidate_urls.append(su)
                    seen_hosts: set[str] = set()
                    for target_u in candidate_urls:
                        host = (urllib.parse.urlsplit(target_u).hostname or "").lower()
                        if not host or host in seen_hosts:
                            continue
                        seen_hosts.add(host)
                        jar = {}
                        for c in ctx_cookies:
                            name = str(c.get("name") or "")
                            val = c.get("value")
                            if not name or val is None:
                                continue
                            cdom = str(c.get("domain") or "").lstrip(".").lower()
                            if not cdom or host == cdom or host.endswith("." + cdom):
                                jar[name] = str(val)
                        if jar:
                            clearance_cache.set_clearance(target_u, jar, user_agent=ua_now)
            except Exception:
                pass
            try:
                await ctx.close()
            except Exception:
                pass

    def start_visit(self, visit: Any, *, cookies: list[dict[str, Any]] | None = None,
                    viewport: dict[str, int] | None = None) -> concurrent.futures.Future:
        """Run `visit(context, blocker)` in a private browser context on the caller's route, for as long as it takes."""
        route_proxy = route_http.active_proxy()
        self._ensure_actor_started()
        if not self._loop or not self._loop.is_running():
            raise RuntimeError("BrowserSolver actor event loop is not running")

        async def work() -> None:
            route_http.bind_task_route(route_proxy)
            self._active_solves += 1
            try:
                browser, _engine = await self._ensure_browser()
                context = await browser.new_context(viewport=viewport, accept_downloads=True, proxy=route_http.playwright_proxy())
                try:
                    if cookies:
                        await context.add_cookies(cookies)
                    await visit(context, _ad_blocker())
                finally:
                    await context.close()
            finally:
                self._active_solves -= 1
                self._last_used = time.time()

        return asyncio.run_coroutine_threadsafe(work(), self._loop)

    async def _ensure_camoufox_browser(self, task_id: str | None = None) -> tuple[Any, str]:
        if self._camoufox_launch.locked():
            self._notify_stage(task_id, "browser_wait", {"engine": "camoufox"})
        async with self._camoufox_launch:
            return await self._get_camoufox(task_id)

    async def _get_camoufox(self, task_id: str | None) -> tuple[Any, str]:
        """Launch or reuse the slim Camoufox Gecko browser via Playwright Firefox."""
        self._last_used = time.time()
        if self._camoufox_browser:
            if self._camoufox_browser.is_connected():
                self._notify_stage(task_id, "browser_reuse", {"engine": "camoufox"})
                return self._camoufox_browser, "camoufox"
            logger.info("Discarding disconnected Camoufox browser")
            self._camoufox_browser = None

        camoufox_exe = get_camoufox_executable()
        if not camoufox_exe or not camoufox_exe.is_file():
            raise RuntimeError("Camoufox executable is not installed")

        self._notify_stage(task_id, "browser_start", {"engine": "camoufox"})
        ensure_playwright_node_path()
        from playwright.async_api import async_playwright as pw_async_playwright

        t0 = time.perf_counter()
        if not self._camoufox_pw:
            self._camoufox_pw = await pw_async_playwright().start()
        browser = await self._camoufox_pw.firefox.launch(
            executable_path=str(camoufox_exe),
            headless=True,
            env=camoufox_launch_env(),
        )
        self._camoufox_browser = browser
        dur = (time.perf_counter() - t0) * 1000.0
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:captcha",
            message=f"[SOLVER_LAUNCHED] Camoufox Gecko active in {dur:.1f}ms",
            context={"engine": "camoufox", "duration_ms": dur, "executable": str(camoufox_exe)},
            tier="engine",
        )
        return self._camoufox_browser, "camoufox"

    def _try_rust_stealth_cdp_render(
        self,
        url: str,
        route_proxy: str | None,
        *,
        timeout_seconds: float,
        initial_cookies: list[dict[str, Any]] | None,
        wait_seconds: float,
    ) -> dict[str, Any] | None:
        """Optional pure-Rust `stealth-cdp-render` fast path (eliminates Node/Patchright)."""
        if os.getenv("MOSSDL_USE_RUST_STEALTH_CDP", "0") != "1":
            return None
        bin_name = "stealth-cdp-render.exe" if os.name == "nt" else "stealth-cdp-render"
        repo_root = Path(__file__).resolve().parent.parent
        candidates = [
            repo_root / "src-tauri" / "target" / "release" / bin_name,
            repo_root / "src-tauri" / "target" / "debug" / bin_name,
        ]
        exe = next((p for p in candidates if p.is_file()), None)
        if exe is None:
            return None
        payload = {
            "url": url,
            "proxy": route_proxy,
            "initial_cookies": list(initial_cookies or []),
            "timeout_seconds": float(timeout_seconds),
            "wait_seconds": float(wait_seconds),
            "prune_assets": True,
        }
        try:
            proc = subprocess.run(
                [str(exe)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(15.0, float(timeout_seconds) + float(wait_seconds) + 10.0),
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None
            data = json.loads(proc.stdout.strip().splitlines()[-1])
            if not isinstance(data, dict) or not data.get("ok") or not data.get("html"):
                return None
            return {
                "html": data["html"],
                "status": 200,
                "headers": {},
                "final_url": data.get("final_url") or url,
                "title": data.get("title") or "",
                "engine": data.get("engine") or "clearcote:stealth-cdp",
                "cookies": data.get("cookies") or {},
                "user_agent": data.get("user_agent") or "",
                "live_elements": [],
                "network_media": [],
            }
        except Exception as exc:
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:solver",
                tier="engine",
                message=f"[STEALTH_CDP_FALLBACK] Falling back to Patchright: {exc}",
                context={"url": url},
            )
            return None

    def render_page_sync(
        self,
        url: str,
        timeout_seconds: float = 35.0,
        initial_cookies: list[dict[str, Any]] | None = None,
        http_credentials: dict[str, str] | None = None,
        wait_seconds: float = 0.0,
        allow_media_embeds: bool = False,
        engine: str = "auto",
        visit: Any | None = None,
        referer: str = "",
    ) -> dict[str, Any]:
        """Render a JS/bot-protected page using Clearcote (default) or Camoufox ('camoufox').

        `visit` drives one site's page: `prepare(page)` before it loads, `finish(page)` in place of the usual waits.
        """
        route_proxy = route_http.active_proxy()
        if visit is None and http_credentials is None and not allow_media_embeds and engine != "camoufox":
            rust_rendered = self._try_rust_stealth_cdp_render(
                url,
                route_proxy,
                timeout_seconds=timeout_seconds,
                initial_cookies=initial_cookies,
                wait_seconds=wait_seconds,
            )
            if rust_rendered is not None:
                return rust_rendered
        self._ensure_actor_started()
        if not self._loop or not self._loop.is_running():
            raise RuntimeError("BrowserSolver actor event loop is not running")
        future = asyncio.run_coroutine_threadsafe(
            self._async_render_page(
                url,
                route_proxy,
                timeout_seconds=timeout_seconds,
                initial_cookies=initial_cookies,
                http_credentials=http_credentials,
                wait_seconds=wait_seconds,
                allow_media_embeds=allow_media_embeds,
                engine=engine,
                visit=visit,
                referer=referer,
            ),
            self._loop,
        )
        try:
            return future.result(timeout=timeout_seconds + 5.0)
        except concurrent.futures.TimeoutError:
            future.cancel()
            label = "Camoufox" if engine == "camoufox" else "Clearcote"
            raise RuntimeError(f"{label} browser render timed out after {timeout_seconds:.0f}s")

    async def _async_render_page(
        self,
        url: str,
        route_proxy: str | None,
        *,
        timeout_seconds: float = 35.0,
        initial_cookies: list[dict[str, Any]] | None = None,
        http_credentials: dict[str, str] | None = None,
        wait_seconds: float = 0.0,
        allow_media_embeds: bool = False,
        engine: str = "auto",
        visit: Any | None = None,
        referer: str = "",
    ) -> dict[str, Any]:
        from .dom_cleaner import is_ad_domain, is_solver_blocked_embed

        route_http.bind_task_route(route_proxy)
        self._active_solves += 1
        ctx = None
        try:
            if engine == "camoufox":
                browser, engine_name = await self._ensure_camoufox_browser()
            else:
                browser, engine_name = await self._ensure_browser()
            ctx_kwargs: dict[str, Any] = {
                "viewport": {"width": 1280, "height": 900},
                "proxy": route_http.playwright_proxy(),
            }
            if http_credentials:
                ctx_kwargs["http_credentials"] = http_credentials
            ctx = await browser.new_context(**ctx_kwargs)
            if initial_cookies:
                try:
                    await ctx.add_cookies(initial_cookies)
                except Exception:
                    pass
            page = await ctx.new_page()

            # H8 (browser-use MIT): auto-dismiss blocking JS dialogs and record main-frame
            # navigation failures so alert()/beforeunload never stalls and chrome-error:// has a real cause.
            dialog_messages: list[str] = []
            nav_failure_text: str = ""

            def _on_dialog(dlg: Any) -> None:
                try:
                    dialog_messages.append(str(getattr(dlg, "message", "") or "")[:160])
                except Exception:
                    pass
                asyncio.ensure_future(dlg.dismiss())

            def _on_request_failed(req: Any) -> None:
                nonlocal nav_failure_text
                try:
                    if getattr(req, "is_navigation_request", lambda: False)() and getattr(req, "frame", None) == page.main_frame:
                        failure = getattr(req, "failure", None)
                        if failure:
                            nav_failure_text = str(failure)[:200]
                except Exception:
                    pass

            try:
                page.on("dialog", _on_dialog)
                page.on("requestfailed", _on_request_failed)
            except Exception:
                pass

            blocker = _ad_blocker()
            check_list = list_verdicts(page, blocker, url) if blocker is not None else None
            last_nav_status: int | None = None
            last_nav_headers: dict[str, str] = {}
            network_media: list[dict[str, Any]] = []

            def _on_response(resp: Any) -> None:
                nonlocal last_nav_status, last_nav_headers
                try:
                    req = resp.request
                    hdrs = dict(resp.headers or {})
                    if req.is_navigation_request() and req.frame == page.main_frame:
                        last_nav_status = resp.status
                        last_nav_headers = hdrs
                    elif len(network_media) < 200 and 200 <= resp.status < 300:
                        ctype = str(hdrs.get("content-type") or "").lower()
                        disp = str(hdrs.get("content-disposition") or "").lower()
                        if (
                            "attachment" in disp
                            or "mpegurl" in ctype
                            or "dash+xml" in ctype
                            or ctype.startswith(("video/", "audio/", "image/"))
                        ):
                            network_media.append({
                                "url": resp.url,
                                "status": resp.status,
                                "headers": hdrs,
                            })
                except Exception:
                    pass

            page.on("response", _on_response)
            captured_download: dict[str, str] = {}

            def _on_download(dl: Any) -> None:
                try:
                    captured_download["url"] = str(dl.url or "")
                    captured_download["suggested_filename"] = str(dl.suggested_filename or "")
                except Exception:
                    pass
                try:
                    asyncio.create_task(dl.cancel())
                except Exception:
                    pass

            page.on("download", _on_download)

            may_send = route_http.request_check()

            async def _filter_route(route: Any) -> None:
                if not await may_send():
                    await route.abort()
                    return
                req_url = route.request.url
                if is_ad_domain(req_url):
                    await route.abort()
                    return
                if not allow_media_embeds and is_solver_blocked_embed(req_url):
                    await route.abort()
                    return
                if check_list is not None and await check_list(route.request):
                    await route.abort()
                    return
                await route.continue_()

            await page.route("**/*", _filter_route)
            if visit is not None:
                await visit.prepare(page)
            try:
                response = await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_seconds * 1000),
                                           **({"referer": referer} if referer else {}))
            except Exception as nav_exc:
                if "download is starting" not in str(nav_exc).lower():
                    if nav_failure_text and nav_failure_text not in str(nav_exc):
                        raise RuntimeError(f"{nav_exc} ({nav_failure_text})") from nav_exc
                    raise
                cookies_dict: dict[str, str] = {}
                user_agent = ""
                try:
                    for c in await ctx.cookies():
                        name, val = c.get("name"), c.get("value")
                        if name and val is not None:
                            cookies_dict[str(name)] = str(val)
                    user_agent = str(await page.evaluate("() => navigator.userAgent") or "")
                except Exception:
                    pass
                dl_url = captured_download.get("url") or url
                return {
                    "is_direct_download": True,
                    "download_url": dl_url,
                    "suggested_filename": captured_download.get("suggested_filename") or "",
                    "headers": last_nav_headers,
                    "cookies": cookies_dict,
                    "user_agent": user_agent,
                    "engine": engine_name,
                    "final_url": dl_url,
                    "status": last_nav_status,
                }
            if last_nav_status is None and response is not None:
                last_nav_status = response.status
                try:
                    last_nav_headers = dict(response.headers or {})
                except Exception:
                    pass
            if visit is not None:
                await visit.finish(page)
            else:
                from .late_content import (
                    POST_GATE_STABILITY_MAX_WAIT,
                    wait_for_late_content,
                    wait_for_link_stability,
                )
                pre_wait_url = str(getattr(page, "url", "") or "")
                try:
                    await wait_for_link_stability(page)
                except Exception:
                    pass
                if wait_seconds > 0:
                    await asyncio.sleep(min(wait_seconds, 45.0))
                late_waited = await wait_for_late_content(page)
                post_wait_url = str(getattr(page, "url", "") or "")
                if late_waited > 0 or (pre_wait_url and post_wait_url and post_wait_url != pre_wait_url):
                    try:
                        await wait_for_link_stability(page, max_wait=POST_GATE_STABILITY_MAX_WAIT)
                    except Exception:
                        pass

            # Gentle scroll pass triggers IntersectionObserver lazy-loaded galleries/media.
            live_elements: list[dict[str, Any]] = []
            try:
                from .live_dom_extractor import LIVE_DOM_EXTRACTOR_JS
                await page.evaluate("() => { try { window.scrollTo(0, Math.min(document.body ? document.body.scrollHeight : 0, 1200)); } catch {} }")
                await asyncio.sleep(0.35)
                extracted_live = await page.evaluate(LIVE_DOM_EXTRACTOR_JS)
                if isinstance(extracted_live, list):
                    live_elements = extracted_live
                # Also extract interactive download buttons/links from non-ad child iframes
                # (including nested cross-origin mirror/countdown widgets).
                frame_extract_js = r"""() => {
                  const out = [];
                  const seen = new Set();
                  const abs = (raw) => { try { return raw ? new URL(raw, document.baseURI).href : ''; } catch { return ''; } };
                  const els = document.querySelectorAll('a[href], button, input[type=submit], input[type=button], [role=button]');
                  for (const el of els) {
                    const tag = (el.tagName || '').toLowerCase();
                    const text = (el.innerText || el.textContent || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 140);
                    if (!text) continue;
                    const form = el.closest ? el.closest('form') : null;
                    const isBtn = tag !== 'a';
                    const url = isBtn ? (form ? abs(form.getAttribute('action') || '') : '') : abs(el.getAttribute('href') || '');
                    const method = isBtn && form ? (form.getAttribute('method') || 'GET').toUpperCase() : 'GET';
                    const formData = {};
                    if (isBtn && form) {
                      for (const inp of form.querySelectorAll('input[name], select[name], textarea[name]')) {
                        const t = (inp.type || '').toLowerCase();
                        if ((t === 'checkbox' || t === 'radio') && !inp.checked) continue;
                        if (t === 'submit' || t === 'button' || t === 'image' || t === 'reset') continue;
                        if (inp.name) formData[inp.name] = inp.value || '';
                      }
                    }
                    const key = tag + '|' + (el.id || '') + '|' + text + '|' + url;
                    if (seen.has(key)) continue;
                    seen.add(key);
                    out.push({
                      kind: isBtn ? 'button' : 'link',
                      url,
                      method,
                      form_data: Object.keys(formData).length ? formData : null,
                      text,
                      id: el.id || '',
                      classes: [...(el.classList || [])],
                      in_frame: true,
                      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
                    });
                  }
                  return out;
                }"""
                main_frame = getattr(page, "main_frame", None)
                child_frames = [
                    f for f in getattr(page, "frames", [])
                    if f != main_frame and str(getattr(f, "url", "") or "").startswith(("http://", "https://"))
                    and not is_ad_domain(str(getattr(f, "url", "") or ""))
                ]
                if child_frames:
                    # Brief settle for short iframe readiness countdowns (e.g. 1s mirror slots)
                    # when a child frame currently shows a disabled button.
                    for _wait_round in range(4):
                        any_disabled = False
                        frame_items: list[dict[str, Any]] = []
                        for cf in child_frames[:6]:
                            try:
                                items = await cf.evaluate(frame_extract_js)
                                if isinstance(items, list):
                                    for it in items:
                                        if it.get("disabled"):
                                            any_disabled = True
                                        else:
                                            frame_items.append(it)
                            except Exception:
                                continue
                        if not any_disabled or _wait_round == 3:
                            live_elements.extend(frame_items)
                            break
                        await asyncio.sleep(0.45)
            except Exception:
                pass

            html = await page.content()
            final_url = page.url or url
            title = ""
            try:
                title = await page.title()
            except Exception:
                pass

            cookies_dict: dict[str, str] = {}
            user_agent = ""
            try:
                ctx_cookies = await ctx.cookies()
                for c in ctx_cookies:
                    name = c.get("name")
                    val = c.get("value")
                    if name and val is not None:
                        cookies_dict[str(name)] = str(val)
                user_agent = str(await page.evaluate("() => navigator.userAgent") or "")
            except Exception:
                pass

            if captured_download.get("url"):
                dl_url = captured_download["url"]
                return {
                    "is_direct_download": True,
                    "download_url": dl_url,
                    "suggested_filename": captured_download.get("suggested_filename") or "",
                    "headers": last_nav_headers,
                    "cookies": cookies_dict,
                    "user_agent": user_agent,
                    "engine": engine_name,
                    "final_url": dl_url,
                    "status": last_nav_status,
                }

            if final_url.startswith("chrome-error://") and nav_failure_text:
                last_nav_status = 0

            return {
                "html": html,
                "status": last_nav_status,
                "headers": last_nav_headers,
                "final_url": final_url,
                "title": title,
                "engine": engine_name,
                "cookies": cookies_dict,
                "user_agent": user_agent,
                "live_elements": live_elements,
                "network_media": network_media,
                "nav_failure": nav_failure_text,
                "dialogs_dismissed": len(dialog_messages),
            }
        finally:
            self._active_solves = max(0, self._active_solves - 1)
            self._last_used = time.time()
            if ctx is not None:
                try:
                    await ctx.close()
                except Exception:
                    pass

    def solve(
        self,
        url: str,
        timeout_seconds: float = 45.0,
        task_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Public alias for solve_challenge_sync."""
        return self.solve_challenge_sync(url, timeout_seconds=timeout_seconds, task_id=task_id)

    def reap(self) -> None:
        """Trigger immediate cleanup of warm browser session."""
        if self._loop and self._loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(self._async_reap_browser(), self._loop)
            try:
                fut.result(timeout=5.0)
            except Exception:
                pass

    def close(self) -> None:
        """Shut down the solver actor daemon."""
        if self._stop_event and self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._stop_event.set)
        if self._actor_thread and self._actor_thread.is_alive():
            self._actor_thread.join(timeout=5.0)


BrowserSolver = BrowserSolverDaemon
solver_daemon = BrowserSolverDaemon()
