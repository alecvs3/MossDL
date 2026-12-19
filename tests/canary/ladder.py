"""4-stage <64 KiB assertion ladder for MossDL Sentinel Layer 3."""

from __future__ import annotations

import re
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from engine import http_client
from engine.extractor_index import DEMOTED_TO_MEDIA_PLUGINS
from engine.plugin_catalog import load_manifest
from engine.plugins import _matches_manifest
from engine.provider_sdk import declared_operations, validate_operation_envelope
from engine.reliability import has_html_prefix
from tests.canary.classifier import DEAD_FIXTURE, NEEDS_AUTH, PARSER_BROKEN, classify_failure, diff_against_cassette
from tests.canary.har_recorder import HarRecorder
from tests.canary.vcr.replay import isolated_plugin_call

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGINS_ROOT = REPO_ROOT / "plugins"
FIRST_64K_LIMIT, RESUME_START, RESUME_END = 65536, 32768, 65535

_MAGIC_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", "pdf"), (b"PK\x03\x04", "zip"), (b"PK\x05\x06", "zip-empty"), (b"Rar!\x1a\x07", "rar"),
    (b"7z\xbc\xaf\x27\x1c", "7z"), (b"\x1f\x8b\x08", "gzip"), (b"BZh", "bzip2"), (b"\xfd7zXZ\x00", "xz"),
    (b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF87a", "gif"), (b"GIF89a", "gif"),
    (b"RIFF", "riff/webp/avi"), (b"\x1aE\xdf\xa3", "matroska/webm"), (b"OggS", "ogg"), (b"fLaC", "flac"),
    (b"ID3", "mp3"), (b"MZ", "pe/exe"), (b"\x7fELF", "elf"),
)


_HLS_CONTENT_TYPES = frozenset({
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "audio/mpegurl",
    "audio/x-mpegurl",
})


def detect_magic(chunk: bytes, content_type: str = "", item_meta: dict[str, Any] | None = None) -> str:
    if item_meta and (item_meta.get("transform") == "mega-ctr" or item_meta.get("mega_key") or item_meta.get("key")):
        return "mega-ctr"
    for sig, label in _MAGIC_SIGNATURES:
        if chunk.startswith(sig):
            return label
    if chunk.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"#EXTM3U"):
        return "hls/m3u8"
    if len(chunk) >= 12 and chunk[4:8] == b"ftyp":
        return "mp4/isobmff"
    if len(chunk) >= 2 and chunk[0] == 0xFF and (chunk[1] & 0xE0) == 0xE0:
        return "mp3/aac"
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if ct in _HLS_CONTENT_TYPES and not has_html_prefix(chunk):
        return "hls/m3u8"
    if ct.startswith(("video/", "audio/", "image/", "application/")) and ct != "application/xhtml+xml":
        return f"mime:{ct}"
    if ct.startswith("text/") and not has_html_prefix(chunk):
        return f"text:{ct}"
    return "binary-stream" if any(b == 0 or b >= 0x80 for b in chunk[:256]) else "plain-bytes"


def _parse_total_size(headers: Any) -> int | None:
    if not headers:
        return None
    cr = str(headers.get("Content-Range") or headers.get("content-range") or "")
    m = re.search(r"/(\d+)\s*$", cr)
    if m:
        return int(m.group(1))
    cl = str(headers.get("Content-Length") or headers.get("content-length") or "").strip()
    return int(cl) if cl.isdigit() else None


def _read_bounded(resp: Any, limit: int) -> bytes:
    buf = bytearray()
    try:
        if hasattr(resp, "iter_content"):
            for chunk in resp.iter_content(chunk_size=min(16384, limit)):
                if chunk:
                    buf.extend(chunk[: limit - len(buf)])
                    if len(buf) >= limit:
                        break
        elif hasattr(resp, "read"):
            while len(buf) < limit:
                piece = resp.read(min(16384, limit - len(buf)))
                if not piece:
                    break
                buf.extend(piece)
    finally:
        if hasattr(resp, "close"):
            try:
                resp.close()
            except Exception:
                pass
    return bytes(buf)


@dataclass
class LadderResult:
    plugin_id: str
    bucket: str
    operation: str
    input_url: str
    status: str
    stage_reached: str
    classification: str | None = None
    reason: str = ""
    elapsed_ms: float = 0.0
    resolved_count: int = 0
    first_64k_bytes: int = 0
    magic: str = ""
    supports_ranges: bool | None = None
    no_range: bool = False
    har_path: str = ""
    cassette_diff: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id, "bucket": self.bucket, "operation": self.operation,
            "input_url": self.input_url, "status": self.status, "stage_reached": self.stage_reached,
            "classification": self.classification, "reason": self.reason, "elapsed_ms": round(self.elapsed_ms, 2),
            "resolved_count": self.resolved_count, "first_64k_bytes": self.first_64k_bytes,
            "magic": self.magic, "supports_ranges": self.supports_ranges, "no_range": self.no_range,
            "har_path": self.har_path, "cassette_diff": self.cassette_diff,
        }


def _looks_like_file_url(url: str) -> bool:
    path = urllib.parse.urlsplit(url).path
    if not path or path.endswith("/"):
        return False
    last_seg = path.rsplit("/", 1)[-1]
    stem, dot, ext = last_seg.rpartition(".")
    return bool(dot and stem and ext)


def _pick_probe_target(operation: str, result: Any) -> tuple[str | None, dict[str, str], dict[str, str], dict[str, Any]]:
    if operation == "metadata" and isinstance(result, dict):
        segments, variants = result.get("segments") or [], result.get("variants") or []
        if segments and isinstance(segments[0], dict) and segments[0].get("url"):
            return str(segments[0]["url"]), {}, {}, {"kind": result.get("kind")}
        if variants and isinstance(variants[0], str):
            return variants[0], {}, {}, {"kind": result.get("kind")}
        return None, {}, {}, {"kind": result.get("kind")}
    if isinstance(result, list):
        candidates = [
            item for item in result
            if isinstance(item, dict) and (item.get("direct_url") or item.get("source_url"))
        ]
        if not candidates:
            return None, {}, {}, {}
        chosen = candidates[0]
        if operation == "extract_links" and len(candidates) > 1:
            for item in candidates:
                candidate_url = str(item.get("direct_url") or item.get("source_url"))
                if _looks_like_file_url(candidate_url):
                    chosen = item
                    break
        meta = dict(chosen.get("metadata") or {})
        if chosen.get("crypto"):
            meta["crypto"] = chosen["crypto"]
        return (
            str(chosen.get("direct_url") or chosen.get("source_url")),
            {str(k): str(v) for k, v in (chosen.get("headers") or {}).items()},
            {str(k): str(v) for k, v in (chosen.get("cookies") or {}).items()},
            meta,
        )
    return None, {}, {}, {}


def run_plugin_ladder(
    entry: dict[str, Any],
    *,
    traces_dir: Path | None = None,
    cassettes_dir: Path | None = None,
    timeout: float = 30.0,
    force_live: bool = False,
) -> LadderResult:
    """Execute MATCH -> RESOLVE -> FIRST_64K -> RESUME_PROOF for one manifest entry."""
    t0 = time.perf_counter()
    plugin_id = str(entry["plugin_id"])
    bucket = str(entry.get("bucket") or "discovery_fallback")
    operation = str(entry.get("operation") or "resolve")
    input_url = str(entry.get("url") or "")
    live_status = str(entry.get("live_status") or "active")
    supports_ranges = entry.get("supports_ranges")
    res = LadderResult(plugin_id, bucket, operation, input_url, "FAIL", "INIT", supports_ranges=supports_ranges)

    try:
        manifest = load_manifest(PLUGINS_ROOT / plugin_id)
    except Exception as exc:
        res.classification, res.reason = PARSER_BROKEN, f"manifest load failed: {exc}"
        res.elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return res

    res.stage_reached = "MATCH"
    if not input_url or not _matches_manifest(manifest, input_url):
        res.classification, res.reason = PARSER_BROKEN, f"manifest failed to match anchor URL: {input_url!r}"
        res.elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return res

    if live_status in {NEEDS_AUTH, DEAD_FIXTURE} and not force_live:
        res.status = res.classification = live_status
        res.reason = str(entry.get("notes") or f"marked {live_status} in manifest")
        res.cassette_diff = diff_against_cassette(plugin_id, [], cassettes_dir=cassettes_dir)
        res.elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return res

    har = HarRecorder(plugin_id, traces_dir=traces_dir)
    stage = "RESOLVE"
    try:
        with har:
            with har.stage_scope("RESOLVE"):
                params = {**(entry.get("params") or {}), "url": input_url}
                raw = isolated_plugin_call(plugin_id, operation, params, clear_network_state=False)
                validate_operation_envelope(plugin_id, operation, raw, declared=declared_operations(manifest))

            if isinstance(raw, list) and not raw:
                raise ValueError(f"{operation}() returned an empty list")
            if isinstance(raw, dict) and not raw:
                raise ValueError(f"{operation}() returned an empty dict")
            res.resolved_count = len(raw) if isinstance(raw, list) else len(raw.get("segments") or raw.get("variants") or [raw])
            res.stage_reached = "RESOLVE"

            target_url, item_hdrs, item_cookies, item_meta = _pick_probe_target(operation, raw)
            if not target_url:
                if operation == "metadata":
                    res.status, res.reason = "PASS", "metadata parsed (no segment probe URL)"
                    return res
                raise ValueError(f"{operation}() returned no direct_url or source_url")
            if item_meta.get("transform") == "mega-ctr" and not (item_meta.get("mega_key") or item_meta.get("key") or item_meta.get("crypto")):
                raise ValueError("mega-ctr item missing key/crypto metadata")

            no_range_declared = (
                supports_ranges is False
                or item_meta.get("supports_ranges") is False
                or manifest.get("capabilities", {}).get("ranges") is False
            )

            stage = "FIRST_64K"
            first_headers = dict(item_hdrs)
            if not no_range_declared:
                first_headers["Range"] = f"bytes=0-{FIRST_64K_LIMIT - 1}"
            with har.stage_scope("FIRST_64K"):
                resp = http_client.request(
                    "GET", target_url, headers=first_headers,
                    cookies=item_cookies or None, timeout=timeout, stream=True,
                )
                status_64k = int(getattr(resp, "status", 0) or getattr(resp, "code", 0) or 0)
                resp_hdrs = getattr(resp, "headers", {}) or {}
                total_size = _parse_total_size(resp_hdrs)
                chunk = _read_bounded(resp, FIRST_64K_LIMIT)

            if status_64k not in (200, 206):
                raise RuntimeError(f"FIRST_64K HTTP {status_64k} from {urllib.parse.urlsplit(target_url).netloc}")
            if not chunk:
                raise RuntimeError("FIRST_64K returned empty body")
            ct = str(resp_hdrs.get("Content-Type") or resp_hdrs.get("content-type") or "").lower()
            if not entry.get("allow_html_payload") and (ct.startswith("text/html") or has_html_prefix(chunk)):
                raise RuntimeError(f"FIRST_64K returned HTML payload instead of binary (ct={ct!r})")

            res.first_64k_bytes, res.magic, res.stage_reached = len(chunk), detect_magic(chunk, ct, item_meta), "FIRST_64K"

            stage = "RESUME_PROOF"
            if no_range_declared:
                res.no_range, res.stage_reached, res.status, res.reason = True, "RESUME_PROOF", "PASS", f"ok (no_range declared; {res.magic})"
            elif total_size is not None and total_size <= 2:
                res.no_range, res.stage_reached, res.status, res.reason = True, "RESUME_PROOF", "PASS", f"ok (tiny {total_size}B fixture)"
            else:
                r_start, r_end = (1, min(total_size - 1, 1023)) if (total_size is not None and total_size <= RESUME_START) else (RESUME_START, RESUME_END)
                with har.stage_scope("RESUME_PROOF"):
                    r_resp = http_client.request(
                        "GET", target_url, headers={**item_hdrs, "Range": f"bytes={r_start}-{r_end}"},
                        cookies=item_cookies or None, timeout=timeout, stream=True,
                    )
                    r_status = int(getattr(r_resp, "status", 0) or getattr(r_resp, "code", 0) or 0)
                    r_hdrs = getattr(r_resp, "headers", {}) or {}
                    _read_bounded(r_resp, (r_end - r_start) + 1)
                has_content_range = bool(str(r_hdrs.get("Content-Range") or r_hdrs.get("content-range") or "").strip())
                if r_status == 206 or (r_status == 200 and has_content_range):
                    res.stage_reached, res.status, res.reason = "RESUME_PROOF", "PASS", f"ok ({r_status} resume; {res.magic})"
                elif r_status == 200 and (supports_ranges in (None, False) or item_meta.get("supports_ranges") is False):
                    res.no_range, res.stage_reached, res.status, res.reason = True, "RESUME_PROOF", "PASS", f"ok (200; no_range; {res.magic})"
                else:
                    raise RuntimeError(f"RESUME_PROOF expected HTTP 206, got {r_status}")
    except Exception as exc:
        cls_name, reason = classify_failure(stage=stage, exc=exc, message=str(exc), har_entries=har.entries, manifest_entry=entry)
        res.status = cls_name if cls_name in {NEEDS_AUTH, DEAD_FIXTURE} else "FAIL"
        res.classification, res.reason = cls_name, reason
    finally:
        if har.entries:
            res.har_path = str(har.save())
        res.cassette_diff = diff_against_cassette(plugin_id, har.entries, cassettes_dir=cassettes_dir)
        res.elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if plugin_id in DEMOTED_TO_MEDIA_PLUGINS and res.status == "PASS":
            res.reason = f"{res.reason} [demoted->media]"
    return res
