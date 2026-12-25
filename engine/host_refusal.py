"""What a host said when it sent a visitor to its error page instead of the page asked for."""
from __future__ import annotations

import re
import urllib.parse

from .telemetry import telemetry_bus

_ERROR_PAGE = re.compile(r"/(?:errors?|denied|access-?denied|forbidden|blocked)(?:\.\w{2,5})?/?$", re.I)
_REASON_KEYS = ("e", "error", "err", "message", "msg", "reason")
_LONGEST = 200


def refusal(landed: str) -> str | None:
    """The refusal to show when `landed` is a host's error page ("/error?e=Referrer not allowed"), else None."""
    parts = urllib.parse.urlsplit(landed or "")
    if parts.scheme not in {"http", "https"} or not _ERROR_PAGE.search(parts.path):
        return None
    host = (parts.hostname or "").removeprefix("www.")
    query = urllib.parse.parse_qs(parts.query)
    said = next((text for key in _REASON_KEYS for text in query.get(key, []) if re.search(r"[^\W\d_]{2,}\s+\w", text)), "")
    said = " ".join("".join(char if char.isprintable() else " " for char in said).split())
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message="[HOST_REFUSED]",
                         context={"host": host, "said": said[:_LONGEST]})
    if not said:
        return f"{host} answered with its error page and gave no reason."
    return f"{host} refused this link: {said if len(said) <= _LONGEST else said[:_LONGEST - 1].rstrip() + '…'}"
