"""PII, credential, IP, and signed-token scrubber for MossDL VCR cassettes."""

from __future__ import annotations

import copy
import ipaddress
import re
import urllib.parse
from typing import Any

REDACTED = "[REDACTED]"

SENSITIVE_HEADER_NAMES: frozenset[str] = frozenset({
    "authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
    "proxy-authorization",
    "cf-connecting-ip",
    "x-forwarded-for",
    "x-real-ip",
})

SENSITIVE_QUERY_PARAMS: frozenset[str] = frozenset({
    "token",
    "sig",
    "signature",
    "expires",
    "x-amz-signature",
    "x-amz-credential",
    "access_token",
    "auth",
    "key",
    "hash",
    "ndus",
    "password",
})

_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_SESSION_COOKIE_RE = re.compile(
    r"(?i)\b(cf_clearance|ndus|__cf_bm|_cfuvid|sessionid|phpsessid)=([^;\s\"'&<>]+)"
)
_INLINE_HEX_KEY_RE = re.compile(
    r"(?i)((?:site_?key|api_?key|apikey)[\"']?\s*[:=]\s*[\"']?)([0-9a-f]{32})\b"
)
_GOOGLE_API_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")
_STRIPE_KEY_RE = re.compile(r"\b(?:pk|sk|rk)_live_[0-9A-Za-z]{20,}\b")
_IPV4_RE = re.compile(
    r"(?<![A-Za-z0-9_./])(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?![\d.])"
)
_VERSION_CONTEXT_RE = re.compile(
    r"(?i)(?:chrome|chromium|firefox|safari|applewebkit|edge|version|opera|rv|v)/?$"
)


def _scrub_ipv4_match(match: re.Match[str], full_text: str) -> str:
    candidate = match.group(1)
    start = match.start(1)
    prefix = full_text[max(0, start - 20):start]
    if _VERSION_CONTEXT_RE.search(prefix):
        return candidate
    try:
        addr = ipaddress.IPv4Address(candidate)
    except ValueError:
        return candidate
    if addr.is_loopback or addr.is_unspecified or candidate.startswith("255."):
        return candidate
    return REDACTED


def scrub_text(text: str) -> str:
    """Redact JWTs, Bearer tokens, session cookies, and non-loopback IPv4 literals."""
    if not text:
        return text
    cleaned = _JWT_RE.sub(REDACTED, text)
    cleaned = _BEARER_RE.sub(f"Bearer {REDACTED}", cleaned)
    cleaned = _SESSION_COOKIE_RE.sub(lambda m: f"{m.group(1)}={REDACTED}", cleaned)
    cleaned = _INLINE_HEX_KEY_RE.sub(lambda m: f"{m.group(1)}{REDACTED}", cleaned)
    cleaned = _GOOGLE_API_KEY_RE.sub(REDACTED, cleaned)
    cleaned = _STRIPE_KEY_RE.sub(REDACTED, cleaned)
    cleaned = _IPV4_RE.sub(lambda m: _scrub_ipv4_match(m, cleaned), cleaned)
    return cleaned


def scrub_url(url: str) -> str:
    """Redact sensitive query parameters from an HTTP/HTTPS URL."""
    if not url or not isinstance(url, str):
        return url
    parsed = urllib.parse.urlsplit(url)
    if not parsed.query:
        return url
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    redacted_pairs: list[tuple[str, str]] = []
    changed = False
    for name, value in pairs:
        if name.lower() in SENSITIVE_QUERY_PARAMS:
            redacted_pairs.append((name, REDACTED))
            changed = True
        else:
            scrubbed_val = scrub_text(value)
            if scrubbed_val != value:
                changed = True
            redacted_pairs.append((name, scrubbed_val))
    if not changed:
        return url
    new_query = urllib.parse.urlencode(redacted_pairs, safe="[]")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))


def scrub_headers(headers: dict[str, Any] | list[tuple[str, str]] | None) -> dict[str, str]:
    """Normalize and redact sensitive HTTP headers."""
    if not headers:
        return {}
    items = headers.items() if isinstance(headers, dict) else headers
    out: dict[str, str] = {}
    for raw_k, raw_v in items:
        key = str(raw_k)
        lower = key.lower()
        if lower in SENSITIVE_HEADER_NAMES:
            out[lower] = REDACTED
        else:
            val = scrub_text(str(raw_v))
            if lower in {"location", "referer", "origin"} and val.startswith(("http://", "https://")):
                val = scrub_url(val)
            out[lower] = val
    return out


def scrub_cassette_dict(data: dict[str, Any]) -> dict[str, Any]:
    """Return a deep-scrubbed copy of a cassette dictionary."""
    out = copy.deepcopy(data)
    if "input_url" in out and isinstance(out["input_url"], str):
        out["input_url"] = scrub_url(out["input_url"])
    if isinstance(out.get("match_urls"), list):
        out["match_urls"] = [scrub_url(u) if isinstance(u, str) else u for u in out["match_urls"]]
    for item in out.get("interactions") or []:
        req = item.get("request")
        if isinstance(req, dict):
            if isinstance(req.get("url"), str):
                req["url"] = scrub_url(req["url"])
            if "headers" in req:
                req["headers"] = scrub_headers(req.get("headers"))
            if isinstance(req.get("body_contains"), str):
                req["body_contains"] = scrub_text(req["body_contains"])
        resp = item.get("response")
        if isinstance(resp, dict):
            if isinstance(resp.get("url"), str):
                resp["url"] = scrub_url(resp["url"])
            resp["headers"] = scrub_headers(resp.get("headers"))
            if isinstance(resp.get("body_text"), str):
                resp["body_text"] = scrub_text(resp["body_text"])
    return out
