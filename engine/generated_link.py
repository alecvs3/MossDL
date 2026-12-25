"""A file host's page whose only way on is "Generate download link": the next page has the file, so go straight there."""
from __future__ import annotations

import re
from typing import Iterable

from .dom_cleaner import CleanedElement
from .file_types import name_category
from .outgoing_links import _site
from .shortlink_resolver import is_safe_external_url
from .telemetry import telemetry_bus

_MAKES_LINK = re.compile(r"\W*(?:generate|create)(?: (?:the|a|your))?(?: (?:direct|fast|free))?(?: download)? links?\W*", re.I)


def generated_link(elements: Iterable[CleanedElement], title: str, url: str) -> str | None:
    """Where the page's one "Generate download link" goes. Only on a page named after a file that offers no file itself."""
    if not name_category(title.strip()):
        return None
    links = [el for el in elements if el.tag == "a" and el.method.upper() == "GET" and el.target_url.startswith("http")]
    targets = {el.target_url for el in links if _MAKES_LINK.fullmatch(" ".join(el.text.split()))} - {url}
    if len(targets) != 1 or any(name_category(el.target_url.split("?")[0].rsplit("/", 1)[-1]) not in {None, "pictures"} for el in links):
        return None
    target = targets.pop()
    if not is_safe_external_url(target):
        return None
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message="[GENERATED_LINK] followed",
                         context={"host": _site(url), "target_host": _site(target)})
    return target
