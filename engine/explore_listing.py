"""Extract navigation evidence from directory listings and version/platform tables."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from . import explore_systems
from .opendir_extractor import is_open_directory_html

_ENDPOINT = re.compile(r"(?:[?&]fileid=\d+|/(?:getfile|download)(?:[.?]|/\d+))", re.I)
_CHECKSUM = re.compile(r"checksum|sha\d+|signature|md5", re.I)


def child_directory(source: str, target: str) -> bool:
    parent, child = urlsplit(source), urlsplit(target)
    prefix = parent.path.rstrip("/") + "/"
    return (child.scheme == parent.scheme and child.netloc == parent.netloc
            and child.path.startswith(prefix) and child.path.endswith("/")
            and child.path[len(prefix):-1] not in {"", ".", ".."}
            and "/" not in child.path[len(prefix):-1] and not child.query)


class _InstallerTable(HTMLParser):
    """Read simple tables only. Spanned cells make positional platform inference ambiguous."""

    def __init__(self, url: str):
        super().__init__()
        self.url = url
        self.headers = []
        self.cells = []
        self.links = []
        self.cell = None
        self.skip = False
        self.targets = {}
        self.checksums = set()

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.headers = []
            self.skip = False
        elif tag == "tr":
            self.cells, self.links = [], []
        elif tag in ("td", "th"):
            self.cell = []
            if any(k in ("colspan", "rowspan") and v != "1" for k, v in attrs):
                self.skip = True
        elif tag == "a" and self.cell is not None:
            href = dict(attrs).get("href") or ""
            if _ENDPOINT.search(href) and not _CHECKSUM.search(href):
                target = urljoin(self.url, href)
                if target.startswith(("http://", "https://")):
                    self.links.append((len(self.cells), target))

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.cells.append(" ".join(" ".join(self.cell).split()))
            self.cell = None
        elif tag == "table":
            self.headers = []
        elif tag == "tr" and self.cells and not self.skip:
            if "version" in self.cells[0].lower():
                self.headers = self.cells
            elif len(self.headers) == len(self.cells) and re.fullmatch(r"v?\d+(?:\.\d+)+", self.cells[0]):
                for index, url in self.links:
                    platform = self.headers[index]
                    if _CHECKSUM.search(platform) or _CHECKSUM.search(self.cells[index]):
                        self.checksums.add(url)
                    elif re.search(r"windows|linux|mac\s?os", platform, re.I):
                        self.targets[url] = (self.cells[0], platform)


def installer_links(html: str, source: str, *, checksums: set[str] | None = None) -> dict[str, tuple[str, str]]:
    if not re.search(r"<table\b", html, re.I) or not re.search(r"\bversion\b", html, re.I) or not _ENDPOINT.search(html):
        return {}
    parser = _InstallerTable(source)
    parser.feed(html)
    parser.close()
    if checksums is not None:
        checksums.update(parser.checksums)
    return parser.targets


def rank_listing(html: str, source: str, items: list) -> bool:
    """Rank a folder or installer listing. True when it settled the page: a folder, or an installer for this computer."""
    directory = is_open_directory_html(html[:8192].encode())
    checksums = set()
    targets = {} if directory else installer_links(html, source, checksums=checksums)
    native_found = False
    if directory or targets:
        native = explore_systems.this_computer()[0].replace("macos", "mac")
        for item in items:
            if item.tag == "a" and item.followable and not item.is_chrome:
                if directory and child_directory(source, item.target_url):
                    item.score = max(55, item.score)
                    item.category = "candidate" if item.score < 70 else "high_utility"
                elif item.target_url in checksums:
                    item.score = min(item.score, 15)
                    item.category = "secondary"
                    item.file_kind = "checksums"
                    item.is_best = False
                elif item.target_url in targets:
                    version, platform = targets[item.target_url]
                    item.text = f"{version} — {platform}"
                    item.score = 94 if native in platform.lower() else 80
                    native_found = native_found or item.score == 94
                    item.category = "high_utility"
    return directory or native_found
