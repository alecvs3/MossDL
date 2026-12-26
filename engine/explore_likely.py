"""Star the link that most likely leads to the program for this computer, when nothing was described.

Rust (`explore_likely`) rates the links from their text and address. This module decides when to listen: only on a
clear lead, and never on pages whose choices are mirrors, parts, listings or buttons, which the ordinary ranking groups.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from .element_scorer import _PREMIUM_UPSELL_RE, ElementScorer, MatrixElement
from .explore_format_links import is_media_format
from .explore_other_product import CODE_HOSTS as _CODE_HOSTS, is_help_page
from .telemetry import telemetry_bus

SHOWN_SCORE = 70  # the page lists this and above under its downloads
SURE_SCORE = 85  # above this the model's page links were no better than the ordinary ranking on training sites
RULED_OUT = 15  # the ordinary ranking caps links it recognises as not downloads here
_NOT_PROGRAMS = ("pictures", "checksums", "video", "audio", "music", "subtitles")
# Links about a release or the project, which share words with download links.
_ABOUT = re.compile(r"\b(?:release|patch) notes?\b|\b(?:version|release) history\b|\bchange ?log\b|\barchives?\b"
                    r"|\bget (?:involved|in touch|help|support)\b|\bwhat.s new\b", re.I)
# Paid plans. The model reads any "Get ..." as a download, as in "Get MyApp"; whole labels only, so "Get Pro Tools" stays.
_PLAN = re.compile(r"(?:get|go|try|buy|unlock|upgrade(?: now)?(?: to)?) (?:pro|plus|premium|vip|unlimited)"
                   r"(?: (?:now|today|free|plan|account|version|access))*\W*", re.I)
# Sending something in is the opposite of a download: "Send a release", "Upload a file".
_SUBMIT = re.compile(r"\W*(?:send|submit|upload|share|suggest|add|request)(?: us)?(?: (?:a|an|the|your|new|my))* "
                     r"(?:release|album|music|track|demo|file|mod|app|game|link|torrent|program|software)s?\W*", re.I)
# "Releases" is a download page; "Releases FM" or "New releases" in a menu is a section of the site.
_SECTION = re.compile(r"(?:new|upcoming|top|popular) releases?|releases? (?!pages?\b|downloads?\b|for\b|v?\d)\w.*", re.I)
# Authentication controls are never downloads, even when low-confidence pages have nothing stronger.
_AUTH_LABEL = re.compile(r"\b(?:log ?(?:me )?in|sign ?in|log ?out|sign ?out|sign ?up|register|create account|forgot password)\b", re.I)
_AUTH_PATH = re.compile(r"/(?:log ?in|sign ?in|log ?out|sign ?out|sign ?up|register|auth|account|wp-login)(?:[/.?#]|$)", re.I)
_SOURCE_ARCHIVE = re.compile(r"\b(?:download\s+)?source(?:\s+code)?\b|/archive/(?:main|master|refs/heads)/", re.I)
_OLD_VERSION = re.compile(r"\b(?:old|legacy|previous|archived)\s+version\b", re.I)
Ask = Callable[[dict[str, Any]], "dict[str, Any] | None"]


def ask_rust(params: dict[str, Any]) -> dict[str, Any] | None:
    try:
        from .rust_session import session
        core = session()
        if not core.available():
            return None
        result, _generation = core.request("explore_likely", params, timeout=5.0)
    except Exception as exc:  # an older helper without this command, or one that stopped
        telemetry_bus.record(level="WARN", subsystem="engine:explore", tier="engine",
                             message="[EXPLORE_LIKELY] helper did not answer", context={"error": f"{type(exc).__name__}: {exc}"[:200]})
        return None
    return result if isinstance(result, dict) else None


def _why_not(items: list[MatrixElement], here: str) -> str:
    """Why the ordinary ranking should be left alone on this page, or ""."""
    if any(item.is_multipart for item in items):
        return "parts"
    if any(item.group_path for item in items):
        return "listing"
    if any(item.target_url.startswith("magnet:") for item in items):
        return "magnet_links"
    if any(item.is_best and is_media_format(item.text) for item in items):
        return "format_links"
    if any(item.mirrors for item in items):
        return "mirrors"
    # One is enough: the mirrors beside it may be on hosts the list does not know.
    hosted = any(True for item in items if not item.is_chrome and ElementScorer.is_storage_host(item.host)
              and not _same_site(item.host, here)
              and not any(item.host == host or item.host.endswith("." + host) for host in _CODE_HOSTS))
    if hosted:
        return "mirrors"
    top = max((item for item in items if not item.is_chrome), key=lambda item: item.score, default=None)
    if top is not None and top.score >= SHOWN_SCORE and not _is_link(top):
        return "button_first"
    return ""


def _is_link(item: MatrixElement) -> bool:
    return item.method.upper() == "GET" and item.target_url.startswith("http")


def _sells_a_plan(item: MatrixElement) -> bool:
    text = " ".join((item.text or "").split())
    return bool(_PREMIUM_UPSELL_RE.search(text) or _PLAN.fullmatch(text))


def _same_site(a: str, b: str) -> bool:
    a, b = a.removeprefix("www."), b.removeprefix("www.")
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def star_likely(items: list[MatrixElement], url: str, ask: Ask = ask_rust, *, listing: bool = False,
                files_only: bool = False) -> bool:
    """Move the star to the likeliest link when the lead is clear. Returns whether it did.

    `files_only` ignores a lead for a page link: some link always looks likeliest, so it proves nothing about the page.
    """
    usable = [item for item in items if _is_link(item) and not _sells_a_plan(item)]
    links: dict[str, MatrixElement] = {}
    for item in sorted(usable, key=lambda i: i.dom_order if i.dom_order >= 0 else 1 << 30):
        key = item.target_url.split("#")[0]
        if key not in links or len(item.text) > len(links[key].text):
            links[key] = item
    if len(links) < 2:
        return False
    why, context = "listing" if listing else _why_not(items, ElementScorer.extract_host(url)), {"url": url, "links": len(links)}
    if not why:
        chosen = list(links.values())
        answer = ask({"here": url, "links": [{"url": i.target_url, "text": " ".join(i.text.split())} for i in chosen]})
        if answer is None:
            why = "no_answer"
        elif not answer.get("clear") or not isinstance(answer.get("first"), int):
            why = "no_clear_lead"
        else:
            address = chosen[answer["first"]].target_url.split("#")[0]
            winner = max((i for i in usable if i.target_url.split("#")[0] == address), key=lambda i: i.score)
            page, best = not answer.get("is_file"), max((i.score for i in items if not i.is_chrome), default=0)
            context.update(lead=round(float(answer["lead"]), 2), text=winner.text[:60], target=winner.target_url[:200])
            if page and files_only:
                why = "files_only"
            elif page and (not answer.get("download_word") or _ABOUT.search(winner.text) or _SUBMIT.fullmatch(winner.text)
                           or _SECTION.fullmatch(" ".join(winner.text.split()))):
                why = "not_a_download"
            elif page and best >= SURE_SCORE and winner.score < best:
                why = "already_sure"
            elif page and (_AUTH_LABEL.search(" ".join(winner.text.split())) or _AUTH_PATH.search(winner.target_url)):
                why = "auth_page"
            elif page and winner.score <= RULED_OUT:
                why = "ruled_out"
            elif page and is_help_page(winner) and (best >= SHOWN_SCORE or any(i.is_best for i in items)):
                why = "help_page"
            elif winner.file_kind in _NOT_PROGRAMS:
                why = "not_a_program"
            elif _OLD_VERSION.search(winner.text) and best >= SURE_SCORE and any(
                not i.is_chrome and i.score >= SURE_SCORE and not _OLD_VERSION.search(i.text) for i in items
            ):
                why = "old_version_vs_sure"
            elif (_SOURCE_ARCHIVE.search(winner.text) or _SOURCE_ARCHIVE.search(winner.target_url)) and any(
                not i.is_chrome and i.score >= SHOWN_SCORE and i.payload_role == "core_payload"
                and not _SOURCE_ARCHIVE.search(i.text) and not _SOURCE_ARCHIVE.search(i.target_url)
                for i in items
            ):
                why = "source_vs_binary"
    if why:
        telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine",
                             message=f"[EXPLORE_LIKELY] left as ranked: {why}", context=context)
        return False
    winner.score = max(SHOWN_SCORE, *(item.score for item in items if not item.is_chrome or item is winner))
    winner.category = "high_utility"
    winner.is_chrome = False
    for item in items:
        item.is_best = item is winner
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine",
                         message="[EXPLORE_LIKELY] starred the likeliest link", context=context)
    return True
