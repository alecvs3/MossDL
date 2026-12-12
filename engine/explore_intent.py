"""Narrow exceptions for download controls that resemble surrounding page chrome."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from .element_scorer import ElementScorer

_DOWNLOAD_LOGIN = re.compile(
    r"<(?:h[1-6]|button)\b[^>]*>\s*(?:sign|log)\s+in\s+to\s+(?:unlock|access)\s+(?:this|the)\s+download\s*</",
    re.I,
)


def download_requires_login(html: str) -> bool:
    return bool(_DOWNLOAD_LOGIN.search(html))


def free_download_button(tag: str, text: str, classes: list[str]) -> bool:
    return bool(tag == "button"
                and not {"locked", "disabled", "premium"}.intersection(classes)
                and re.fullmatch(r"\s*free\s+downloads?(?:\s+(?:standard|normal|slow)\s+speed)?\s*", text, re.I)
                and any("download" in c.lower() for c in classes))


def creator_post(url: str, label: str) -> bool:
    return bool(ElementScorer.extract_host(url) == "patreon.com"
                and re.fullmatch(r"/posts/[\w-]*\d+/?", urlsplit(url).path)
                and re.fullmatch(r"download\s*[-–:]\s*free|free download", label, re.I))


def release_child(source_url: str, target_url: str, label: str) -> bool:
    """A versioned entry immediately beneath the current download listing."""
    if not re.search(r"\b\d+\.\d+(?:\.\d+)*\b", label):
        return False
    source = urlsplit(source_url)
    target = urlsplit(target_url)
    parent = source.path.rstrip("/")
    return bool(parent.lower().endswith(("/downloads", "/releases"))
                and source.hostname == target.hostname and target.scheme in {"http", "https"}
                and target.path.rstrip("/").rpartition("/")[0] == parent
                and not re.search(r"\b(?:comments?|reviews?|screenshots?)\b", label, re.I))


def is_release_page(url: str) -> bool:
    """Full articles need DOM ranking instead of a generic outbound link scan."""
    path = urlsplit(url).path.rstrip("/")
    return bool(re.search(r"/(?:downloads|releases)/[^/]*[a-z][^/]*-\d[\w.-]*$", path, re.I)
                or (ElementScorer.extract_host(url) == "patreon.com"
                    and re.search(r"/posts/[\w-]*\d+$", path, re.I)))


def post_attachment(source: str, target: str, attrs: dict, label: str) -> bool:
    if attrs.get("data-tag") != "post-attachment-link" or not re.search(r"\.\w{2,10}$", label):
        return False
    src, dst = urlsplit(source), urlsplit(target)
    return bool(dst.scheme in {"http", "https"} and src.hostname == dst.hostname and dst.path == "/file")


def creator_shop(url: str) -> bool:
    return ElementScorer.extract_host(url) == "ko-fi.com" and urlsplit(url).path.rstrip("/").endswith("/shop")
