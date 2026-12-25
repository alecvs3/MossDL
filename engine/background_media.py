"""The video a page plays behind its text is decoration, not its download."""
from __future__ import annotations

import re
from urllib.parse import unquote, urljoin, urlsplit

from .element_scorer import MatrixElement
from .explore_mirror_choice import log

_VIDEO = re.compile(r"<video\b([^>]*)>(.*?)</video\s*>", re.I | re.S)
_SRC = re.compile(r"""\bsrc\s*=\s*["']([^"']+)["']""", re.I)
_PLAYS_ALONE = [re.compile(rf"(?:^|\s){word}(?=[\s=/]|$)", re.I) for word in ("autoplay", "loop", "muted")]
_CONTROLS = re.compile(r"(?:^|\s)controls(?=[\s=/]|$)", re.I)


def _background_videos(html: str, url: str) -> set[str]:
    """Videos that start by themselves, silently, over and over, with nothing to operate them by."""
    found: set[str] = set()
    for tag, inner in _VIDEO.findall(html) if "autoplay" in html else ():
        if all(word.search(tag) for word in _PLAYS_ALONE) and not _CONTROLS.search(tag):
            found.update(urljoin(url, src.strip()) for src in _SRC.findall(f" {tag} {inner}"))
    return found


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"[^\W_]{3,}", unquote(text).lower())}


def hold_back_background_video(html: str, url: str, title: str, items: list[MatrixElement]) -> int:
    """List it with the page's pictures, unless it carries the page's name or is all the page has: a clip's own page plays it the same way."""
    videos = _background_videos(html, url)
    others = [item for item in items if item.target_url not in videos and not item.is_chrome and item.score >= 70 and item.payload_role != "page_media"]
    held = 0
    for item in items:
        if item.target_url not in videos or item.payload_role == "page_media":
            continue
        why = "carries_the_pages_name" if _words(urlsplit(item.target_url).path.rsplit("/", 1)[-1]) & _words(title) else "" if others else "nothing_else_to_download"
        if why:
            log(f"background video left as ranked: {why}", url=item.target_url[:160])
            continue
        item.payload_role, item.category, item.is_best = "page_media", "secondary", False
        item.score = min(item.score, 35)
        held += 1
    if held:
        log("moved the page's background video down", count=held)
        if not any(item.is_best for item in items):
            max(others, key=lambda item: item.score).is_best = True
    return held
