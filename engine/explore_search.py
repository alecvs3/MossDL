"""Find the file someone asked for: open the most promising page anywhere, going back when a page looks wrong.

Rust (`explore_pick`) supplies every chance. This module only decides which page to open next, when to
stop, and what to report. A CAPTCHA or sign-in never lowers a chance: gated pages are listed beside the files.
"""

from __future__ import annotations

import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable

from .explore_mirrors import mirror_order, same_file_key
from .explore_press import is_download_button, offered
from .telemetry import telemetry_bus

MAX_PAGES = 8
STOP_AT = 0.90
CARRY = 0.3  # how much a page's own chance counts for the links on it
SAME_FOLDER = 0.8  # each page already opened in a folder makes the next one there less worth opening
TIME_LIMIT = 90.0
MAX_LINKS = 800
MAX_FILES = 18
LIKELY = 0.60  # the page calls this and above a likely match
SAME_CHANCE = 0.05  # closer than this, the route with fewer obstacles goes first

_FILE_NAME = re.compile(r"/[^/]+\.(?!html?$|php$|aspx?$|jsp$)[a-z0-9]{2,8}$", re.I)
Crawl = Callable[[str, bool], dict[str, Any]]
Pick = Callable[[dict[str, Any]], dict[str, Any]]


class PickUnavailable(RuntimeError):
    """The Rust picker could not answer, so the caller should show ordinary results."""


def rust_pick(params: dict[str, Any]) -> dict[str, Any]:
    from .rust_session import CoreUnavailable, session
    try:
        result, _generation = session().request("explore_pick", params, timeout=5.0)
    except CoreUnavailable as exc:
        raise PickUnavailable(str(exc)) from exc
    except Exception as exc:
        raise PickUnavailable(f"{type(exc).__name__}: {exc}") from exc
    if not isinstance(result, dict) or not isinstance(result.get("files"), list):
        raise PickUnavailable("unexpected answer from explore_pick")
    return result


def page_key(url: str) -> str:
    """Host and path only, matching `page_key` in Rust."""
    parts = urllib.parse.urlsplit(url)
    return (parts.hostname or "").removeprefix("www.") + parts.path.rstrip("/")


def _log(reason: str, **context: Any) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine",
                         message=f"[EXPLORE_SEARCH] {reason}", context=context)


@dataclass
class _File:
    value: float
    element: dict[str, Any]
    page: str
    parts: list[dict[str, Any]] = field(default_factory=list)  # every part when the choice is a multi-part archive
    chance: float = 0.0
    reasons: list[str] = field(default_factory=list)
    copies: dict[str, _File] = field(default_factory=dict)  # every address or host seen with this name, itself included


@dataclass
class _Search:
    goal: str
    start: str
    pick: Pick
    opened: set[str] = field(default_factory=set)
    queue: dict[str, tuple[float, str]] = field(default_factory=dict)
    files: dict[str, _File] = field(default_factory=dict)
    gates: list[dict[str, Any]] = field(default_factory=list)
    read_pages: list[str] = field(default_factory=list)
    buttons: list[tuple[float, str, dict[str, Any]]] = field(default_factory=list)  # page chance, page, button
    none: float = 1.0

    def read(self, page: str, response: dict[str, Any], page_chance: float) -> None:
        here = page_key(page)
        self.read_pages.append(here)
        self.buttons += [(page_chance, page, e) for e in response.get("elements") or [] if is_download_button(e)][:1]
        links: dict[str, dict[str, Any]] = {}
        elements = [e for e in response.get("elements") or [] if str(e.get("target_url") or "").startswith("http")]
        elements.sort(key=lambda e: e["dom_order"] if isinstance(e.get("dom_order"), int) and e["dom_order"] >= 0 else 1 << 30)
        for element in elements:
            if element.get("item_id") or element.get("method", "GET") != "GET":
                key = str(element.get("id"))
            else:
                key = page_key(element["target_url"])
            if key == here and not _known_file(element):
                step = _next_step(page, element)
                if not step:
                    continue
                key = f"{here}?{step}"
            kept = links.get(key)
            if kept is None:
                links[key] = element
            elif len(element.get("text") or "") > len(kept.get("text") or ""):
                links[key] = {**element, "dom_order": kept.get("dom_order")}
        if str(response.get("tier_used") or "").startswith("plugin:"):
            links = {key: {**e, "supported_site": True} for key, e in links.items()}
        items = _within_limit(links)
        if len(links) > MAX_LINKS:
            _log("links_over_limit", page=page, seen=len(links), kept=MAX_LINKS)
        if not items:
            return
        answer = self.pick({"goal": self.goal, "start": self.start, "here": page,
                            "links": [{"url": e["target_url"], "text": e.get("text") or ""} for _, e in items]})
        carried = page_chance ** CARRY
        for (key, element), link in zip(items, answer["links"]):
            value = float(link["chance"]) * float(link.get("weight", 1.0)) * carried
            if link["is_file"] or _known_file(element):
                name = _file_name(element)
                known = self.files.get(name)
                copies = known.copies if known is not None else {}
                source = _source(element)
                same = copies.get(source)
                if same is None:
                    copies[source] = _File(value, element, page, [element])
                else:
                    same.value = max(same.value, value)
                    if element.get("is_multipart") and same.page == page:
                        same.parts.append(element)
                # A copy behind a redirect never replaces a plain link.
                lead = max(copies.values(), key=lambda f: (_direct(f.element), f.value))
                self.files[name] = _File(max(f.value for f in copies.values()), lead.element, lead.page, lead.parts, copies=copies)
            elif element.get("followable", True) and key not in self.opened and value > self.queue.get(key, (0.0, ""))[0]:
                self.queue[key] = (value, element["target_url"])

    def rate(self) -> None:
        """Compare the files found so far with each other."""
        top = sorted(self.files.values(), key=lambda f: -f.value)[:MAX_FILES]
        for found in self.files.values():
            found.chance, found.reasons = 0.0, []
        if not top:
            self.none = 1.0
            return
        answer = self.pick({
            "goal": self.goal, "start": self.start,
            "unopened": self.worth(self.next_page()),
            "files": [{"name": _file_name(f.element), "url": f.element["target_url"],
                       "text": f.element.get("text") or "", "page": f.page, "value": f.value} for f in top],
        })
        self.none = float(answer["none"])
        for found, rated in zip(top, answer["files"]):
            found.chance, found.reasons = float(rated["chance"]), list(rated["reasons"])

    def worth(self, key: str | None) -> float:
        """What opening this page is worth now, given the pages already opened beside it."""
        if key is None:
            return 0.0
        folder = _folder(key)
        beside = sum(1 for k in self.read_pages if _folder(k) == folder) if folder else 0
        return self.queue[key][0] * SAME_FOLDER ** beside

    def next_page(self) -> str | None:
        return max(self.queue, key=self.worth, default=None)

    def best(self) -> float:
        return max((f.chance for f in self.files.values()), default=0.0)


def _next_step(page: str, element: dict[str, Any]) -> str:
    """The query of a "continue to download" link back to this same address, such as ?step=2; empty for anything else."""
    query = urllib.parse.urlsplit(element["target_url"]).query
    if not query or query == urllib.parse.urlsplit(page).query or "download" not in str(element.get("text") or "").lower():
        return ""
    return query


def _within_limit(links: dict[str, dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    """On a huge page keep files and download links first, still in page order."""
    items = list(links.items())
    if len(items) <= MAX_LINKS:
        return items

    def useful(e: dict[str, Any]) -> bool:
        return _known_file(e) or e.get("file_kind", "other") != "other" or bool(_FILE_NAME.search(page_key(e["target_url"]))) or "download" in f"{e.get('text')} {e['target_url']}".lower()

    order = sorted(range(len(items)), key=lambda i: (not useful(items[i][1]), i))[:MAX_LINKS]
    return [items[i] for i in sorted(order)]


def _folder(key: str) -> str:
    """Host and folder of a page key; empty for a site's front page."""
    return key.rsplit("/", 1)[0] if "/" in key else ""


def _known_file(element: dict[str, Any]) -> bool:
    """A plugin or direct probe already said this is a file, whatever its address looks like."""
    return not element.get("followable", True) and bool(element.get("filename_hint")) \
        and element.get("file_kind") not in {"pictures", "checksums"}


def _direct(element: dict[str, Any]) -> bool:
    """The address itself ends in the file's name, not a redirect such as /latest/download."""
    return "." in urllib.parse.urlsplit(element["target_url"]).path.rsplit("/", 1)[-1]


def _source(element: dict[str, Any]) -> str:
    """One set of archive parts per host; otherwise one address."""
    if element.get("is_multipart"):
        return "parts:" + str(element.get("mirror_host") or element.get("host")
                              or urllib.parse.urlsplit(element["target_url"]).hostname or "").lower()
    return element["target_url"]


def _with_mirrors(found: _File, start: str, gated: set[str]) -> tuple[_File, list[dict[str, Any]]]:
    """The address to use first, and backups that are certainly the same file."""
    if found.element.get("is_multipart"):  # each host has its own set of parts, so there is no one-to-one backup
        whole = max(found.copies.values(), key=lambda f: (f.page not in gated, len(f.parts), f.value))
        others = [{"host": key.removeprefix("parts:"), "parts": len(f.parts)} for key, f in found.copies.items() if f is not whole]
        return whole, others
    key = _same_key(found)
    links = [{"url": f.element["target_url"], "value": f.value, "gated": f.page in gated, "file": f}
             for f in found.copies.values() if f.element is found.element or _same_key(f) == key]
    first, *others = mirror_order(links, start)
    return first["file"], [{"url": m["url"], "host": urllib.parse.urlsplit(m["url"]).hostname or "", "found_on": m["file"].page}
                           for m in others if _usable_backup(m["file"].element)]


def _usable_backup(element: dict[str, Any]) -> bool:
    """A download can only switch to a plain address, not to a button or one item of a plugin's list."""
    return not element.get("item_id") and element.get("method", "GET") == "GET"


def _same_key(found: _File) -> tuple:
    e = found.element
    return same_file_key(str(e.get("filename_hint") or "") if _known_file(e) else "", e["target_url"], e.get("text") or "", found.page)


def _file_name(element: dict[str, Any]) -> str:
    """One name per choice: mirrors of a file and parts of one archive count once."""
    if element.get("is_multipart") and element.get("multipart_base"):
        return str(element["multipart_base"]).lower()
    path = urllib.parse.unquote(urllib.parse.urlsplit(element["target_url"]).path)
    hint = str(element.get("filename_hint") or "") if _known_file(element) else ""
    return (hint or path.rsplit("/", 1)[-1] or str(element.get("text") or "")).lower()


def find_file(
    goal: str,
    url: str,
    crawl: Crawl,
    *,
    pick: Pick = rust_pick,
    max_pages: int = MAX_PAGES,
    stop_at: float = STOP_AT,
    cancelled: Callable[[], bool] = lambda: False,
    on_progress: Callable[[dict[str, Any]], None] = lambda _p: None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """`crawl(url, is_start)` returns an ordinary Explore response. It may solve a CAPTCHA; one still in the way is reported.
    Nothing is downloaded and no button is pressed: the person decides what to do with the answer."""
    began = clock()
    first = crawl(url, True)
    search = _Search(goal, url, pick)
    search.opened.update({page_key(url), page_key(str(first.get("final_url") or url))})
    pages = [url]
    response, page, chance = first, url, 1.0
    while True:
        if response.get("gated"):
            search.gates.append({"url": response.get("verification_url") or page, "page_url": page, "chance": round(chance, 4),
                                 "gate_type": response.get("gate_type"), "reason": response.get("terminal_reason")})
            _log("gate_on_route", page=page, gate=response.get("gate_type"), start=page == url)
        search.read(page, response, chance)
        search.rate()
        on_progress({"pages": len(pages), "files": len(search.files), "best": round(search.best(), 4)})
        stopped = _why_stop(search, len(pages), max_pages, stop_at, cancelled(), clock() - began)
        if stopped:
            break
        response = None
        while search.queue and response is None and len(pages) < max_pages and not cancelled():
            key = search.next_page()
            chance, page = search.queue.pop(key)
            search.opened.add(key)
            pages.append(page)
            try:
                response = crawl(page, False)
            except Exception as exc:  # one unreadable page is a wrong turn, not the end of the search
                _log("page_failed", page=page, error=f"{type(exc).__name__}: {exc}")
        if response is None:
            search.rate()
            stopped = "cancelled" if cancelled() else "page_limit" if search.queue else "no_more_pages"
            break
    _log("finished", stopped=stopped, pages=len(pages), files=len(search.files), best=round(search.best(), 4),
         none=round(search.none, 4), gates=len(search.gates), seconds=round(clock() - began, 2))
    return _result(first, search, pages, stopped)


def _why_stop(search: _Search, pages: int, max_pages: int, stop_at: float, cancelled: bool, seconds: float) -> str:
    if search.best() >= stop_at:
        return "sure"
    if cancelled:
        return "cancelled"
    if not search.queue:
        return "no_more_pages"
    if pages >= max_pages:
        return "page_limit"
    if seconds >= TIME_LIMIT:
        return "time_limit"
    return ""


def _result(first: dict[str, Any], search: _Search, pages: list[str], stopped: str) -> dict[str, Any]:
    """The start page's ordinary response with the rated files put first."""
    gated = {g["page_url"] for g in search.gates}
    rated = sorted((f for f in search.files.values() if f.chance > 0), key=lambda f: -f.chance)
    for i in range(len(rated) - 1):  # near ties only: an open route goes before a gated one
        a, b = rated[i], rated[i + 1]
        if a.page in gated and b.page not in gated and a.chance - b.chance < SAME_CHANCE:
            rated[i], rated[i + 1] = b, a
    files, chosen = [], set()
    for f in rated:
        lead, mirrors = _with_mirrors(f, search.start, gated)
        files += [{**part, "chance": round(f.chance, 4), "chance_reasons": f.reasons, "found_on": lead.page, "mirrors": mirrors}
                  for part in sorted(lead.parts, key=lambda p: p.get("multipart_part") or 0)]
        used = {m.get("url") for m in mirrors}  # another build with the same name stays in the list below
        chosen |= {(c.page, part.get("id")) for c in f.copies.values() if c is lead or c.element["target_url"] in used for part in c.parts}
        chosen |= {(lead.page, part.get("id")) for part in lead.parts}
    start = pages[0]
    rest = [e for e in first.get("elements") or [] if (start, e.get("id")) not in chosen]
    taken = {e.get("id") for e in rest}
    for item in files:  # ids are only unique within one page
        while item.get("id") in taken:
            item["id"] = f"{item['id']}-found"
        taken.add(item.get("id"))
    buttons = offered(search.buttons) if search.best() < LIKELY else []
    offers = {(b["found_on"], b.get("id")) for b in buttons}
    rest = [e for e in rest if (start, e.get("id")) not in offers]
    taken = {e.get("id") for e in files + rest}
    for button in buttons:
        while button.get("id") in taken:
            button["id"] = f"{button['id']}-found"
        taken.add(button.get("id"))
    elements = files + buttons + rest
    out = {**first, "elements": elements, "total_elements": len(elements)}
    if files:
        out["terminal"] = False
    out["pick"] = {"request": search.goal, "pages": pages, "stopped": stopped, "files": len(rated),
                   "buttons": [b.get("id") for b in buttons],
                   "none": round(search.none, 4), "gates": sorted(search.gates, key=lambda g: -g["chance"])}
    return out
