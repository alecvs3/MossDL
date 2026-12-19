"""Shared helpers for daily GitHub/AMO snapshots and delta calculation."""

from __future__ import annotations

from typing import Any


def compute_github_deltas(snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compute day-over-day GitHub star and release download deltas from cumulative snapshots."""
    if not snapshots:
        return []
    ordered = sorted(
        (row for row in snapshots if row.get("day")),
        key=lambda r: str(r.get("day", "")),
    )
    deltas: list[dict[str, Any]] = []
    prev: dict[str, Any] | None = None
    for row in ordered:
        if prev is None:
            new_stars = 0
            new_win = 0
            new_mac = 0
            new_linux = 0
            new_ext = 0
        else:
            new_stars = int(row.get("stars", 0) or 0) - int(prev.get("stars", 0) or 0)
            new_win = max(0, int(row.get("win_installers", 0) or 0) - int(prev.get("win_installers", 0) or 0))
            new_mac = max(0, int(row.get("mac_installers", 0) or 0) - int(prev.get("mac_installers", 0) or 0))
            new_linux = max(0, int(row.get("linux_installers", 0) or 0) - int(prev.get("linux_installers", 0) or 0))
            new_ext = max(0, int(row.get("ext_zips", 0) or 0) - int(prev.get("ext_zips", 0) or 0))
        deltas.append(
            {
                "day": str(row.get("day", "")),
                "new_stars": new_stars,
                "new_win_dls": new_win,
                "new_mac_dls": new_mac,
                "new_linux_dls": new_linux,
                "new_ext_zips": new_ext,
                "views_14d": int(row.get("views_14d", 0) or 0),
                "unique_views_14d": int(row.get("unique_views_14d", 0) or 0),
                "amo_daily_users": int(row.get("amo_daily_users", 0) or 0),
            }
        )
        prev = row
    return deltas


__all__ = ["compute_github_deltas"]
