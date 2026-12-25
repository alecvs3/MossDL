"""Whether a link to an unfamiliar site is a page's way on, or only something the page also links to.

A short link's gateway often has one way on, to a host nobody has heard of. An ordinary page also links out:
to its blog, its social accounts, its app. Those are told apart by what the page shows.
"""
from __future__ import annotations

import urllib.parse
from collections.abc import Collection
from html.parser import HTMLParser

from . import file_types
from .continue_form import says_go_on
from .telemetry import telemetry_bus

# A hand-on page has few links. One with more is a page to read, where only a link that says so leads on.
FEW_LINKS = 12
# Places to follow or install, never a step towards a file. A redirect to one is still followed.
_ELSEWHERE = ("medium.com", "play.google.com", "apps.apple.com", "t.me", "telegram.me", "youtube.com", "reddit.com",
              "linkedin.com", "tumblr.com", "skype.com", "whatsapp.com", "patreon.com", "trustpilot.com")
_CHROME = {"header", "nav", "footer", "aside"}


class _Links(HTMLParser):
    """Every <a>, <area> and <form>: its address, its wording and whether it sits in the page's frame."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[list] = []  # [address, wording, framed]
        self._framed = 0
        self._open: list | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag in _CHROME:
            self._framed += 1
        address = values.get("href") if tag in {"a", "area"} else values.get("action") if tag == "form" else None
        if address:
            said = " ".join(values.get(key, "") for key in ("title", "aria-label", "alt"))
            self.links.append([address, said, self._framed > 0])
            self._open = self.links[-1] if tag == "a" else None
        elif tag == "img" and self._open is not None:
            self._open[1] += " " + values.get("alt", "")

    def handle_data(self, data: str) -> None:
        if self._open is not None:
            self._open[1] += " " + data

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._open = None
        if tag in _CHROME and self._framed:
            self._framed -= 1


def _refusal(url: str, seen: list[list], ordinary_page: bool, file_hosts: Collection[str]) -> str:
    """Why this address is not the way on, or "" if it may be."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if any(host == name or host.endswith("." + name) for name in _ELSEWHERE):
        return "a social, blog or app store site"
    if not seen:
        return ""  # named by a refresh, script or data attribute, not offered as a link
    if all(framed for _, _, framed in seen):
        return "in the page's header, menu, sidebar or footer"
    if any(says_go_on(wording) for _, wording, _ in seen):
        return ""
    parts = urllib.parse.urlsplit(url)
    if file_types.is_file_link(url) or (parts.path not in {"", "/"} and any(
            host == name or host.endswith("." + name) for name in file_hosts)):
        return ""  # a file, or a page of a known file host, needs no label such as "Download"
    if parts.path in {"", "/"} and not parts.query and not parts.fragment:
        return "another site's front page, and nothing says it leads on"
    if ordinary_page:
        return "one link among many on an ordinary page, and nothing says it leads on"
    return ""


def _own_refusal(url: str, seen: list[list], ordinary_page: bool) -> str:
    """The site's own links: on a page to read, a menu or article link is not a step either."""
    if not ordinary_page or file_types.is_file_link(url) or "download" in urllib.parse.urlsplit(url).path.lower():
        return ""
    if any(says_go_on(wording) for _, wording, _ in seen):
        return ""
    return "the site's own link on an ordinary page, and nothing says it leads on"


def ways_on(page: str, page_url: str, candidates: list[str], file_hosts: Collection[str] = ()) -> list[str]:
    """`candidates` without the links that nothing on the page marks as the way on."""
    reader = _Links()
    reader.feed(page)
    found: dict[str, list[list]] = {}
    for link in reader.links:
        found.setdefault(urllib.parse.urljoin(page_url, link[0]), []).append(link)
    ordinary = len({address for address in found if not address.startswith(page_url + "#")}) > FEW_LINKS
    here = (urllib.parse.urlsplit(page_url).hostname or "").lower().removeprefix("www.")
    kept, refused = [], []
    for url in candidates:
        there = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
        seen = found.get(url, [])
        reason = _own_refusal(url, seen, ordinary) if there == here else _refusal(url, seen, ordinary, file_hosts)
        if reason:
            refused.append({"url": url, "reason": reason})
        else:
            kept.append(url)
    if refused:
        telemetry_bus.record(level="INFO", subsystem="provider:shortlink", tier="engine",
                             message="[SHORTLINK_OUTBOUND_REJECTED] " + "; ".join(sorted({r["reason"] for r in refused})),
                             context={"page": page_url, "count": len(refused), "rejected": refused[:40]})
    return kept
