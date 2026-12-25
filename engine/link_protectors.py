"""Pages that hide download links behind a check: Filecrypt containers and Keeplinks packages.

Once a page is open its links sit in a table (and, on Filecrypt, in the Click'N'Load data).
Reading them there gives the real files, where ranking the page's controls finds its adverts.
"""
from __future__ import annotations

import hashlib
import http.cookiejar
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Callable

from bs4 import BeautifulSoup, Tag

from . import route_http
from .archive_joiner import MultiPartDetector
from .cnl_crypto import CnlCryptoError, decrypt_cnl2, extract_safe_urls, sanitize_http_url
from .element_scorer import ElementScorer, MatrixElement, apply_multipart_grouping
from .file_classifier import classify_file
from .telemetry import telemetry_bus

MAX_LINKS = 500
CODE_ATTEMPTS = 3
_MAX_PAGE = 2 * 1024 * 1024
_CNL_CALL = re.compile(r"CNLPOP\(\s*'[^']*'\s*,\s*'([0-9a-fA-F]{32})'\s*,\s*'([^']+)'")

FILECRYPT_CHECK = (
    "Filecrypt's security check did not clear on its own. Open the page in your browser and complete it, then press "
    "Click'n Load there to send the links to MossDL. Click'N'Load must be on under Settings > General."
)

_PLACEHOLDER = re.compile(r"^\s*$|^[\w.-]+\.\w+ · file\b")

ReadCode = Callable[[bytes, str, Callable[[str], bool]], bool]


@dataclass(frozen=True)
class ProtectedLink:
    name: str
    url: str
    size: str = ""
    online: bool = True
    host: str = ""


@dataclass(frozen=True)
class OpenedPage:
    title: str
    links: list[ProtectedLink]
    problem: str = ""  # why the links are still hidden, in words for the user


def _log(reason: str, url: str, level: str = "INFO", **context: object) -> None:
    telemetry_bus.record(level=level, subsystem="engine:explore", tier="engine",
                         message=f"[LINK_PROTECTOR] {reason}", context={"url": url, **context})


def _site(url: str) -> tuple[str, str]:
    parts = urllib.parse.urlsplit(url)
    return (parts.hostname or "").lower().removeprefix("www."), parts.path


def is_filecrypt(url: str) -> bool:
    host, path = _site(url)
    return host in {"filecrypt.cc", "filecrypt.co"} and path.lower().startswith("/container/")


def is_keeplinks(url: str) -> bool:
    host, path = _site(url)
    return host == "keeplinks.org" and re.fullmatch(r"/p\d+/\w+/?", path) is not None


def _text(node: Tag | None) -> str:
    return " ".join(node.get_text(" ").split()) if node else ""


def _cnl_urls(html: str, url: str) -> list[str]:
    urls: list[str] = []
    for call in _CNL_CALL.finditer(html):  # one block per mirror
        try:
            urls += extract_safe_urls(decrypt_cnl2(call[2], k=call[1]), max_urls=MAX_LINKS)[0]
        except CnlCryptoError as exc:
            _log("click_n_load_unreadable", url, "WARN", error=str(exc))
    return list(dict.fromkeys(urls))[:MAX_LINKS]


def addresses_by_order(html: str, url: str, rows: list[ProtectedLink]) -> dict[str, str]:
    """A guess for rows no file name could pair: a host's rows and its Click'N'Load addresses, in order.

    Only made where the two counts agree. The caller must confirm it before using it.
    """
    real = _cnl_urls(html, url)
    guess: dict[str, str] = {}
    for host in {row.host for row in rows if row.host}:
        ours = [row for row in rows if row.host == host]
        theirs = [u for u in real if _site(u)[0] == host or _site(u)[0].endswith("." + host)]
        if len(ours) == len(theirs):
            guess.update((row.url, u) for row, u in zip(ours, theirs))
    return guess


def filecrypt_links(html: str, url: str, followed: dict[str, str] | None = None) -> list[ProtectedLink]:
    """The files of an opened container, with their real addresses when Click'N'Load names them."""
    rows: list[ProtectedLink] = []
    for button in BeautifulSoup(html, "html.parser").select('tr a.button[href*="/Link/"]'):
        row = button.find_parent("tr")
        cells = row.find_all("td")
        named = row.find("td", title=True)
        rows.append(ProtectedLink(
            name=str(named["title"]).strip() if named else "",
            url=urllib.parse.urljoin(url, str(button["href"])),
            size=next((t for t in map(_text, cells) if re.fullmatch(r"[\d.,]+ ?[KMGT]?i?B", t)), ""),
            online=row.select_one("i.offline") is None,
            host=_text(row.select_one("a.external_link")).lower().removeprefix("www."),
        ))
    real = _cnl_urls(html, url)
    if not rows:
        return [ProtectedLink(urllib.parse.unquote(u.rstrip("/").rsplit("/", 1)[-1]), u) for u in real]
    # Pair by file name only: a row given another file's address would download the wrong file.
    by_name = {urllib.parse.unquote(part).lower(): u for u in real for part in urllib.parse.urlsplit(u).path.split("/") if part}
    followed = followed or {}
    links = [replace(row, url=followed.get(row.url) or by_name.get(row.name.lower(), row.url)) for row in rows]
    redirects = sum(link.url == row.url for link, row in zip(links, rows))
    _log("filecrypt_opened", url, files=len(rows), click_n_load=len(real), left_as_redirect=redirects)
    return links


def keeplinks_links(html: str, url: str) -> list[ProtectedLink]:
    links: list[ProtectedLink] = []
    for button in BeautifulSoup(html, "html.parser").select('a[href*="/go/"]'):
        row = button.find_parent(class_="lgl-r")
        links.append(ProtectedLink(
            name=_text(row.select_one(".lgl-nm b")) if row else _text(button),
            url=urllib.parse.urljoin(url, str(button["href"])),
            size=_text(row.select_one(".lgl-sz")) if row else "",
            online=not (row and row.select_one(".lgl-off")),
        ))
    return links[:MAX_LINKS]


class _StayPut(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _destinations(links: list[ProtectedLink], page: str, agent: str) -> list[ProtectedLink]:
    """Swap each /go/ address for the host link it redirects to; one that fails stays as it is."""
    # The route belongs to this thread, so read it before starting workers.
    opener = route_http.opener(_StayPut(), proxy=route_http.active_proxy())

    def follow(link: ProtectedLink) -> ProtectedLink:
        try:
            opener.open(urllib.request.Request(link.url, headers={"User-Agent": agent, "Referer": page}), timeout=12).close()
            reason = "no redirect"
        except urllib.error.HTTPError as exc:
            target = sanitize_http_url(exc.headers.get("Location")) if 300 <= exc.code < 400 else None
            if target and _site(target)[0] != _site(page)[0]:
                return replace(link, url=target)
            reason = f"HTTP {exc.code}"
        except OSError as exc:
            reason = str(exc)
        _log("keeplinks_redirect_failed", page, "WARN", link=link.url, error=reason)
        return link

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(follow, links))


def open_keeplinks(url: str, agent: str, read_code: ReadCode | None = None) -> OpenedPage:
    """Press "Click To Proceed" and read the links. A page that shows an image code asks `read_code`."""
    # The session cookie ties an image code to the form it answers.
    opener = route_http.opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def fetch(target: str, form: dict[str, str] | None = None) -> tuple[bytes, str]:
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        request = urllib.request.Request(target, data=data, headers={"User-Agent": agent, "Referer": url})
        with opener.open(request, timeout=15) as response:
            return response.read(_MAX_PAGE), response.headers.get_content_type()

    def submit(form: dict[str, str]) -> str:
        return fetch(url, form)[0].decode("utf-8", "replace")

    def opened(page: str) -> OpenedPage | None:
        links = keeplinks_links(page, url)
        if not links:
            return None
        _log("keeplinks_opened", url, files=len(links))
        title = _text(BeautifulSoup(page, "html.parser").title).removesuffix(" - keeplinks.org")
        return OpenedPage(title, _destinations(links, url, agent))

    page = submit({"showpageval": "1"})
    for attempt in range(1, CODE_ATTEMPTS + 1):
        if done := opened(page):
            return done
        form = BeautifulSoup(page, "html.parser").find("form", id="frmprotect")
        if form is None:
            raise ValueError("Keeplinks sent a page without its form")
        fields = {str(i["name"]): str(i.get("value") or "") for i in form.find_all("input")
                  if i.get("name") and i.get("type") != "submit"}
        image = form.select_one('img[src*="captcha"]')
        problem = ""
        if fields.get("hiddenpwd"):
            problem = "This Keeplinks page needs a password. Open it in your browser to enter it."
        elif image is None or "captcha_cool" not in fields:
            problem = "Keeplinks wants a check completed. Open the page in your browser to complete it."
        elif read_code is None:
            problem = "Keeplinks wants the code from an image. Open the page in your browser to type it."
        if problem:
            _log("keeplinks_not_opened", url, problem=problem, check=fields.get("captchatype", ""))
            return OpenedPage("", [], problem)
        picture, kind = fetch(urllib.parse.urljoin(url, str(image["src"])))

        typed = False

        def check(code: str) -> bool:
            nonlocal page, typed
            typed = True
            page = submit({**fields, "captcha_cool": code})
            return bool(keeplinks_links(page, url))

        if not read_code(picture, kind, check):
            _log("keeplinks_code_not_accepted", url, attempt=attempt, typed=typed)
            if not typed:
                break  # skipped or left unanswered: do not ask again
    if done := opened(page):
        return done
    return OpenedPage("", [], "The Keeplinks code was not entered or not accepted. Explore the page again for a new code.")


def with_real_names(links: list[ProtectedLink], describe: Callable[[str], tuple[str, str]]) -> list[ProtectedLink]:
    """Keeplinks lists some hosts as "send.now · file ya5s1abyl8vm"; ask the host, or the parts cannot be grouped."""
    def name(link: ProtectedLink) -> ProtectedLink:
        if not link.online or not _PLACEHOLDER.search(link.name):
            return link
        try:
            found, size = describe(link.url)
        except Exception as exc:  # any plugin failure: the row stays usable under its placeholder
            _log("name_lookup_failed", link.url, "WARN", error=str(exc))
            return link
        return replace(link, name=found or link.name, size=size or link.size)

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(name, links))


def as_elements(links: list[ProtectedLink]) -> list[MatrixElement]:
    """Explore rows, in page order, with a split archive kept together and its first live part starred."""
    items: list[MatrixElement] = []
    for order, link in enumerate(links):
        part = MultiPartDetector.detect(link.name) if link.name else None
        split = bool(part and part.is_multipart)
        items.append(MatrixElement(
            id=hashlib.sha256(f"protected:{order}:{link.url}".encode()).hexdigest()[:16],
            tag="a", text=link.name or link.url, target_url=link.url, host=ElementScorer.extract_host(link.url),
            score=95 if link.online else 20, category="high_utility" if link.online else "secondary",
            filename_hint=link.name, size_hint=link.size,
            file_kind=classify_file(filename=link.name, source_url=link.url).category,
            is_multipart=split, multipart_base=part.base_name if split else "",
            multipart_part=part.part_number if split else 0, multipart_format=part.format_type if split else "",
            dom_order=order,
        ))
    apply_multipart_grouping(items, boost_score=False)
    items.sort(key=lambda item: (item.package_name.lower(), item.multipart_part))
    live = next((item for item in items if item.category == "high_utility"), None)
    if live:
        live.is_best = True
    return items
