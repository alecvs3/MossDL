"""Collect browser extension stats from Firefox AMO API and Chrome Web Store."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import re
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

from . import DEFAULT_OUTPUT_DIR
from .gsc import _norm_key, _parse_float, _parse_int, _pick

AMO_API_URL = "https://addons.mozilla.org/api/v5/addons/addon/mossdl-capture/"
CWS_LISTING_URL = "https://chromewebstore.google.com/detail/mossdl-capture/dknlgnaknfaoflbmobdknjfjdagieccm"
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


def parse_cws_html(html_text: str) -> dict[str, Any]:
    """Best-effort extract public user count and rating from a CWS listing page."""
    users = 0
    m_users = re.search(r"([\d,]+)\s+users\b", html_text, re.IGNORECASE)
    if m_users:
        users = _parse_int(m_users.group(1))

    rating = 0.0
    m_rating = re.search(r'"ratingValue"\s*:\s*"?([0-5](?:\.\d+)?)"?', html_text)
    if not m_rating:
        m_rating = re.search(r"([0-5]\.\d)\s*(?:out of 5|stars?)", html_text, re.IGNORECASE)
    if m_rating:
        rating = round(_parse_float(m_rating.group(1)), 2)

    rating_count = 0
    m_rc = re.search(r'"ratingCount"\s*:\s*"?(\d+)"?', html_text)
    if not m_rc:
        m_rc = re.search(r"([\d,]+)\s+ratings?\b", html_text, re.IGNORECASE)
    if m_rc:
        rating_count = _parse_int(m_rc.group(1))

    return {
        "users": users,
        "rating": rating,
        "rating_count": rating_count,
    }


def load_cws_csvs(cws_dir: Path = DEFAULT_OUTPUT_DIR / "cws") -> dict[str, Any]:
    """Load optional Chrome Web Store Developer Dashboard CSV exports."""
    files_loaded: list[str] = []
    latest_users = 0
    total_installs = 0
    latest_date = ""

    if not cws_dir.exists() or not cws_dir.is_dir():
        return {"users": 0, "installs": 0, "latest_date": "", "files_loaded": []}

    for csv_path in sorted(cws_dir.glob("*.csv")):
        try:
            with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if not reader.fieldnames:
                    continue
                loaded = False
                for raw_row in reader:
                    row = _norm_key(raw_row)
                    day = str(_pick(row, "date", "day")).strip()
                    users_val = _parse_int(
                        _pick(row, "weekly users", "active users", "users", "total users", "weekly active users")
                    )
                    installs_val = _parse_int(_pick(row, "installs", "daily installs", "new installs"))
                    if users_val > 0 and (not latest_date or day >= latest_date):
                        latest_users = users_val
                        if day:
                            latest_date = day
                        loaded = True
                    if installs_val > 0:
                        total_installs += installs_val
                        loaded = True
                if loaded:
                    files_loaded.append(csv_path.name)
        except (OSError, csv.Error, UnicodeDecodeError):
            continue

    return {
        "users": latest_users,
        "installs": total_installs,
        "latest_date": latest_date,
        "files_loaded": files_loaded,
    }


def fetch_chrome_cws(cws_dir: Path = DEFAULT_OUTPUT_DIR / "cws", *, timeout: int = 10) -> dict[str, Any]:
    """Best-effort scrape CWS public listing and merge optional CWS CSV exports."""
    scraped = {"users": 0, "rating": 0.0, "rating_count": 0}
    scrape_err = ""
    try:
        html_text = _fetch_text(CWS_LISTING_URL, timeout=timeout)
        scraped = parse_cws_html(html_text)
    except (OSError, URLError, ValueError) as exc:
        scrape_err = str(exc)[:180]

    csv_data = load_cws_csvs(cws_dir)
    users = csv_data["users"] or scraped["users"]
    source = "csv" if csv_data["files_loaded"] else ("web" if (scraped["users"] or scraped["rating"]) else "none")
    return {
        "available": source != "none",
        "source": source,
        "users": users,
        "installs": csv_data["installs"],
        "rating": scraped["rating"],
        "rating_count": scraped["rating_count"],
        "files_loaded": csv_data["files_loaded"],
        "error": scrape_err if source == "none" else "",
        "url": CWS_LISTING_URL,
    }


def empty_extension_stats(reason: str = "Skipped") -> dict[str, Any]:
    """Return an empty extensions payload when live collection is skipped."""
    return {
        "firefox_amo": _empty_amo(reason),
        "chrome_cws": {
            "available": False,
            "source": "none",
            "users": 0,
            "installs": 0,
            "rating": 0.0,
            "rating_count": 0,
            "files_loaded": [],
            "error": reason,
            "url": CWS_LISTING_URL,
        },
    }


def collect_extension_stats(cws_dir: Path = DEFAULT_OUTPUT_DIR / "cws") -> dict[str, Any]:
    """Collect Firefox AMO and Chrome Web Store statistics."""
    return {
        "firefox_amo": fetch_firefox_amo(),
        "chrome_cws": fetch_chrome_cws(cws_dir),
    }


__all__ = [
    "collect_extension_stats",
    "empty_extension_stats",
    "fetch_chrome_cws",
    "fetch_firefox_amo",
    "load_cws_csvs",
    "parse_amo_payload",
    "parse_cws_html",
]
