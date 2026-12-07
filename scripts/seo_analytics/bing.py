"""Collect Bing Webmaster Tools query & page stats via JSON API or CSV exports."""

from __future__ import annotations

from collections import defaultdict
import csv
import json
import os
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from . import DEFAULT_OUTPUT_DIR
from .gsc import _norm_key, _parse_ctr_pct, _parse_float, _parse_int, _pick

BING_API_BASE = "https://ssl.bing.com/webmaster/api.svc/json"
BING_SITE_URL = "https://mossdownloader.com/"
USER_AGENT = "MossDL-Analytics/1.0 (+https://mossdownloader.com)"


def _fetch_bing_json(endpoint: str, api_key: str, *, site_url: str = BING_SITE_URL, timeout: int = 15) -> list[dict[str, Any]]:
    url = f"{BING_API_BASE}/{endpoint}?apikey={quote(api_key, safe='')}&siteUrl={quote(site_url, safe='')}"
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as resp:  # noqa: S310
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    if isinstance(payload, dict) and isinstance(payload.get("d"), list):
        return [row for row in payload["d"] if isinstance(row, dict)]
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    return []


def _aggregate_bing_rows(rows: list[dict[str, Any]], *, key_field: str) -> list[dict[str, Any]]:
    """Aggregate daily Bing Webmaster API rows by query or page."""
    acc: dict[str, dict[str, float]] = defaultdict(lambda: {"clicks": 0.0, "impressions": 0.0, "pos_sum": 0.0, "pos_w": 0.0})
    for r in rows:
        label = str(r.get("Query") or r.get("Url") or r.get("Page") or "").strip()
        if not label:
            continue
        clicks = float(r.get("Clicks", 0) or 0)
        impr = float(r.get("Impressions", 0) or 0)
        pos = float(r.get("AvgImpressionPosition") or r.get("AvgClickPosition") or 0.0)
        bucket = acc[label]
        bucket["clicks"] += clicks
        bucket["impressions"] += impr
        if pos > 0:
            w = impr if impr > 0 else 1.0
            bucket["pos_sum"] += pos * w
            bucket["pos_w"] += w

    out: list[dict[str, Any]] = []
    for label, b in acc.items():
        clicks_i = int(round(b["clicks"]))
        impr_i = int(round(b["impressions"]))
        ctr = round((clicks_i / impr_i) * 100.0, 2) if impr_i > 0 else 0.0
        pos = round(b["pos_sum"] / b["pos_w"], 1) if b["pos_w"] > 0 else 0.0
        out.append({key_field: label, "clicks": clicks_i, "impressions": impr_i, "ctr": ctr, "position": pos})
    out.sort(key=lambda r: (r["clicks"], r["impressions"]), reverse=True)
    return out


def load_bing_csvs(bing_dir: Path = DEFAULT_OUTPUT_DIR / "bing") -> dict[str, Any]:
    """Auto-load Bing Webmaster Tools CSV exports dropped into bing_dir."""
    queries: list[dict[str, Any]] = []
    pages: list[dict[str, Any]] = []
    files_loaded: list[str] = []

    if not bing_dir.exists() or not bing_dir.is_dir():
        return {"queries": queries, "pages": pages, "files_loaded": files_loaded}

    for csv_path in sorted(bing_dir.glob("*.csv")):
        try:
            with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if not reader.fieldnames:
                    continue
                headers = {str(h or "").strip().lower().lstrip("\ufeff") for h in reader.fieldnames}
                is_query = bool(headers & {"query", "queries", "keyword", "search query", "top queries"})
                is_page = bool(headers & {"page", "pages", "url", "landing page", "top pages"})
                if not is_query and not is_page:
                    fname = csv_path.name.lower()
                    is_query = "quer" in fname or "keyword" in fname
                    is_page = "page" in fname or "url" in fname
                if not is_query and not is_page:
                    continue

                loaded = False
                for raw_row in reader:
                    row = _norm_key(raw_row)
                    clicks = _parse_int(_pick(row, "clicks"))
                    impressions = _parse_int(_pick(row, "impressions"))
                    ctr_raw = _pick(row, "ctr")
                    ctr = _parse_ctr_pct(ctr_raw) if ctr_raw != "" else (
                        round((clicks / impressions) * 100.0, 2) if impressions > 0 else 0.0
                    )
                    position = round(
                        _parse_float(
                            _pick(row, "avg position", "avg. position", "position", "avg. impression position", "avg. click position")
                        ),
                        1,
                    )
                    if is_query:
                        q = str(_pick(row, "query", "queries", "keyword", "search query", "top queries")).strip()
                        if not q:
                            continue
                        queries.append({"query": q, "clicks": clicks, "impressions": impressions, "ctr": ctr, "position": position})
                        loaded = True
                    elif is_page:
                        p = str(_pick(row, "page", "pages", "url", "landing page", "top pages")).strip()
                        if not p:
                            continue
                        pages.append({"page": p, "clicks": clicks, "impressions": impressions, "ctr": ctr, "position": position})
                        loaded = True
                if loaded:
                    files_loaded.append(csv_path.name)
        except (OSError, csv.Error, UnicodeDecodeError):
            continue

    queries.sort(key=lambda r: (r["clicks"], r["impressions"]), reverse=True)
    pages.sort(key=lambda r: (r["clicks"], r["impressions"]), reverse=True)
    return {"queries": queries, "pages": pages, "files_loaded": files_loaded}


def collect_bing_stats(
    bing_dir: Path = DEFAULT_OUTPUT_DIR / "bing",
    *,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Collect Bing Webmaster Tools stats from API (if key set) or CSV exports."""
    key = (api_key if api_key is not None else os.environ.get("BING_WEBMASTER_API_KEY", "")).strip()
    api_err = ""
    if key:
        try:
            q_raw = _fetch_bing_json("GetQueryStats", key)
            p_raw = _fetch_bing_json("GetPageStats", key)
            return {
                "source": "api",
                "queries": _aggregate_bing_rows(q_raw, key_field="query"),
                "pages": _aggregate_bing_rows(p_raw, key_field="page"),
                "files_loaded": [],
            }
        except (OSError, URLError, ValueError, TypeError) as exc:
            api_err = str(exc)[:180]

    csv_res = load_bing_csvs(bing_dir)
    source = "csv" if csv_res["files_loaded"] else "none"
    res: dict[str, Any] = {
        "source": source,
        "queries": csv_res["queries"],
        "pages": csv_res["pages"],
        "files_loaded": csv_res["files_loaded"],
    }
    if api_err:
        res["error"] = api_err
    return res


__all__ = ["collect_bing_stats", "load_bing_csvs"]
