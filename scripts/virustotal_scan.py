"""Scan release installers on VirusTotal v3, wait for verdicts, and emit reports.

Designed for pre-release draft review and post-release verification:
- Looks up each installer by SHA-256 before uploading (uses /files/upload_url >32 MiB)
- Polls queued/in-progress analyses until completed or --wait-seconds expires
- Emits stable /gui/file/{sha}/detection URLs (always reflects re-analysis after FP clearance)
- Writes a Markdown verdict table to $GITHUB_STEP_SUMMARY and GitHub annotations for detections
- Optionally exits non-zero (--fail-on-detection) when any vendor flags an installer
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

API = "https://www.virustotal.com/api/v3"
INSTALLER_PATTERNS = (
    "*.exe",
    "*.msi",
    "*.dmg",
    "MossDL_*.AppImage",
    "*.deb",
    "*.rpm",
)


@dataclass
class ScanReport:
    path: Path
    sha256: str
    status: str = "pending"  # clean | flagged | pending | error
    malicious: int = 0
    suspicious: int = 0
    undetected: int = 0
    total_engines: int = 0
    timeouts: int = 0
    analysis_id: str | None = None
    flagged_vendors: list[tuple[str, str]] = field(default_factory=list)
    error: str | None = None

    @property
    def url(self) -> str:
        return f"https://www.virustotal.com/gui/file/{self.sha256}/detection"


def clean_api_key(raw: str) -> str:
    key = raw.strip().lstrip("\ufeff").strip()
    if not key or not key.isascii() or any(c.isspace() for c in key):
        raise SystemExit("VirusTotal API key contains invalid characters")
    return key


def discover_installers(directory: Path) -> list[Path]:
    found: list[Path] = []
    if not directory.is_dir():
        return found
    for entry in sorted(directory.iterdir()):
        if not entry.is_file():
            continue
        if any(fnmatch.fnmatch(entry.name, pat) for pat in INSTALLER_PATTERNS):
            found.append(entry)
    return found


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def apply_stats_and_results(
    report: ScanReport,
    stats: dict[str, Any] | None,
    results: dict[str, Any] | None,
) -> bool:
    """Populate report counts/vendors from VT stats/results. Returns True if engines ran."""
    stats = stats or {}
    malicious = int(stats.get("malicious") or 0)
    suspicious = int(stats.get("suspicious") or 0)
    undetected = int(stats.get("undetected") or 0)
    harmless = int(stats.get("harmless") or 0)
    timeouts = int(stats.get("timeout") or 0) + int(stats.get("confirmed-timeout") or 0)
    total = malicious + suspicious + undetected + harmless
    if total <= 0:
        return False

    vendors: list[tuple[str, str]] = []
    for engine, entry in sorted((results or {}).items()):
        if not isinstance(entry, dict):
            continue
        cat = str(entry.get("category") or "")
        if cat in {"malicious", "suspicious"}:
            name = str(entry.get("engine_name") or engine)
            label = str(entry.get("result") or cat)
            vendors.append((name, label))

    report.malicious = malicious
    report.suspicious = suspicious
    report.undetected = undetected
    report.total_engines = total
    report.timeouts = timeouts
    report.flagged_vendors = vendors
    report.status = "flagged" if (malicious > 0 or suspicious > 0) else "clean"
    return True


class VTClient:
    def __init__(self, api_key: str, *, spacing_s: float = 16.0) -> None:
        self.api_key = api_key
        self.spacing_s = spacing_s
        self._first = True

    def call(
        self,
        url: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        if not self._first and self.spacing_s > 0:
            time.sleep(self.spacing_s)
        self._first = False
        req = urllib.request.Request(
            url,
            data=data,
            headers={"x-apikey": self.api_key, **(headers or {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as exc:
            return exc.code, None

    def upload(self, path: Path) -> tuple[int, dict[str, Any] | None]:
        url = f"{API}/files"
        if path.stat().st_size > (32 << 20):
            code, payload = self.call(f"{API}/files/upload_url")
            if code != 200 or not payload or "data" not in payload:
                return code, None
            url = str(payload["data"])
        boundary = uuid.uuid4().hex
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        body = head + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode("utf-8")
        return self.call(url, body, {"Content-Type": f"multipart/form-data; boundary={boundary}"})


def scan_files(
    paths: list[Path],
    client: VTClient,
    *,
    wait_seconds: int = 900,
) -> list[ScanReport]:
    reports: list[ScanReport] = []
    for path in paths:
        report = ScanReport(path=path, sha256=sha256_file(path))
        print(f"[vt] checking {path.name} ({report.sha256[:12]}...)", flush=True)
        code, payload = client.call(f"{API}/files/{report.sha256}")
        if code == 200 and payload:
            attrs = (payload.get("data") or {}).get("attributes") or {}
            if apply_stats_and_results(
                report,
                attrs.get("last_analysis_stats"),
                attrs.get("last_analysis_results"),
            ):
                print(
                    f"[vt] cached {path.name}: {report.status} "
                    f"({report.malicious + report.suspicious}/{report.total_engines})",
                    flush=True,
                )
        elif code == 404:
            size_mb = path.stat().st_size / (1 << 20)
            print(f"[vt] uploading {path.name} ({size_mb:.1f} MiB)...", flush=True)
            up_code, up_payload = client.upload(path)
            if up_code == 200 and up_payload and "data" in up_payload and "id" in up_payload["data"]:
                report.analysis_id = str(up_payload["data"]["id"])
                print(f"[vt] queued {path.name} (analysis={report.analysis_id[:16]}...)", flush=True)
            elif up_code == 409:
                report.status = "pending"
                print(f"[vt] already queued {path.name}", flush=True)
            else:
                report.status = "error"
                report.error = f"VirusTotal upload answered {up_code}"
        else:
            report.status = "error"
            report.error = f"VirusTotal lookup answered {code}"
        reports.append(report)

    deadline = time.monotonic() + max(0, wait_seconds)
    while time.monotonic() < deadline:
        pending = [r for r in reports if r.status == "pending"]
        if not pending:
            break
        for report in pending:
            if time.monotonic() >= deadline:
                break
            if report.analysis_id:
                code, payload = client.call(f"{API}/analyses/{report.analysis_id}")
                if code == 200 and payload:
                    attrs = (payload.get("data") or {}).get("attributes") or {}
                    status = str(attrs.get("status") or "unknown")
                    if status == "completed":
                        apply_stats_and_results(report, attrs.get("stats"), attrs.get("results"))
                        print(
                            f"[vt] completed {report.path.name}: {report.status} "
                            f"({report.malicious + report.suspicious}/{report.total_engines})",
                            flush=True,
                        )
                    else:
                        print(f"[vt] waiting on {report.path.name}: {status}", flush=True)
            else:
                code, payload = client.call(f"{API}/files/{report.sha256}")
                if code == 200 and payload:
                    attrs = (payload.get("data") or {}).get("attributes") or {}
                    if apply_stats_and_results(
                        report,
                        attrs.get("last_analysis_stats"),
                        attrs.get("last_analysis_results"),
                    ):
                        print(
                            f"[vt] completed {report.path.name}: {report.status} "
                            f"({report.malicious + report.suspicious}/{report.total_engines})",
                            flush=True,
                        )
                    else:
                        print(f"[vt] waiting on {report.path.name}: queued", flush=True)
    return reports


def select_primary_url(reports: list[ScanReport]) -> str:
    for suffix in ("-setup.exe", ".exe", ".msi"):
        for r in reports:
            if r.path.name.endswith(suffix):
                return r.url
    return reports[0].url if reports else ""


def format_summary_markdown(reports: list[ScanReport], *, tag: str) -> str:
    lines = [
        f"## VirusTotal Release Review (`{tag}`)",
        "",
        "| Installer | Verdict | Detections | Flagging Vendors | Report |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in reports:
        if r.status == "clean":
            verdict = "CLEAN"
            score = f"0/{r.total_engines}"
            vendors = "None"
        elif r.status == "flagged":
            verdict = "FLAGGED"
            score = f"{r.malicious + r.suspicious}/{r.total_engines}"
            vendors = ", ".join(f"`{eng}: {lbl}`" for eng, lbl in r.flagged_vendors) or "Flagged"
        elif r.status == "pending":
            verdict = "PENDING"
            score = "in progress"
            vendors = "Analysis still queued on VirusTotal"
        else:
            verdict = "ERROR"
            score = "-"
            vendors = r.error or "Unknown error"
        lines.append(f"| `{r.path.name}` | **{verdict}** | `{score}` | {vendors} | [View]({r.url}) |")
    lines.append("")
    return "\n".join(lines)


def format_release_notes_section(reports: list[ScanReport]) -> str:
    rows = [f"- [`{r.path.name}`]({r.url})" for r in reports]
    return "<!-- virustotal -->\n\n**VirusTotal scans**\n\n" + "\n".join(rows) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan release installers on VirusTotal v3.")
    parser.add_argument("--dir", type=Path, required=True, help="Directory with installers to scan")
    parser.add_argument("--tag", default="draft", help="Release tag label for summary output")
    parser.add_argument("--wait-seconds", type=int, default=900, help="Max seconds to wait for VT results")
    parser.add_argument("--github-output", type=Path, help="Optional GITHUB_OUTPUT file path")
    parser.add_argument("--summary-file", type=Path, help="Optional GITHUB_STEP_SUMMARY file path")
    parser.add_argument("--notes-section-out", type=Path, help="Optional output path for release notes section")
    parser.add_argument("--fail-on-detection", action="store_true", help="Exit non-zero if any vendor flags a file")
    args = parser.parse_args(argv)

    api_key = clean_api_key(os.environ.get("VT_API_KEY") or os.environ.get("VIRUSTOTAL_API_KEY") or "")
    paths = discover_installers(args.dir)
    if not paths:
        raise SystemExit(f"No release installers found in {args.dir}")

    client = VTClient(api_key)
    reports = scan_files(paths, client, wait_seconds=args.wait_seconds)

    summary_md = format_summary_markdown(reports, tag=args.tag)
    print(summary_md, flush=True)
    if args.summary_file:
        with args.summary_file.open("a", encoding="utf-8") as fh:
            fh.write(summary_md + "\n")

    if args.notes_section_out:
        args.notes_section_out.write_text(format_release_notes_section(reports), encoding="utf-8")

    flagged = [r for r in reports if r.status == "flagged"]
    pending = [r for r in reports if r.status == "pending"]
    errors = [r for r in reports if r.status == "error"]

    for r in flagged:
        detail = ", ".join(f"{eng}: {lbl}" for eng, lbl in r.flagged_vendors)
        level = "error" if args.fail_on_detection else "warning"
        print(
            f"::{level}::VirusTotal flagged {r.path.name} ({r.malicious + r.suspicious}/{r.total_engines}): "
            f"{detail} | SHA-256={r.sha256} | {r.url}",
            flush=True,
        )
    for r in pending:
        print(f"::warning::VirusTotal analysis still pending for {r.path.name}: {r.url}", flush=True)
    for r in errors:
        print(f"::error::{r.path.name}: {r.error}", flush=True)

    if args.github_output:
        analysis_pairs = ",".join(f"{r.path.name}={r.url}" for r in reports)
        with args.github_output.open("a", encoding="utf-8") as fh:
            fh.write(f"analysis={analysis_pairs}\n")
            fh.write(f"url={select_primary_url(reports)}\n")
            fh.write(f"flagged_count={len(flagged)}\n")
            fh.write(f"pending_count={len(pending)}\n")

    if errors:
        return 1
    if args.fail_on_detection and flagged:
        print(
            f"Pre-release VirusTotal gate blocked: {len(flagged)} installer(s) flagged. "
            "Review the summary above and clear false positives before publishing the draft release.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
