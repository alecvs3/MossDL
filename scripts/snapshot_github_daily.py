"""Daily GitHub + Firefox AMO snapshot archiver (local JSONL + Cloudflare D1)."""

from __future__ import annotations

import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seo_analytics import CLOUDFLARE_ACCOUNT_ID, D1_DATABASE, DEFAULT_OUTPUT_DIR, WEBSITE_DIR  # noqa: E402
from seo_analytics.clock import reporting_now  # noqa: E402
from seo_analytics.github import collect_github  # noqa: E402
from seo_analytics.firefox import fetch_firefox_amo  # noqa: E402
from seo_analytics.snapshots import compute_github_deltas  # noqa: E402

D1_DATABASE_ID = "61b789c6-9bae-419c-b8ea-ebf2019e3e48"
D1_REST_URL = (
    f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}"
    f"/d1/database/{D1_DATABASE_ID}/query"
)
DEFAULT_HISTORY_PATH = DEFAULT_OUTPUT_DIR / "history.jsonl"


def build_snapshot_row(
    gh: dict[str, Any],
    ext: dict[str, Any],
    *,
    day: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build normalized github_daily_snapshots and github_referrers_daily rows."""
    day_str = day or reporting_now().date().isoformat()
    dos = gh.get("downloads_by_os") or {}
    views_14d = gh.get("views_14d") or {}
    clones_14d = gh.get("clones_14d") or {}
    amo = (ext or {}).get("firefox_amo") or {}

    snap = {
        "day": day_str,
        "stars": int(gh.get("stars", 0) or 0),
        "forks": int(gh.get("forks", 0) or 0),
        "views_14d": int(views_14d.get("count", 0) or 0),
        "unique_views_14d": int(views_14d.get("uniques", 0) or 0),
        "clones_14d": int(clones_14d.get("count", 0) or 0),
        "unique_clones_14d": int(clones_14d.get("uniques", 0) or 0),
        "win_installers": int(dos.get("windows", gh.get("windows_installers", 0)) or 0),
        "mac_installers": int(dos.get("macos", 0) or 0),
        "linux_installers": int(dos.get("linux", 0) or 0),
        "ext_zips": int(dos.get("extensions", 0) or 0),
        "amo_daily_users": int(amo.get("average_daily_users", 0) or 0),
        "amo_weekly_dls": int(amo.get("weekly_downloads", 0) or 0),
    }

    refs: list[dict[str, Any]] = []
    for r in gh.get("referrers") or []:
        name = str(r.get("referrer", "") or "").strip()
        if not name:
            continue
        refs.append(
            {
                "day": day_str,
                "referrer": name,
                "views": int(r.get("count", 0) or 0),
                "uniques": int(r.get("uniques", 0) or 0),
            }
        )
    return snap, refs


def build_extended_rows(
    gh: dict[str, Any],
    *,
    day: str | None = None,
) -> dict[str, Any]:
    """Build extended GitHub analytics rows for paths, daily traffic, assets, and repo health."""
    day_str = day or reporting_now().date().isoformat()
    dos = gh.get("downloads_by_os") or {}

    paths: list[dict[str, Any]] = []
    for p in gh.get("paths") or []:
        path = str(p.get("path", "") or "").strip()
        if not path:
            continue
        paths.append(
            {
                "day": day_str,
                "path": path,
                "views": int(p.get("count", 0) or 0),
                "uniques": int(p.get("uniques", 0) or 0),
            }
        )

    daily_traffic: list[dict[str, Any]] = []
    for row in gh.get("daily_traffic") or []:
        t_day = str(row.get("day", "") or "").strip()
        if not t_day:
            continue
        daily_traffic.append(
            {
                "day": t_day,
                "views": int(row.get("views", 0) or 0),
                "unique_views": int(row.get("unique_views", 0) or 0),
                "clones": int(row.get("clones", 0) or 0),
                "unique_clones": int(row.get("unique_clones", 0) or 0),
            }
        )

    release_assets: list[dict[str, Any]] = []
    for asset in gh.get("release_assets") or []:
        tag = str(asset.get("tag", "") or "").strip()
        name = str(asset.get("asset_name", "") or "").strip()
        if not name:
            continue
        release_assets.append(
            {
                "day": day_str,
                "tag": tag,
                "asset_name": name,
                "kind": str(asset.get("kind", "other") or "other"),
                "downloads": int(asset.get("downloads", 0) or 0),
            }
        )

    health = {
        "day": day_str,
        "watchers": int(gh.get("watchers", 0) or 0),
        "open_issues": int(gh.get("open_issues", 0) or 0),
        "other_assets": int(dos.get("other", 0) or 0),
        "updater_checks": int(gh.get("updater_checks", 0) or 0),
    }

    return {
        "paths": paths,
        "daily_traffic": daily_traffic,
        "release_assets": release_assets,
        "health": health,
    }


def upsert_history_jsonl(
    snapshot: dict[str, Any],
    referrers: list[dict[str, Any]],
    history_path: Path = DEFAULT_HISTORY_PATH,
    *,
    extended: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Upsert today's snapshot row by day into local history.jsonl atomically."""
    history_path.parent.mkdir(parents=True, exist_ok=True)
    by_day: dict[str, dict[str, Any]] = {}
    if history_path.exists():
        for line in history_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if isinstance(rec, dict) and rec.get("day"):
                    by_day[str(rec["day"])] = rec
            except ValueError:
                continue

    record = {**snapshot, "referrers": referrers}
    if extended:
        record.update(
            {
                "paths": extended.get("paths") or [],
                "daily_traffic": extended.get("daily_traffic") or [],
                "release_assets": extended.get("release_assets") or [],
                "health": extended.get("health") or {},
            }
        )
    by_day[str(snapshot["day"])] = record
    ordered = [by_day[k] for k in sorted(by_day)]

    payload = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in ordered)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=history_path.parent, delete=False
    ) as handle:
        tmp = Path(handle.name)
        handle.write(payload)
    try:
        tmp.replace(history_path)
    finally:
        tmp.unlink(missing_ok=True)
    return ordered


def _sql_quote(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _d1_rest_execute(sql: str, params: list[Any], api_token: str, *, timeout: int = 30) -> None:
    body = json.dumps({"sql": sql, "params": params}).encode("utf-8")
    req = Request(
        D1_REST_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "User-Agent": "MossDL-Analytics/1.0",
        },
    )
    try:
        with urlopen(req, timeout=timeout) as resp:  # noqa: S310
            result = json.loads(resp.read().decode("utf-8", errors="replace"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Cloudflare D1 REST HTTP {exc.code}: {detail}") from exc
    except (OSError, URLError, ValueError) as exc:
        raise RuntimeError(f"Cloudflare D1 REST error: {exc}") from exc

    if not result.get("success", False):
        raise RuntimeError(f"Cloudflare D1 REST failed: {result.get('errors')}")


def _d1_wrangler_execute(sql: str, *, website_dir: Path = WEBSITE_DIR, timeout: int = 60) -> None:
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
        "--command",
        sql,
    ]
    env = {**os.environ, "CLOUDFLARE_ACCOUNT_ID": CLOUDFLARE_ACCOUNT_ID}
    proc = subprocess.run(args, cwd=website_dir, env=env, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(detail or f"Wrangler exited with code {proc.returncode}")


def write_snapshot_to_d1(
    snapshot: dict[str, Any],
    referrers: list[dict[str, Any]],
    *,
    api_token: str | None = None,
    website_dir: Path = WEBSITE_DIR,
) -> str:
    """Persist github_daily_snapshots and github_referrers_daily to Cloudflare D1."""
    token = (api_token if api_token is not None else os.environ.get("CLOUDFLARE_API_TOKEN", "")).strip()
    snap_cols = (
        "day, stars, forks, views_14d, unique_views_14d, clones_14d, unique_clones_14d, "
        "win_installers, mac_installers, linux_installers, ext_zips, amo_daily_users, amo_weekly_dls"
    )
    snap_vals = [
        snapshot["day"], snapshot["stars"], snapshot["forks"],
        snapshot["views_14d"], snapshot["unique_views_14d"],
        snapshot["clones_14d"], snapshot["unique_clones_14d"],
        snapshot["win_installers"], snapshot["mac_installers"], snapshot["linux_installers"],
        snapshot["ext_zips"], snapshot["amo_daily_users"], snapshot["amo_weekly_dls"],
    ]

    # A limited CI rerun must preserve traffic from a complete same-day snapshot.
    updates = ", ".join(
        f"{col} = CASE WHEN excluded.{col} < 0 THEN {col} ELSE excluded.{col} END"
        for col in snap_cols.split(", ")[1:]
    )
    conflict = f"ON CONFLICT(day) DO UPDATE SET {updates}"
    if token:
        _d1_rest_execute(
            f"INSERT INTO github_daily_snapshots ({snap_cols}) "
            f"VALUES ({', '.join('?' for _ in snap_vals)}) {conflict}",
            snap_vals,
            token,
        )
        for ref in referrers:
            _d1_rest_execute(
                "INSERT OR REPLACE INTO github_referrers_daily (day, referrer, views, uniques) VALUES (?, ?, ?, ?)",
                [ref["day"], ref["referrer"], ref["views"], ref["uniques"]],
                token,
            )
        return "rest"

    val_sql = ", ".join(_sql_quote(v) if isinstance(v, str) else str(int(v)) for v in snap_vals)
    statements = [f"INSERT INTO github_daily_snapshots ({snap_cols}) VALUES ({val_sql}) {conflict};"]
    for ref in referrers:
        statements.append(
            "INSERT OR REPLACE INTO github_referrers_daily (day, referrer, views, uniques) "
            f"VALUES ({_sql_quote(ref['day'])}, {_sql_quote(ref['referrer'])}, {int(ref['views'])}, {int(ref['uniques'])});"
        )
    _d1_wrangler_execute("\n".join(statements), website_dir=website_dir)
    return "wrangler"


def write_extended_to_d1(
    extended: dict[str, Any],
    *,
    api_token: str | None = None,
    website_dir: Path = WEBSITE_DIR,
) -> bool:
    """Best-effort persistence for migration 0005 extended GitHub tables."""
    token = (api_token if api_token is not None else os.environ.get("CLOUDFLARE_API_TOKEN", "")).strip()
    paths = extended.get("paths") or []
    daily_traffic = extended.get("daily_traffic") or []
    release_assets = extended.get("release_assets") or []
    health = extended.get("health") or {}

    try:
        if token:
            for p in paths:
                _d1_rest_execute(
                    "INSERT OR REPLACE INTO github_paths_daily (day, path, views, uniques) VALUES (?, ?, ?, ?)",
                    [p["day"], p["path"], p["views"], p["uniques"]],
                    token,
                )
            for row in daily_traffic:
                _d1_rest_execute(
                    "INSERT OR REPLACE INTO github_traffic_daily (day, views, unique_views, clones, unique_clones) VALUES (?, ?, ?, ?, ?)",
                    [row["day"], row["views"], row["unique_views"], row["clones"], row["unique_clones"]],
                    token,
                )
            for asset in release_assets:
                _d1_rest_execute(
                    "INSERT OR REPLACE INTO github_release_assets_daily (day, tag, asset_name, kind, downloads) VALUES (?, ?, ?, ?, ?)",
                    [asset["day"], asset["tag"], asset["asset_name"], asset["kind"], asset["downloads"]],
                    token,
                )
            if health.get("day"):
                _d1_rest_execute(
                    "INSERT OR REPLACE INTO github_repo_health_daily (day, watchers, open_issues, other_assets, updater_checks) VALUES (?, ?, ?, ?, ?)",
                    [health["day"], health["watchers"], health["open_issues"], health["other_assets"], health["updater_checks"]],
                    token,
                )
            return True

        statements: list[str] = []
        for p in paths:
            statements.append(
                "INSERT OR REPLACE INTO github_paths_daily (day, path, views, uniques) "
                f"VALUES ({_sql_quote(p['day'])}, {_sql_quote(p['path'])}, {int(p['views'])}, {int(p['uniques'])});"
            )
        for row in daily_traffic:
            statements.append(
                "INSERT OR REPLACE INTO github_traffic_daily (day, views, unique_views, clones, unique_clones) "
                f"VALUES ({_sql_quote(row['day'])}, {int(row['views'])}, {int(row['unique_views'])}, "
                f"{int(row['clones'])}, {int(row['unique_clones'])});"
            )
        for asset in release_assets:
            statements.append(
                "INSERT OR REPLACE INTO github_release_assets_daily (day, tag, asset_name, kind, downloads) "
                f"VALUES ({_sql_quote(asset['day'])}, {_sql_quote(asset['tag'])}, {_sql_quote(asset['asset_name'])}, "
                f"{_sql_quote(asset['kind'])}, {int(asset['downloads'])});"
            )
        if health.get("day"):
            statements.append(
                "INSERT OR REPLACE INTO github_repo_health_daily (day, watchers, open_issues, other_assets, updater_checks) "
                f"VALUES ({_sql_quote(health['day'])}, {int(health['watchers'])}, {int(health['open_issues'])}, "
                f"{int(health['other_assets'])}, {int(health['updater_checks'])});"
            )
        if statements:
            _d1_wrangler_execute("\n".join(statements), website_dir=website_dir)
        return True
    except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
        print(
            f"Warning: Extended GitHub D1 tables skipped ({exc}). Apply website/migrations/0005_github_extended_metrics.sql if not migrated yet.",
            file=sys.stderr,
        )
        return False


def run_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Archive daily GitHub & Firefox AMO stats to history.jsonl and Cloudflare D1.")
    parser.add_argument("--local-only", action="store_true", help="Skip Cloudflare D1 write; only update history.jsonl")
    parser.add_argument("--history-path", type=Path, default=DEFAULT_HISTORY_PATH, help="Local JSONL history file path")
    parser.add_argument("--completed-day", action="store_true", help="Attribute midnight sample to the previous Edmonton day")
    args = parser.parse_args(argv)
    day = reporting_now().date() - timedelta(days=int(args.completed_day))

    gh = collect_github()
    if not gh.get("available"):
        print(f"Warning: GitHub API unavailable ({gh.get('error', 'unknown error')})", file=sys.stderr)
        return 1
    ext = {"firefox_amo": fetch_firefox_amo()}
    snapshot, referrers = build_snapshot_row(gh, ext, day=day.isoformat())
    extended = build_extended_rows(gh, day=snapshot["day"])
    history = upsert_history_jsonl(snapshot, referrers, history_path=args.history_path, extended=extended)
    deltas = compute_github_deltas(history)
    latest_delta = deltas[-1] if deltas else {}

    print(
        f"Snapshot {snapshot['day']}: stars={snapshot['stars']} (+{latest_delta.get('new_stars', 0)}), "
        f"win={snapshot['win_installers']} (+{latest_delta.get('new_win_dls', 0)}), "
        f"views_14d={snapshot['views_14d']}, amo_dau={snapshot['amo_daily_users']}, "
        f"referrers={len(referrers)}, paths={len(extended['paths'])}, "
        f"assets={len(extended['release_assets'])}, updater_checks={extended['health']['updater_checks']}"
    )
    print(f"Updated local history: {args.history_path} ({len(history)} days)")

    if not args.local_only:
        via = write_snapshot_to_d1(snapshot, referrers)
        ext_ok = write_extended_to_d1(extended)
        ext_note = " + extended tables" if ext_ok else " (extended tables skipped)"
        print(f"Persisted snapshot & {len(referrers)} referrers{ext_note} to Cloudflare D1 via {via}.")
    return 0


__all__ = [
    "build_extended_rows",
    "build_snapshot_row",
    "compute_github_deltas",
    "run_cli",
    "upsert_history_jsonl",
    "write_extended_to_d1",
    "write_snapshot_to_d1",
]

if __name__ == "__main__":
    raise SystemExit(run_cli())
