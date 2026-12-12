"""Archive MossDL's GitHub traffic and release statistics outside the public tree."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


REPO = "repos/alecvs3/MossDL"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "scratch" / "github-stats"


def github(path="", *, paginate=False):
    args = ["gh", "api", f"{REPO}{path}"]
    if paginate:
        args += ["--paginate", "--slurp"]
    return json.loads(subprocess.check_output(args, encoding="utf-8", timeout=60))


def campaign_clicks():
    website = ROOT / "website"
    wrangler = website / "node_modules" / "wrangler" / "bin" / "wrangler.js"
    args = ["node", str(wrangler), "d1", "execute", "mossdl-campaign-stats", "--remote",
            "--env", "production", "--json", "--command",
            "SELECT source, SUM(clicks) AS clicks FROM campaign_clicks "
            "WHERE day >= date('now', '-29 days') GROUP BY source ORDER BY clicks DESC, source"]
    env = {**os.environ, "CLOUDFLARE_ACCOUNT_ID": "74699fe912649bc75e205075ca4dc1bf"}
    result = json.loads(subprocess.check_output(args, cwd=website, env=env, encoding="utf-8", timeout=60))
    return result[0]["results"]


def download_summary(releases):
    rows = []
    total = Counter()
    for release in releases:
        if release["draft"]:
            continue
        assets = []
        counts = Counter()
        for asset in release["assets"]:
            name, downloads = asset["name"], asset["download_count"]
            suffix = Path(name).suffix.lower()
            kind = suffix[1:] if suffix in {".exe", ".msi"} else "other"
            assets.append({"id": asset["id"], "name": name, "kind": kind, "downloads": downloads})
            counts[kind] += downloads
        total.update(counts)
        rows.append({"tag": release["tag_name"], "published_at": release["published_at"],
                     "installer_downloads": counts["exe"] + counts["msi"], "assets": assets})
    return {"all_assets": total.total(), "windows_installers": total["exe"] + total["msi"],
            "exe": total["exe"], "msi": total["msi"], "releases": rows}


def atomic_write(path, contents):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as output:
        temp_path = Path(output.name)
        output.write(contents)
    try:
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def render_report(snapshot, history):
    repo, traffic, downloads = (snapshot[key] for key in ("repo", "traffic", "downloads"))
    lines = ["# MossDL GitHub statistics", "", f"Updated {snapshot['collected_at']} (UTC)", "",
             f"- Stars · {repo['stars']}", f"- Forks · {repo['forks']}",
             f"- Windows installer downloads · {downloads['windows_installers']} "
             f"({downloads['exe']} EXE, {downloads['msi']} MSI)",
             f"- All uploaded release asset downloads · {downloads['all_assets']}",
             f"- Repository views over the last 14 days · {traffic['views']['count']} "
             f"({traffic['views']['uniques']} unique)",
             f"- Clones over the last 14 days · {traffic['clones']['count']} "
             f"({traffic['clones']['uniques']} unique)", "",
             "## Where repo traffic came from", "",
             "| Referrer | Views | Unique visitors |", "| --- | ---: | ---: |"]
    for row in traffic["referrers"]:
        lines.append(f"| {row['referrer']} | {row['count']} | {row['uniques']} |")
    if not traffic["referrers"]:
        lines.append("| GitHub reported no referrers |  |  |")
    lines += ["", "## Most viewed repository paths", "",
              "| Path | Views | Unique visitors |", "| --- | ---: | ---: |"]
    for row in traffic["paths"]:
        lines.append(f"| {row['path']} | {row['count']} | {row['uniques']} |")
    if "campaigns" in snapshot:
        lines += ["", "## Tagged links to GitHub over the last 30 days", "",
                  "| Campaign | Clicks |", "| --- | ---: |"]
        campaigns = snapshot["campaigns"]
        if campaigns is None:
            lines.append("| Cloudflare counts unavailable for this refresh |  |")
        elif not campaigns:
            lines.append("| No tagged clicks recorded | 0 |")
        else:
            for row in campaigns:
                lines.append(f"| {row['source']} | {row['clicks']} |")
    lines += ["", "## Installer downloads by release", "",
              "| Release | Downloads |", "| --- | ---: |"]
    for row in downloads["releases"]:
        lines.append(f"| {row['tag']} | {row['installer_downloads']} |")
    lines += ["", "## Daily history", "", "GitHub traffic is deduplicated by UTC day. "
              "Unique daily visitors may recur on multiple days. Referrer and path reports cover "
              "overlapping 14-day windows. Release downloads can include updates and repeat downloads.", "",
              "| Day (UTC) | Views | Unique viewers | Clones | Unique cloners | Stars at capture | Installer downloads at capture |",
              "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for day, counts in sorted(history.items(), reverse=True):
        views, clones = counts.get("views", {}), counts.get("clones", {})
        lines.append(f"| {day} | {views.get('count', '—')} | {views.get('uniques', '—')} | "
                     f"{clones.get('count', '—')} | {clones.get('uniques', '—')} | "
                     f"{counts.get('stars', '—')} | {counts.get('installer_downloads', '—')} |")
    return "\n".join(lines) + "\n"


def collect(output_dir, *, include_campaigns=False):
    now = datetime.now(timezone.utc)
    repo = github()
    traffic = {name: github(f"/traffic/{endpoint}") for name, endpoint in {
        "views": "views", "clones": "clones", "referrers": "popular/referrers", "paths": "popular/paths"
    }.items()}
    releases = [release for page in github("/releases?per_page=100", paginate=True) for release in page]
    snapshot = {"collected_at": now.isoformat(timespec="seconds"),
                "repo": {"stars": repo["stargazers_count"], "forks": repo["forks_count"]},
                "traffic": traffic, "downloads": download_summary(releases)}
    campaign_error = None
    if include_campaigns:
        try:
            snapshot["campaigns"] = campaign_clicks()
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError) as error:
            snapshot["campaigns"] = None
            campaign_error = error

    output_dir.mkdir(parents=True, exist_ok=True)
    snapshots = output_dir / "snapshots"
    snapshots.mkdir(exist_ok=True)
    day = now.date().isoformat()
    atomic_write(snapshots / f"{day}.json", json.dumps(snapshot, indent=2) + "\n")

    history = {}
    for file in sorted(snapshots.glob("*.json")):
        previous = json.loads(file.read_text(encoding="utf-8"))
        for kind in ("views", "clones"):
            for row in previous["traffic"][kind][kind]:
                history.setdefault(row["timestamp"][:10], {})[kind] = row
        history.setdefault(file.stem, {}).update(stars=previous["repo"]["stars"],
            installer_downloads=previous["downloads"]["windows_installers"])
    report = output_dir / "report.md"
    atomic_write(report, render_report(snapshot, history))
    print(f"Updated {report}")
    if campaign_error:
        print(f"Cloudflare campaign query failed: {campaign_error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--include-campaigns", action="store_true")
    args = parser.parse_args()
    sys.exit(collect(args.output_dir, include_campaigns=args.include_campaigns))
