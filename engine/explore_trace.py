"""Dev-only temporary Explore lifecycle trace recorder.

Records step-by-step HTML snapshots, candidate/element decisions, and outcomes
for Explore crawls and button-follower runs so bugs can be replayed offline
against MossDL's exact parser, ranker, and follower without hitting live sites.

Strictly disabled in release/production builds: active only when running in a
`-dev` data directory, with `TRANSFER_DEV_RELOAD=1`, or explicit
`MOSSDL_EXPLORE_TRACE=1` (and always disabled when `MOSSDL_EXPLORE_TRACE=0`).
"""
from __future__ import annotations

import datetime
import json
import os
import re
import secrets
import shutil
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

MAX_TRACES = 20
MAX_HTML_BYTES = 2 * 1024 * 1024  # 2 MiB cap per saved HTML step
STALE_SESSION_SECONDS = 2 * 3600  # prune prior-session traces older than 2h on startup

_STATE_LOCK = threading.Lock()
_CONFIGURED_DATA_DIR: Path | None = None
_SESSION_TAG: str = f"p{os.getpid()}"

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_PASSWORD_INPUT_VALUE_RE = re.compile(
    r'(<input\b[^>]*\btype\s*=\s*["\']?password["\']?[^>]*\bvalue\s*=\s*)(["\'])[^"\']*\2',
    re.I,
)


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _redact_url(raw: str) -> str:
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return raw[:160]
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    path = parts.path or ""
    query = "?<redacted>" if parts.query else ""
    return f"{parts.scheme}://{host}{port}{path}{query}" if parts.scheme else f"{path}{query}"


def _sanitize_html(html: str) -> bytes:
    if not html:
        return b""
    cleaned = _PASSWORD_INPUT_VALUE_RE.sub(r'\1\2[REDACTED]\2', html)
    raw = cleaned.encode("utf-8", errors="replace")
    if len(raw) <= MAX_HTML_BYTES:
        return raw
    marker = b"\n<!-- [MOSSDL_EXPLORE_TRACE: truncated at 2 MiB] -->\n"
    return raw[: MAX_HTML_BYTES - len(marker)] + marker


def _slug_host(url: str) -> str:
    try:
        host = (urllib.parse.urlsplit(url).hostname or "page").lower()
    except ValueError:
        host = "page"
    host = host.removeprefix("www.")
    slug = _SLUG_RE.sub("-", host).strip("-")
    return (slug or "page")[:32]


def _default_dev_trace_root() -> Path | None:
    override = os.environ.get("MOSSDL_EXPLORE_TRACE_DIR", "").strip()
    if override:
        return Path(override)
    with _STATE_LOCK:
        data_dir = _CONFIGURED_DATA_DIR
    if data_dir is not None:
        return data_dir / "logs" / "explore_traces"
    return None


def is_enabled() -> bool:
    flag = os.environ.get("MOSSDL_EXPLORE_TRACE", "").strip().lower()
    if flag in {"0", "false", "off", "no"}:
        return False
    if flag in {"1", "true", "on", "yes"}:
        return _default_dev_trace_root() is not None
    if os.environ.get("MOSSDL_EXPLORE_TRACE_DIR", "").strip():
        return True
    if os.environ.get("TRANSFER_DEV_RELOAD", "").strip() == "1":
        return _default_dev_trace_root() is not None
    with _STATE_LOCK:
        data_dir = _CONFIGURED_DATA_DIR
    return data_dir is not None and data_dir.name.lower().endswith("-dev")


def trace_root() -> Path | None:
    return _default_dev_trace_root() if is_enabled() else None


def configure(data_dir: Path | str | None) -> None:
    """Bind the dev data_dir and prune stale prior-session traces on startup."""
    global _CONFIGURED_DATA_DIR
    with _STATE_LOCK:
        _CONFIGURED_DATA_DIR = Path(data_dir) if data_dir else None
    if is_enabled():
        prune_traces(prune_stale_sessions=True)


def prune_traces(*, prune_stale_sessions: bool = False, max_traces: int = MAX_TRACES) -> int:
    """Delete old or excess temporary trace directories."""
    root = _default_dev_trace_root()
    if root is None or not root.is_dir():
        return 0
    now = time.time()
    dirs = [p for p in root.iterdir() if p.is_dir()]
    dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    removed = 0
    kept: list[Path] = []
    for d in dirs:
        try:
            age = now - d.stat().st_mtime
        except OSError:
            continue
        if prune_stale_sessions and age > STALE_SESSION_SECONDS:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
        else:
            kept.append(d)
    for extra in kept[max_traces:]:
        shutil.rmtree(extra, ignore_errors=True)
        removed += 1
    return removed


def clear_all_traces(root: Path | None = None) -> int:
    """Remove all temporary Explore traces in `root` (or the active dev trace root)."""
    target = root or _default_dev_trace_root()
    if target is None or not target.is_dir():
        return 0
    removed = 0
    for child in list(target.iterdir()):
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
        else:
            try:
                child.unlink()
                removed += 1
            except OSError:
                pass
    return removed


class ExploreTraceSession:
    """Incremental writer for one Explore crawl or button-follow lifecycle."""

    def __init__(self, kind: str, start_url: str, *, extra: dict[str, Any] | None = None) -> None:
        self.kind = kind
        self.start_url = start_url
        self.enabled = is_enabled()
        self.trace_dir: Path | None = None
        self.trace_id: str = ""
        self._steps: list[dict[str, Any]] = []
        self._started_at = _utc_now()
        self._finished = False
        self._extra = dict(extra or {})

        if not self.enabled:
            return
        root = _default_dev_trace_root()
        if root is None:
            self.enabled = False
            return
        try:
            root.mkdir(parents=True, exist_ok=True)
            prune_traces(max_traces=max(1, MAX_TRACES - 1))
            ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
            self.trace_id = f"{ts}_{kind}_{_slug_host(start_url)}_{secrets.token_hex(3)}"
            self.trace_dir = root / self.trace_id
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            self._write_manifest(outcome="in_progress")
        except Exception:
            self.enabled = False
            self.trace_dir = None

    def record_step(
        self,
        stage: str,
        *,
        url: str = "",
        title: str = "",
        html: str | None = None,
        elements: list[dict[str, Any]] | None = None,
        candidates: list[dict[str, Any]] | None = None,
        selected: dict[str, Any] | None = None,
        rejected: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        if not self.enabled or self.trace_dir is None:
            return
        idx = len(self._steps)
        safe_stage = _SLUG_RE.sub("_", (stage or "step").lower()).strip("_")[:28] or "step"
        entry: dict[str, Any] = {
            "step": idx,
            "timestamp": _utc_now(),
            "stage": stage,
            "url": _redact_url(url),
            "title": (title or "")[:140],
        }
        if meta:
            entry["meta"] = meta
        if selected is not None:
            entry["selected"] = {
                k: (_redact_url(str(v)) if k in {"href", "url", "target_url"} and v else v)
                for k, v in selected.items()
                if k in {"index", "tag", "text", "href", "url", "id", "classes", "score", "reason", "strategy"}
            }
        if rejected is not None:
            entry["rejected_count"] = len(rejected)
            entry["rejected_sample"] = [
                {
                    k: (_redact_url(str(v)) if k in {"url", "href"} and v else v)
                    for k, v in r.items()
                    if k in {"tag", "text", "url", "reason", "score"}
                }
                for r in rejected[:20]
            ]

        try:
            if html:
                html_name = f"step_{idx:02d}_{safe_stage}.html"
                raw = _sanitize_html(html)
                (self.trace_dir / html_name).write_bytes(raw)
                entry["html_file"] = html_name
                entry["html_bytes"] = len(raw)
            if elements is not None:
                el_name = f"step_{idx:02d}_{safe_stage}_elements.json"
                compact = [
                    {
                        k: (_redact_url(str(v)) if k in {"target_url", "source_url"} and v else v)
                        for k, v in e.items()
                        if k != "form_data"
                    }
                    for e in elements[:250]
                ]
                (self.trace_dir / el_name).write_text(json.dumps(compact, ensure_ascii=False, indent=2), encoding="utf-8")
                entry["elements_file"] = el_name
                entry["elements_count"] = len(elements)
            if candidates is not None:
                cand_name = f"step_{idx:02d}_{safe_stage}_candidates.json"
                (self.trace_dir / cand_name).write_text(json.dumps(candidates[:200], ensure_ascii=False, indent=2), encoding="utf-8")
                entry["candidates_file"] = cand_name
                entry["candidates_count"] = len(candidates)
            self._steps.append(entry)
            self._write_manifest(outcome="in_progress")
        except Exception:
            pass

    def finish(self, *, outcome: str, final_url: str = "", summary: dict[str, Any] | None = None) -> None:
        if not self.enabled or self.trace_dir is None or self._finished:
            return
        self._finished = True
        try:
            self._write_manifest(outcome=outcome, final_url=final_url, summary=summary)
        except Exception:
            pass

    def _write_manifest(
        self,
        *,
        outcome: str,
        final_url: str = "",
        summary: dict[str, Any] | None = None,
    ) -> None:
        if self.trace_dir is None:
            return
        payload = {
            "schema_version": 1,
            "trace_id": self.trace_id,
            "session_tag": _SESSION_TAG,
            "kind": self.kind,
            "started_at": self._started_at,
            "finished_at": _utc_now() if self._finished else None,
            "start_url": _redact_url(self.start_url),
            "final_url": _redact_url(final_url or self.start_url),
            "outcome": outcome,
            "extra": self._extra,
            "summary": summary or {},
            "steps": self._steps,
        }
        tmp = self.trace_dir / "trace.json.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.trace_dir / "trace.json")
