from __future__ import annotations

import mimetypes
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message

from ..models import ResolvedItem
from .. import route_http


_CANONICAL_MIME_EXT: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "image/bmp": ".bmp",
    "image/svg+xml": ".svg",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "audio/wav": ".wav",
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/gzip": ".gz",
    "application/x-7z-compressed": ".7z",
    "application/x-rar-compressed": ".rar",
}


def _infer_extension(url: str, content_type: str = "") -> str:
    """Infer a concrete file extension from URL query (?format=jpg) or Content-Type."""
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    for key in ("format", "fm", "ext"):
        if key in params and params[key]:
            raw = params[key][0].strip().lstrip(".").lower()
            if raw in {"jpg", "jpeg", "png", "webp", "gif", "avif", "mp4", "webm", "mp3", "m4a", "flac", "pdf", "zip"}:
                return ".jpg" if raw == "jpeg" else f".{raw}"
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime in _CANONICAL_MIME_EXT:
        return _CANONICAL_MIME_EXT[mime]
    if mime and mime not in {"application/octet-stream", "binary/octet-stream", "text/plain"}:
        guessed = mimetypes.guess_extension(mime) or ""
        if guessed == ".jpe":
            return ".jpg"
        if guessed and len(guessed) <= 6:
            return guessed
    return ""


def _filename(url: str, headers: Message | None = None) -> str:
    if headers:
        value = headers.get_filename()
        if value:
            return os.path.basename(value)
        disposition = headers.get("Content-Disposition", "")
        match = re.search(r"filename\*?=(?:UTF-8'')?['\"]?([^;\"']+)", disposition, re.I)
        if match:
            return os.path.basename(urllib.parse.unquote(match.group(1)))
    name = os.path.basename(urllib.parse.urlsplit(url).path.rstrip("/"))
    # Strip Twitter legacy ":orig" / ":large" suffix on path
    if ":" in name:
        base, _, tail = name.rpartition(":")
        if tail.lower() in {"orig", "large", "medium", "small", "thumb"} and base:
            name = base
    name = name or "download"
    if "." not in name:
        ct = headers.get("Content-Type", "") if headers else ""
        ext = _infer_extension(url, ct)
        if ext:
            name = f"{name}{ext}"
    return name


_DIRECT_FILE_EXTENSIONS = (
    ".bin", ".iso", ".img", ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".xz", ".bz2", ".zst",
    ".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".mp3", ".flac", ".wav", ".ogg", ".m4a",
    ".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".apk", ".appimage", ".pdf", ".epub",
    ".whl", ".jar", ".war", ".dat", ".pak", ".vpk", ".nsp", ".xci", ".cia", ".nsp",
    ".001", ".002", ".003", ".004", ".005", ".r00", ".r01", ".z01", ".z02",
)


def _has_direct_file_extension(path: str) -> bool:
    name = os.path.basename((path or "").rstrip("/")).lower()
    if not name or "." not in name:
        return False
    return name.endswith(_DIRECT_FILE_EXTENSIONS)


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
        parsed = urllib.parse.urlsplit(url)
        secrets = secrets or {}
        user_agent = secrets.get("user_agent") or "transfer-manager/0.1"
        headers = {"User-Agent": user_agent}
        if secrets.get("referer"):
            headers["Referer"] = secrets["referer"]
        cookies = secrets.get("cookies", {})
        if isinstance(cookies, str):
            cookies = {part.split("=", 1)[0].strip(): part.split("=", 1)[1].strip()
                       for part in cookies.split(";") if "=" in part}
        if parsed.hostname in {"megaup.net", "www.megaup.net"} and re.fullmatch(r"/[\da-fA-F]{32}/[^/]+", parsed.path):
            from .megaup import resolve_file_page
            page_headers = headers.copy()
            if not secrets.get("user_agent"):
                page_headers.pop("User-Agent")
            return resolve_file_page(url, _filename(url), page_headers, cookies)
        # When transfer-core will handle the transfer directly and the URL
        # already carries a concrete non-HTML file extension, skip the unpooled
        # urllib HEAD round-trip: transfer-core's opening `Range: bytes=0-` GET
        # learns size, redirects, Content-Type, and streams segment 0 in 1 RTT.
        if (
            secrets.get("allow_direct_fast_path")
            and parsed.scheme.lower() in {"http", "https"}
            and _has_direct_file_extension(parsed.path)
        ):
            name = _filename(url)
            return [ResolvedItem(cls.id, url, name, size=None, direct_url=url, headers=headers, cookies=cookies,
                                 metadata={"direct_fast_path": True})]
        request = urllib.request.Request(url, method="HEAD", headers=headers)
        response = None
        try:
            response = route_http.urlopen(request, timeout=10)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError):
            response = None
        if response is None and parsed.scheme.lower() in {"http", "https"}:
            fallback_headers = {
                **headers,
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
            return [ResolvedItem(cls.id, url, name, size=None, direct_url=url)]
        try:
            content_type = response.headers.get("Content-Type", "")
            final_url = response.geturl() or url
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
