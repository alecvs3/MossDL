"""A file's name and size as its host's page shows them.

Only for describing a file before it is downloaded: nothing here presses a button or answers a check.
"""
from __future__ import annotations

import html
import re

from .. import file_types

_TITLES = (
    re.compile(r"""<[^>]+\bid=["'](?:file-?name|name)["'][^>]*>(.*?)</""", re.I | re.S),
    re.compile(r"""<meta\b[^>]*\b(?:property|name)=["']og:title["'][^>]*\bcontent=(?:"([^"]+)"|'([^']+)')""", re.I),
    re.compile(r"""<meta\b[^>]*\bcontent=(?:"([^"]+)"|'([^']+)')[^>]*\b(?:property|name)=["']og:title["']""", re.I),
    re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S),
    re.compile(r"<h[1-3]\b[^>]*>(.*?)</h[1-3]>", re.I | re.S),
)
_LEAD = re.compile(r"^(?:(?:free\s+)?download(?:\s+file)?|file(?:\s*name)?)\s*[:\-–]?\s+", re.I)
_SUFFIX = re.compile(r"\.[A-Za-z0-9]{1,6}(?![\w.-])")
_SIZE = re.compile(r"(?<![\w.])\d[\d.,]*\s*[KMGT]i?B\b", re.I)

_ADVERT = re.compile(r"\b(?:up to|max(?:imum)?|limit|over|upload|premium|storage)\b", re.I)  # "Up to 5 GB free"


def _plain(markup: str) -> str:
    markup = re.sub(r"<(script|style)\b.*?</\1>", " ", markup, flags=re.I | re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def file_name_in(text: str) -> str:
    """The file name a title holds, without "Download" before it or the site's name after it. "" when it holds none."""
    text = _LEAD.sub("", _plain(text))
    for end in reversed([m.end() for m in _SUFFIX.finditer(text)]):
        name = text[:end]
        if file_types.is_uncategorized(name) or (file_types.name_category(name) and not file_types.is_domain_like(name)):
            return re.sub(r"[/\\]", "_", name)[:240]
    return ""


def details_from_page(markup: str) -> tuple[str, int | None]:
    """The name in the page's title or heading, and a size only when it is written right beside that name."""
    from .hosted import parse_size
    for pattern in _TITLES:
        for found in pattern.finditer(markup):
            name = file_name_in(next((group for group in found.groups() if group), ""))
            if not name:
                continue
            text = _plain(markup)
            for at in re.finditer(re.escape(name), text):
                beside = text[at.end():at.end() + 80]
                size = _SIZE.search(beside)
                if size and not _ADVERT.search(beside[:size.start()]):
                    return name, parse_size(size[0])
            return name, None
    return "", None
