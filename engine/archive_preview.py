"""What an archive holds, before or after it is downloaded. Only runs when the person asks.

For a link this reads small ranges of the file (see archive_headers) on the
same network route a download would use; nothing is kept.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import archive_headers as headers
from . import route_http
from .errors import NeedsUser, QuotaExceeded
from .remote_zip import RangeNotSupportedError
from .telemetry import telemetry_bus
from .url_cleanup import strip_tracking_params

MAX_REQUESTS = 80
MAX_SECONDS = 50.0
MAX_LISTED = 1000
MAX_PARTS = 200
SCRAMBLED = {"mega", "transfer.it"}  # these hosts encrypt every byte of the file themselves
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"


class _Page(ValueError):
    """The link opens a web page, not a file."""


class _Budget:
    def __init__(self) -> None:
        self.requests, self.bytes, self.ends = 0, 0, time.monotonic() + MAX_SECONDS

    def left(self) -> float:
        return self.ends - time.monotonic()

    def spend(self) -> float:
        if self.requests >= MAX_REQUESTS or self.left() <= 1:
            raise headers.LimitReached
        self.requests += 1
        return min(20.0, self.left())


class _Remote:
    def __init__(self, url: str, extra: dict[str, str], budget: _Budget) -> None:
        self.url, self.extra, self.budget, self.size = url, extra, budget, 0
        self.start = self._get(0, headers.WINDOW)

    def _get(self, offset: int, length: int) -> bytes:
        timeout = self.budget.spend()
        request = urllib.request.Request(self.url, headers={"User-Agent": _USER_AGENT})
        for name, value in self.extra.items():
            # A sign-in belongs to this address only: it must not follow a redirect to another site.
            (request.add_unredirected_header if name.lower() in {"cookie", "authorization"} else request.add_header)(name, value)
        request.add_header("Range", f"bytes={offset}-{offset + length - 1}")
        with route_http.urlopen(request, timeout=timeout) as response:
            if (response.headers.get("Content-Type") or "").startswith("text/html"):
                raise _Page
            span, _, total = (response.headers.get("Content-Range") or "").removeprefix("bytes ").partition("/")
            if response.status != 206 or not total.isdigit() or not span.startswith(f"{offset}-"):
                raise RangeNotSupportedError(f"HTTP {response.status}")
            if self.size and int(total) != self.size:
                raise OSError("the file changed while it was being read")
            self.size = int(total)
            data = response.read(min(length, self.size - offset))
        self.budget.bytes += len(data)
        return data

    def read_at(self, offset: int, length: int) -> bytes:
        length = min(length, self.size - offset)
        if offset + length <= len(self.start):
            return self.start[offset:offset + length]
        return self._get(offset, length)


def _open(service: Any, link: dict[str, Any], budget: _Budget) -> _Remote:
    """The file behind a link: through its host's plugin when it has one."""
    url = strip_tracking_params(str(link.get("url") or "").strip())
    if urllib.parse.urlsplit(url).scheme.lower() not in {"http", "https"}:
        raise ValueError("only http and https links can be previewed")
    cookies, agent = service.get_browser_login_cookies(url)
    page = str(link.get("referrer") or "")
    extra = {"Referer": sent} if (sent := route_http.source_referer(page, url)) else {}
    provider = service.plugins.provider_for(url)
    if provider in SCRAMBLED:
        raise headers.NotListable("host_scrambles")
    if provider != "generic":
        secrets = {"cookies": cookies} if cookies else {}
        items = service.plugins.resolve(url, {**secrets, **({"user_agent": agent} if agent else {})}, timeout=max(5.0, budget.left() - 10))
        item = next((i for i in items if i.direct_url), None)
        if len(items) > 1 or item is None:
            raise headers.NotListable("folder" if len(items) > 1 else "no_direct_link")
        if item.provider in SCRAMBLED:
            raise headers.NotListable("host_scrambles")
        extra = {"Referer": sent} if (sent := route_http.source_referer(page, item.direct_url)) else {}
        url, extra, cookies, agent = item.direct_url, {**extra, **item.headers}, item.cookies, None
    if cookies:
        extra["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    if agent:
        extra["User-Agent"] = agent
    return _Remote(url, extra, budget)


def _read(service: Any, links: list[dict[str, Any]], budget: _Budget) -> tuple[str, list[dict[str, Any]], bool]:
    """(format, entries, complete). Parts must be in order; a split ZIP or 7z needs only its first and last."""
    first = _open(service, links[0], budget)
    magic = first.read_at(0, 32)
    if magic.startswith((headers.RAR4, headers.RAR5)):
        direct = all(service.plugins.provider_for(str(link["url"])) == "generic" for link in links)
        # Asking a file host for every part would use up its waits and limits, so only the first is read there.
        rest = [_open(service, link, budget) for link in links[1:]] if direct else []
        entries, complete = headers.list_rar([first, *rest])
        return "rar", entries, complete and (direct or len(links) == 1)
    if not magic.startswith((headers.SEVEN_ZIP, b"PK")):
        raise headers.NotListable("not_archive")
    last = _open(service, links[-1], budget) if len(links) > 1 else first
    if magic.startswith(headers.SEVEN_ZIP):
        return "7z", headers.list_7z(first, last, service.archive_backend.list), True
    return "zip", headers.list_zip(last), True


def _reason(exc: Exception) -> str:
    """A code the window turns into a sentence."""
    if isinstance(exc, headers.NamesLocked):
        return "names_locked"
    if isinstance(exc, headers.NotListable):
        code = str(exc)
        return code if code in {"host_scrambles", "folder", "no_direct_link", "not_archive"} else "unreadable"
    if isinstance(exc, _Page):
        return "page"
    if isinstance(exc, RangeNotSupportedError):
        return "no_partial"
    if isinstance(exc, (NeedsUser, QuotaExceeded)):
        return "host_wait"
    if isinstance(exc, (headers.LimitReached, TimeoutError)):
        return "too_slow"
    return "unreachable"


def _result(kind: str, entries: list[dict[str, Any]], complete: bool, **extra: Any) -> dict[str, Any]:
    files = [e for e in entries if not e["directory"]]
    return {"format": kind, "entries": [{"path": e["path"], "size": e["size"]} for e in files[:MAX_LISTED]], "files": len(files),
            "unpacked_size": sum(e["size"] for e in files), "encrypted": any(e["encrypted"] for e in files), "complete": complete, **extra}


def preview_links(service: Any, links: list[dict[str, Any]]) -> dict[str, Any]:
    if not links or len(links) > MAX_PARTS:
        raise ValueError(f"a preview takes 1 to {MAX_PARTS} links")
    budget, started = _Budget(), time.monotonic()
    try:
        result = _result(*_read(service, links, budget))
    except Exception as exc:  # every failure becomes a reason the person can read, and a log line
        result = {"error": _reason(exc)}
        telemetry_bus.record(level="WARNING", subsystem="engine:archive", tier="engine", message=f"[ARCHIVE_PREVIEW_FAILED] {result['error']}",
                             context={"host": urllib.parse.urlsplit(str(links[0].get("url"))).hostname, "type": type(exc).__name__,
                                      "detail": str(exc)[:200], "requests": budget.requests})
    result |= {"read_bytes": budget.bytes, "parts": len(links)}
    telemetry_bus.record(level="INFO", subsystem="engine:archive", tier="engine", message="[ARCHIVE_PREVIEW]",
                         context={k: v for k, v in result.items() if k != "entries"} | {"requests": budget.requests, "seconds": round(time.monotonic() - started, 1)})
    return result


def preview_tasks(service: Any, task_ids: list[str]) -> dict[str, Any]:
    """A download, or the parts of one in order: from the disk when finished, otherwise from its link."""
    tasks = [task for task in (service.store.get(str(i)) for i in task_ids) if task]
    if not tasks:
        raise ValueError("this download is no longer in the list")
    if all(task.state == "completed" for task in tasks):
        folder = Path(tasks[0].destination)  # some downloads store the full file path here
        path = folder if folder.is_file() else folder / tasks[0].display_name
        if path.is_file():
            try:
                listed = service.archive_backend.list(path, None)
                return _result(listed["format"], listed["entries"], True, read_bytes=0, parts=len(tasks))
            except Exception as exc:
                locked = "password" in str(exc).lower()
                telemetry_bus.record(level="WARNING", subsystem="engine:archive", tier="engine", message="[ARCHIVE_PREVIEW_FAILED] on disk",
                                     context={"task_id": tasks[0].id, "detail": str(exc)[:200]})
                return {"error": "names_locked" if locked else "unreadable", "read_bytes": 0, "parts": len(tasks)}
    # A download with its own route must not be asked about over another one. RPC threads are reused, so the route is put back.
    with route_http.task_route(service._usable_route_profile(tasks[0].route_profile_id)):
        return preview_links(service, [{"url": t.source_url, "referrer": t.referrer} for t in tasks])
