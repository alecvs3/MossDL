"""Extract numbered, publisher-described text links without navigating to them."""
from __future__ import annotations

import re
from html.parser import HTMLParser

from .dom_cleaner import CleanedElement, is_ad_domain
from .element_scorer import ElementScorer, MatrixElement

_INSTRUCTION = re.compile(
    r"(?:replace\s+(?:\*|\[\*\]|\[\.\]|\(dot\))\s*(?:\(stars?\))?\s+with\s+\.|hxxps?://)",
    re.I,
)
_LINE = re.compile(
    r"(?:part\s*)?(EXE|[1-9]\d{0,2})\s*[:\-]\s*(h(?:tt|xx)ps?://([a-z\d-]+(?:(?:\*|\[\.\]|\(dot\))[a-z\d-]+)+)(/[^\s<>]+))",
    re.I,
)


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = ""
        self.lines: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "noscript"} and not self.hidden:
            self.hidden = tag

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = ""

    def handle_data(self, data):
        if not self.hidden:
            self.lines.extend(line.strip() for line in data.splitlines() if line.strip())


def declared_text_links(html: str, source: str) -> list[MatrixElement]:
    if not _INSTRUCTION.search(html):
        return []
    parser = _VisibleText()
    parser.feed(html)
    if not any(_INSTRUCTION.search(line) for line in parser.lines):
        return []
    rows = []
    seen = set()
    for i, line in enumerate(parser.lines):
        if i == 0 or line.rstrip(":").casefold() not in {"download link", "download links"}:
            continue
        label = parser.lines[i - 1][:140]
        section_items: list[tuple[int | None, MatrixElement]] = []
        for j in range(i + 1, min(i + 513, len(parser.lines))):
            match = _LINE.fullmatch(parser.lines[j])
            if not match:
                break
            name, original, host, _ = match.groups()
            fixed_host = re.sub(r"\*|\[\.\]|\(dot\)", ".", host, flags=re.I)
            url = re.sub(r"^hxxp", "http", original.replace(host, fixed_host, 1), flags=re.I)
            if url not in seen and not is_ad_domain(url):
                item = ElementScorer.score_element(CleanedElement(tag="a", text=name if name.isalpha() else f"Part {name}", target_url=url), source)
                item.group_path = [label]
                item.multipart_format = "declared_text_link"
                item.file_kind = "other"
                item.filename_hint = ""
                item.score = max(88, item.score)
                item.category = "high_utility"
                item.payload_role = "core_payload"
                item.followable = True
                part_num = int(name) if name.isdigit() else None
                section_items.append((part_num, item))
                rows.append(item)
                seen.add(url)
        numbered = [n for n, _ in section_items if n is not None]
        if len(numbered) >= 2:
            total = max(numbered)
            for part_num, item in section_items:
                if part_num is not None:
                    item.is_multipart = True
                    item.multipart_part = part_num
                    item.multipart_total = total
                    item.multipart_base = label
                    item.package_name = label
                    item.logical_group_id = f"text:{label}"
    return rows
