"""File names, extensions and MIME types, read from ``engine/file_types.json``.

The Rust twin is ``src-tauri/crates/file-types``; ``tests/test_file_types.py``
runs the same cases through both.
"""
from __future__ import annotations

import json
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit


def _table_path() -> Path:
    candidates = [Path(__file__).resolve().with_name("file_types.json")]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "engine" / "file_types.json")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("engine/file_types.json not found")


@lru_cache(maxsize=1)
def load_file_types() -> dict[str, Any]:
    return json.loads(_table_path().read_text(encoding="utf-8"))


_TABLE = load_file_types()
EXTENSIONS: dict[str, str] = {}
for _category, _names in _TABLE["categories"].items():
    for _name in _names.split():
        EXTENSIONS.setdefault(_name, _category)
FILE_NAMES: dict[str, str] = _TABLE["file_names"]
MIME_EXTENSIONS: dict[str, str] = _TABLE["mime"]
GENERIC_MIMES = frozenset(_TABLE["mime_generic"])
PAGE_MIMES = frozenset(_TABLE["mime_pages"])
WEB_PAGE_EXTENSIONS = frozenset(_TABLE["web_pages"].split())
_DOMAIN_LIKE = frozenset(_TABLE["domain_like"].split())
_UNCATEGORIZED = frozenset(_TABLE["uncategorized"].split())
_UNFINISHED = frozenset(_TABLE["unfinished"].split())
_NEVER_APPEND = frozenset(_TABLE["never_append"].split())

# Split volumes: .r00 / .r100, .z01, and numbered parts. A number is a part
# after an archive suffix (.7z.0001) or when written with a leading zero
# (.001), but not at the end of a version (app-1.250, v2.0.012).
_LETTER_VOLUME = re.compile(r"[rz][0-9]{2,3}")
_NUMBER_VOLUME = re.compile(r"[0-9]{2,4}")
_COPY_NUMBER = re.compile(r"\s*\([0-9]{1,3}\)$")
_FILE_SCHEMES = frozenset({"http", "https", "ftp", "ftps", "file", ""})
_QUERY_NAME_KEYS = ("filename", "file", "file_name", "fname", "name", "fn", "title")


def base_mime(value: str | None) -> str:
    return (value or "").split(";", 1)[0].strip().lower()


def _split(name: str) -> tuple[str, str]:
    stem, dot, suffix = name.rpartition(".")
    return (stem, suffix) if dot and stem and suffix else (name, "")


def is_split_volume(name: str) -> bool:
    stem, suffix = _split(name.lower())
    if _LETTER_VOLUME.fullmatch(suffix):
        return True
    if not _NUMBER_VOLUME.fullmatch(suffix):
        return False
    inner = _split(stem)[1]
    if EXTENSIONS.get(inner) in {"archives", "disk_images"}:
        return True
    return len(suffix) == 3 and suffix[0] == "0" and not inner.isdecimal()


def clean_name(value: str) -> str:
    """The last path part, without a copy number or an unfinished-download suffix."""
    name = re.split(r"[\\/]", value.strip())[-1].rstrip(". ")
    name = _COPY_NUMBER.sub("", name)
    while True:
        stem, suffix = _split(name)
        if suffix.lower() not in _UNFINISHED or not name_category(stem):
            return name
        name = stem


def name_category(name: str) -> str | None:
    """Category of an already cleaned file name, or None when it says nothing."""
    lower = name.lower()
    if lower in FILE_NAMES:
        return FILE_NAMES[lower]
    suffix = _split(lower)[1]
    if suffix in EXTENSIONS:
        return EXTENSIONS[suffix]
    return "archives" if is_split_volume(lower) else None


def is_uncategorized(name: str) -> bool:
    """A known file suffix that has no category, such as .bin or .rom."""
    return _split(name.lower())[1] in _UNCATEGORIZED


def is_file_link(url: str) -> bool:
    """Whether a link's address itself ends in a downloadable file's name.

    Text formats are left out: sites serve pages under .md, .txt or .js names.
    """
    for name in url_names(url)[:1]:
        category = name_category(name)
        suffix = _split(name.lower())[1]
        return is_uncategorized(name) or suffix in {"pdf", "docx", "xlsx", "pptx"} or (
            category is not None and category not in {"code_data", "documents", "checksums", "torrents"}
            and suffix not in _DOMAIN_LIKE)
    return False


def with_suffix(name: str, mime: str | None) -> str:
    """Give a name taken from a link the suffix its MIME type calls for.

    A suffix that looks real is kept. A web page's (get.php) is replaced, and
    the end of a version (v1.2.3) is not a suffix.
    """
    added = extension_for_mime(mime)
    if not added or added == ".txt" or name_category(name):
        return name
    stem, suffix = _split(name)
    if suffix.lower() in WEB_PAGE_EXTENSIONS:
        return f"{stem}{added}"
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,7}", suffix):
        return name
    return f"{name}{added}"


def extension(name: str) -> str | None:
    suffix = _split(clean_name(name).lower())[1]
    return f".{suffix}" if suffix else None


def is_domain_like(name: str) -> bool:
    """``character.ai``: a site name far more often than a file name."""
    return _split(name.lower())[1] in _DOMAIN_LIKE


def url_names(url: str, *, hints: bool = False) -> list[str]:
    """Names a link may carry: its last path part, then its fragment.

    ``hints`` also reads names from the query (``?file=a.rar``) and from an
    earlier path part (``/a.zip/download``). Those describe what the link leads
    to; the address itself is usually a page.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return []
    if parts.scheme.lower() not in _FILE_SCHEMES:
        return []
    segments = [unquote(p) for p in parts.path.split("/") if p]
    # A last part with a suffix speaks for the link, even an unknown one.
    names = [segments[-1]] if segments else []
    if parts.fragment and "." in parts.fragment and not (names and _split(names[0])[1]):
        names.append(unquote(parts.fragment.strip()))
    if hints:
        query = {key.lower(): value for key, value in parse_qsl(parts.query)}
        names += [query[key] for key in _QUERY_NAME_KEYS if "." in query.get(key, "")]
        if len(segments) > 1:
            names.append(segments[-2])
    return [name for name in map(clean_name, names) if name]


def mime_category(mime: str) -> str | None:
    known = MIME_EXTENSIONS.get(mime)
    if known:
        return EXTENSIONS.get(known)
    major = mime.split("/", 1)[0]
    return {"video": "video", "audio": "audio", "image": "pictures", "font": "fonts",
            "model": "models_3d", "text": "documents"}.get(major)


def extension_for_mime(mime: str | None) -> str:
    """The suffix to give a nameless file, or "" when none is safe to add.

    A program suffix is never added: a server's label must not turn an unnamed
    file into something Windows runs on a double-click.
    """
    known = MIME_EXTENSIONS.get(base_mime(mime), "")
    return f".{known}" if known and known not in _NEVER_APPEND else ""
