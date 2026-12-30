"""Universal anti-bot HTTP client & clearance cache for Transfer Manager.

Provides TLS fingerprint camouflage (impersonating modern Chrome via curl_cffi),
domain-level cf_clearance cookie harvesting and reuse, and automatic fallback
to standard urllib.request if curl_cffi is unavailable.
"""

from __future__ import annotations

import collections
import html
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.client import HTTPMessage
from io import BytesIO
from typing import Any, Callable, Iterator, List, Optional, Union

curl_requests: Any = None
_HAVE_CURL_CFFI: Optional[bool] = None
_CURL_IMPORT_LOCK = threading.Lock()


def _ensure_curl_cffi() -> bool:
    """Lazily import curl_cffi on first HTTP request to keep Python boot fast."""
    global curl_requests, _HAVE_CURL_CFFI
    if _HAVE_CURL_CFFI is not None:
        return _HAVE_CURL_CFFI
    with _CURL_IMPORT_LOCK:
        if _HAVE_CURL_CFFI is not None:
            return _HAVE_CURL_CFFI
        try:
            from curl_cffi import requests as _curl_requests
            curl_requests = _curl_requests
            _HAVE_CURL_CFFI = True
        except ImportError:
            curl_requests = None
            _HAVE_CURL_CFFI = False
        return _HAVE_CURL_CFFI

from . import route_http
from .stream_executor import StreamExecutor
from .telemetry import telemetry_bus
from .challenge_classifier import (
    ChallengeVerdict,
    ReplayInspectableStream,
    classify,
    is_inspectable_text,
    observe_received_response,
    response_observation,
)

logger = logging.getLogger(__name__)

DEFAULT_IMPERSONATE = "chrome131"
FALLBACK_IMPERSONATE = "chrome124"
DEFAULT_TIMEOUT = 20.0
MAX_RESPONSE_SIZE = 16 * 1024 * 1024  # 16 MB


@dataclass
class DomainClearance:
    """Cached domain clearance tokens (e.g. Cloudflare cf_clearance)."""
    hostname: str
    cookies: dict[str, str]
    user_agent: str
    created_at: float = field(default_factory=time.time)
    ttl_seconds: float = 7200.0  # 2 hours default Cloudflare clearance TTL
    # The route it was earned on ("direct" or the proxy URL): clearance is bound
    # to the address that earned it (challenge_artifacts.reuse_decision).
    route: str = "direct"

    def is_valid(self) -> bool:
        return (time.time() - self.created_at) < self.ttl_seconds


class ClearanceCache:
    """Thread-safe cache of anti-bot clearance cookies indexed by domain."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[str, DomainClearance] = {}
        self._quarantined: dict[str, float] = {}

    def set_clearance(self, url_or_domain: str, cookies: dict[str, str], user_agent: str, ttl: float = 7200.0) -> None:
        domain = self._normalize_domain(url_or_domain)
        if not domain:
            return
        with self._lock:
            self._quarantined.pop(domain, None)
            self._cache[domain] = DomainClearance(
                hostname=domain,
                cookies=dict(cookies),
                user_agent=user_agent,
                created_at=time.time(),
                ttl_seconds=ttl,
                route=_current_route(),
            )
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:http_client",
                message=f"[CLEARANCE_CACHED] Saved clearance cookies for domain '{domain}' ({len(cookies)} cookies, ttl={ttl}s)",
                context={"domain": domain, "cookie_names": list(cookies.keys())},
                tier="engine",
            )

    def get_clearance(self, url_or_domain: str, user_agent: str | None = None) -> Optional[DomainClearance]:
        """Clearance for the domain, only if the current request shares its identity."""
        from .challenge_artifacts import reuse_decision
        domain = self._normalize_domain(url_or_domain)
        if not domain:
            return None
        with self._lock:
            entry = self._cache.get(domain)
            if not entry:
                parts = domain.split(".")
                if len(parts) > 2:
                    parent = ".".join(parts[-2:])
                    entry = self._cache.get(parent)
            if entry and entry.is_valid():
                ok, reason = reuse_decision({"route": entry.route, "user_agent": entry.user_agent},
                                            {"route": _current_route(), "user_agent": user_agent})
                if not ok:
                    telemetry_bus.record(level="INFO", subsystem="engine:http_client",
                                         message=f"[CLEARANCE_NOT_REUSED] {domain}: {reason}",
                                         context={"domain": domain, "reason": reason}, tier="engine")
                    return None
                return entry
            if entry and not entry.is_valid():
                self._cache.pop(entry.hostname, None)
            return None

    def find_subdomain_clearance(self, url_or_domain: str, user_agent: str | None = None) -> Optional[DomainClearance]:
        """Match exact, parent, or subdomain clearance (e.g. download.megaup.net for megaup.net)."""
        direct = self.get_clearance(url_or_domain, user_agent=user_agent)
        if direct is not None:
            return direct
        from .challenge_artifacts import reuse_decision
        domain = self._normalize_domain(url_or_domain)
        if not domain:
            return None
        suffix = "." + domain
        with self._lock:
            candidates = [e for d, e in self._cache.items() if d.endswith(suffix) and e.is_valid()]
        candidates.sort(key=lambda e: e.created_at, reverse=True)
        for entry in candidates:
            ok, _ = reuse_decision({"route": entry.route, "user_agent": entry.user_agent},
                                   {"route": _current_route(), "user_agent": user_agent})
            if ok:
                return entry
        return None

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
            self._quarantined.clear()

    def quarantine(self, url_or_domain: str) -> None:
        """Drop the domain's clearance after the site rejected an answer that used it."""
        domain = self._normalize_domain(url_or_domain)
        with self._lock:
            dropped = [d for d in self._cache if d == domain or d.endswith("." + domain) or domain.endswith("." + d)]
            for d in dropped:
                del self._cache[d]
            if domain:
                self._quarantined[domain] = time.time()
        if dropped:
            telemetry_bus.record(level="WARN", subsystem="engine:http_client",
                                 message=f"[CLEARANCE_QUARANTINED] {domain}: rejected by the site",
                                 context={"domain": domain, "dropped": dropped}, tier="engine")

    def evict_cookie(self, url_or_domain: str, cookie_name: str = "__cf_bm") -> bool:
        """H14: Evict a stale single cookie (e.g. `__cf_bm` on `cf-mitigated: challenge`)
        while preserving valid long-lived clearance cookies like `cf_clearance`."""
        domain = self._normalize_domain(url_or_domain)
        if not domain or not cookie_name:
            return False
        removed_from: list[str] = []
        with self._lock:
            for d, entry in list(self._cache.items()):
                if d == domain or d.endswith("." + domain) or domain.endswith("." + d):
                    if cookie_name in entry.cookies:
                        entry.cookies.pop(cookie_name, None)
                        removed_from.append(d)
        if removed_from:
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:http_client",
                message=f"[CLEARANCE_COOKIE_EVICTED] evicted '{cookie_name}' for {domain}",
                context={"domain": domain, "cookie": cookie_name, "entries": removed_from},
                tier="engine",
            )
        return bool(removed_from)

    @staticmethod
    def _normalize_domain(url_or_domain: str) -> str:
        if not url_or_domain:
            return ""
        if "://" in url_or_domain:
            parsed = urllib.parse.urlsplit(url_or_domain)
            return (parsed.hostname or "").lower()
        return url_or_domain.split(":")[0].strip().lower()


def _current_route() -> str:
    """The route this request goes out on (the bound task route, else the active one)."""
    try:
        return route_http.active_proxy() or "direct"
    except route_http.RouteUnavailable:
        return "blocked"


clearance_cache = ClearanceCache()


# Persistent curl_cffi sessions keyed by impersonation profile. Reusing a
# session amortizes TCP/TLS handshakes and preserves Set-Cookie state across a
# hoster's landing/step-1/step-2 sequence (previously each request recreated a
# fresh session, discarding challenge cookies and forcing repeated solves).
#
# Stickiness must not extend ACROSS tasks. A hoster like DataNodes registers the
# pending download server-side against the session cookie and then serves it from
# one shared URL, so two parts posting step one into the same jar overwrite each
# other and at most one of them can still fetch its own file. Callers driving a
# per-file flow pass `session_key` (the task id) to get a private jar; everything
# else keeps sharing the default one.
_SESSION_POOL: "collections.OrderedDict[tuple[str, str], Any]" = collections.OrderedDict()
_SESSION_LOCK = threading.Lock()
_SHARED_STREAM_EXECUTOR: Optional[StreamExecutor] = None

_SHARED_SESSION_KEY = ""
_THREAD_KEY = "__tid:"  # the shared session is one per thread

# Per-key jars are evicted least-recently-used so a long-lived engine cannot
# accumulate one session per file it has ever touched. The shared jar is never
# evicted. An evicted flow simply re-solves; it does not fail.
_MAX_KEYED_SESSIONS = 64


def _get_stream_executor_locked() -> StreamExecutor:
    global _SHARED_STREAM_EXECUTOR
    if _SHARED_STREAM_EXECUTOR is None:
        _SHARED_STREAM_EXECUTOR = StreamExecutor(max_workers=16, thread_name_prefix="curl-stream")
    return _SHARED_STREAM_EXECUTOR


def _get_session(impersonate: str, session_key: str = _SHARED_SESSION_KEY) -> Any:
    if not _ensure_curl_cffi():
        return None
    # curl_cffi.requests.Session wraps a libcurl easy handle / cookie jar that
    # is NOT thread-safe under concurrent perform() calls (causes Windows
    # 0xc0000374 heap corruption). Scope the default shared pool per-thread so
    # sequential multi-step plugin flows on a worker still share TCP/TLS and
    # cookies, while concurrent workers never collide on the same handle.
    effective_key = session_key or f"{_THREAD_KEY}{threading.get_ident()}"
    pool_key = (impersonate, effective_key)
    with _SESSION_LOCK:
        session = _SESSION_POOL.get(pool_key)
        if session is None:
            try:
                session = curl_requests.Session(impersonate=impersonate)
            except Exception:
                session = curl_requests.Session()
            session._executor = _get_stream_executor_locked()
            _SESSION_POOL[pool_key] = session
        _SESSION_POOL.move_to_end(pool_key)
        _evict_keyed_sessions_locked()
        return session


def _new_stream_session(impersonate: str, base_session: Any) -> Any:
    """Create a dedicated curl_cffi Session for stream=True so background curl.perform() never collides with pooled requests."""
    try:
        sess = curl_requests.Session(impersonate=impersonate)
    except Exception:
        sess = curl_requests.Session()
    sess._executor = _get_stream_executor_locked()
    try:
        if base_session is not None and getattr(base_session, "cookies", None):
            sess.cookies.update(base_session.cookies)
    except Exception:
        pass
    return sess


def _evict_keyed_sessions_locked() -> None:
    """A living thread's own session stays: closing it could hit a request that is running on it."""
    alive = {f"{_THREAD_KEY}{thread.ident}" for thread in threading.enumerate()}
    keyed = [k for k in _SESSION_POOL if not k[1].startswith(_THREAD_KEY)]
    ended = [k for k in _SESSION_POOL if k[1].startswith(_THREAD_KEY) and k[1] not in alive]
    for key in ended + keyed[: max(0, len(keyed) - _MAX_KEYED_SESSIONS)]:
        session = _SESSION_POOL.pop(key, None)
        try:
            if session is not None:
                session.close()
        except Exception:
            pass


def drop_session(session_key: str) -> None:
    """Discard every session held for `session_key` (call when a task finishes).

    Without this a long-lived engine accumulates one curl session per task.
    """
    if not session_key:
        return
    with _SESSION_LOCK:
        doomed = [k for k in _SESSION_POOL if k[1] == session_key]
        for key in doomed:
            session = _SESSION_POOL.pop(key, None)
            try:
                if session is not None:
                    session.close()
            except Exception:
                pass


def close_sessions() -> None:
    """Close the persistent session pool (idempotent; used on engine shutdown)."""
    global _SHARED_STREAM_EXECUTOR
    with _SESSION_LOCK:
        for session in _SESSION_POOL.values():
            try:
                session.close()
            except Exception:
                pass
        _SESSION_POOL.clear()
        executor = _SHARED_STREAM_EXECUTOR
        _SHARED_STREAM_EXECUTOR = None
    if executor is not None:
        try:
            executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass


def _header_pairs(headers: Any) -> list[tuple[str, str]]:
    """Every header as it was sent, repeated ones included."""
    return list(headers.multi_items() if hasattr(headers, "multi_items") else headers.items())


class HttpResponseAdapter:
    """
    Adapter mimicking urllib.response / http.client response for seamless
    drop-in compatibility across existing engine downloaders and providers.
    """

    def __init__(self, content: bytes, status_code: int, url: str, headers: dict[str, str] | list[tuple[str, str]]) -> None:
        self._content = content
        self._status = status_code
        self._url = url
        self._io = BytesIO(content)
        self.code = status_code
        self.status = status_code

        self.headers = HTTPMessage()
        header_dict: dict[str, str] = {}
        if isinstance(headers, dict):
            for k, v in headers.items():
                self.headers[k] = v
                header_dict[k] = v
        else:
            for k, v in headers:
                self.headers.add_header(str(k), str(v))
                header_dict[str(k)] = str(v)
        prefix = content[:65536] if is_inspectable_text(header_dict) else b""
        self.challenge_verdict: ChallengeVerdict = observe_received_response(
            source="http_client.response", status=status_code, headers=header_dict, final_url=url, body_prefix=prefix,
        )

    def read(self, amt: Optional[int] = None) -> bytes:
        return self._io.read(amt)

    def geturl(self) -> str:
        return self._url

    def getcode(self) -> int:
        return self._status

    def close(self) -> None:
        self._io.close()

    def __enter__(self) -> "HttpResponseAdapter":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


class HttpStreamAdapter:
    """Stream adapter for chunked downloading with iter_content."""

    def __init__(self, raw_resp: Any, url: str) -> None:
        self._resp = raw_resp
        self._url = url
        self.status = getattr(raw_resp, "status_code", 200)
        self.code = self.status
        self._iter: Optional[Iterator[bytes]] = None
        self._buffer = bytearray()

        self.headers = HTTPMessage()
        raw_headers = getattr(raw_resp, "headers", {})
        # items() joins repeated headers into one, which loses every Set-Cookie but the first.
        for k, v in _header_pairs(raw_headers):
            self.headers.add_header(str(k), str(v))
        observation = response_observation(
            status=self.status, headers=raw_headers, final_url=url,
        )
        self._replay = ReplayInspectableStream(self._raw_chunks(), observation, is_inspectable_text(raw_headers))
        self.challenge_verdict: ChallengeVerdict | None = None

    def _raw_chunks(self) -> Iterator[bytes]:
        if hasattr(self._resp, "iter_content"):
            yield from self._resp.iter_content()
            return
        if hasattr(self._resp, "read"):
            while True:
                chunk = self._resp.read(65536)
                if not chunk:
                    return
                yield chunk

    def iter_content(self, chunk_size: int = 65536) -> Iterator[bytes]:
        for chunk in self._replay.iter_bytes():
            self.challenge_verdict = self._replay.verdict
            if chunk:
                yield chunk

    def read(self, amt: Optional[int] = None) -> bytes:
        result = self._replay.read(amt)
        self.challenge_verdict = self._replay.verdict
        return result

    def geturl(self) -> str:
        return self._url

    def getcode(self) -> int:
        return self.status

    def close(self) -> None:
        if hasattr(self._resp, "close"):
            self._resp.close()

    def __enter__(self) -> "HttpStreamAdapter":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


def request(
    method: str,
    url: str,
    *,
    data: Optional[Union[bytes, dict[str, Any], str]] = None,
    json_data: Optional[Any] = None,
    headers: Optional[dict[str, str]] = None,
    cookies: Optional[dict[str, str]] = None,
    timeout: float = DEFAULT_TIMEOUT,
    allow_redirects: bool = True,
    stream: bool = False,
    impersonate: str = DEFAULT_IMPERSONATE,
    use_clearance: bool = True,
    session_key: str = _SHARED_SESSION_KEY,
    proxy: Any = route_http.ACTIVE,
) -> Union[HttpResponseAdapter, HttpStreamAdapter]:
    """
    Execute HTTP request using curl_cffi with TLS camouflage & clearance cache.
    Falls back to urllib if curl_cffi is missing or encounters a C-level failure.

    `proxy` defaults to the active route; transfers pass their own route's
    proxy (None for a kernel-routed route). Neither path ever goes around it.
    """
    method = method.upper()
    proxies = route_http.curl_proxies(proxy)
    req_headers = dict(headers or {})
    req_cookies = dict(cookies or {})
    # The caller's own Cookie header wins: a site given two values for one name may read the stale one.
    given = {pair.partition("=")[0].strip() for k, v in req_headers.items() if k.lower() == "cookie" for pair in str(v).split(";")} - {""}

    clearance_hit = False
    if use_clearance:
        domain_clearance = clearance_cache.get_clearance(url, user_agent=req_headers.get("User-Agent"))
        if domain_clearance:
            clearance_hit = True
            for ck, cv in domain_clearance.cookies.items():
                if ck not in req_cookies and ck not in given:
                    req_cookies[ck] = cv
            if domain_clearance.user_agent and "User-Agent" not in req_headers:
                req_headers["User-Agent"] = domain_clearance.user_agent

    t0 = time.perf_counter()

    if _ensure_curl_cffi():
        try:
            session = _get_session(impersonate, session_key)
            if session is None:
                raise RuntimeError("curl_cffi session unavailable")
            exec_session = _new_stream_session(impersonate, session) if stream else session
            if stream:
                for name in given:
                    exec_session.cookies.delete(name)
            resp = exec_session.request(
                method=method,
                url=url,
                data=data if json_data is None else None,
                json=json_data,
                headers=req_headers,
                cookies=req_cookies,
                timeout=timeout,
                allow_redirects=allow_redirects,
                stream=stream,
                impersonate=impersonate,
                proxies=proxies,
            )

            dur_ms = (time.perf_counter() - t0) * 1000.0
            telemetry_bus.record(
                level="DEBUG",
                subsystem="engine:http_client",
                message=f"[HTTP_REQUEST] {method} {url} -> {resp.status_code} ({dur_ms:.1f}ms, clearance_hit={clearance_hit})",
                context={
                    "method": method,
                    "url": url,
                    "status": resp.status_code,
                    "clearance_hit": clearance_hit,
                    "stream": stream,
                    "impersonate": impersonate,
                    "proxied": bool(proxies),
                },
                duration_ms=dur_ms,
                tier="engine",
            )

            if "set-cookie" in resp.headers:
                sc = resp.headers.get("set-cookie", "")
                if "cf_clearance=" in sc:
                    m = re.search(r"cf_clearance=([^;]+)", sc)
                    if m:
                        # Preserve any previously cached challenge cookies
                        # (__cf_bm, _cfuvid, ...) instead of replacing the jar
                        # with only cf_clearance, which re-triggers challenges.
                        prior = clearance_cache.get_clearance(url)
                        merged = dict(prior.cookies) if prior else {}
                        merged["cf_clearance"] = m.group(1)
                        effective_ua = req_headers.get("User-Agent") or (prior.user_agent if prior else "")
                        if effective_ua:
                            clearance_cache.set_clearance(url, merged, user_agent=effective_ua)

            if stream:
                return HttpStreamAdapter(resp, resp.url or url)
            return HttpResponseAdapter(resp.content, resp.status_code, resp.url or url, _header_pairs(resp.headers))

        except Exception as exc:
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:http_client",
                message=f"[HTTP_CURL_FALLBACK] curl_cffi request failed ({exc}); attempting urllib fallback",
                context={"method": method, "url": url, "error": str(exc)},
                tier="engine",
            )

    return _urllib_fallback(
        method=method,
        url=url,
        data=data,
        json_data=json_data,
        headers=req_headers,
        cookies=req_cookies,
        timeout=timeout,
        stream=stream,
        proxy=proxies["https"] if proxies else None,
    )


def _urllib_fallback(
    method: str,
    url: str,
    data: Optional[Union[bytes, dict[str, Any], str]],
    json_data: Optional[Any],
    headers: dict[str, str],
    cookies: dict[str, str],
    timeout: float,
    stream: bool,
    proxy: str | None,
) -> Union[HttpResponseAdapter, HttpStreamAdapter]:
    body_bytes: Optional[bytes] = None
    if json_data is not None:
        body_bytes = json.dumps(json_data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif isinstance(data, dict):
        body_bytes = urllib.parse.urlencode(data).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif isinstance(data, str):
        body_bytes = data.encode("utf-8")
    elif isinstance(data, bytes):
        body_bytes = data

    if cookies:
        cookie_header = "; ".join(f"{k}={v}" for k, v in cookies.items())
        headers["Cookie"] = cookie_header

    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
    try:
        resp = route_http.urlopen(req, timeout=timeout, proxy=proxy)
        if stream:
            return HttpStreamAdapter(resp, resp.geturl() or url)
        body = resp.read()
        return HttpResponseAdapter(body, getattr(resp, "status", 200), resp.geturl() or url, dict(resp.headers))
    except urllib.error.HTTPError as exc:
        body = exc.read() if hasattr(exc, "read") else b""
        return HttpResponseAdapter(body, exc.code, exc.geturl() or url, dict(exc.headers or {}))


def get(url: str, **kwargs: Any) -> HttpResponseAdapter:
    return request("GET", url, **kwargs)


def post(url: str, **kwargs: Any) -> HttpResponseAdapter:
    return request("POST", url, **kwargs)


def head(url: str, **kwargs: Any) -> HttpResponseAdapter:
    return request("HEAD", url, **kwargs)
