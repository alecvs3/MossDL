"""Per-chain HTTP session state for dynamic multi-hop Explore resolution.

Preserves cookies, User-Agent, Referer, visited `(url, method, form_data)` keys,
and hop telemetry across redirects, form submissions, and solver handoffs while
staying synchronized with `http_client.clearance_cache` to prevent UA mismatches.
"""

from __future__ import annotations

import hashlib
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from email.message import Message
from http.cookiejar import CookieJar, DefaultCookiePolicy
from types import SimpleNamespace
from typing import Any

from . import http_client
from .route_http import source_referer
from .telemetry import telemetry_bus

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
DEDICATED_PLUGIN_EXCLUDED = frozenset({"generic", "page", "media", "shortlink"})
SOCIAL_PROFILE_PROVIDERS = frozenset({"twitter", "x", "facebook", "instagram", "tiktok", "pinterest", "reddit"})


def is_locker_navigation(url: str) -> bool:
    """A supported domain can still point to a profile or a help article."""
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").removeprefix("www.")
    first = parsed.path.strip("/").partition("/")[0].lower()
    return host in {"modsfire.com", "sharemods.com", "modsbase.com"} and first in {
        "", "make_money", "authors", "pages", "guide", "get-premium", "contact", "login", "register",
    }


def match_dedicated_plugin(plugins: Any, url: str, *, allow_social: bool = False) -> str | None:
    """Return dedicated provider name if `plugins` handles `url`, else None."""
    if is_locker_navigation(url):
        telemetry_bus.record(level="DEBUG", subsystem="engine:explore_session",
                             message="[PLUGIN_NAVIGATION_REJECTED]", context={"host": urllib.parse.urlsplit(url).hostname})
        return None
    provider_for = getattr(plugins, "provider_for", None)
    if not callable(provider_for) or not url:
        return None
    try:
        provider = provider_for(url)
    except Exception as exc:
        telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:explore_session",
            message=f"[PLUGIN_MATCH_ERROR] {url}: {exc}",
            context={"url": url, "error": str(exc)},
            tier="engine",
        )
        return None
    if isinstance(provider, str) and provider and provider not in DEDICATED_PLUGIN_EXCLUDED:
        if not allow_social and provider.lower() in SOCIAL_PROFILE_PROVIDERS:
            return None
        return provider
    return None


def _normalize_domain(url_or_domain: str) -> str:
    if not url_or_domain:
        return ""
    if "://" in url_or_domain:
        return (urllib.parse.urlsplit(url_or_domain).hostname or "").lower()
    return url_or_domain.split(":", 1)[0].strip().lower()


def _domain_ancestors(domain: str) -> list[str]:
    parts = [p for p in domain.split(".") if p]
    if len(parts) <= 2:
        return [domain] if domain else []
    return [".".join(parts[i:]) for i in range(len(parts) - 2, -1, -1)]


def _set_cookie_lines(headers: Any) -> list[str]:
    """Every Set-Cookie header in a dict, HTTPMessage, or header tuples."""
    if not headers:
        return []
    raw_values: list[str] = []
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        raw_values.extend(str(v) for v in (get_all("Set-Cookie") or []) if v)
    elif isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == "set-cookie" and v:
                raw_values.extend(str(x) for x in v if x) if isinstance(v, (list, tuple)) else raw_values.append(str(v))
    elif isinstance(headers, (list, tuple)):
        raw_values.extend(str(item[1]) for item in headers if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[0]).lower() == "set-cookie" and item[1])
    return raw_values


def _new_jar() -> CookieJar:
    """A cookie set without a Domain goes back to that host only, as in a browser."""
    return CookieJar(DefaultCookiePolicy(strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain))


@dataclass
class HostSessionHealth:
    """H12 (Crawlee Apache-2.0): Asymmetric session health tracking per host.

    Transient failures raise `error_score` by +1.0 while successful requests heal
    it by -0.5; terminal `retire()` cannot be healed by subsequent successes.
    `is_blocked` and `is_expired` are tracked separately so callers know whether
    to rotate identity vs simply refresh an aged session.
    """

    host: str
    error_score: float = 0.0
    max_error_score: float = 3.0
    retired: bool = False
    blocked: bool = False
    retire_reason: str = ""
    created_at: float = field(default_factory=time.time)
    max_age_seconds: float = 1800.0

    def mark_good(self, heal: float = 0.5) -> None:
        if self.retired:
            return
        self.error_score = max(0.0, self.error_score - max(0.0, heal))
        if self.error_score < self.max_error_score:
            self.blocked = False

    def mark_bad(self, weight: float = 1.0) -> None:
        self.error_score += max(0.0, weight)
        if self.error_score >= self.max_error_score:
            self.blocked = True

    def retire(self, reason: str = "") -> None:
        self.retired = True
        self.blocked = True
        self.retire_reason = reason or self.retire_reason

    @property
    def is_blocked(self) -> bool:
        return self.retired or self.blocked or self.error_score >= self.max_error_score

    def is_expired(self, now: float | None = None) -> bool:
        ts = time.time() if now is None else now
        return (ts - self.created_at) >= self.max_age_seconds

    def is_usable(self, now: float | None = None) -> bool:
        return not self.is_blocked and not self.is_expired(now=now)


def _header_get_ci(headers: Any, target: str) -> str:
    if not headers:
        return ""
    low = target.lower()
    if isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == low:
                return str(v or "")
    elif isinstance(headers, (list, tuple)):
        for item in headers:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[0]).lower() == low:
                return str(item[1] or "")
    else:
        getter = getattr(headers, "get", None)
        if callable(getter):
            val = getter(target) or getter(low)
            if val is not None:
                return str(val)
    return ""


@dataclass
class HopSession:
    """Mutable session carried across multi-hop Explore/shortlink/button-follow chains."""

    cookies: dict[str, dict[str, str]] = field(default_factory=dict)  # handed in by a caller or the clearance cache
    jar: CookieJar = field(default_factory=_new_jar, repr=False)  # set by the sites, each with its own domain, path and expiry
    user_agent: str = DEFAULT_USER_AGENT
    referer: str = ""
    route_profile: str = "direct"
    visited: set[str] = field(default_factory=set)
    hops: list[dict[str, Any]] = field(default_factory=list)
    clearance_synced: bool = False
    cookies_set_at: float = 0.0
    host_health: dict[str, HostSessionHealth] = field(default_factory=dict)

    def health_for(self, url_or_domain: str) -> HostSessionHealth:
        domain = _normalize_domain(url_or_domain) or "unknown"
        h = self.host_health.get(domain)
        if h is None:
            h = HostSessionHealth(host=domain)
            self.host_health[domain] = h
        return h

    def evict_cookie(self, url_or_domain: str, cookie_name: str = "__cf_bm") -> bool:
        """H14: Remove a stale cookie (such as `__cf_bm`) from session, jar, and clearance_cache."""
        domain = _normalize_domain(url_or_domain)
        removed = False
        if domain:
            for suffix in _domain_ancestors(domain):
                if suffix in self.cookies and cookie_name in self.cookies[suffix]:
                    self.cookies[suffix].pop(cookie_name, None)
                    removed = True
            for c in list(self.jar):
                c_dom = (c.domain or "").lstrip(".").lower()
                if c.name == cookie_name and (c_dom == domain or domain.endswith("." + c_dom) or c_dom.endswith("." + domain)):
                    try:
                        self.jar.clear(c.domain, c.path, c.name)
                        removed = True
                    except KeyError:
                        pass
            if http_client.clearance_cache.evict_cookie(domain, cookie_name):
                removed = True
        return removed

    def sync_from_browser_cookies(
        self,
        url: str,
        browser_cookies: list[dict[str, Any]] | dict[str, str],
        *,
        user_agent: str = "",
        ttl: float = 7200.0,
    ) -> bool:
        """H12: Guaranteed sync of browser context cookies back into session + clearance_cache."""
        domain = _normalize_domain(url)
        if not domain or not browser_cookies:
            return False
        if user_agent:
            self.user_agent = user_agent
        merged: dict[str, str] = {}
        if isinstance(browser_cookies, dict):
            merged = {str(k): str(v) for k, v in browser_cookies.items() if k and v is not None}
        else:
            for item in browser_cookies:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "")
                val = item.get("value")
                c_dom = str(item.get("domain") or "").lstrip(".").lower()
                if not name or val is None:
                    continue
                if not c_dom or c_dom == domain or domain.endswith("." + c_dom):
                    merged[name] = str(val)
        if not merged:
            return False
        self.cookies.setdefault(domain, {}).update(merged)
        return self.sync_to_clearance_cache(url, ttl=ttl)

    def cookies_for(self, url: str) -> dict[str, str]:
        """Return merged session cookies applicable to `url` (parent domains + exact domain)."""
        domain = _normalize_domain(url)
        if not domain:
            return {}
        merged: dict[str, str] = {}
        for suffix in _domain_ancestors(domain):
            if suffix in self.cookies:
                merged.update(self.cookies[suffix])
        request = urllib.request.Request(url) if "://" in url else None
        if request is not None:
            self.jar.add_cookie_header(request)
            for pair in (request.get_header("Cookie") or "").split("; "):
                name, found, value = pair.partition("=")
                if found:
                    merged[name] = value
        return merged

    def browser_cookies(self) -> list[dict[str, Any]]:
        """The cookies the sites set, for a browser context. A host-only cookie keeps its bare host."""
        self.jar.clear_expired_cookies()
        return [{"name": c.name, "value": c.value or "", "domain": c.domain, "path": c.path, "secure": c.secure,
                 **({"expires": c.expires} if c.expires else {})} for c in self.jar]

    def headers_for(
        self,
        url: str,
        *,
        referer: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Build request headers reusing `clearance_cache` UA and cookies when available."""
        cached = http_client.clearance_cache.get_clearance(url)
        effective_ua = self.user_agent or DEFAULT_USER_AGENT
        merged_cookies: dict[str, str] = {}

        if cached is not None:
            if cached.user_agent:
                effective_ua = cached.user_agent
                self.user_agent = cached.user_agent
            if cached.cookies:
                merged_cookies.update(cached.cookies)
                domain = _normalize_domain(url)
                if domain:
                    jar = self.cookies.setdefault(domain, {})
                    for k, v in cached.cookies.items():
                        jar.setdefault(k, v)

        merged_cookies.update(self.cookies_for(url))
        headers: dict[str, str] = {"User-Agent": effective_ua}
        effective_referer = referer if referer is not None else self.referer
        if effective_referer and (allowed := source_referer(effective_referer, url)):
            headers["Referer"] = allowed
        if merged_cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in merged_cookies.items())
        if extra:
            for k, v in extra.items():
                if k.lower() == "user-agent" and cached is not None and cached.user_agent:
                    continue
                headers[k] = v
        return headers

    def record_response(self, url: str, headers: Any = None, cookies: dict[str, str] | None = None) -> None:
        """Record response cookies and update Referer for the next hop."""
        if url:
            self.referer = url
        domain = _normalize_domain(url)
        if not domain:
            return
        if _header_get_ci(headers, "cf-mitigated").strip().lower() == "challenge":
            self.evict_cookie(url, "__cf_bm")
        if lines := _set_cookie_lines(headers):
            answer = Message()
            for line in lines:
                answer.add_header("Set-Cookie", line)
            self.cookies_set_at = time.time()
            self.jar.extract_cookies(SimpleNamespace(info=lambda: answer), urllib.request.Request(url))  # type: ignore[arg-type]
        if cookies:
            self.cookies.setdefault(domain, {}).update({str(k): str(v) for k, v in cookies.items() if k})

    def sync_to_clearance_cache(self, url: str, ttl: float = 7200.0) -> bool:
        """Persist session cookies + UA for `url` into `http_client.clearance_cache`."""
        domain = _normalize_domain(url)
        merged = self.cookies_for(url)
        if not domain or not merged:
            telemetry_bus.record(
                level="DEBUG",
                subsystem="engine:explore_session",
                message=f"[EXPLORE_SESSION] clearance_sync_skipped: {domain or url}",
                context={"domain": domain, "cookie_count": len(merged)},
                tier="engine",
            )
            return False
        http_client.clearance_cache.set_clearance(url, merged, self.user_agent or DEFAULT_USER_AGENT, ttl=ttl)
        self.clearance_synced = True
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:explore_session",
            message=f"[EXPLORE_SESSION] clearance_synced: {domain} ({len(merged)} cookies)",
            context={"domain": domain, "cookie_names": sorted(merged.keys()), "route_profile": self.route_profile},
            tier="engine",
        )
        return True

    def record_hop(self, input_url: str, output_url: str, strategy: str, state_kind: str, detail: Any = None) -> dict[str, Any]:
        """Append a structured hop record to `self.hops` and return it."""
        entry: dict[str, Any] = {
            "hop_number": len(self.hops) + 1,
            "input_url": input_url,
            "output_url": output_url,
            "strategy": strategy,
            "state_kind": state_kind,
            "detail": detail,
            "timestamp": time.time(),
        }
        self.hops.append(entry)
        return entry

    @staticmethod
    def visit_key(url: str, method: str = "GET", form_data: dict[str, Any] | None = None) -> str:
        """Build a canonical loop-detection key for `(url, method, form_data)`."""
        parsed = urllib.parse.urlsplit((url or "").strip())
        query = urllib.parse.urlencode(sorted(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)))
        base = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path}" + (f"?{query}" if query else "")
        verb = (method or "GET").strip().upper()
        if form_data:
            payload = urllib.parse.urlencode(sorted((str(k), str(v)) for k, v in form_data.items()))
            digest = hashlib.sha256(payload.encode("utf-8", errors="ignore")).hexdigest()[:16]
            return f"{verb}|{base}|form:{digest}"
        return f"{verb}|{base}"

    def has_visited(self, url: str, method: str = "GET", form_data: dict[str, Any] | None = None) -> bool:
        return self.visit_key(url, method=method, form_data=form_data) in self.visited

    def mark_visited(self, url: str, method: str = "GET", form_data: dict[str, Any] | None = None) -> str:
        key = self.visit_key(url, method=method, form_data=form_data)
        self.visited.add(key)
        return key
