from __future__ import annotations

import os
import re
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message

from .. import file_types, route_http
from ..content_disposition import filename_from_disposition
from ..errors import NeedsUser, ProviderMappedError
from ..host_refusal import refusal
from ..models import ResolvedItem


def _infer_extension(url: str, content_type: str = "") -> str:
    """Infer a concrete file extension from URL query (?format=jpg) or Content-Type."""
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    for key in ("format", "fm", "ext"):
        if key in params and params[key]:
            raw = params[key][0].strip().lstrip(".").lower()
            if raw in {"jpg", "jpeg", "png", "webp", "gif", "avif", "mp4", "webm", "mp3", "m4a", "flac", "pdf", "zip"}:
                return ".jpg" if raw == "jpeg" else f".{raw}"
    mime = file_types.base_mime(content_type)
    # text/plain says too little to name a file by. A page gets no .html here:
    # that name would let a sign-in or error page pass as the file asked for.
    return "" if mime == "text/plain" else file_types.extension_for_mime(mime)


def _filename(url: str, headers: Message | None = None) -> str:
    content_type = (headers.get("Content-Type") or "") if headers else ""
    if headers:
        value = filename_from_disposition(headers.get("Content-Disposition"))
        if value:
            return value if "." in value else file_types.with_suffix(value, content_type)
    name = os.path.basename(urllib.parse.unquote(urllib.parse.urlsplit(url).path.rstrip("/")))
    # Strip Twitter legacy ":orig" / ":large" suffix on path
    if ":" in name:
        base, _, tail = name.rpartition(":")
        if tail.lower() in {"orig", "large", "medium", "small", "thumb"} and base:
            name = base
    name = name or "download"
    if "." not in name:
        return f"{name}{_infer_extension(url, content_type)}"
    return file_types.with_suffix(name, content_type)


def _file_page_host(url: str) -> str:
    """The host's name when it is a known file host without a plugin, else ""."""
    from ..shortlink_resolver import FILE_PAGE_HOSTS
    host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    return host if host in FILE_PAGE_HOSTS else ""


def _has_direct_file_extension(path: str) -> bool:
    return file_types.is_file_link("https://host/" + (path or "").lstrip("/"))


class GenericProvider:
    id = "generic"

    @classmethod
    def manifest(cls) -> dict:
        return {"id": cls.id, "version": "1.0.0", "hosts": ["*"], "capabilities": ["http", "ftp"]}

    @classmethod
    def match(cls, url: str) -> bool:
        return urllib.parse.urlsplit(url).scheme.lower() in {"http", "https", "ftp"}

    @classmethod
    def resolve(cls, url: str, secrets: dict[str, str] | None = None) -> list[ResolvedItem]:
        from ..http_client import clearance_cache

        parsed = urllib.parse.urlsplit(url)
        secrets = secrets or {}
        cookies = secrets.get("cookies", {})
        if isinstance(cookies, str):
            cookies = {part.split("=", 1)[0].strip(): part.split("=", 1)[1].strip()
                       for part in cookies.split(";") if "=" in part}
        else:
            cookies = dict(cookies or {})

        # Adopt cached browser/Explore clearance (cookies + matching UA) when the caller
        # did not specify a conflicting UA, so non-plugin direct links never drop clearance.
        explicit_ua = str(secrets.get("user_agent") or "")
        clearance = clearance_cache.get_clearance(url, user_agent=explicit_ua or None)
        if clearance is not None:
            for ck, cv in clearance.cookies.items():
                cookies.setdefault(ck, cv)
            if not explicit_ua and clearance.user_agent:
                explicit_ua = clearance.user_agent

        user_agent = explicit_ua or "transfer-manager/0.1"
        headers = {"User-Agent": user_agent}
        extra_req_hdrs = secrets.get("request_headers")
        if isinstance(extra_req_hdrs, dict):
            for hk, hv in extra_req_hdrs.items():
                if hk and hv and str(hk).lower() not in {"cookie", "host", "content-length"}:
                    headers.setdefault(str(hk), str(hv))
        if referer := route_http.source_referer(str(secrets.get("referer") or ""), url):
            headers["Referer"] = referer
        probe_headers = dict(headers)
        if cookies:
            probe_headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())

        # When transfer-core will handle the transfer directly and the URL
        # already carries a concrete non-HTML file extension, skip the unpooled
        # urllib HEAD round-trip: transfer-core's opening `Range: bytes=0-` GET
        # learns size, redirects, Content-Type, and streams segment 0 in 1 RTT.
        if (
            secrets.get("allow_direct_fast_path")
            and parsed.scheme.lower() in {"http", "https"}
            and _has_direct_file_extension(parsed.path)
            and not _file_page_host(url)
        ):
            name = _filename(url)
            return [ResolvedItem(cls.id, url, name, size=None, direct_url=url, headers=headers, cookies=cookies,
                                 metadata={"direct_fast_path": True})]
        request = urllib.request.Request(url, method="HEAD", headers=probe_headers)
        response = None
        try:
            response = route_http.urlopen(request, timeout=10)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError):
            response = None
        if response is None and parsed.scheme.lower() in {"http", "https"}:
            fallback_headers = {
                **probe_headers,
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                if user_agent == "transfer-manager/0.1" else user_agent
            }
            try:
                request = urllib.request.Request(url, method="GET", headers={**fallback_headers, "Range": "bytes=0-0"})
                response = route_http.urlopen(request, timeout=15)
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError):
                try:
                    request = urllib.request.Request(url, method="GET", headers=fallback_headers)
                    response = route_http.urlopen(request, timeout=15)
                except Exception:
                    response = None
        if response is None:
            name = _filename(url)
            return [ResolvedItem(cls.id, url, name, size=None, direct_url=url, headers=headers, cookies=cookies)]
        try:
            content_type = response.headers.get("Content-Type", "")
            final_url = response.geturl() or url
            is_page = file_types.base_mime(content_type) in {"text/html", "application/xhtml+xml"}
            if is_page and (reason := refusal(final_url)):
                raise ProviderMappedError(reason, "provider_rejected")
            host = _file_page_host(url) if is_page else ""
            if host:
                raise NeedsUser(f"This link opens a page on {host}, not the file. MossDL cannot download from {host} "
                                "by itself yet, so open it in Explore", "browser_handoff",
                                {"url": url, "reason": "file_page", "can_show_page": True})
            if is_page and getattr(response, "read", None):
                try:
                    preview = response.read(65536).decode("utf-8", "replace")
                except Exception:
                    preview = ""
                if preview:
                    from .xfs_template import detect_xfs_page
                    xfs_info = detect_xfs_page(final_url, preview)
                    if xfs_info is not None:
                        xfs_host = urllib.parse.urlsplit(final_url).hostname or "this host"
                        raise NeedsUser(
                            f"{xfs_host} uses an interactive download form; open it in Explore to continue",
                            "browser_handoff",
                            {
                                "url": final_url,
                                "reason": "xfilesharing_template",
                                "template": "xfilesharing",
                                "can_show_page": True,
                            },
                        )
            length = response.headers.get("Content-Length")
            size = int(length) if length and length.isdigit() else None
            name = _filename(url, response.headers)
            if name == "download":
                name = _filename(final_url, response.headers)
            if content_type.startswith("text/html") and name == "download":
                name = "download.html"
            if not route_http.same_site(url, final_url):
                cookies = {}  # they belong to the site that redirected, not to this one
            return [ResolvedItem(cls.id, url, name, size=size, direct_url=final_url, headers=headers, cookies=cookies,
                                 metadata={"content_type": content_type,
                                           "final_url": final_url,
                                           "redirected": final_url != url,
                                           "status": getattr(response, "status", None)})]
        finally:
            response.close()
