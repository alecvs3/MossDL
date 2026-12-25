"""Real file names for links whose text is only a button or a host's name.

Asks a plugin's `describe` operation, which reads a page or an API and nothing more. Lookups run in the
background, a few at a time and fewer per host, and both answers and failures are kept for a while.
"""
from __future__ import annotations

import contextvars
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable
from urllib.parse import urlsplit

from .errors import NeedsUser, ProviderMappedError, ProviderUnavailable, QuotaExceeded
from .explore_confirmed import confirmed_score
from .file_classifier import classify_file
from .telemetry import telemetry_bus
from .title_scorer import is_random_name, is_real_name, name_from_items

TOTAL, PER_HOST, PER_REQUEST = 4, 2, 40
KEEP, KEEP_FAILURE, MAX_KEPT = 30 * 60, 10 * 60, 1000
Details = dict[str, Any]


def _log(event: str, level: str = "INFO", **context: Any) -> None:
    telemetry_bus.record(level=level, subsystem="engine:explore", tier="engine", message=f"[FILE_DETAILS] {event}", context=context)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


class FileDetails:
    def __init__(self, plugins: Any, clock: Callable[[], float] = time.monotonic) -> None:
        self._plugins, self._clock = plugins, clock
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=TOTAL, thread_name_prefix="file-details")
        self._waiting: dict[str, deque[tuple[str, contextvars.Context, Future]]] = {}
        self._active: dict[str, int] = {}
        self._pending: dict[str, Future] = {}
        self._kept: OrderedDict[str, tuple[float, Details | None]] = OrderedDict()
        self._resting: dict[str, float] = {}  # hosts that refused, and until when they are left alone

    def known(self, url: str) -> tuple[bool, Details | None]:
        """Whether this link was looked up lately, and what it holds (None: no name was found)."""
        with self._lock:
            until, details = self._kept.get(url, (0.0, None))
        return until > self._clock(), details if until > self._clock() else None

    def refusal(self, url: str) -> str:
        """Why a link is not looked up, or "" when it may be."""
        if urlsplit(url).scheme not in {"http", "https"}:
            return "not_a_web_link"
        provider = self._plugins.provider_for(url)
        if not self._plugins.can_describe(provider):
            return "no_cheap_lookup"
        return "host_refused_lately" if self._resting.get(_host(url), 0) > self._clock() else ""

    def ask(self, url: str) -> Future:
        """The lookup's future answer: Details, or None. Joins one already under way."""
        with self._lock:
            if url in self._pending:
                return self._pending[url]
            answer: Future = Future()
            self._pending[url] = answer
            self._waiting.setdefault(_host(url), deque()).append((url, contextvars.copy_context(), answer))
            self._start_next()
        return answer

    def _start_next(self) -> None:
        """Start what the limits allow, taking hosts in turn. Call with the lock held."""
        for host in sorted(self._waiting, key=lambda h: self._active.get(h, 0)):
            while self._waiting[host] and self._active.get(host, 0) < PER_HOST and sum(self._active.values()) < TOTAL:
                url, context, answer = self._waiting[host].popleft()
                self._active[host] = self._active.get(host, 0) + 1
                self._pool.submit(context.run, self._run, host, url, answer)
        self._waiting = {host: queue for host, queue in self._waiting.items() if queue}

    def _run(self, host: str, url: str, answer: Future) -> None:
        details = None
        try:
            why = self.refusal(url)  # the host may have refused while this one waited
            if why:
                _log("skipped", host=host, why=why)
            else:
                details = self._describe(host, url)
        except (NeedsUser, ProviderUnavailable, QuotaExceeded) as exc:  # the site's answer, not our fault
            why_code = getattr(exc, "category", "") or type(exc).__name__
            status_code = getattr(exc, "status_code", None)
            _log("refused", host=host, url=url, why=why_code, status=status_code, error=str(exc)[:200])
            if isinstance(exc, ProviderMappedError) and (exc.category == "not_found" or status_code in (404, 410)):
                details = {
                    "name": "",
                    "size": None,
                    "files": 0,
                    "kind": "",
                    "dead": True,
                    "status": status_code or 404,
                    "error": str(exc)[:160],
                }
        except Exception as exc:  # a fault in the plugin or here: the row keeps its link text
            _log("failed", "WARN", host=host, url=url, error=str(exc)[:200])
        with self._lock:
            self._kept[url] = (self._clock() + (KEEP if details else KEEP_FAILURE), details)
            while len(self._kept) > MAX_KEPT:
                self._kept.popitem(last=False)
            self._pending.pop(url, None)
            self._active[host] -= 1
            if not self._active[host]:
                del self._active[host]
            self._start_next()
        answer.set_result(details)

    def _describe(self, host: str, url: str) -> Details | None:
        try:
            items = self._plugins.describe(url)
        except (NeedsUser, ProviderMappedError, QuotaExceeded) as exc:
            if not isinstance(exc, ProviderMappedError) or exc.category != "not_found":
                with self._lock:
                    self._resting[host] = self._clock() + KEEP_FAILURE  # a check or a limit: asking on would make it worse
            raise
        files = [i for i in items if (i.metadata or {}).get("type") != "folder"]
        name = name_from_items(files)
        # An id the uploader's file really has is passed on: Explore shows the page's release name beside it.
        if not is_real_name(name, url) and not (is_random_name(name) and "." in name):
            _log("no_name", host=host, url=url, got=name[:80])
            return None
        sizes = [i.size for i in files]
        return {"name": name, "size": sum(sizes) if all(isinstance(s, int) for s in sizes) else None, "files": len(files),
                "kind": classify_file(filename=files[0].display_name).category if len(files) == 1 else ""}

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


_making = threading.Lock()


def file_details(plugins: Any) -> FileDetails:
    """The registry's one shared lookup, so the cache and the limits cover every caller."""
    with _making:
        found = getattr(plugins, "_file_details", None)
        if found is None:
            found = plugins._file_details = FileDetails(plugins)
        return found


def name_and_size(plugins: Any, url: str) -> tuple[str, int | None]:
    """For a caller already off the UI's path. ("", None) when the link cannot be named cheaply."""
    lookup = file_details(plugins)
    fresh, details = lookup.known(url)
    if not fresh:
        details = None if lookup.refusal(url) else lookup.ask(url).result(timeout=60)
    return (details["name"], details["size"]) if (details and not details.get("dead")) else ("", None)


def explore_file_details(service: Any, params: dict[str, Any]) -> dict[str, Any]:
    """RPC: what is known now. The rest arrives as ExploreFileDetails events."""
    lookup = file_details(service.plugins)
    urls = list(dict.fromkeys(str(u) for u in params.get("urls") or [] if u))
    pages = params.get("pages") or {}
    known: dict[str, Details] = {}
    pending: list[str] = []
    skipped: dict[str, int] = {}

    def scored(url: str, details: Details) -> Details:
        """With a score for each page whose title the host's own name confirms. Not cached: a link can be on two pages."""
        if details.get("dead"):
            return dict(details)
        scores = {page: score for page, about in pages.items() if url in (about.get("urls") or ())
                  and (score := confirmed_score(details["name"], str(about.get("title") or ""), page)) is not None}
        return {**details, "scores": scores}

    def tell(url: str, answer: Future) -> None:
        if answer.result():
            service._loop.call_soon_threadsafe(service.events.emit, "ExploreFileDetails", None, {"url": url, **scored(url, answer.result())})

    for url in urls:
        fresh, details = lookup.known(url)
        why = "" if fresh else lookup.refusal(url) or ("page_limit" if len(pending) >= PER_REQUEST else "")
        if details:
            known[url] = scored(url, details)
        elif why:
            skipped[why] = skipped.get(why, 0) + 1
        elif not fresh:
            pending.append(url)
            lookup.ask(url).add_done_callback(lambda answer, url=url: tell(url, answer))
    if urls:
        _log("requested", links=len(urls), known=len(known), started=len(pending), skipped=skipped)
    return {"known": known, "pending": pending}
