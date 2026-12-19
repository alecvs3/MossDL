"""Standalone public Firefox AMO metrics for daily snapshots."""

from __future__ import annotations

import json
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

AMO_API_URL = "https://addons.mozilla.org/api/v5/addons/addon/mossdl-capture/"
USER_AGENT = "MossDL-Analytics/1.0 (+https://mossdownloader.com)"


def _fetch_text(url: str, *, timeout: int = 10) -> str:
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    with urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.read().decode("utf-8", errors="replace")


def parse_amo_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized metrics from a Firefox AMO v5 addon JSON payload."""
    ratings = payload.get("ratings") or {}
    cur_ver = payload.get("current_version") or {}
    version = str(cur_ver.get("version", "") or "") if isinstance(cur_ver, dict) else ""
    return {
        "available": True,
        "average_daily_users": int(payload.get("average_daily_users", 0) or 0),
        "weekly_downloads": int(payload.get("weekly_downloads", 0) or 0),
        "average_rating": round(float(ratings.get("average", 0.0) or 0.0), 2),
        "rating_count": int(ratings.get("count", 0) or 0),
        "current_version": version,
        "url": str(payload.get("url", "") or "https://addons.mozilla.org/firefox/addon/mossdl-capture/"),
    }


def _empty_amo(error: str = "") -> dict[str, Any]:
    return {
        "available": False,
        "error": error[:180],
        "average_daily_users": 0,
        "weekly_downloads": 0,
        "average_rating": 0.0,
        "rating_count": 0,
        "current_version": "",
        "url": "https://addons.mozilla.org/firefox/addon/mossdl-capture/",
    }


def fetch_firefox_amo(*, timeout: int = 10) -> dict[str, Any]:
    """Fetch public Firefox AMO addon statistics (free, unauthenticated)."""
    try:
        raw = _fetch_text(AMO_API_URL, timeout=timeout)
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return _empty_amo("Unexpected AMO response")
        return parse_amo_payload(payload)
    except (OSError, URLError, ValueError, TypeError) as exc:
        return _empty_amo(str(exc))
