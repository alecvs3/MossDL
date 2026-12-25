"""Pages that only send the visitor on, first to an advert page, while already carrying the real address in their script.

The address is packed (base64, sometimes letter-shifted, sometimes inside JSON). Reading it there makes the advert
page's clicks and countdown unnecessary. When it cannot be read, `asks_for_clicks` recognises the advert page, so its
unrelated links are not offered as the result.
"""
from __future__ import annotations

import base64
import codecs
import json
import re
from typing import Any

from bs4 import BeautifulSoup

from . import http_client
from .outgoing_links import _read as read_address
from .outgoing_links import _site
from .shortlink_resolver import is_safe_external_url
from .telemetry import telemetry_bus

_MAX_PAGE, _MAX_LAYERS = 20_000, 5
_LEAVES = re.compile(r"location(?:\.href|\.replace|\.assign)?\s*[=(]\s*['\"`](https?://[^'\"`]+)")
_PACKED = re.compile(r"['\"`]([A-Za-z0-9+/_-]{40,}={0,2})['\"`]")
_CONTINUE = re.compile(r"\W*(?:click (?:here )?to |tap to )?(?:continue|verify|proceed)(?: to (?:the )?(?:link|download|page))?\W*", re.I)
_WAIT = re.compile(r"please wait|verify (?:yourself|that you|you are)|click (?:on )?(?:the )?continue", re.I)


def _unpack(text: str) -> str:
    text = text.translate(str.maketrans("-_", "+/")).rstrip("=")
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), validate=True).decode("ascii").strip()
    except ValueError:  # not base64, or not text inside
        return ""


def _addresses(packed: str) -> set[str]:
    """Every address found by unpacking `packed`, layer by layer."""
    found: set[str] = set()
    layer = {packed}
    for _ in range(_MAX_LAYERS):
        opened = {_unpack(form) for text in layer for form in (text, codecs.decode(text, "rot13"))} - {""}
        for text in opened:
            values: list[Any] = [text]
            if text.startswith(("{", "[")):
                try:
                    data = json.loads(text)
                    values = list(data.values()) if isinstance(data, dict) else data
                except ValueError:  # it only looked like JSON
                    continue
            found.update(address for value in values if isinstance(value, str) and (address := read_address(value)))
        if found:
            return found
        layer = opened
    return found


def _is_redirect_page(soup: BeautifulSoup, script: str) -> re.Match[str] | None:
    """Nothing to read or press, only a script that leaves."""
    leaves = _LEAVES.search(script)
    if not leaves or soup.select_one("a[href], button, input:not([type=hidden])"):
        return None
    body = soup.body or soup
    words = sum(len(text) for text in body.find_all(string=True) if text.parent.name not in {"script", "style", "noscript"})
    return leaves if words < 300 else None


def carried_address(html: str, url: str, asked: str = "") -> str | None:
    """The other site's address a scripted redirect page carries. None on any other page, or when it is not certain."""
    if not html or len(html) > _MAX_PAGE or "location" not in html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    script = "\n".join(tag.get_text() for tag in soup.find_all("script", src=False))
    leaves = _is_redirect_page(soup, script)
    if leaves is None:
        return None
    on_the_way = {_site(url), _site(asked), _site(leaves[1])}
    found = {address for packed in _PACKED.findall(script) for address in _addresses(packed)
             if _site(address) not in on_the_way and is_safe_external_url(address)}
    _log("read" if len(found) == 1 else "not_readable", url, found=len(found), next_site=_site(leaves[1]))
    return found.pop() if len(found) == 1 else None


def ask_again(url: str, headers: dict[str, str]) -> str | None:
    """`carried_address` of a page a browser has already moved on from."""
    try:
        response = http_client.request("GET", url, headers=headers, timeout=12)
        return carried_address(response.read(_MAX_PAGE + 1).decode("utf-8", "replace"), response.geturl() or url, url)
    except Exception as exc:  # the browser's page is still the result
        _log("request_failed", url, error=type(exc).__name__)
        return None


def asks_for_clicks(html: str) -> bool:
    """An advert page between a link and its target: it says to wait and its "Continue" is a link without an address.

    A real button is not counted: Explore lists those, and the user can press one."""
    if "ontinue" not in html and "erify" not in html:
        return False
    soup = BeautifulSoup(html, "html.parser")
    return any(_CONTINUE.fullmatch(" ".join(link.get_text(" ").split())) for link in soup.select('a[href^="javascript:" i], a[href^="#"]')
               ) and bool(_WAIT.search(soup.get_text(" ")))


CLICKS_REASON = ("This link stops at an advert page that wants its own clicks before it gives the address. "
                 "Show the page and press its buttons to go through it.")


def _log(outcome: str, url: str, **context: object) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message=f"[CARRIED_ADDRESS] {outcome}",
                         context={"host": _site(url), **context})
