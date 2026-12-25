"""Links labelled only with a format or quality ("FLAC", "MP3, 320 kbps", "WEB-DL 1080p") that lead to the file.

The same words are also genres, tags and filters, so the address decides: a file host, a shortener, the site's own file
server, or a redirect that carries its destination.
"""
from __future__ import annotations

import re
from collections import Counter
from urllib.parse import parse_qsl, urlsplit

from .element_scorer import _FILE_SERVER_LABELS, ElementScorer, MatrixElement
from .explore_other_product import on_code_host
from .file_types import EXTENSIONS
from .telemetry import telemetry_bus

_QUALITY = re.compile(
    r"(?<![^\W_])(?:\d{2,4}\s?(?:kbps|kbit/s|k)|\d{3,4}[pi]|[248]k|\d{2}[- ]?bits?|\d{2,3}(?:\.\d)?\s?khz|v0|vbr|cbr|kbps|uhd|fhd|hdr(?:10)?|remux|hevc|av1"
    r"|[xh]\.?26[45]|web[- ]?(?:dl|rip)|blu-?ray|(?:bd|br|dvd|hd|cd|vinyl)[- ]?rip|hdtv|cd|lossless|hi-?res)(?![^\W_])", re.I)
_FILLER = re.compile(r"\d+(?:[.,]\d+)?|[kmg]i?b|web|hd|sd|audio|video|image|tracks?|format|quality|version|file|in|as|or|and|stereo|download|mirror|link", re.I)
_KINDS = frozenset(("music", "video", "archives", "applications", "disk_images", "documents", "ebooks"))  # not "JSON" or "SHA256"
_SPLIT = re.compile(r"[\s,/|+&()\[\]:#]+")
_FILTER_PATH = re.compile(r"/(?:tags?|category|categories|genres?|formats?|quality|search|xfsearch|filter|label|artist)(?:/|$)", re.I)
_REDIRECT_PATH = re.compile(r"(?:^|/)(?:go|out|away|redirect|redir|dl|download|get|link|leech)(?:\.php)?/?$", re.I)
_LOSSLESS = re.compile(r"\b(?:flac|alac|ape|wav|aiff?|wavpack|wv|dsd|dsf|dff|lossless|hi-?res)\b", re.I)
_MIRROR_WORD = re.compile(r"\bmirror\b|#\s*\d", re.I)
_PROGRAM_KINDS = frozenset(("applications", "disk_images", "archives"))
_DESTINATION_KEYS = frozenset("url u link hash target to go encryptedurl id file dest destination".split())


def is_format_label(text: str) -> bool:
    """Nothing but formats and qualities, at least one of them."""
    label = _QUALITY.sub(" \0 ", " ".join((text or "").split()))
    strong = "\0" in label
    for word in _SPLIT.split(label.replace("\0", " ")):
        if not word:
            continue
        if EXTENSIONS.get(word.lower()) in _KINDS:
            strong = True
        elif not _FILLER.fullmatch(word):
            return False
    return strong and len(text) <= 60


def is_media_format(text: str) -> bool:
    """A format of music, video or a book. "AppImage" or "Zip" names a build of a program instead."""
    return is_format_label(text) and not any(EXTENSIONS.get(word.lower()) in _PROGRAM_KINDS for word in _SPLIT.split(text))


def is_gateway(url: str, page_url: str) -> bool:
    """The address hands out one file: a file host, a shortener, or a redirect that carries its destination."""
    parts, host, here = urlsplit(url), ElementScorer.extract_host(url), ElementScorer.extract_host(page_url)
    if parts.scheme not in ("http", "https") or not host or _FILTER_PATH.search(parts.path):
        return False
    if on_code_host(host):  # a label there names a repository or its documentation
        return False
    if host != here and (ElementScorer.is_storage_host(host) or ElementScorer.is_shortlink_host(host)):
        return True
    query = {key.lower(): value for key, value in parse_qsl(parts.query)}
    carries = any(len(value) >= 16 for key, value in query.items() if key in _DESTINATION_KEYS)
    own_server = host != here and host.split(".")[0] in _FILE_SERVER_LABELS and host.partition(".")[2] == here.removeprefix("www.")
    return (own_server and bool(query or parts.path.strip("/"))) or (
        carries and (bool(_REDIRECT_PATH.search(parts.path)) or query.get("do", "").lower() in ("go", "out", "redirect")))


def format_link_label(label: str, title_attr: str, url: str, page_url: str) -> str:
    """The label to show for a format link, or "" when it is not one. "#2" is named by its title, "Download FLAC (mirror #2)"."""
    named = next((text for text in (label, title_attr) if is_format_label(text)), "")
    return named if named and is_gateway(url, page_url) else ""


def star_best_format(links: list[MatrixElement], items: list[MatrixElement]) -> None:
    """Star one format of the release: the first lossless one, else the first on the page; a mirror only when nothing else is left.

    Programs are left to the ranking that knows this computer. A label repeated three times is a list of releases.
    """
    labels = [" ".join(item.text.lower().split()) for item in links]
    why = ""
    if not all(is_media_format(item.text) for item in links):
        why = "program_formats"
    elif max(Counter(labels).values(), default=0) >= 3:
        why = "several_releases"
    elif max((item.score for item in items if not item.is_chrome), default=0) > max((item.score for item in links), default=0):
        why = "better_download"
    if links and not why:
        best = min(links, key=lambda item: (bool(_MIRROR_WORD.search(item.text)), not _LOSSLESS.search(item.text)))
        for item in items:
            item.is_best = item is best
    if links:
        telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine",
                             message=f"[EXPLORE_FORMATS] {'no star: ' + why if why else 'starred one format of the release'}",
                             context={"formats": [item.text[:60] for item in links[:8]]})
