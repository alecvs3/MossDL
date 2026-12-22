"""Stdlib HTTP session, cookie capture, and error mapping for OneDrive/SharePoint."""

from __future__ import annotations

import http.cookiejar
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from engine import route_http
from engine.errors import ProviderMappedError

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
AUTH_HOSTS = ("login.microsoftonline.com", "login.live.com", "login.windows.net")
AUTH_PATH_MARKERS = ("accessdenied.aspx", "/_forms/default.aspx", "authenticate.aspx")


def parse_cookie_header(cookie_str: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in str(cookie_str or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def append_query_param(url: str, key: str, value: str) -> str:
    parts = urllib.parse.urlsplit(url)
    params = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if not any(k.lower() == key.lower() for k, _ in params):
        params.append((key, value))
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(params), ""))


def filename_from_url(url: str, default: str = "onedrive-file") -> str:
    parsed = urllib.parse.urlsplit(url)
    qs = urllib.parse.parse_qs(parsed.query)
    for key in ("SourceUrl", "id", "file"):
        val = (qs.get(key) or [""])[0]
        if val:
            name = urllib.parse.unquote(val.rstrip("/").rsplit("/", 1)[-1])
            if name:
                return name
    tail = urllib.parse.unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1])
    return tail or default


def map_http_error(exc: urllib.error.HTTPError, context: str) -> ProviderMappedError:
    code = int(getattr(exc, "code", 0) or 0)
    retry_after = None
    if exc.headers and exc.headers.get("Retry-After"):
        try:
            retry_after = float(exc.headers.get("Retry-After"))
        except ValueError:
            retry_after = None
    if code in (401, 403):
        return ProviderMappedError(
            f"{context}: access denied or authentication required (HTTP {code}).",
            "auth_required",
            status_code=code,
        )
    if code in (404, 410):
        return ProviderMappedError(
            f"{context}: item not found or link expired (HTTP {code}).",
            "not_found",
            status_code=code,
        )
    if code == 429:
        return ProviderMappedError(
            f"{context}: rate limit exceeded (HTTP 429).",
            "quota",
            status_code=429,
            retry_after=retry_after,
        )
    return ProviderMappedError(
        f"{context}: HTTP {code}.",
        "provider_unavailable",
        status_code=code or None,
    )


def check_auth_redirect(final_url: str) -> None:
    parsed = urllib.parse.urlsplit(final_url)
    host = (parsed.hostname or "").lower()
    path = parsed.path.lower()
    if any(host == ah or host.endswith("." + ah) for ah in AUTH_HOSTS) or any(
        m in path for m in AUTH_PATH_MARKERS
    ):
        raise ProviderMappedError(
            "Link requires Microsoft sign-in or tenant permissions.",
            "auth_required",
            status_code=401,
        )


class Session:
    """Stdlib HTTP session with CookieJar capture across redirects."""

    def __init__(self, secrets: dict[str, Any] | None = None, timeout: float = 25.0) -> None:
        self.jar = http.cookiejar.CookieJar()
        self.opener = route_http.opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.timeout = timeout
        self.extra_headers: dict[str, str] = {"User-Agent": USER_AGENT}
        if secrets and secrets.get("cookie"):
            self.extra_headers["Cookie"] = str(secrets["cookie"])

    def cookies_dict(self) -> dict[str, str]:
        cookies = parse_cookie_header(self.extra_headers.get("Cookie", ""))
        for cookie in self.jar:
            cookies[cookie.name] = cookie.value
        return cookies

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        data: bytes | None = None,
        context: str = "OneDrive/SharePoint",
    ) -> tuple[str, dict[str, str], bytes]:
        req_headers = dict(self.extra_headers)
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                final_url = resp.geturl()
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                body = resp.read()
                return final_url, resp_headers, body
        except urllib.error.HTTPError as exc:
            raise map_http_error(exc, context) from exc
        except urllib.error.URLError as exc:
            raise ProviderMappedError(f"{context}: network error ({exc.reason}).", "network") from exc

    def request_json(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
        context: str = "OneDrive/SharePoint",
    ) -> dict[str, Any]:
        req_headers = {"Accept": "application/json"}
        data = None
        if headers:
            req_headers.update(headers)
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        _, _, body = self.request(url, method=method, headers=req_headers, data=data, context=context)
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderMappedError(f"{context}: invalid JSON response.", "provider_unavailable") from exc
        if not isinstance(parsed, dict):
            raise ProviderMappedError(f"{context}: unexpected API response shape.", "provider_unavailable")
        return parsed
