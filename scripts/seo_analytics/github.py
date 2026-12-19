"""GitHub analytics shared by the dashboard and standalone daily job."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import subprocess
from typing import Any

from . import GITHUB_REPO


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
        pages = _gh_api("/releases?per_page=100", paginate=True)
        releases_raw = [rel for page in pages for rel in page]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        return _empty_github(str(exc))

    try:
        views = _gh_api("/traffic/views")
        clones = _gh_api("/traffic/clones")
        referrers = _gh_api("/traffic/popular/referrers")
        paths = _gh_api("/traffic/popular/paths")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        logging.warning("Repository traffic unavailable, retaining public metrics: %s", exc)
        # D1 traffic fields are NOT NULL. Reserve -1 for unavailable counts.
        views = clones = {"count": -1, "uniques": -1}
        referrers = paths = []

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
