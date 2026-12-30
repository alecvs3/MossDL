#!/usr/bin/env python3
"""Side-by-side Python vs Rust E2E canary & VCR parity matrix for all 95 MossDL plugins.

Runs live canary URLs from `tests/canary/manifest.json` through both Python
(`engine.plugins.PluginRegistry`) and Rust (`mossdl_plugin_cli`) and writes
a structured JSON + Markdown scoreboard showing which plugins pass on both.

Usage:
    python scripts/e2e_parity_matrix.py --mode live --limit 95 --output .test-artifacts/e2e_parity_report.json
    python scripts/e2e_parity_matrix.py --mode live --only catbox,pixeldrain,modrinth,huggingface,gofile
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MANIFEST_PATH = ROOT / "tests" / "canary" / "manifest.json"
_RUST_CLI_CANDIDATES = [
    Path(r"N:\mossdl-plugins-target\debug\mossdl_plugin_cli.exe"),
    ROOT / "src-tauri" / "target" / "debug" / "mossdl_plugin_cli.exe",
]
RUST_CLI = next((p for p in _RUST_CLI_CANDIDATES if p.is_file()), _RUST_CLI_CANDIDATES[0])
NATIVE_COMPILED_PLUGINS = {"mega", "transfer.it", "transferit"}


def _has_rust_plugin(pid: str) -> bool:
    if pid in NATIVE_COMPILED_PLUGINS:
        return True
    pdir = ROOT / "plugins" / pid
    return (pdir / "recipe.jsonc").is_file() or (pdir / "plugin.js").is_file()


@dataclass
class PluginMatrixRow:
    plugin_id: str
    bucket: str
    live_status: str
    demoted_to_media: bool
    has_rust_plugin: bool
    python_live: str
    python_ms: int
    rust_live: str
    rust_ms: int
    both_live_pass: bool


def _probe_download(url: str, headers: dict[str, str] | None = None, timeout: float = 12.0) -> tuple[bool, str]:
    req_headers = {"User-Agent": "MossDL-E2E/1.0", "Range": "bytes=0-16383"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            chunk = resp.read(16384)
            return (200 <= resp.status < 300 and len(chunk) > 0), f"HTTP{resp.status}({len(chunk)}B)"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP{exc.code}"
    except Exception as exc:
        return False, f"ERR:{type(exc).__name__}"


def _run_python_one(entry: dict[str, Any], download_check: bool) -> tuple[str, int]:
    from engine.plugins import PluginRegistry

    t0 = time.monotonic()
    try:
        reg = PluginRegistry()
        items = reg.resolve(entry["url"])
        ms = int((time.monotonic() - t0) * 1000)
        if not items:
            return "EMPTY", ms
        first = items[0]
        dl = first.direct_url or first.url
        if download_check and dl:
            ok, info = _probe_download(dl, dict(first.headers or {}))
            return (f"PASS({len(items)},{info})" if ok else f"RESOLVE_OK_DL_FAIL({info})"), ms
        return f"PASS({len(items)})", ms
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        name = type(exc).__name__
        if name in ("NeedsUser", "NeedsCaptcha"):
            return f"GATE:{name}", ms
        return f"FAIL:{name}", ms


def _run_rust_one(entry: dict[str, Any], download_check: bool) -> tuple[str, int]:
    pid = entry["plugin_id"]
    if not _has_rust_plugin(pid):
        return "NOT_MIGRATED", 0
    if not RUST_CLI.is_file():
        return "NO_CLI_BIN", 0

    cmd = [str(RUST_CLI), "resolve", pid, entry["url"], "--plugins-dir", str(ROOT / "plugins")]
    if download_check:
        cmd.append("--download-check")
    t0 = time.monotonic()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
        ms = int((time.monotonic() - t0) * 1000)
        if proc.returncode == 0:
            try:
                data = json.loads(proc.stdout)
                items = (data.get("outcome") or {}).get("items") or []
                return f"PASS({len(items)})", ms
            except Exception:
                return "PASS", ms
        try:
            data = json.loads(proc.stdout)
            out = data.get("outcome") or {}
            kind = out.get("outcome", "fail")
            if kind in ("needs_captcha", "needs_user"):
                return f"GATE:{kind}", ms
            return f"FAIL:{kind}", ms
        except Exception:
            return f"FAIL:exit_{proc.returncode}", ms
    except subprocess.TimeoutExpired:
        return "FAIL:timeout", int((time.monotonic() - t0) * 1000)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Python vs Rust E2E canary parity matrix")
    parser.add_argument("--only", help="Comma-separated plugin IDs")
    parser.add_argument("--download-check", action="store_true", help="Also range-probe resolved direct_url")
    parser.add_argument("--workers", type=int, default=6, help="Concurrent workers")
    parser.add_argument("--output", type=Path, help="Output JSON report path")
    parser.add_argument("--markdown", type=Path, help="Output Markdown table path")
    parser.add_argument("--rust-only-migrated", action="store_true", help="Only run plugins that have recipe.jsonc or plugin.js")
    args = parser.parse_args(argv)

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    entries = manifest["plugins"]
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        entries = [e for e in entries if e["plugin_id"] in wanted]
    if args.rust_only_migrated:
        entries = [e for e in entries if _has_rust_plugin(e["plugin_id"])]

    def _eval(entry: dict[str, Any]) -> PluginMatrixRow:
        pid = entry["plugin_id"]
        has_rust = _has_rust_plugin(pid)
        if entry.get("live_status") != "active":
            return PluginMatrixRow(
                plugin_id=pid,
                bucket=entry.get("bucket", ""),
                live_status=entry.get("live_status", "unknown"),
                demoted_to_media=bool(entry.get("demoted_to_media")),
                has_rust_plugin=has_rust,
                python_live="SKIP_DEAD",
                python_ms=0,
                rust_live="SKIP_DEAD" if has_rust else "NOT_MIGRATED",
                rust_ms=0,
                both_live_pass=False,
            )
        py_res, py_ms = _run_python_one(entry, args.download_check)
        rs_res, rs_ms = _run_rust_one(entry, args.download_check)
        both = py_res.startswith("PASS") and rs_res.startswith("PASS")
        return PluginMatrixRow(
            plugin_id=pid,
            bucket=entry.get("bucket", ""),
            live_status=entry.get("live_status", ""),
            demoted_to_media=bool(entry.get("demoted_to_media")),
            has_rust_plugin=has_rust,
            python_live=py_res,
            python_ms=py_ms,
            rust_live=rs_res,
            rust_ms=rs_ms,
            both_live_pass=both,
        )

    rows: list[PluginMatrixRow] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for row in pool.map(_eval, entries):
            rows.append(row)
            print(
                f"{row.plugin_id:20s} | py={row.python_live:24s} ({row.python_ms:5d}ms) | "
                f"rs={row.rust_live:18s} ({row.rust_ms:5d}ms) | both={'YES' if row.both_live_pass else '-'}"
            )

    py_pass = sum(1 for r in rows if r.python_live.startswith("PASS"))
    rs_pass = sum(1 for r in rows if r.rust_live.startswith("PASS"))
    both_pass = sum(1 for r in rows if r.both_live_pass)
    migrated = sum(1 for r in rows if r.has_rust_plugin)
    print(
        f"\nSUMMARY: total={len(rows)} migrated={migrated} "
        f"python_pass={py_pass} rust_pass={rs_pass} both_pass={both_pass}"
    )

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(
                {
                    "summary": {
                        "total": len(rows),
                        "migrated": migrated,
                        "python_pass": py_pass,
                        "rust_pass": rs_pass,
                        "both_pass": both_pass,
                    },
                    "rows": [asdict(r) for r in rows],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "# MossDL Python vs Rust Live E2E Parity Matrix",
            "",
            f"- **Total evaluated:** {len(rows)} | **Migrated to Rust:** {migrated} | **Python Pass:** {py_pass} | **Rust Pass:** {rs_pass} | **Both Pass:** {both_pass}",
            "",
            "| Plugin | Bucket | Python Live | Py ms | Rust Live | Rs ms | Both Pass |",
            "| :--- | :--- | :--- | ---: | :--- | ---: | :---: |",
        ]
        for r in rows:
            lines.append(
                f"| `{r.plugin_id}` | {r.bucket} | `{r.python_live}` | {r.python_ms} | `{r.rust_live}` | {r.rust_ms} | {'YES' if r.both_live_pass else '-'} |"
            )
        args.markdown.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
