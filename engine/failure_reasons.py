"""Why a download failed, as a stable code the interface turns into plain words and a next step."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .reliability import failure_http_status
from .route_http import RouteUnavailable


@lru_cache(maxsize=1)
def _rules() -> list[dict[str, Any]]:
    return json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))["rules"]


def failure_reason(error: BaseException | str, status: int | None = None) -> str:
    """The first matching code, or "unknown", where the raw message is all there is to show."""
    if isinstance(error, RouteUnavailable):
        return "route"
    text, status = str(error).lower(), status or failure_http_status(error)
    if not status and (core := re.match(r"(?:auth|throttled|retryable):([45]\d\d)\b", text)):  # as transfer-core writes it
        status = int(core[1])
    # An HTTP status is firmer evidence than words that may come from a page.
    for rule in _rules():
        if status in rule["status"]:
            return rule["code"]
    return next((rule["code"] for rule in _rules() if any(marker in text for marker in rule["text"])), "unknown")
