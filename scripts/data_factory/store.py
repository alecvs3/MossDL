"""Bundle Lake v2 storage, structural URL sanitization, DOM SimHash, and SQLite WAL index."""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import re
import sqlite3
import time
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import DEFAULT_FACTORY_DIR, PAGE_STATES, SCHEMA_VERSION

_PASSWORD_VAL_RE = re.compile(
    r'(<input\b[^>]*\btype\s*=\s*["\']?password["\']?[^>]*\bvalue\s*=\s*)(["\'])[^"\']*\2',
    re.I,
)
_TAG_TOKEN_RE = re.compile(r"<(/?[a-z][a-z0-9]{0,15})\b([^>]*)>", re.I)
_CLASS_ATTR_RE = re.compile(r'\bclass\s*=\s*["\']([^"\']{1,120})["\']', re.I)
_ID_ATTR_RE = re.compile(r'\bid\s*=\s*["\']([^"\']{1,64})["\']', re.I)
_TWO_PART_TLDS = frozenset({
    "co.uk", "org.uk", "com.au", "com.br", "co.jp", "co.in", "com.mx",
    "com.tr", "com.ar", "co.id", "biz.id", "web.id", "my.id", "com.ua",
})


def normalize_host(host_or_url: str) -> str:
    raw = (host_or_url or "").strip().lower()
    if "://" in raw:
        raw = (urllib.parse.urlsplit(raw).hostname or "").lower()
    return raw.removeprefix("www.").rstrip(".")


def extract_root_domain(host_or_url: str) -> str:
    host = normalize_host(host_or_url)
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return host
    tail2 = ".".join(parts[-2:])
    if tail2 in _TWO_PART_TLDS and len(parts) >= 3:
        return ".".join(parts[-3:])
    return tail2


def _shape_token(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return "<EMPTY>"
    if s.startswith(("http://", "https://")):
        return f"<URL:{normalize_host(s)}>"
    if s.isdigit():
        return f"<INT_{len(s)}>"
    if re.fullmatch(r"[0-9a-fA-F]{16,}", s):
        return f"<HEX_{len(s)}>"
    if re.fullmatch(r"[A-Za-z0-9_-]{12,}", s):
        return f"<TOK_{len(s)}>"
    return f"<STR_{min(len(s), 64)}>"


def tokenize_url_query(url: str) -> str:
    """Redact secret query values while preserving parameter names & value shapes for ML features."""
    if not url:
        return ""
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return url[:200]
    if not parts.query:
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", parts.fragment))
    pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if pairs:
        shaped = "&".join(f"{k}={_shape_token(v)}" for k, v in pairs)
    else:
        shaped = _shape_token(parts.query)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, shaped, parts.fragment))


def sanitize_html(html: str, max_bytes: int = 2 * 1024 * 1024) -> bytes:
    if not html:
        return b""
    cleaned = _PASSWORD_VAL_RE.sub(r"\1\2[REDACTED]\2", html)
    raw = cleaned.encode("utf-8", errors="replace")
    return raw[:max_bytes]


def compute_dom_simhash(html: str) -> str:
    """Compute a 64-bit structural DOM-skeleton SimHash (domain-blind template fingerprint)."""
    if not html:
        return "0" * 16
    tokens: list[str] = []
    for m in _TAG_TOKEN_RE.finditer(html[:200_000]):
        tag = m.group(1).lower()
        attrs = m.group(2)
        tokens.append(f"t:{tag}")
        if not tag.startswith("/"):
            cm = _CLASS_ATTR_RE.search(attrs)
            if cm:
                for cls in cm.group(1).split()[:4]:
                    if 2 <= len(cls) <= 32:
                        tokens.append(f"c:{tag}.{cls.lower()}")
            im = _ID_ATTR_RE.search(attrs)
            if im:
                tokens.append(f"i:{tag}#{im.group(1).lower()[:24]}")
        if len(tokens) >= 2500:
            break
    if not tokens:
        return "0" * 16
    bits = [0] * 64
    for tok in tokens:
        h = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "big")
        for b in range(64):
            bits[b] += 1 if (h >> b) & 1 else -1
    val = 0
    for b in range(64):
        if bits[b] > 0:
            val |= 1 << b
    return f"{val:016x}"


def assign_leakproof_split(root_domain: str, template_cluster: str | None = None) -> str:
    """Deterministic 70/15/15 split keyed by template cluster (or root domain) to prevent leakage."""
    key = (template_cluster or "").strip().lower() or extract_root_domain(root_domain)
    bucket = int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16) % 100
    if bucket < 70:
        return "train"
    if bucket < 85:
        return "val"
    return "frozen_holdout"


class DataFactoryStore:
    """SQLite WAL index + compressed content-addressed Bundle Lake under `.data_factory/`."""

    def __init__(self, root_dir: Path | str = DEFAULT_FACTORY_DIR) -> None:
        self.root = Path(root_dir)
        self.bundles_dir = self.root / "bundles"
        self.batches_dir = self.root / "judge_batches"
        self.db_path = self.root / "index.sqlite"
        self.root.mkdir(parents=True, exist_ok=True)
        self.bundles_dir.mkdir(parents=True, exist_ok=True)
        self.batches_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS seeds (
                    seed_id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    root_domain TEXT NOT NULL,
                    source TEXT NOT NULL,
                    prior_class TEXT NOT NULL,
                    template_cluster TEXT,
                    selector_hints_json TEXT DEFAULT '[]',
                    meta_json TEXT DEFAULT '{}',
                    status TEXT DEFAULT 'pending',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_seeds_domain ON seeds(domain);
                CREATE INDEX IF NOT EXISTS idx_seeds_prior ON seeds(prior_class, status);

                CREATE TABLE IF NOT EXISTS bundles (
                    bundle_id TEXT PRIMARY KEY,
                    schema_version INTEGER NOT NULL,
                    source_engine TEXT NOT NULL,
                    url TEXT NOT NULL,
                    final_url TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    root_domain TEXT NOT NULL,
                    template_cluster TEXT,
                    dom_simhash TEXT,
                    split TEXT NOT NULL,
                    http_status INTEGER DEFAULT 0,
                    ads_blocked INTEGER DEFAULT 0,
                    popups_blocked INTEGER DEFAULT 0,
                    has_screenshot INTEGER DEFAULT 0,
                    has_trajectory INTEGER DEFAULT 0,
                    candidate_count INTEGER DEFAULT 0,
                    bundle_path TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bundles_split ON bundles(split);
                CREATE INDEX IF NOT EXISTS idx_bundles_domain ON bundles(root_domain);
                CREATE INDEX IF NOT EXISTS idx_bundles_cluster ON bundles(template_cluster);

                CREATE TABLE IF NOT EXISTS labels (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bundle_id TEXT NOT NULL,
                    label_source TEXT NOT NULL,
                    page_state TEXT NOT NULL,
                    secondary_states_json TEXT DEFAULT '[]',
                    captcha_vendor TEXT DEFAULT 'none',
                    download_method TEXT DEFAULT 'none_dead',
                    best_action_ids_json TEXT DEFAULT '[]',
                    decoy_button_ids_json TEXT DEFAULT '[]',
                    confidence REAL DEFAULT 0.5,
                    reasoning TEXT DEFAULT '',
                    suggested_feature TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    UNIQUE(bundle_id, label_source)
                );
                CREATE INDEX IF NOT EXISTS idx_labels_bundle ON labels(bundle_id);
                CREATE INDEX IF NOT EXISTS idx_labels_state ON labels(page_state, label_source);

                CREATE TABLE IF NOT EXISTS judge_batches (
                    batch_id TEXT PRIMARY KEY,
                    strategy TEXT NOT NULL,
                    bundle_ids_json TEXT NOT NULL,
                    status TEXT DEFAULT 'exported',
                    created_at REAL NOT NULL,
                    ingested_at REAL
                );
                """
            )

    def upsert_seeds_bulk(self, items: list[dict[str, Any]]) -> int:
        """Batch-upsert seeds in a single SQLite transaction (orders of magnitude faster on Windows)."""
        if not items:
            return 0
        now = time.time()
        rows: list[tuple[Any, ...]] = []
        for it in items:
            clean_url = str(it["url"]).strip()
            if "://" not in clean_url:
                clean_url = f"https://{clean_url}"
            domain = normalize_host(clean_url)
            root = extract_root_domain(domain)
            seed_id = hashlib.sha256(f"{domain}|{clean_url}".encode("utf-8")).hexdigest()[:16]
            rows.append((
                seed_id,
                clean_url,
                domain,
                root,
                str(it["source"]),
                str(it["prior_class"]),
                it.get("template_cluster"),
                json.dumps(it.get("selector_hints") or []),
                json.dumps(it.get("meta") or {}),
                now,
                now,
            ))
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO seeds (
                    seed_id, url, domain, root_domain, source, prior_class,
                    template_cluster, selector_hints_json, meta_json, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT(seed_id) DO UPDATE SET
                    prior_class = CASE WHEN excluded.prior_class != 'unknown' THEN excluded.prior_class ELSE seeds.prior_class END,
                    template_cluster = COALESCE(excluded.template_cluster, seeds.template_cluster),
                    selector_hints_json = CASE WHEN length(excluded.selector_hints_json) > 2 THEN excluded.selector_hints_json ELSE seeds.selector_hints_json END,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
        return len(rows)

    def upsert_seed(
        self,
        *,
        url: str,
        source: str,
        prior_class: str,
        template_cluster: str | None = None,
        selector_hints: list[str] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> str:
        clean_url = url.strip()
        if "://" not in clean_url:
            clean_url = f"https://{clean_url}"
        domain = normalize_host(clean_url)
        seed_id = hashlib.sha256(f"{domain}|{clean_url}".encode("utf-8")).hexdigest()[:16]
        self.upsert_seeds_bulk([{
            "url": clean_url,
            "source": source,
            "prior_class": prior_class,
            "template_cluster": template_cluster,
            "selector_hints": selector_hints or [],
            "meta": meta or {},
        }])
        return seed_id

    def save_bundle(
        self,
        *,
        source_engine: str,
        url: str,
        final_url: str | None = None,
        html: str = "",
        candidates: list[dict[str, Any]] | None = None,
        network: dict[str, Any] | None = None,
        trajectory: list[dict[str, Any]] | None = None,
        screenshot_bytes: bytes | None = None,
        screenshot_ext: str = "png",
        template_cluster: str | None = None,
        extra_meta: dict[str, Any] | None = None,
        bundle_id: str | None = None,
    ) -> str:
        safe_url = tokenize_url_query(url)
        safe_final = tokenize_url_query(final_url or url)
        domain = normalize_host(safe_final or safe_url)
        root = extract_root_domain(domain)
        simhash = compute_dom_simhash(html)
        net = dict(network or {})
        cands = list(candidates or [])
        traj = list(trajectory or [])

        if not bundle_id:
            digest = hashlib.sha256(f"{source_engine}|{safe_final}|{simhash}".encode("utf-8")).hexdigest()[:16]
            bundle_id = f"{domain.replace('.', '-')[:24]}_{digest}"

        cluster = template_cluster or (f"sim:{simhash[:8]}" if simhash != "0" * 16 else f"dom:{root}")
        split = assign_leakproof_split(root, cluster)
        bdir = self.bundles_dir / bundle_id[:2] / bundle_id
        bdir.mkdir(parents=True, exist_ok=True)

        if html:
            (bdir / "dom.html.gz").write_bytes(gzip.compress(sanitize_html(html)))
        if cands:
            (bdir / "candidates.json.gz").write_bytes(
                gzip.compress(json.dumps(cands, ensure_ascii=False).encode("utf-8"))
            )
        (bdir / "network.json").write_text(json.dumps(net, indent=2, ensure_ascii=False), encoding="utf-8")
        if traj:
            (bdir / "trajectory.json").write_text(json.dumps(traj, indent=2, ensure_ascii=False), encoding="utf-8")
        has_ss = 0
        if screenshot_bytes:
            (bdir / f"screenshot.{screenshot_ext.lstrip('.')}").write_bytes(screenshot_bytes)
            has_ss = 1

        now = time.time()
        meta = {
            "schema_version": SCHEMA_VERSION,
            "bundle_id": bundle_id,
            "source_engine": source_engine,
            "url": safe_url,
            "final_url": safe_final,
            "domain": domain,
            "root_domain": root,
            "template_cluster": cluster,
            "dom_simhash": simhash,
            "split": split,
            "created_at": now,
            "extra": dict(extra_meta or {}),
        }
        (bdir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO bundles (
                    bundle_id, schema_version, source_engine, url, final_url, domain,
                    root_domain, template_cluster, dom_simhash, split, http_status,
                    ads_blocked, popups_blocked, has_screenshot, has_trajectory,
                    candidate_count, bundle_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bundle_id) DO UPDATE SET
                    http_status = excluded.http_status,
                    ads_blocked = excluded.ads_blocked,
                    popups_blocked = excluded.popups_blocked,
                    has_screenshot = MAX(bundles.has_screenshot, excluded.has_screenshot),
                    has_trajectory = MAX(bundles.has_trajectory, excluded.has_trajectory),
                    candidate_count = excluded.candidate_count,
                    bundle_path = excluded.bundle_path
                """,
                (
                    bundle_id, SCHEMA_VERSION, source_engine, safe_url, safe_final, domain,
                    root, cluster, simhash, split, int(net.get("status", 0) or 0),
                    int(net.get("ads_blocked", 0) or 0), int(net.get("popups_blocked", 0) or 0),
                    has_ss, 1 if traj else 0, len(cands), str(bdir), now,
                ),
            )
        return bundle_id

    def upsert_label(
        self,
        *,
        bundle_id: str,
        label_source: str,
        page_state: str,
        secondary_states: list[str] | None = None,
        captcha_vendor: str = "none",
        download_method: str = "none_dead",
        best_action_ids: list[str] | None = None,
        decoy_button_ids: list[str] | None = None,
        confidence: float = 0.7,
        reasoning: str = "",
        suggested_feature: str = "",
    ) -> None:
        if page_state not in PAGE_STATES:
            raise ValueError(f"Invalid page_state {page_state!r}; expected one of {PAGE_STATES}")
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO labels (
                    bundle_id, label_source, page_state, secondary_states_json,
                    captcha_vendor, download_method, best_action_ids_json,
                    decoy_button_ids_json, confidence, reasoning, suggested_feature, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bundle_id, label_source) DO UPDATE SET
                    page_state = excluded.page_state,
                    secondary_states_json = excluded.secondary_states_json,
                    captcha_vendor = excluded.captcha_vendor,
                    download_method = excluded.download_method,
                    best_action_ids_json = excluded.best_action_ids_json,
                    decoy_button_ids_json = excluded.decoy_button_ids_json,
                    confidence = excluded.confidence,
                    reasoning = excluded.reasoning,
                    suggested_feature = excluded.suggested_feature,
                    created_at = excluded.created_at
                """,
                (
                    bundle_id, label_source, page_state, json.dumps(secondary_states or []),
                    captcha_vendor, download_method, json.dumps(best_action_ids or []),
                    json.dumps(decoy_button_ids or []), float(confidence), reasoning[:1000],
                    suggested_feature[:300], now,
                ),
            )

    def load_bundle_artifacts(self, bundle_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM bundles WHERE bundle_id = ?", (bundle_id,)).fetchone()
            if not row:
                raise KeyError(f"Unknown bundle_id: {bundle_id}")
            lbls = [dict(r) for r in conn.execute("SELECT * FROM labels WHERE bundle_id = ?", (bundle_id,)).fetchall()]
        bdir = Path(row["bundle_path"])
        html = ""
        if (bdir / "dom.html.gz").is_file():
            html = gzip.decompress((bdir / "dom.html.gz").read_bytes()).decode("utf-8", errors="replace")
        cands: list[dict[str, Any]] = []
        if (bdir / "candidates.json.gz").is_file():
            cands = json.loads(gzip.decompress((bdir / "candidates.json.gz").read_bytes()).decode("utf-8"))
        net = json.loads((bdir / "network.json").read_text(encoding="utf-8")) if (bdir / "network.json").is_file() else {}
        traj = json.loads((bdir / "trajectory.json").read_text(encoding="utf-8")) if (bdir / "trajectory.json").is_file() else []
        ss_path = next((p for p in (bdir / "screenshot.png", bdir / "screenshot.webp", bdir / "screenshot.jpg") if p.is_file()), None)
        return {
            "row": dict(row),
            "html": html,
            "candidates": cands,
            "network": net,
            "trajectory": traj,
            "screenshot_path": str(ss_path) if ss_path else None,
            "labels": lbls,
        }

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            seeds_total = conn.execute("SELECT COUNT(*) FROM seeds").fetchone()[0]
            seeds_by_prior = dict(conn.execute("SELECT prior_class, COUNT(*) FROM seeds GROUP BY prior_class").fetchall())
            bundles_total = conn.execute("SELECT COUNT(*) FROM bundles").fetchone()[0]
            bundles_by_split = dict(conn.execute("SELECT split, COUNT(*) FROM bundles GROUP BY split").fetchall())
            bundles_by_engine = dict(conn.execute("SELECT source_engine, COUNT(*) FROM bundles GROUP BY source_engine").fetchall())
            labels_by_source = dict(conn.execute("SELECT label_source, COUNT(*) FROM labels GROUP BY label_source").fetchall())
            labels_by_state = dict(conn.execute("SELECT page_state, COUNT(*) FROM labels GROUP BY page_state").fetchall())
        return {
            "factory_dir": str(self.root),
            "seeds_total": seeds_total,
            "seeds_by_prior": seeds_by_prior,
            "bundles_total": bundles_total,
            "bundles_by_split": bundles_by_split,
            "bundles_by_engine": bundles_by_engine,
            "labels_by_source": labels_by_source,
            "labels_by_state": labels_by_state,
        }
