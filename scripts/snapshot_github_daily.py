"""Daily GitHub + Firefox AMO snapshot archiver (local JSONL + Cloudflare D1)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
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
    day_str = day or datetime.now(timezone.utc).date().isoformat()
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


def upsert_history_jsonl(
    snapshot: dict[str, Any],
    referrers: list[dict[str, Any]],
    history_path: Path = DEFAULT_HISTORY_PATH,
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


def run_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Archive daily GitHub & Firefox AMO stats to history.jsonl and Cloudflare D1.")
    parser.add_argument("--local-only", action="store_true", help="Skip Cloudflare D1 write; only update history.jsonl")
    parser.add_argument("--history-path", type=Path, default=DEFAULT_HISTORY_PATH, help="Local JSONL history file path")
    args = parser.parse_args(argv)

    gh = collect_github()
    if not gh.get("available"):
        print(f"Warning: GitHub API unavailable ({gh.get('error', 'unknown error')})", file=sys.stderr)
        return 1
    ext = {"firefox_amo": fetch_firefox_amo()}
    snapshot, referrers = build_snapshot_row(gh, ext)
    history = upsert_history_jsonl(snapshot, referrers, history_path=args.history_path)
    deltas = compute_github_deltas(history)
    latest_delta = deltas[-1] if deltas else {}

    print(
        f"Snapshot {snapshot['day']}: stars={snapshot['stars']} (+{latest_delta.get('new_stars', 0)}), "
        f"win={snapshot['win_installers']} (+{latest_delta.get('new_win_dls', 0)}), "
        f"views_14d={snapshot['views_14d']}, amo_dau={snapshot['amo_daily_users']}, referrers={len(referrers)}"
    )
    print(f"Updated local history: {args.history_path} ({len(history)} days)")

    if not args.local_only:
        via = write_snapshot_to_d1(snapshot, referrers)
        print(f"Persisted snapshot & {len(referrers)} referrers to Cloudflare D1 via {via}.")
    return 0


__all__ = [
    "build_snapshot_row",
    "compute_github_deltas",
    "run_cli",
    "upsert_history_jsonl",
    "write_snapshot_to_d1",
]

if __name__ == "__main__":
    raise SystemExit(run_cli())
