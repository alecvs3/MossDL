"""One key for one download, however its link is written.

Two links get the same key only when they certainly name the same file: a wrong match would keep a download from
starting, a missed one only starts it twice.
"""
from __future__ import annotations

import hashlib
import re
from ipaddress import ip_address
from urllib.parse import parse_qsl, urlsplit

from .file_types import is_file_link
from .url_cleanup import strip_tracking_params

_PORTS = {"http": 80, "https": 443, "ftp": 21}
_YOUTUBE = ("youtube.com", "m.youtube.com", "music.youtube.com")
# Hosts that name a file by an id: the rest of the link (its file name, the page it is shown on) does not matter.
_FILE_IDS = tuple((name, frozenset(hosts), re.compile(pattern)) for name, hosts, pattern in (
    ("pixeldrain", ("pixeldrain.com",), r"/(?:u|api/file)/(\w+)/?$"),
    ("rapidgator", ("rapidgator.net", "rg.to"), r"/file/([0-9a-f]{32}|\d+)(?:/[^/]*)?$"),
    ("nitroflare", ("nitroflare.com", "nitro.download"), r"/view/(\w+)(?:/[^/]*)?$"),
    ("ddownload", ("ddownload.com", "ddl.to"), r"/([0-9a-z]{12})(?:/[^/]*)?$"),
    ("mediafire", ("mediafire.com",), r"/file/(\w+)(?:/[^/]*){0,2}$"),
    ("google-drive", ("drive.google.com",), r"/file/d/([\w-]+)(?:/(?:view|preview|edit))?/?$"),
    ("youtube", _YOUTUBE, r"/(?:shorts|live|embed)/([\w-]{11})/?$"),
    ("youtube", ("youtu.be",), r"/([\w-]{11})/?$"),
))
# Hosts that name it in the query: host, path, field. Any other field in `unless` makes it something else.
_QUERY_IDS = (
    ("youtube", frozenset(_YOUTUBE), "/watch", "v"),
    ("google-drive", frozenset({"drive.google.com"}), "/uc", "id"),
    ("google-drive", frozenset({"drive.google.com"}), "/open", "id"),
    ("google-drive", frozenset({"drive.usercontent.google.com"}), "/download", "id"),
)
# Signatures that only say how long a link works. Other tokens may be what names the file, so they stay.
_CLOUDFRONT = {"expires", "signature", "key-pair-id"}


def download_key(url: str) -> str:
    """A hash, since links can hold secrets."""
    return hashlib.sha256((_file_id(url) or _address(url)).encode("utf-8")).hexdigest()


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _file_id(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.scheme.lower() not in {"http", "https"} or parts.port not in {None, 80, 443}:
        return None
    host, fields = _host(url), dict(parse_qsl(parts.query))
    if "list" in fields:  # a playlist, or a video inside one
        return None
    for name, hosts, pattern in _FILE_IDS:
        if host in hosts and (found := pattern.match(parts.path)):
            return f"{name}:{found[1]}"
    for name, hosts, path, field in _QUERY_IDS:
        if host in hosts and parts.path == path and fields.get(field):
            return f"{name}:{fields[field]}"
    return None


def _is_public_name(host: str) -> bool:
    try:
        ip_address(host)
        return False
    except ValueError:
        return "." in host


def _address(url: str) -> str:
    url = strip_tracking_params(url.strip())
    parts = urlsplit(url)
    scheme, host, port = parts.scheme.lower(), (parts.hostname or "").lower(), parts.port
    if port == _PORTS.get(scheme):
        port = None
    if _is_public_name(host):
        # On a machine of your own, another scheme or name can be another server.
        host = host.removeprefix("www.")
        if scheme == "http" and port is None:
            scheme = "https"
    path = parts.path[:-1] if parts.path.endswith("/") else parts.path
    fragment = "" if _only_a_place_in_the_page(url, parts.fragment) else f"#{parts.fragment}"
    return f"{scheme}://{host}{f':{port}' if port else ''}{path}?{_lasting_query(parts.query)}{fragment}"


def _lasting_query(query: str) -> str:
    fields = query.split("&") if query else []
    names = [field.partition("=")[0].lower() for field in fields]
    if "x-amz-signature" in names:
        fields = [f for f, name in zip(fields, names) if not name.startswith("x-amz-")]
    elif "x-goog-signature" in names:
        fields = [f for f, name in zip(fields, names) if not name.startswith("x-goog-")]
    elif _CLOUDFRONT <= set(names):
        fields = [f for f, name in zip(fields, names) if name not in _CLOUDFRONT]
    return "&".join(fields)


def _only_a_place_in_the_page(url: str, fragment: str) -> bool:
    """Not a key (Mega), a route (#/file) or a choice (#item=2)."""
    return not fragment or is_file_link(url.partition("#")[0]) or re.fullmatch(r"[A-Za-z]{1,15}", fragment) is not None
