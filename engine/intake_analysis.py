"""Work out what a pasted link is before anything is downloaded.

One entry point, :func:`analyze_link`, answers "what should the Add window
show for this URL?":

* ``hoster``   a file-host link a dedicated provider understands (single file),
               or a video page yt-dlp has a dedicated extractor for
* ``folder``   a file-host folder that can be browsed and picked from
* ``file``     a plain URL that serves a file directly
* ``page``     any other web page; it is saved as HTML unless the user takes
               it to Explore. The page is never crawled here: crawling is
               Explore's job and could take long enough to stall the window.
* ``shortlink`` a link shortener that could not be unwrapped right now
* ``unsupported`` something the engine cannot download (e.g. magnet links)
* ``unknown``  the link could not be checked; it can still be added as-is

Network access and provider lookups are injected so the logic is testable.
"""

from __future__ import annotations

import html
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message
from typing import Any, Callable
from . import file_types, route_http
from .content_disposition import filename_from_disposition
from .url_cleanup import strip_tracking_params

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
_PAGE_TYPES = {"text/html", "application/xhtml+xml"}
# Enough of a page to reach its <title>; the rest is never read.
_TITLE_READ_BYTES = 64 * 1024
_TITLE_RE = re.compile(rb"<title[^>]*>(.*?)</title", re.I | re.S)
_VIDEO_PROVIDER = {"provider_id": "media", "provider_name": "Video", "media_kind": "video"}
_AUDIO_PROVIDER = {"provider_id": "media", "provider_name": "Audio", "media_kind": "audio"}


def _filename_from_headers(headers: Message, url: str) -> str | None:
    name = filename_from_disposition(headers.get("Content-Disposition"))
    if name:
        return name
    leaf = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    return leaf if "." in leaf else None


def _title_from(body: bytes, charset: str | None) -> str | None:
    match = _TITLE_RE.search(body)
    if not match:
        return None
    text = match.group(1).decode(charset or "utf-8", errors="replace")
    return re.sub(r"\s+", " ", html.unescape(text)).strip() or None


def _read_title(response: Any) -> str | None:
    charset = response.headers.get_content_charset() if hasattr(response.headers, "get_content_charset") else None
    return _title_from(response.read(_TITLE_READ_BYTES), charset)


def _fetch_title(url: str, timeout: float) -> str | None:
    """A plain GET of the page's first bytes, for servers that honoured the probe's Range."""
    request = urllib.request.Request(url, headers={
        "User-Agent": _BROWSER_UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
    try:
        with route_http.urlopen(request, timeout=timeout) as response:
            return _read_title(response)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        # The title only names the saved file; the host name stands in for it.
        return None


def probe_url(url: str, timeout: float = 12.0) -> dict[str, Any]:
    """Fetch response headers, to tell a file from a web page, and a page's title."""
    request = urllib.request.Request(url, headers={
        "User-Agent": _BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Range": "bytes=0-0",
    })
    try:
        response = route_http.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        # Error pages (403 from a bot wall, 404) still say what they are.
        response = exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, socket.gaierror):
            return {"ok": False, "error": "the site's address couldn't be found"}
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return {"ok": False, "error": "the site took too long to respond"}
        return {"ok": False, "error": str(reason)}
    if response.status in {301, 302, 303, 307, 308}:  # the opener gave up following them
        response.close()
        return {"ok": False, "error": "the site keeps sending the browser in circles"}
    try:
        headers = response.headers
        final_url = response.geturl() or url
        content_type = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        size = None
        content_range = headers.get("Content-Range") or ""
        if "/" in content_range and content_range.rsplit("/", 1)[1].isdigit():
            size = int(content_range.rsplit("/", 1)[1])
        elif (headers.get("Content-Length") or "").isdigit() and getattr(response, "status", None) != 206:
            size = int(headers["Content-Length"])
        attachment = "attachment" in (headers.get("Content-Disposition") or "").lower()
        status = getattr(response, "status", None) or getattr(response, "code", None)
        is_page = content_type in _PAGE_TYPES and not attachment
        is_xml = content_type in {
            "application/rss+xml", "application/atom+xml",
            "application/xml", "text/xml", "application/rdf+xml",
        }
        title = None
        detected_collection: str | None = None
        if is_page or is_xml:
            body_prefix = b""
            if status == 206:
                try:
                    req2 = urllib.request.Request(final_url, headers={
                        "User-Agent": _BROWSER_UA,
                        "Accept": "text/html,application/xhtml+xml,application/xml,text/xml,*/*;q=0.8",
                    })
                    with route_http.urlopen(req2, timeout=timeout) as resp2:
                        charset = resp2.headers.get_content_charset() if hasattr(resp2.headers, "get_content_charset") else None
                        body_prefix = resp2.read(_TITLE_READ_BYTES)
                except (urllib.error.URLError, TimeoutError, OSError, ValueError):
                    charset = None
            else:
                charset = response.headers.get_content_charset() if hasattr(response.headers, "get_content_charset") else None
                body_prefix = response.read(_TITLE_READ_BYTES)

            if body_prefix:
                from .feed_extractor import is_xml_feed_response
                from .opendir_extractor import is_open_directory_html, is_s3_bucket_xml

                if is_s3_bucket_xml(body_prefix):
                    detected_collection = "s3"
                elif is_xml_feed_response(content_type, body_prefix):
                    detected_collection = "feed"
                elif is_page and is_open_directory_html(body_prefix):
                    detected_collection = "opendir"
                if is_page:
                    title = _title_from(body_prefix, charset)
        return {
            "ok": True,
            "status": status,
            "final_url": final_url,
            "content_type": content_type,
            "size": size,
            "filename": _filename_from_headers(headers, final_url),
            "is_page": is_page,
            "title": title,
            "detected_collection": detected_collection,
        }
    finally:
        response.close()


def _refused_page(probed: dict[str, Any], url: str) -> bool:
    """A site that answered a plain request with an error is still a page to open, not a file to save."""
    leaf = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
    return int(probed.get("status") or 0) >= 400 and "." not in leaf


def _gone_file(probed: dict[str, Any], url: str) -> str:
    """The file a dead link names: the site's "not found" page is not what was asked for.

    Other refusals, such as a 403 bot check, stay pages that Explore can open."""
    if probed.get("status") not in {404, 410} or not probed.get("is_page") or not file_types.is_file_link(url):
        return ""
    return urllib.parse.unquote(urllib.parse.urlsplit(url).path).rsplit("/", 1)[-1]


def _refused_file(probed: dict[str, Any], url: str) -> str:
    """The name in a file link the site refused. Its error page's title would give every refused link one name."""
    if int(probed.get("status") or 0) < 400 or not file_types.is_file_link(url):
        return ""
    return urllib.parse.unquote(urllib.parse.urlsplit(url).path).rsplit("/", 1)[-1]


def _page_filename(title: str, url: str) -> str:
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", title or "").strip(" .")
    if not base:
        base = urllib.parse.urlsplit(url).hostname or "page"
    return f"{base[:120].rstrip(' .')}.html"


def analyze_link(
    url: str,
    *,
    inspect: Callable[[str], dict[str, Any]],
    is_shortlink: Callable[[str], bool],
    unwrap_shortlink: Callable[[str], tuple[str, list[dict[str, Any]]]],
    probe: Callable[[str], dict[str, Any]],
    media_can_handle: Callable[[str], bool] | None = None,
    provider_for: Callable[[str], str] | None = None,
    _depth: int = 0,
) -> dict[str, Any]:
    # `provider_for` is still accepted from the engine, but a page's links are
    # no longer crawled and annotated here (see the module docstring).
    del provider_for
    can_handle_media = media_can_handle or _ytdlp_can_handle
    url = strip_tracking_params(url.strip())
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme == "magnet":
        return {"url": url, "kind": "unsupported",
                "message": "Magnet and torrent links aren't supported. Paste a direct or file-host link instead."}
    if scheme not in {"http", "https"}:
        return {"url": url, "kind": "unsupported", "message": "Only http and https links can be downloaded."}

    info = inspect(url)
    provider_id = str(info.get("provider_id") or "generic")
    base = {"url": url, "provider_id": provider_id, "provider_name": info.get("display_name") or provider_id}
    if provider_id != "generic":
        # A dedicated provider claimed the link; it knows how to resolve it.
        return {**base, "kind": "folder" if info.get("ui_mode") == "tree_picker" else "hoster"}

    from .extractor_index import lookup_url as _lookup_extractor_url
    _ext_lookup = _lookup_extractor_url(url)

    # Gallery-first hosts (ArtStation, Flickr, Pixiv, Imgur, Pinterest, DeviantArt, VSCO, etc.)
    # go straight to gallery-dl in <1ms without paying yt-dlp cold-import cost.
    if _ext_lookup.get("gallerydl") and _ext_lookup.get("preference") == "gallerydl":
        return {**base, "provider_id": "gallery", "provider_name": "Gallery", "kind": "folder"}

    if can_handle_media(url):
        # yt-dlp has a dedicated extractor (YouTube, Vimeo, Bandcamp, ...).
        provider_meta = _AUDIO_PROVIDER if _ext_lookup.get("audio_only") else _VIDEO_PROVIDER
        return {**base, **provider_meta, "kind": "hoster"}

    # Fallback: if yt-dlp did not claim this URL, check gallery-dl (including overlap hosts
    # like Twitter/X photo posts or Reddit image galleries).
    if _ext_lookup.get("gallerydl"):
        return {**base, "provider_id": "gallery", "provider_name": "Gallery", "kind": "folder"}

    if is_shortlink(url) and _depth == 0:
        try:
            final_url, hops = unwrap_shortlink(url)
        except Exception as exc:  # the engine will retry during the download
            return {**base, "kind": "shortlink",
                    "message": f"Couldn't unwrap this shortlink right now ({exc}). It will be unwrapped when the download starts."}
        if final_url and final_url != url:
            result = analyze_link(final_url, inspect=inspect,
                                  is_shortlink=is_shortlink, unwrap_shortlink=unwrap_shortlink,
                                  probe=probe, media_can_handle=can_handle_media, _depth=_depth + 1)
            return {**result, "via_shortlink": {"url": url, "hops": len(hops)}}
        return {**base, "kind": "shortlink",
                "message": "This shortlink didn't lead anywhere yet. It will be unwrapped when the download starts."}

    probed = probe(url)
    if not probed.get("ok"):
        return {**base, "kind": "unknown", "message": f"Couldn't reach this link: {probed.get('error') or 'no response'}"}

    final_url = strip_tracking_params(probed.get("final_url") or url)
    if final_url != url and _depth < 2:
        # A redirect may land on a file host the engine has a provider for.
        landed = inspect(final_url)
        if (landed.get("provider_id") or "generic") != "generic":
            return {"url": final_url, "provider_id": landed["provider_id"],
                    "provider_name": landed.get("display_name") or landed["provider_id"],
                    "kind": "folder" if landed.get("ui_mode") == "tree_picker" else "hoster",
                    "redirected_from": url}

    _detected = probed.get("detected_collection")
    if _detected in {"s3", "feed", "opendir"}:
        _labels = {"s3": "S3 Bucket", "feed": "RSS / Podcast Feed", "opendir": "Open Directory"}
        return {
            **base,
            "url": final_url,
            "provider_id": _detected,
            "provider_name": _labels[_detected],
            "kind": "folder",
            **({"redirected_from": url} if final_url != url else {}),
        }

    gone_file = _gone_file(probed, url)
    if gone_file:
        return {**base, "kind": "file", "file": {"name": gone_file, "size": None, "mime": None}}

    if not probed.get("is_page") and not _refused_page(probed, final_url):
        return {**base, "kind": "file", "file": {
            "name": probed.get("filename"),
            "size": probed.get("size"),
            "mime": probed.get("content_type") or None,
        }}

    if final_url != url and can_handle_media(final_url):
        provider_meta = _AUDIO_PROVIDER if _lookup_extractor_url(final_url).get("audio_only") else _VIDEO_PROVIDER
        return {**base, **provider_meta, "url": final_url, "kind": "hoster", "redirected_from": url}
    title = probed.get("title") or ""
    return {**base, "kind": "page", "page": {
        "url": final_url,
        "title": title or urllib.parse.urlsplit(final_url).hostname or final_url,
        "elements": [],
        "total_elements": 0,
        "save_as": _refused_file(probed, url) or _page_filename(title, final_url),
    }}


_MEDIA_EXTRACTOR: Any = None


def _ytdlp_can_handle(url: str) -> bool:
    """yt-dlp's own extractor match, built once per engine."""
    global _MEDIA_EXTRACTOR
    if _MEDIA_EXTRACTOR is None:
        from .media_extractor import MediaExtractor
        _MEDIA_EXTRACTOR = MediaExtractor()
    return _MEDIA_EXTRACTOR.can_handle(url)
