"""Offline snapshot recorder for Explore v2 corpus pages.

Saves and loads gzip-compressed HTML alongside HTTP headers, extracted
CleanedElement dicts, and ranked candidate fixtures so offline feature
extraction and model training run in seconds without network I/O.
"""
from __future__ import annotations

import gzip
import json
import re
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_SNAPSHOTS_DIR = Path(__file__).resolve().parent / "snapshots"
_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _safe_stem(site_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", (site_id or "").strip()).strip("._")
    if not cleaned:
        raise ValueError("site_id must contain at least one alphanumeric character")
    return cleaned


@dataclass
class PageSnapshot:
    site_id: str
    url: str
    final_url: str
    status: int
    headers: dict[str, str]
    html: str
    elements: list[dict[str, Any]] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    recorded_at: float = field(default_factory=time.time)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def domain(self) -> str:
        return (urllib.parse.urlsplit(self.final_url or self.url).hostname or "").lower().removeprefix("www.")

    def to_meta_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "site_id": self.site_id,
            "url": self.url,
            "final_url": self.final_url,
            "domain": self.domain,
            "status": self.status,
            "headers": dict(self.headers),
            "elements": list(self.elements),
            "candidates": list(self.candidates),
            "recorded_at": self.recorded_at,
            "extra": dict(self.extra),
        }

    @classmethod
    def from_parts(cls, meta: dict[str, Any], html: str) -> "PageSnapshot":
        return cls(
            site_id=str(meta["site_id"]),
            url=str(meta["url"]),
            final_url=str(meta.get("final_url") or meta["url"]),
            status=int(meta.get("status", 200)),
            headers={str(k).lower(): str(v) for k, v in (meta.get("headers") or {}).items()},
            html=html,
            elements=list(meta.get("elements") or []),
            candidates=list(meta.get("candidates") or []),
            recorded_at=float(meta.get("recorded_at") or 0.0),
            extra=dict(meta.get("extra") or {}),
        )


def extract_elements_and_candidates(html: str, page_url: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Run Explore's HTML cleaner and link ranker offline on an HTML string."""
    from engine.explore_orchestrator import _parse_html, rank_page_links

    cleaner = _parse_html(html, page_url)
    raw_elements = getattr(cleaner, "elements", None) or []
    elements = [
        el.to_dict() if hasattr(el, "to_dict") else dict(el)
        for el in raw_elements
    ]
    rows, _multipart_count = rank_page_links(cleaner, html, page_url, contextual=True)
    candidates = [
        {
            "id": r.id,
            "tag": r.tag,
            "text": r.text,
            "target_url": r.target_url,
            "host": r.host,
            "method": r.method,
            "score": r.score,
            "category": r.category,
            "is_best": bool(getattr(r, "is_best", False)),
            "is_chrome": bool(getattr(r, "is_chrome", False)),
            "followable": bool(getattr(r, "followable", True)),
            "is_shortlink": bool(getattr(r, "is_shortlink", False)),
            "is_multipart": bool(getattr(r, "is_multipart", False)),
            "payload_role": str(getattr(r, "payload_role", "") or ""),
            "file_kind": str(getattr(r, "file_kind", "") or ""),
        }
        for r in rows
    ]
    return elements, candidates


class SnapshotRecorder:
    """Persists and loads compressed HTML + JSON element/candidate fixtures."""

    def __init__(self, root_dir: Path | str = DEFAULT_SNAPSHOTS_DIR) -> None:
        self.root_dir = Path(root_dir)

    def _paths(self, site_id: str) -> tuple[Path, Path]:
        stem = _safe_stem(site_id)
        return self.root_dir / f"{stem}.html.gz", self.root_dir / f"{stem}.meta.json"

    def exists(self, site_id: str) -> bool:
        html_path, meta_path = self._paths(site_id)
        return html_path.is_file() and meta_path.is_file()

    def list_ids(self) -> list[str]:
        if not self.root_dir.is_dir():
            return []
        ids: list[str] = []
        for meta_path in sorted(self.root_dir.glob("*.meta.json")):
            stem = meta_path.name[: -len(".meta.json")]
            if (self.root_dir / f"{stem}.html.gz").is_file():
                ids.append(stem)
        return ids

    def save(self, snapshot: PageSnapshot) -> Path:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        html_path, meta_path = self._paths(snapshot.site_id)
        with gzip.open(html_path, "wb", compresslevel=6) as fh:
            fh.write(snapshot.html.encode("utf-8"))
        meta_path.write_text(
            json.dumps(snapshot.to_meta_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return meta_path

    def save_explore_result(self, entry: Any, result: dict[str, Any]) -> Path:
        """Legacy trusted local fixtures only. Live collection uses AttemptLedger."""
        self.root_dir.mkdir(parents=True, exist_ok=True)
        stem = _safe_stem(str(getattr(entry, "id", "site")))
        path = self.root_dir / f"{stem}.{uuid.uuid4().hex}.explore.json"
        payload = {
            "site_id": str(getattr(entry, "id", "")),
            "split": str(getattr(entry, "split", "")),
            "domain": str(getattr(entry, "domain", "")),
            "url": str(getattr(entry, "url", "")),
            "archetype": str(getattr(entry, "archetype", "")),
            "expected_outcome": str(getattr(entry, "expected_outcome", "")),
            "expected_terminal_host": getattr(entry, "expected_terminal_host", None),
            "title": str(result.get("title") or ""),
            "tier_used": str(result.get("tier_used") or ""),
            "gated": bool(result.get("gated", False)),
            "elements": list(result.get("elements") or []),
        }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return path

    def load(self, site_id: str) -> PageSnapshot:
        html_path, meta_path = self._paths(site_id)
        if not html_path.is_file() or not meta_path.is_file():
            raise FileNotFoundError(f"Snapshot not found for site_id='{site_id}' in {self.root_dir}")
        with gzip.open(html_path, "rb") as fh:
            html = fh.read().decode("utf-8", errors="replace")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return PageSnapshot.from_parts(meta, html)

    def record_from_html(
        self,
        site_id: str,
        url: str,
        html: str,
        *,
        headers: dict[str, str] | None = None,
        status: int = 200,
        final_url: str | None = None,
        extract_elements: bool = True,
        extra: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> PageSnapshot:
        resolved_url = final_url or url
        elements: list[dict[str, Any]] = []
        candidates: list[dict[str, Any]] = []
        if extract_elements and html.strip():
            elements, candidates = extract_elements_and_candidates(html, resolved_url)

        norm_headers = {str(k).lower(): str(v) for k, v in (headers or {"content-type": "text/html; charset=utf-8"}).items()}
        snap = PageSnapshot(
            site_id=site_id,
            url=url,
            final_url=resolved_url,
            status=status,
            headers=norm_headers,
            html=html,
            elements=elements,
            candidates=candidates,
            extra=dict(extra or {}),
        )
        if persist:
            self.save(snap)
        return snap

    def record_live(
        self,
        site_id: str,
        url: str,
        *,
        timeout: float = 12.0,
        extract_elements: bool = True,
    ) -> PageSnapshot:
        from benchmark.harness.explore_eval import _fetch_step, _new_session

        session = _new_session()
        step = _fetch_step(url, timeout=timeout, session=session)
        html = (step.get("body") or b"").decode("utf-8", errors="replace")
        return self.record_from_html(
            site_id=site_id,
            url=url,
            html=html,
            headers=step.get("headers") or {},
            status=int(step.get("status") or 0),
            final_url=str(step.get("final_url") or url),
            extract_elements=extract_elements,
            extra={"is_file": bool(step.get("is_file")), "filename": str(step.get("filename") or "")},
            persist=True,
        )


def generate_synthetic_snapshot(
    site_id: str,
    url: str,
    *,
    tier: str = "normal",
    archetype: str = "official_installer",
    terminal_host: str | None = None,
    filename: str = "release-v1.0-win64.exe",
    include_ads: bool = True,
    extract_elements: bool = True,
) -> PageSnapshot:
    """Build a deterministic synthetic PageSnapshot fixture for unit tests and offline pipelines."""
    parsed = urllib.parse.urlsplit(url)
    origin = f"{parsed.scheme or 'https'}://{parsed.netloc or 'example.org'}"
    ad_block = (
        '<aside class="ad-banner"><a href="https://ads.example.net/click?dl=1" class="btn-ad">'
        "Download Free Driver Updater Now</a></aside>"
        if include_ads
        else ""
    )

    if tier == "hard_chain" and terminal_host:
        target = f"https://{terminal_host}/file/abc123/{filename}"
        body_inner = (
            f"<h1>Mirror Hub — {filename}</h1>"
            f'<div class="download-mirrors">'
            f'<a id="primary-mirror" class="download-btn primary" href="{target}">'
            f"Download via {terminal_host} (142 MB)</a>"
            f'<form method="POST" action="{origin}/dl/token" class="countdown-form">'
            f'<input type="hidden" name="op" value="download2"/>'
            f'<input type="hidden" name="id" value="abc123"/>'
            f'<button type="submit">Create Download Link</button></form>'
            f"</div>"
        )
    else:
        target = f"{origin}/releases/{filename}"
        body_inner = (
            f"<h1>Official Release — {filename}</h1>"
            f'<main class="release-card">'
            f'<a id="official-dl" class="btn-download" href="{target}">'
            f"Download {filename} (64-bit Windows)</a>"
            f'<a href="{origin}/docs">Documentation</a>'
            f"</main>"
        )

    html = (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{site_id} Download</title></head><body>"
        f"<nav><a href='{origin}/'>Home</a><a href='{origin}/login'>Login</a></nav>"
        f"{ad_block}{body_inner}</body></html>"
    )
    elements: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    if extract_elements:
        elements, candidates = extract_elements_and_candidates(html, url)

    return PageSnapshot(
        site_id=site_id,
        url=url,
        final_url=url,
        status=200,
        headers={"content-type": "text/html; charset=utf-8", "x-fixture": "synthetic"},
        html=html,
        elements=elements,
        candidates=candidates,
        extra={"synthetic": True, "tier": tier, "archetype": archetype, "terminal_host": terminal_host},
    )
