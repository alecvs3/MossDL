"""Collect live SEO & traffic analytics from Cloudflare D1, GitHub API, and GSC CSVs."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
from typing import Any

from . import CLOUDFLARE_ACCOUNT_ID, D1_DATABASE, DEFAULT_OUTPUT_DIR, GITHUB_REPO, WEBSITE_DIR
from .bing import collect_bing_stats
from .catalog import load_catalog
from .demo import build_demo_dataset
from .extensions import collect_extension_stats, empty_extension_stats
from .gsc import collect_gsc_stats, load_gsc_csvs
from .snapshots import compute_github_deltas

D1_TABLES: dict[str, str] = {
    "campaign_clicks": "SELECT day, source, clicks FROM campaign_clicks WHERE day >= date('now', '-{days} days') ORDER BY day ASC",
    "page_views_daily": (
        "SELECT day, path, page_group, slug, views, COALESCE(unique_visitors, 0) AS unique_visitors, "
        "desktop_views, windows_views FROM page_views_daily WHERE day >= date('now', '-{days} days') ORDER BY day ASC"
    ),
    "site_daily_uniques": "SELECT day, unique_visitors FROM site_daily_uniques WHERE day >= date('now', '-{days} days') ORDER BY day ASC",
    "traffic_sources_daily": (
        "SELECT day, page_group, slug, channel, referrer_host, utm_source, utm_campaign, visits "
        "FROM traffic_sources_daily WHERE day >= date('now', '-{days} days') ORDER BY day ASC"
    ),
    "referrer_details_daily": (
        "SELECT day, page_group, slug, channel, referrer_host, referrer_context, keyword, "
        "click_id_source, browser, lang, visits FROM referrer_details_daily WHERE day >= date('now', '-{days} days') ORDER BY day ASC"
    ),
    "geo_os_daily": "SELECT day, page_group, country, os, visits FROM geo_os_daily WHERE day >= date('now', '-{days} days') ORDER BY day ASC",
    "conversion_events_daily": (
        "SELECT day, source_group, source_slug, event_type, target, count "
        "FROM conversion_events_daily WHERE day >= date('now', '-{days} days') ORDER BY day ASC"
    ),
    "conversion_attribution_daily": (
        "SELECT day, source_group, source_slug, channel, referrer_or_kw, event_type, target, count "
        "FROM conversion_attribution_daily WHERE day >= date('now', '-{days} days') ORDER BY day ASC"
    ),
    "crawler_hits_daily": "SELECT day, bot, page_group, slug, hits FROM crawler_hits_daily WHERE day >= date('now', '-{days} days') ORDER BY day ASC",
    "fleet_active_daily": (
        "SELECT day, app_version, os, arch, unique_clients, check_count "
        "FROM fleet_active_daily WHERE day >= date('now', '-{days} days') ORDER BY day ASC"
    ),
    "github_daily_snapshots": (
        "SELECT day, stars, forks, views_14d, unique_views_14d, clones_14d, unique_clones_14d, "
        "win_installers, mac_installers, linux_installers, ext_zips, amo_daily_users, amo_weekly_dls "
        "FROM github_daily_snapshots WHERE day >= date('now', '-{days} days') ORDER BY day ASC"
    ),
    "github_referrers_daily": (
        "SELECT day, referrer, views, uniques FROM github_referrers_daily "
        "WHERE day >= date('now', '-{days} days') ORDER BY day ASC"
    ),
}

D1_FALLBACKS: dict[str, str] = {
    "page_views_daily": (
        "SELECT day, path, page_group, slug, views, 0 AS unique_visitors, desktop_views, windows_views "
        "FROM page_views_daily WHERE day >= date('now', '-{days} days') ORDER BY day ASC"
    ),
}


def query_d1(sql: str, *, website_dir: Path = WEBSITE_DIR, timeout: int = 60) -> list[dict[str, Any]]:
    """Run a single read-only SQL query against production Cloudflare D1."""
    wrangler = website_dir / "node_modules" / "wrangler" / "bin" / "wrangler.js"
    if not wrangler.exists():
        raise FileNotFoundError(f"Wrangler CLI not found at {wrangler}")
    args = [
        "node",
        str(wrangler),
        "d1",
        "execute",
        D1_DATABASE,
        "--remote",
        "--env",
        "production",
        "--json",
        "--command",
        sql,
    ]
    env = {**os.environ, "CLOUDFLARE_ACCOUNT_ID": CLOUDFLARE_ACCOUNT_ID}
    proc = subprocess.run(
        args,
        cwd=website_dir,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(detail or f"Wrangler exited with code {proc.returncode}")
    payload = json.loads(proc.stdout)
    if not payload or not isinstance(payload, list):
        return []
    return list(payload[0].get("results", []))


def collect_d1(days: int = 90, *, website_dir: Path = WEBSITE_DIR) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Query all D1 analytics tables, gracefully handling missing/empty tables or columns."""
    lookback = max(1, int(days))
    data: dict[str, list[dict[str, Any]]] = {}
    table_status: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    for table, template in D1_TABLES.items():
        sql = template.format(days=lookback)
        try:
            rows = query_d1(sql, website_dir=website_dir)
            data[table] = rows
            note = "OK" if rows else "Empty (no rows yet)"
            table_status[table] = {"ok": True, "rows": len(rows), "note": note}
        except (OSError, subprocess.SubprocessError, ValueError, RuntimeError, KeyError, IndexError) as exc:
            msg = str(exc).splitlines()[-1][:180] if str(exc) else type(exc).__name__
            if table in D1_FALLBACKS and "no such column" in msg.lower():
                try:
                    rows = query_d1(D1_FALLBACKS[table].format(days=lookback), website_dir=website_dir)
                    data[table] = rows
                    table_status[table] = {"ok": True, "rows": len(rows), "note": "OK (legacy schema)"}
                    continue
                except (OSError, subprocess.SubprocessError, ValueError, RuntimeError, KeyError, IndexError):
                    pass
            data[table] = []
            if "no such table" in msg.lower():
                note = "Table not migrated yet"
            else:
                note = f"Query failed: {msg}"
            table_status[table] = {"ok": False, "rows": 0, "note": note}
            warnings.append(f"{table}: {note}")

    status = {"mode": "live", "tables": table_status, "warnings": warnings}
    return data, status


def _gh_api(path: str = "", *, paginate: bool = False, accept: str | None = None) -> Any:
    args = ["gh", "api"]
    if accept:
        args += ["-H", f"Accept: {accept}"]
    args.append(f"{GITHUB_REPO}{path}")
    if paginate:
        args += ["--paginate", "--slurp"]
    out = subprocess.check_output(args, encoding="utf-8", timeout=60)
    return json.loads(out)


def aggregate_stars_history(stargazer_pages: Any, *, today: date | None = None) -> list[dict[str, Any]]:
    """Aggregate GitHub stargazer timestamps into a continuous daily star history."""
    if not stargazer_pages or not isinstance(stargazer_pages, list):
        return []
    items: list[dict[str, Any]] = []
    for entry in stargazer_pages:
        if isinstance(entry, list):
            items.extend(x for x in entry if isinstance(x, dict))
        elif isinstance(entry, dict):
            items.append(entry)

    daily_counts: Counter[str] = Counter()
    for item in items:
        ts = str(item.get("starred_at", "") or "").strip()
        if len(ts) >= 10:
            daily_counts[ts[:10]] += 1

    if not daily_counts:
        return []

    first_day = date.fromisoformat(min(daily_counts))
    end_day = today or datetime.now(timezone.utc).date()
    if end_day < first_day:
        end_day = first_day

    history: list[dict[str, Any]] = []
    running = 0
    cur = first_day
    while cur <= end_day:
        day_str = cur.isoformat()
        new_stars = int(daily_counts.get(day_str, 0))
        running += new_stars
        history.append({"day": day_str, "new_stars": new_stars, "total_stars": running})
        cur += timedelta(days=1)
    return history


def _empty_downloads_by_os() -> dict[str, int]:
    return {
        "windows_exe": 0, "windows_msi": 0, "windows": 0, "macos": 0,
        "linux": 0, "total_installers": 0, "extensions": 0, "other": 0,
    }


def _classify_release_asset(name: str) -> str:
    """Classify a GitHub release asset filename into an OS/artifact bucket."""
    lower = name.lower()
    suffix = Path(lower).suffix
    if suffix == ".exe":
        return "windows_exe"
    if suffix == ".msi":
        return "windows_msi"
    if suffix == ".dmg":
        return "macos"
    if suffix in {".appimage", ".deb", ".rpm"}:
        return "linux"
    if lower.endswith(".zip") and "extension" in lower:
        return "extensions"
    return "other"


def _empty_github(error: str, latest_tag: str = "") -> dict[str, Any]:
    return {
        "available": False, "error": error[:200], "stars": 0, "forks": 0,
        "views_14d": {"count": 0, "uniques": 0}, "clones_14d": {"count": 0, "uniques": 0},
        "windows_installers": 0, "all_assets": 0, "downloads_by_os": _empty_downloads_by_os(),
        "latest_tag": latest_tag, "referrers": [], "paths": [], "releases": [], "stars_history": [],
    }


def collect_github() -> dict[str, Any]:
    """Fetch GitHub repo stats, 14-day traffic, stargazer history, and release installers."""
    try:
        repo = _gh_api()
        views = _gh_api("/traffic/views")
        clones = _gh_api("/traffic/clones")
        referrers = _gh_api("/traffic/popular/referrers")
        paths = _gh_api("/traffic/popular/paths")
        pages = _gh_api("/releases?per_page=100", paginate=True)
        releases_raw = [rel for page in pages for rel in page]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        return _empty_github(str(exc))

    try:
        star_pages = _gh_api(
            "/stargazers?per_page=100",
            paginate=True,
            accept="application/vnd.github.star+json",
        )
        stars_history = aggregate_stars_history(star_pages)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        stars_history = []

    total: Counter[str] = Counter()
    rel_rows: list[dict[str, Any]] = []
    for rel in releases_raw:
        if rel.get("draft"):
            continue
        counts: Counter[str] = Counter()
        for asset in rel.get("assets", []):
            name = str(asset.get("name", "") or "")
            dl = int(asset.get("download_count", 0) or 0)
            counts[_classify_release_asset(name)] += dl
        total.update(counts)
        win = counts["windows_exe"] + counts["windows_msi"]
        rel_rows.append(
            {
                "tag": rel.get("tag_name", ""),
                "published_at": (rel.get("published_at") or "")[:10],
                "windows_exe": counts["windows_exe"],
                "windows_msi": counts["windows_msi"],
                "windows": win,
                "macos": counts["macos"],
                "linux": counts["linux"],
                "installer_downloads": win + counts["macos"] + counts["linux"],
                "extensions": counts["extensions"],
            }
        )

    win_total = total["windows_exe"] + total["windows_msi"]
    return {
        "available": True,
        "stars": int(repo.get("stargazers_count", 0)),
        "forks": int(repo.get("forks_count", 0)),
        "views_14d": {"count": int(views.get("count", 0)), "uniques": int(views.get("uniques", 0))},
        "clones_14d": {"count": int(clones.get("count", 0)), "uniques": int(clones.get("uniques", 0))},
        "windows_installers": win_total,
        "all_assets": total.total(),
        "downloads_by_os": {
            "windows_exe": total["windows_exe"],
            "windows_msi": total["windows_msi"],
            "windows": win_total,
            "macos": total["macos"],
            "linux": total["linux"],
            "total_installers": win_total + total["macos"] + total["linux"],
            "extensions": total["extensions"],
            "other": total["other"],
        },
        "latest_tag": rel_rows[0]["tag"] if rel_rows else "",
        "referrers": referrers or [],
        "paths": paths or [],
        "releases": rel_rows,
        "stars_history": stars_history,
    }


def collect_all(
    *,
    days: int = 90,
    include_github: bool = True,
    website_dir: Path = WEBSITE_DIR,
    gsc_dir: Path | None = None,
    bing_dir: Path | None = None,
    cws_dir: Path | None = None,
) -> dict[str, Any]:
    """Collect full analytics dataset across D1, GitHub, extensions, GSC, and Bing."""
    catalog = load_catalog(website_dir)
    d1_data, d1_status = collect_d1(days=days, website_dir=website_dir)
    github_data = collect_github() if include_github else _empty_github(
        "Skipped (--no-github)", latest_tag=catalog["latest_release"].get("tag", "")
    )
    ext_data = (
        collect_extension_stats(cws_dir if cws_dir is not None else DEFAULT_OUTPUT_DIR / "cws")
        if include_github
        else empty_extension_stats("Skipped (--no-github)")
    )
    gsc_data = collect_gsc_stats(
        gsc_dir if gsc_dir is not None else DEFAULT_OUTPUT_DIR / "gsc",
        days=days,
    )
    bing_data = collect_bing_stats(bing_dir if bing_dir is not None else DEFAULT_OUTPUT_DIR / "bing")
    github_deltas = compute_github_deltas(d1_data.get("github_daily_snapshots", []))
    return {
        "meta": {
            "collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": "live",
            "days": int(days),
            "site": "mossdownloader.com",
        },
        "catalog": catalog,
        "d1": d1_data,
        "d1_status": d1_status,
        "github": github_data,
        "github_deltas": github_deltas,
        "extensions": ext_data,
        "gsc": gsc_data,
        "bing": bing_data,
    }


__all__ = [
    "aggregate_stars_history",
    "build_demo_dataset",
    "collect_all",
    "collect_d1",
    "collect_github",
    "compute_github_deltas",
    "load_gsc_csvs",
    "query_d1",
]
