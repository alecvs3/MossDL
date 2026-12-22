"""Buttons a search found but did not press. The person decides; the search only points them out."""

from __future__ import annotations

import re
from typing import Any

MAX_OFFERED = 2

_DOWNLOADS = re.compile(r"\bdownload|\bget (?:the )?(?:file|link|installer)\b", re.I)
_NOT_THESE = re.compile(r"\b(?:buy|purchase|subscribe|sign|log ?in|register|premium|donate|checkout|order|trial|upgrade|install (?:our|the) app|manager|accelerat)", re.I)


def is_download_button(element: dict[str, Any]) -> bool:
    """A real button without an address of its own whose label is about downloading and nothing else."""
    text = str(element.get("text") or "")
    return (element.get("tag") != "a" and not str(element.get("target_url") or "").startswith("http")
            and element.get("method", "GET") == "GET" and element.get("followable", True) and not element.get("item_id")
            and bool(_DOWNLOADS.search(text)) and not _NOT_THESE.search(text))


def offered(buttons: list[tuple[float, str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """The buttons on the most promising pages, each saying which page it is on."""
    best = sorted(buttons, key=lambda b: -b[0])[:MAX_OFFERED]
    return [{**element, "found_on": page} for _chance, page, element in best]
