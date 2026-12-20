"""Compare archived GitHub totals and completed UTC days of website activity."""
from datetime import date, timedelta
import json
from pathlib import Path


def weekly_report(data: dict, snapshots: Path) -> str:
    end = date.fromisoformat(data["meta"]["collected_at"][:10])
    start = end - timedelta(days=7)
    previous = snapshots / f"{start}.json"
    lines = [f"## Seven complete UTC days ending {end - timedelta(days=1)}", ""]
    if previous.exists() and data["github"].get("available"):
        old = json.loads(previous.read_text(encoding="utf8"))["github"]
        new = data["github"]
        if old.get("available"):
            lines += [f"GitHub snapshots from {start} and {end} UTC", "",
                      "| Metric | Earlier | Latest | Change |", "|---|---:|---:|---:|"]
            for label, key in [("Stars", "stars"), ("Forks", "forks"),
                               ("Windows", "windows"), ("macOS", "macos"), ("Linux", "linux"),
                               ("Installer downloads", "total_installers"), ("Extension ZIPs", "extensions")]:
                a, b = [g.get(key, g.get("downloads_by_os", {}).get(key)) for g in (old, new)]
                if a is not None and b is not None:
                    lines.append(f"| {label} | {a:,} | {b:,} | {b-a:+,} |")
            lines += ["", "Downloads count asset requests and can include updates or repeat downloads.", ""]
    d1 = data["d1"]
    tables = ("page_views_daily", "site_daily_uniques", "conversion_events_daily", "fleet_active_daily")
    lines += ["| Day | Views | Daily visitors | Installer clicks | Updater clients |", "|---|---:|---:|---:|"]
    for offset in range(7):
        day = str(start + timedelta(days=offset))
        cells = []
        for table, key in zip(tables, ("views", "unique_visitors", "count", "unique_clients")):
            rows = [r for r in d1.get(table, []) if r["day"] == day]
            value = sum(r[key] for r in rows if r.get("event_type", "installer_download") == "installer_download")
            cells.append(str(value) if rows else "n/a")
        lines.append("| " + " | ".join([day, *cells]) + " |")
    lines += ["", "Daily visitors can return on multiple days. Installer clicks and updater checks cannot establish successful installs.", ""]
    return "\n".join(lines)
