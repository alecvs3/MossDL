"""CLI entrypoint for collecting MossDL SEO analytics and building the HTML dashboard."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import webbrowser

# Ensure scripts/ is importable whether run as `python scripts/seo_dashboard.py` or imported
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seo_analytics.weekly import weekly_report
from seo_analytics import DEFAULT_OUTPUT_DIR  # noqa: E402
from seo_analytics.audit import compute_audit, render_markdown_report  # noqa: E402
from seo_analytics.collect import build_demo_dataset, collect_all  # noqa: E402
from seo_analytics.render_html import render_dashboard_html  # noqa: E402


def atomic_write(path: Path, contents: str) -> None:
    """Write text atomically to avoid truncated dashboard/snapshot files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        tmp = Path(handle.name)
        handle.write(contents)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _find_windows_browser() -> str | None:
    """Resolve the user's real web browser executable on Windows (avoids .html -> Notepad)."""
    candidates: list[str] = []
    for name in ("chrome", "msedge", "brave", "firefox"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    prog_dirs = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    rel_paths = [
        r"Google\Chrome\Application\chrome.exe",
        r"BraveSoftware\Brave-Browser\Application\brave.exe",
        r"Microsoft\Edge\Application\msedge.exe",
        r"Mozilla Firefox\firefox.exe",
    ]
    for base in prog_dirs:
        if not base:
            continue
        for rel in rel_paths:
            exe = Path(base) / rel
            if exe.is_file():
                candidates.append(str(exe))
    try:
        import winreg  # type: ignore[import-not-found]
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice",
        ) as key:
            prog_id = winreg.QueryValueEx(key, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\shell\open\command") as cmd_key:
            cmd = winreg.QueryValueEx(cmd_key, "")[0]
        exe = cmd.split('"')[1] if cmd.startswith('"') else cmd.split()[0]
        if Path(exe).is_file():
            return exe
    except OSError:
        pass
    return candidates[0] if candidates else None


def open_in_browser(html_path: Path) -> None:
    """Open a local HTML file in a real web browser rather than a text editor."""
    uri = html_path.resolve().as_uri()
    if sys.platform == "win32":
        browser_exe = _find_windows_browser()
        if browser_exe:
            subprocess.Popen([browser_exe, uri], close_fds=True)
            return
    webbrowser.open(uri)


def run_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Collect MossDL Cloudflare D1 & GitHub analytics and build an interactive SEO dashboard."
    )
    parser.add_argument("--days", type=int, default=90, help="Lookback window in days (default: 90)")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Output directory (default: scratch/seo-dashboard)",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Generate 30-day realistic demo preview at <output-dir>/demo.html without overwriting index.html",
    )
    parser.add_argument("--no-github", action="store_true", help="Skip GitHub API traffic/release queries")
    parser.add_argument("--open", action="store_true", help="Open generated HTML dashboard in default browser")
    args = parser.parse_args(argv)

    out_dir: Path = args.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.demo:
        demo_days = min(args.days, 30) if args.days == 90 else max(7, args.days)
        data = build_demo_dataset(days=demo_days)
        audit = compute_audit(data)
        html_path = out_dir / "demo.html"
        report_path = out_dir / "demo-report.md"
        atomic_write(html_path, render_dashboard_html(data, audit))
        atomic_write(report_path, render_markdown_report(data, audit))
        print(f"Generated demo SEO dashboard: {html_path}")
        print(f"Generated demo report:        {report_path}")
    else:
        data = collect_all(days=args.days, include_github=not args.no_github)
        audit = compute_audit(data)
        day_str = datetime.now(timezone.utc).date().isoformat()
        snapshot_path = out_dir / "snapshots" / f"{day_str}.json"
        html_path = out_dir / "index.html"
        report_path = out_dir / "report.md"

        atomic_write(out_dir / "weekly.md", weekly_report(data, snapshot_path.parent))
        atomic_write(snapshot_path, json.dumps(data, indent=2) + "\n")
        atomic_write(html_path, render_dashboard_html(data, audit))
        atomic_write(report_path, render_markdown_report(data, audit))

        print(f"Archived snapshot:   {snapshot_path}")
        print(f"Generated dashboard: {html_path}")
        print(f"Generated report:    {report_path}")
        for warn in data.get("d1_status", {}).get("warnings", []):
            print(f"  [D1 note] {warn}", file=sys.stderr)

    if args.open:
        open_in_browser(html_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli())
