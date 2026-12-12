"""Per-chain HTTP session state for dynamic multi-hop Explore resolution.

Preserves cookies, User-Agent, Referer, visited `(url, method, form_data)` keys,
and hop telemetry across redirects, form submissions, and solver handoffs while
staying synchronized with `http_client.clearance_cache` to prevent UA mismatches.
"""

from __future__ import annotations

import hashlib
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from . import http_client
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


def _parse_set_cookie_headers(headers: Any) -> dict[str, str]:
    """Extract `name=value` cookie pairs from dict, HTTPMessage, or header tuples."""
    if not headers:
        return {}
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

    cookies: dict[str, str] = {}
    for raw in raw_values:
        pair = raw.split(";", 1)[0].strip()
        if "=" in pair:
            name, val = pair.split("=", 1)
            if name.strip():
                cookies[name.strip()] = val.strip()
    return cookies


def source_referer(source: str, target: str) -> str:
    """Forward only a same-origin page path, without credentials, tokens or fragments."""
    if not source or not target:
        return ""
    src, dst = urllib.parse.urlsplit(source), urllib.parse.urlsplit(target)
    if (src.scheme not in ("http", "https") or not src.hostname or src.username is not None
            or (src.scheme, src.netloc.lower()) != (dst.scheme, dst.netloc.lower())):
        return ""
    return src._replace(query="", fragment="").geturl()


@dataclass
class HopSession:
    """Mutable session carried across multi-hop Explore/shortlink/button-follow chains."""

    cookies: dict[str, dict[str, str]] = field(default_factory=dict)
    user_agent: str = DEFAULT_USER_AGENT
    referer: str = ""
    route_profile: str = "direct"
    visited: set[str] = field(default_factory=set)
    hops: list[dict[str, Any]] = field(default_factory=list)
    clearance_synced: bool = False

    def cookies_for(self, url: str) -> dict[str, str]:
        """Return merged session cookies applicable to `url` (parent domains + exact domain)."""
        domain = _normalize_domain(url)
        if not domain:
            return {}
        merged: dict[str, str] = {}
        for suffix in _domain_ancestors(domain):
            if suffix in self.cookies:
                merged.update(self.cookies[suffix])
        return merged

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
        if effective_referer:
            headers["Referer"] = effective_referer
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
        parsed = _parse_set_cookie_headers(headers)
        if cookies:
            parsed.update({str(k): str(v) for k, v in cookies.items() if k})
        if parsed:
            self.cookies.setdefault(domain, {}).update(parsed)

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
