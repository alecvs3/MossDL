"""Links on a page that belong to some other program or release, and the hosted files that are the page's own.

Three kinds are recognised: helpers a site offers in passing ("on Windows 7, use Edge: 32-bit - 64-bit"), related
articles in a side list ("PicView 5.3.1 Win/Mac/Linux + Portable"), and the site's pages for other releases, once this
page has a file host link of its own. A file merely named differently from the page title is left alone: many makers do
that, and holding those back hid real downloads on eight of 916 saved pages.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from urllib.parse import unquote, urlsplit

from .dom_cleaner import CleanedElement
from .element_scorer import ElementScorer, MatrixElement
from .file_types import EXTENSIONS
from .telemetry import telemetry_bus

HELD_SCORE = 45  # still listed on the page, below what counts as a found download
OWN_FILE_SCORE = 95  # at least this for a file host link named after the page; mirrors share one score to stay together
_OWN_SHARE = 0.75  # this much of a name must be in the page title: "Artist - Other Song" shares half
CODE_HOSTS = ("github.com", "gitlab.com", "codeberg.org")  # several links there are builds, not mirrors
_RELEASE_WORDS = frozenset("""web flac mp3 wav aac alac lossless vinyl single album remux bluray webrip bdrip dvdrip hdtv hevc
repack multi part rar zip iso html htm""".split())
_GROUP_TAG = re.compile(r"(?<=[^\W_])-[A-Z0-9]{2,10}$")  # the "-RUNE" that release groups add
_SITE_FILE = re.compile(r"/(?:(?:rss|atom|feeds?|sitemap|opensearch|osd|manifest|site|browserconfig|robots|wlwmanifest)[\w-]*"
                        r"\.(?:xml|json|webmanifest|txt|rss|atom)(?:\.gz)?|[^/]+\.(?:webmanifest|rss|atom))$", re.I)
_SITE_FILE_TOPIC = re.compile(r"\b(?:rss|atom|feeds?|sitemaps?|opensearch|manifests?|robots)\b", re.I)
_HELP_LABEL = re.compile(r"\b(?:help|how[- ]to|guides?|instructions?|tutorials?|faqs?|troubleshoot\w*)\b", re.I)
# "Watch Download Tutorial" and "How to download" explain a download; "Download User Guide" is one.
_ABOUT_DOWNLOADING = re.compile(r"\bhow[- ]to\b|\bdownload(?:ing)? (?:tutorial|help|faqs?|instructions?)\b|^\W*(?:watch|read|see|view)\b.*\b(?:tutorial|guide|help|instructions?)\b", re.I)
_HELP_PATH = re.compile(r"/(?:help|faqs?|guides?|tutorials?|troubleshooting|knowledge-?base|how-?to)(?:[/.]|$)|/how-to-", re.I)
_ACTION = re.compile(r"\b(?:download|mirror|continue|proceed|click|get|server|direct)\b", re.I)
_WORD = re.compile(r"[a-z]+")
_VERSION = re.compile(r"\bv?\d+\.\d+")
# Browsers, runtimes and archive tools that pages for other programs link as a help to the reader.
_HELPER = re.compile(
    r"(?<![a-z])(?:microsoft[ ._-]?edge|msedge|edge[ ._-]?(?:setup|webview2?)|webview2|google[ ._-]?chrome|chrome[ ._-]?(?:setup|standalone)"
    r"|firefox[ ._-]?(?:setup|installer)|opera[ ._-]?setup|vc[ ._-]?redist|vcredist|directx|dxwebsetup|dotnet[ ._-]?(?:fx|runtime)|ndp\d+"
    r"|winrar|(?<![\d.])7[ _-]?zip|(?<![\d.])7z\d{3,4})(?![a-z])", re.I)
_GENERIC = frozenset("""app apps software program tool tools utility client desktop mobile edition version release latest free full
portable installer install setup download downloader downloads file files package windows win mac macos linux android bit the and for
with from new pro plus lite home page site""".split())


def _names(text: str) -> set[str]:
    """Words in the Latin alphabet that could name a program."""
    return {word for word in _WORD.findall(unquote(text or "").lower()) if len(word) >= 3 and word not in _GENERIC}


def _squash(text: str) -> str:
    return "".join(_WORD.findall(unquote(text or "").lower()))


def is_other_program_article(label: str, title: str) -> bool:
    """The label gives a program and its version, and the page title names a different one."""
    own, about = _names(label), _names(title)
    return bool(own and about and _VERSION.search(label)) and not any(
        word in _squash(label) for word in about) and not any(word in _squash(title) for word in own)


def marks_main_content(raw: list[CleanedElement]) -> bool:
    return any(element.dom_region in ("article", "main") for element in raw)


def hold_back_helpers(items: list[MatrixElement], title: str) -> int:
    """Lower helper programs, only when the page also has a file named after its own program."""
    about = _names(title)
    if not about or _HELPER.search(title):
        return 0
    files = [item for item in items if item.payload_role == "core_payload" and not item.is_chrome
             and not item.is_multipart and item.target_url.startswith("http")]
    path = lambda item: unquote(urlsplit(item.target_url).path)
    helpers = [item for item in files if _HELPER.search(path(item).rsplit("/", 1)[-1]) and item.score > HELD_SCORE]
    if not helpers or not any(any(word in _squash(path(item)) for word in about) for item in files if item not in helpers):
        return 0
    for item in helpers:
        item.score, item.category, item.is_best = HELD_SCORE, "candidate", False
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine",
                         message="[EXPLORE_HELPER_HELD] held back helper programs on another program's page",
                         context={"about": sorted(about)[:8], "held": [item.target_url.split("?")[0][:160] for item in helpers[:8]]})
    return len(helpers)


def _title_words(text: str) -> list[str]:
    """Words of a release name in any alphabet. Catalogue numbers, years, formats and one or two letters say nothing."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", unquote(text or "")) if not unicodedata.combining(c)).lower()
    return [word for word in re.split(r"[\W_]+", plain) if len(word) >= (3 if word.isascii() else 2)
            and not any(c.isdigit() for c in word) and word not in _GENERIC and word not in _RELEASE_WORDS]


def _named_after(name: str, title: str) -> bool | None:
    """Whether a file or link carries the page's name, in any word order. None when it names nothing."""
    words = _title_words(name)
    if not words:
        return None
    about = set(_title_words(title))
    joined = "".join(_title_words(title))
    found = sum(word in about or (len(word) >= 6 and word in joined) for word in words)
    return found / len(words) >= _OWN_SHARE and (len(words) > 1 or len(words[0]) >= 4)


def _hosted_name(item: MatrixElement) -> str:
    """The file name a file host link shows, without extension and release group, or ""."""
    leaf = unquote(urlsplit(item.target_url).path).rstrip("/").rsplit("/", 1)[-1]
    for name in (item.text.strip(), re.sub(r"\.html?$", "", leaf, flags=re.I)):
        stem, dot, ending = name.rpartition(".")
        if dot and ending.lower() in EXTENSIONS:
            return _GROUP_TAG.sub("", stem)
    return ""


def is_site_file(url: str, page_url: str, title: str) -> bool:
    """A feed, sitemap or manifest of this site, on a page that is not about such files."""
    host, here = ElementScorer.extract_host(url), ElementScorer.extract_host(page_url)
    return (host == here and not on_code_host(host) and bool(_SITE_FILE.search(urlsplit(url).path))
            and not _SITE_FILE_TOPIC.search(title or ""))


def is_help_page(item: MatrixElement) -> bool:
    """A page that explains something ("Read the install help"), not a file such as a guide in PDF."""
    path = urlsplit(item.target_url).path
    if item.tag != "a" or item.file_kind != "other" or item.method.upper() != "GET":
        return False
    if _ABOUT_DOWNLOADING.search(" ".join(item.text.split())) and not item.is_shortlink and not ElementScorer.is_storage_host(item.host):
        return True
    return (not re.search(r"\bdownload", item.text, re.I)
            and "download" not in path.lower() and bool(_HELP_LABEL.search(item.text) or _HELP_PATH.search(path)))


def hold_back_help(items: list[MatrixElement]) -> None:
    """Help pages never compete with a download. Without one they stay: a guide may be the only way on."""
    if not any(item.category == "high_utility" and not item.is_chrome and not is_help_page(item) for item in items):
        return
    held = [item for item in items if item.score > 35 and is_help_page(item)]
    for item in held:
        item.score, item.category, item.is_best = 35, "secondary", False
    if held:
        telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message="[EXPLORE_HELP_HELD] ranked help pages below the downloads",
                             context={"held": [item.target_url.split("?")[0][:160] for item in held[:8]]})


def on_code_host(host: str) -> bool:
    return any(host == code or host.endswith("." + code) for code in CODE_HOSTS)


def _page_shape(url: str) -> tuple[str, ...]:
    """"/download/166465/some-title" as ("download", "#", "*"), or () for an address without a page number."""
    parts = [part for part in urlsplit(url).path.lower().split("/") if part]
    at = next((i for i, part in enumerate(parts) if re.match(r"\d+(?![^\W_])", part)), -1)
    return (*parts[:at], "#", *("*" for _ in parts[at + 1:])) if at >= 0 else ()


def prefer_own_hosted_files(items: list[MatrixElement], title: str, url: str) -> int:
    """Put file host links named after the page first, and hold back the site's pages for other releases.

    Pages without a file host link of their own are left alone, and so are listings, whose releases are the content.
    """
    here = ElementScorer.extract_host(url)
    live = [item for item in items if not item.is_chrome and item.method.upper() == "GET" and item.target_url.startswith("http")]
    hosted = [item for item in live if item.host != here and item.payload_role == "core_payload"
              and item.file_kind not in ("pictures", "checksums") and ElementScorer.is_storage_host(item.host)
              and not on_code_host(item.host)]
    named = [(item, _named_after(_hosted_name(item), title)) for item in hosted]
    own = [item for item, match in named if match]
    unnamed = [item for item, match in named if match is None and not item.is_multipart]
    if not own and not unnamed:
        return 0
    shape = _page_shape(url)
    others, siblings = [], []
    for item in live:
        if item.host != here or item.tag != "a" or item.file_kind != "other" or item.target_url.split("#")[0] == url.split("#")[0]:
            continue
        label = item.text if _title_words(item.text) else urlsplit(item.target_url).path.rstrip("/").rsplit("/", 1)[-1]
        if _named_after(label, title) is not False or _ACTION.search(item.text):
            continue
        if shape and _page_shape(item.target_url) == shape:
            siblings.append(item)
        elif len(_title_words(label)) >= 2:
            others.append(item)
    # A listing repeats each host once per release, so links that name no file prove nothing there.
    per_host = max(Counter(item.host for item in unnamed).values(), default=0)
    if not own and per_host >= max(2, len({item.target_url for item in siblings})):
        return 0
    held = [item for item in (siblings + others if own else siblings) if item.score > HELD_SCORE]
    for item in held:
        item.score, item.category, item.is_best = HELD_SCORE, "secondary", False  # listed under the site's pages
    single = [item for item in own if not item.is_multipart]
    lead = max(single, key=lambda item: (item.is_best, item.score), default=None)
    level = max([OWN_FILE_SCORE, *(item.score for item in single)])
    for item in single:
        item.score, item.category = level, "high_utility"
    top = max((item.score for item in items if not item.is_chrome), default=0)
    if lead is not None and lead.score >= top and not any(item.is_best for item in items):
        lead.is_best = True
    if held or single:
        telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine",
                             message="[EXPLORE_OWN_FILES] ranked the page's own hosted files above other releases",
                             context={"own": [item.target_url.split("?")[0][:160] for item in own[:8]], "unnamed": len(unnamed),
                                      "held": [item.target_url.split("?")[0][:160] for item in held[:8]], "held_count": len(held)})
    return len(held) + len(single)
