"""How sure Explore is once a file host has confirmed the file behind a link: its real name, compared with the page."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from .explore_other_product import _GROUP_TAG, _named_after
from .file_types import EXTENSIONS
from .telemetry import telemetry_bus

CONFIRMED_SCORE = 97


def confirmed_score(name: str, page_title: str, page_url: str = "") -> int | None:
    """The score of a link whose host confirmed `name`, or None to leave the link's own score alone.

    A match: three quarters of the words in the file's name are in the page title. Not counted are the ending, the
    page's own site name, versions, numbers, formats, words like "setup" and those of one or two letters. A name with
    nothing left ("setup.exe", "PlayHub Installer.exe") confirms nothing.
    """
    stem, dot, ending = (name or "").strip().rpartition(".")
    if not dot or ending.lower() not in EXTENSIONS:
        return None
    host = (urlsplit(page_url).hostname or "").removeprefix("www.")
    site = host.rsplit(".", 1)[0].split(".")[-1]
    if site:  # "Among Us VR - PlayHub.net.zip"
        own = re.compile(rf"(?<![^\W_])(?:{re.escape(host)}|{re.escape(site)}(?:\.[a-z]{{2,6}}\b)?)(?![^\W_])", re.I)
        stem, page_title = own.sub(" ", stem), own.sub(" ", page_title or "")
    matched = _named_after(_GROUP_TAG.sub("", stem.strip()), page_title or "")
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine",
                         message="[EXPLORE_CONFIRMED] " + {True: "the file carries the page's name", False: "the file is named after something else",
                                                           None: "the file's name says nothing"}[matched],
                         context={"name": name[:120], "title": (page_title or "")[:120]})
    return CONFIRMED_SCORE if matched else None
