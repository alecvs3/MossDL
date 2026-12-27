"""Rows that say only "Download" or "1.04 GB" are named after the part of the page they stand in.

Each such link is looked at in the largest block that holds no other link of its kind. A file name there names the row,
shortened to where it differs from the others; without one, the block's own words about quality do. Only links are
renamed: following a button finds it on the page by its label.
"""
from __future__ import annotations

import os.path
import re
from collections import defaultdict
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from .content_disposition import filename_from_disposition
from .dom_cleaner import CleanedElement
from .element_scorer import _SIZE_RE, MatrixElement
from .file_types import is_file_link, name_category
from .telemetry import telemetry_bus

_DOWNLOADS = re.compile(r"\b(?:download|get|mirror|server|link)\b", re.I)
_QUALITY = re.compile(r"\b(?:\d{3,4}p|[48]k|uhd|x26[45]|h\.?26[45]|hevc|flac|(?:128|192|256|320) ?kbps)\b", re.I)
_MAX_BLOCK, _MAX_NAME = 2500, 160


def _label(text: str) -> str:
    return " ".join((text or "").split())


def _is_size(label: str) -> bool:
    return bool(_SIZE_RE.fullmatch(label))


def _candidates(items: list[MatrixElement]) -> list[list[MatrixElement]]:
    """Links that cannot be told apart: the same label for different addresses, or nothing but a size.

    An address that ends in a file name is told apart by that."""
    kinds: dict[str, list[MatrixElement]] = defaultdict(list)
    for item in items:
        label = _label(item.text)
        if (item.tag == "a" and item.method.upper() == "GET" and item.target_url.startswith("http") and not item.is_chrome
                and not item.is_multipart and not item.mirrors and not is_file_link(item.target_url) and (_is_size(label) or _DOWNLOADS.search(label))):
            kinds["size" if _is_size(label) else label.lower()].append(item)
    return [group for group in kinds.values() if len({item.target_url for item in group}) > 1]


def _block(anchor: Tag, others: set[int]) -> Tag:
    """The largest part of the page around `anchor` without another link of its kind."""
    block = anchor
    for parent in anchor.parents:
        if parent.name in {"body", "html", "[document]"} or any(id(a) in others for a in parent.find_all("a")):
            break
        block = parent
    return block


def _facts(block: Tag, anchor: Tag) -> tuple[str, str, str]:
    """The file name, the words about quality and the size a block states, each "" unless there is exactly one."""
    words = [text for text in (_label(s) for s in block.stripped_strings) if text]
    if sum(map(len, words)) > _MAX_BLOCK:
        return "", "", ""
    said = _label(anchor.get_text(" "))
    names = {w for w in words if len(w) <= _MAX_NAME and w != said and name_category(w) and re.search(r"\w{2}.*[._ -].*\.\w+$", w)}
    quality = [w for w in words if len(w) <= _MAX_NAME and w != said and _QUALITY.search(w)]
    sizes = {_label(size[0]) for w in words if (size := _SIZE_RE.search(w))}
    return (names.pop() if len(names) == 1 else "", quality[0] if quality else "", sizes.pop() if len(sizes) == 1 else "")


def _shorten(names: list[str]) -> list[str]:
    """What tells the names apart: without the words they all start and end with, and without the file type."""
    stems = [os.path.splitext(name)[0] if name_category(name) else name for name in names]
    split = [re.findall(r"\d+(?:\.\d+)+(?![^\W_])|[^\W_]+|[\W_]+", stem) for stem in stems]
    start = len(os.path.commonprefix(split))
    end = len(os.path.commonprefix([parts[start:][::-1] for parts in split]))
    short = [re.sub(r"^[^\w(\[]+|[^\w)\]]+$", "", "".join(parts[start:len(parts) - end])) for parts in split]
    if len(set(names)) < 2 or not all(re.search(r"\w{2}", text) for text in short):
        short = stems
    # "1080p.WEB-DL.DDP5.1.H.264" reads "1080p WEB-DL DDP5.1 H.264".
    return [re.sub(r"_|(?<!\bH)(?<!\d)\.|(?<!\bH)\.(?!\d)", " ", text) for text in short]


def declared_name(url: str) -> str:
    """The file name a signed storage address tells its server to send, "" when it does not."""
    if "content-disposition=" not in url.lower():
        return ""
    query = {key.lower(): values[0] for key, values in parse_qs(urlsplit(url).query).items()}
    return filename_from_disposition(query.get("response-content-disposition")) or ""


def name_rows_by_section(html: str, url: str, items: list[MatrixElement], raw: list[CleanedElement]) -> int:
    for item in items:
        if name := declared_name(item.target_url):
            item.filename_hint = name
    groups = _candidates(items)
    if not groups:
        return 0
    soup = BeautifulSoup(html, "html.parser")
    anchors: dict[str, list[Tag]] = defaultdict(list)
    for anchor in soup.find_all("a", href=True):
        anchors[urljoin(url, str(anchor["href"]).strip())].append(anchor)
    headings = {el.target_url: _label(el.section_heading) for el in raw if el.section_heading}
    renamed = 0
    for group in groups:
        found: list[tuple[MatrixElement, str]] = []
        kind = {id(a) for item in group for a in anchors.get(item.target_url, ())}
        for item in group:
            own = anchors.get(item.target_url, [])
            if len(own) != 1:  # the same address twice belongs to no one part of the page
                continue
            name, quality, size = _facts(_block(own[0], kind - {id(own[0])}), own[0])
            heading = headings.get(item.target_url, "")
            if size and not item.size_hint:
                item.size_hint = size
            if text := name or quality or (heading if _QUALITY.search(heading) else ""):
                found.append((item, text))
        if len({text for _, text in found}) < 2:
            continue  # it would not tell them apart
        for (item, _), short in zip(found, _shorten([text for _, text in found])):
            label = _label(item.text)
            if _is_size(label):
                item.size_hint = item.size_hint or label
            item.text = short if _is_size(label) else f"{label} - {short}"
            renamed += 1
    if renamed:
        telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine",
                             message=f"[EXPLORE_ROW_NAMES] named {renamed} rows after their section", context={"url": url})
    return renamed
