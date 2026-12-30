#!/usr/bin/env python3
"""Automated E2E test-file seeder & SHA-256 round-trip verifier for MossDL plugins.

Uploads a deterministic 64 KiB binary payload (or 4 KiB PNG for image hosts)
to tokenless anonymous file hosters, resolves the resulting live share URL
through MossDL (Python or Rust), downloads the bytes, and asserts an exact
SHA-256 match.

Usage:
    python scripts/e2e_seed_and_verify.py --list
    python scripts/e2e_seed_and_verify.py --tier1 --dry-run
    python scripts/e2e_seed_and_verify.py --host catbox --host pixeldrain
    python scripts/e2e_seed_and_verify.py --tier1 --output .test-artifacts/e2e_seed_report.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid
import zlib
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

USER_AGENT = "MossDL-E2E-Seeder/1.0"


def make_deterministic_payload(size: int = 65536, seed: str = "mossdl-e2e") -> tuple[bytes, str]:
    """Build a deterministic binary payload and return (bytes, sha256_hex)."""
    buf = bytearray()
    counter = 0
    while len(buf) < size:
        block = hashlib.sha256(f"{seed}:{counter}".encode("utf-8")).digest()
        buf.extend(block)
        counter += 1
    data = bytes(buf[:size])
    return data, hashlib.sha256(data).hexdigest()


def make_minimal_png(width: int = 16, height: int = 16) -> tuple[bytes, str]:
    """Generate a valid minimal RGB PNG without external dependencies."""
    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    raw_rows = b"".join(
        b"\x00" + bytes((x * 16 % 256, y * 16 % 256, (x + y) * 8 % 256) for x in range(width) for _ in ())
        for y in range(height)
    )
    # Build proper RGB scanlines
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            rows.extend(((x * 15) & 0xFF, (y * 15) & 0xFF, ((x + y) * 7) & 0xFF))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(rows)))
        + _chunk(b"IEND", b"")
    )
    return png, hashlib.sha256(png).hexdigest()


def _multipart_body(
    fields: dict[str, str],
    file_field: str,
    filename: str,
    content: bytes,
    content_type: str = "application/octet-stream",
) -> tuple[bytes, str]:
    boundary = f"----MossDLBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for key, val in fields.items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
            f"{val}\r\n".encode("utf-8")
        )
    parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        + content
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _http_request(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, str], bytes]:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp else b""
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, body


def _upload_catbox_litterbox(filename: str, data: bytes) -> str:
    body, ctype = _multipart_body(
        {"reqtype": "fileupload", "time": "1h"},
        "fileToUpload",
        filename,
        data,
    )
    status, _, raw = _http_request(
        "https://litterbox.catbox.moe/resources/internals/api.php",
        method="POST",
        data=body,
        headers={"Content-Type": ctype},
    )
    text = raw.decode("utf-8", errors="replace").strip()
    if status != 200 or not text.startswith("https://"):
        raise RuntimeError(f"litterbox upload failed: HTTP {status}")
    return text


def _upload_pixeldrain(filename: str, data: bytes) -> str:
    status, _, raw = _http_request(
        f"https://pixeldrain.com/api/file/{filename}",
        method="PUT",
        data=data,
        headers={"Content-Type": "application/octet-stream"},
    )
    payload = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    file_id = payload.get("id")
    if status not in (200, 201) or not file_id:
        raise RuntimeError(f"pixeldrain upload failed: HTTP {status}")
    return f"https://pixeldrain.com/u/{file_id}"


def _upload_gofile(filename: str, data: bytes) -> str:
    body, ctype = _multipart_body({}, "file", filename, data)
    status, _, raw = _http_request(
        "https://upload.gofile.io/uploadfile",
        method="POST",
        data=body,
        headers={"Content-Type": ctype},
    )
    payload = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    page = (payload.get("data") or {}).get("downloadPage")
    if status != 200 or not page:
        raise RuntimeError(f"gofile upload failed: HTTP {status}")
    return str(page)


def _upload_buzzheavier(filename: str, data: bytes) -> str:
    status, _, raw = _http_request(
        f"https://w.buzzheavier.com/{filename}",
        method="PUT",
        data=data,
        headers={"Content-Type": "application/octet-stream"},
    )
    payload = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    file_id = (payload.get("data") or {}).get("id")
    if status not in (200, 201) or not file_id:
        raise RuntimeError(f"buzzheavier upload failed: HTTP {status}")
    return f"https://buzzheavier.com/{file_id}"


def _upload_fileditch(filename: str, data: bytes) -> str:
    body, ctype = _multipart_body({}, "files[]", filename, data)
    status, _, raw = _http_request(
        "https://up1.fileditch.com/upload.php",
        method="POST",
        data=body,
        headers={"Content-Type": ctype},
    )
    payload = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    files = payload.get("files") or []
    url = files[0].get("url") if files else None
    if status != 200 or not url:
        raise RuntimeError(f"fileditch upload failed: HTTP {status}")
    return str(url)


def _upload_krakenfiles(filename: str, data: bytes) -> str:
    status, _, raw = _http_request("https://krakenfiles.com/api/server/available")
    srv = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    srv_data = srv.get("data") or {}
    upload_url = srv_data.get("url")
    token = srv_data.get("serverAccessToken")
    if status != 200 or not upload_url or not token:
        raise RuntimeError(f"krakenfiles server lookup failed: HTTP {status}")
    body, ctype = _multipart_body({"serverAccessToken": str(token)}, "file", filename, data)
    up_status, _, up_raw = _http_request(
        str(upload_url),
        method="POST",
        data=body,
        headers={"Content-Type": ctype},
    )
    up_payload = json.loads(up_raw.decode("utf-8", errors="replace") or "{}")
    page_url = (up_payload.get("data") or {}).get("url")
    if up_status != 200 or not page_url:
        raise RuntimeError(f"krakenfiles upload failed: HTTP {up_status}")
    return str(page_url)


def _upload_pixhost(filename: str, data: bytes) -> str:
    body, ctype = _multipart_body(
        {"content_type": "0"},
        "img",
        filename,
        data,
        content_type="image/png",
    )
    status, _, raw = _http_request(
        "https://api.pixhost.to/images",
        method="POST",
        data=body,
        headers={"Content-Type": ctype, "Accept": "application/json"},
    )
    payload = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    show_url = payload.get("show_url")
    if status != 200 or not show_url:
        raise RuntimeError(f"pixhost upload failed: HTTP {status}")
    return str(show_url)


@dataclass(frozen=True)
class SeederSpec:
    plugin_id: str
    tier: int
    payload_kind: str  # "bin" | "png"
    uploader: Callable[[str, bytes], str]
    notes: str


SEEDERS: dict[str, SeederSpec] = {
    "catbox": SeederSpec("catbox", 1, "bin", _upload_catbox_litterbox, "Litterbox 1h auto-expiring upload"),
    "pixeldrain": SeederSpec("pixeldrain", 1, "bin", _upload_pixeldrain, "Anonymous PUT /api/file/{name}"),
    "gofile": SeederSpec("gofile", 1, "bin", _upload_gofile, "Guest multipart upload"),
    "buzzheavier": SeederSpec("buzzheavier", 1, "bin", _upload_buzzheavier, "Anonymous PUT w.buzzheavier.com"),
    "fileditch": SeederSpec("fileditch", 1, "bin", _upload_fileditch, "Anonymous multipart upload"),
    "krakenfiles": SeederSpec("krakenfiles", 1, "bin", _upload_krakenfiles, "2-step serverAccessToken upload"),
    "pixhost": SeederSpec("pixhost", 1, "png", _upload_pixhost, "Anonymous SFW PNG upload"),
}


@dataclass
class SeederResult:
    plugin_id: str
    status: str  # "passed" | "failed" | "dry_run"
    elapsed_ms: int
    uploaded_bytes: int
    downloaded_bytes: int
    sha256_match: bool
    resolved_count: int
    error_category: str | None = None


def verify_plugin_roundtrip(spec: SeederSpec, *, dry_run: bool = False) -> SeederResult:
    """Upload deterministic payload, resolve via MossDL, download, verify SHA-256."""
    t0 = time.monotonic()
    if spec.payload_kind == "png":
        payload, expected_sha = make_minimal_png()
        filename = f"mossdl_e2e_{uuid.uuid4().hex[:8]}.png"
    else:
        payload, expected_sha = make_deterministic_payload(65536)
        filename = f"mossdl_e2e_{uuid.uuid4().hex[:8]}.bin"

    if dry_run:
        return SeederResult(
            plugin_id=spec.plugin_id,
            status="dry_run",
            elapsed_ms=int((time.monotonic() - t0) * 1000),
            uploaded_bytes=len(payload),
            downloaded_bytes=0,
            sha256_match=False,
            resolved_count=0,
        )

    try:
        from engine.plugins import PluginRegistry

        share_url = spec.uploader(filename, payload)
        mgr = PluginRegistry()
        items = mgr.resolve(share_url)
        if not items:
            raise RuntimeError("resolver returned 0 items")
        first = items[0]
        direct_url = first.direct_url or first.url
        if not direct_url:
            raise RuntimeError("resolved item has no direct_url")
        headers = dict(first.headers or {})
        dl_status, _, dl_bytes = _http_request(direct_url, headers=headers, timeout=45.0)
        if dl_status not in (200, 206):
            raise RuntimeError(f"download returned HTTP {dl_status}")
        actual_sha = hashlib.sha256(dl_bytes).hexdigest()
        matched = actual_sha == expected_sha
        return SeederResult(
            plugin_id=spec.plugin_id,
            status="passed" if matched else "failed",
            elapsed_ms=int((time.monotonic() - t0) * 1000),
            uploaded_bytes=len(payload),
            downloaded_bytes=len(dl_bytes),
            sha256_match=matched,
            resolved_count=len(items),
            error_category=None if matched else "sha256_mismatch",
        )
    except Exception as exc:
        return SeederResult(
            plugin_id=spec.plugin_id,
            status="failed",
            elapsed_ms=int((time.monotonic() - t0) * 1000),
            uploaded_bytes=len(payload),
            downloaded_bytes=0,
            sha256_match=False,
            resolved_count=0,
            error_category=f"{type(exc).__name__}: {str(exc)[:120]}",
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ephemeral SHA-256 round-trip E2E seeder for MossDL plugins")
    parser.add_argument("--list", action="store_true", help="List configured anonymous upload seeders")
    parser.add_argument("--tier1", action="store_true", help="Run all Tier-1 verified tokenless upload seeders")
    parser.add_argument("--host", action="append", default=[], help="Specific plugin_id to seed & verify")
    parser.add_argument("--dry-run", action="store_true", help="Generate payloads and validate specs without network calls")
    parser.add_argument("--output", type=Path, help="Optional path to write redacted JSON report")
    args = parser.parse_args(argv)

    if args.list:
        for pid, spec in sorted(SEEDERS.items()):
            print(f"{pid:14s} tier={spec.tier} kind={spec.payload_kind:3s}  {spec.notes}")
        return 0

    selected: list[SeederSpec] = []
    if args.host:
        for pid in args.host:
            if pid not in SEEDERS:
                print(f"Unknown seeder host: {pid}", file=sys.stderr)
                return 2
            selected.append(SEEDERS[pid])
    elif args.tier1:
        selected = [s for s in SEEDERS.values() if s.tier == 1]
    else:
        parser.print_help()
        return 0

    results = [verify_plugin_roundtrip(spec, dry_run=args.dry_run) for spec in selected]
    for r in results:
        print(
            f"[{r.status.upper():7s}] {r.plugin_id:14s} "
            f"up={r.uploaded_bytes}B down={r.downloaded_bytes}B "
            f"sha256={r.sha256_match} items={r.resolved_count} ({r.elapsed_ms}ms)"
            + (f" err={r.error_category}" if r.error_category else "")
        )

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps({"results": [asdict(r) for r in results]}, indent=2),
            encoding="utf-8",
        )

    return 0 if all(r.status in ("passed", "dry_run") for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
