"""MossDL V5 Pillar 1: Production Multi-Hop Telemetry & Live Feature Capture.

Records live multi-hop browser navigation events from ``button_follower.follow``
into an append-only SQLite store with privacy-minimized URLs, computes
cross-hop temporal diffs (``newly_appeared``, ``became_enabled``,
``href_mutated``, ``above_fold``), and replays stored hops into dicts
100% compatible with ``engine.explore_features.extract_page_features``.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
import urllib.parse
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .v5_evidence import context_vector, validate_network
from engine.explore_features import _has_signed_token_params

_WHITESPACE_RE = re.compile(r"\s+")

VALID_PAGE_STATES: frozenset[str] = frozenset({
    "",
    "direct_downloads",
    "intermediate_nav",
    "collection",
    "verification_gate",
    "waiting_loading",
    "no_useful_candidate",
    "ambiguous",
})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS v5_attempts (
    attempt_id TEXT PRIMARY KEY,
    site_id TEXT NOT NULL DEFAULT '',
    start_url_redacted TEXT NOT NULL DEFAULT '',
    start_host TEXT NOT NULL DEFAULT '',
    created_ns INTEGER NOT NULL,
    outcome TEXT NOT NULL DEFAULT '',
    ended_ns INTEGER,
    goal_title TEXT NOT NULL DEFAULT '',
    goal_h1 TEXT NOT NULL DEFAULT '',
    goal_url_slug TEXT NOT NULL DEFAULT '',
    goal_filename_hint TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS v5_hops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id TEXT NOT NULL REFERENCES v5_attempts(attempt_id),
    hop_index INTEGER NOT NULL CHECK(hop_index >= 0),
    page_url_redacted TEXT NOT NULL DEFAULT '',
    page_host TEXT NOT NULL DEFAULT '',
    next_url_redacted TEXT NOT NULL DEFAULT '',
    viewport_height INTEGER NOT NULL DEFAULT 800,
    chosen_index INTEGER,
    action TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT '',
    error TEXT,
    hint_used INTEGER NOT NULL DEFAULT 0,
    candidate_count INTEGER NOT NULL DEFAULT 0,
    recorded_ns INTEGER NOT NULL,
    page_title TEXT NOT NULL DEFAULT '',
    h1_text TEXT NOT NULL DEFAULT '',
    meta_description TEXT NOT NULL DEFAULT '',
    canonical_url_redacted TEXT NOT NULL DEFAULT '',
    page_state TEXT NOT NULL DEFAULT '',
    candidates_digest TEXT NOT NULL DEFAULT '',
    UNIQUE(attempt_id, hop_index)
);

CREATE TABLE IF NOT EXISTS v5_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id TEXT NOT NULL REFERENCES v5_attempts(attempt_id),
    hop_index INTEGER NOT NULL CHECK(hop_index >= 0),
    candidate_index INTEGER NOT NULL,
    tag TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    href_redacted TEXT NOT NULL DEFAULT '',
    href_host TEXT NOT NULL DEFAULT '',
    element_id TEXT NOT NULL DEFAULT '',
    classes_json TEXT NOT NULL DEFAULT '[]',
    dom_region TEXT NOT NULL DEFAULT '',
    bbox_width REAL,
    bbox_height REAL,
    bbox_top REAL,
    area REAL,
    frame_index INTEGER NOT NULL DEFAULT -1,
    is_visible INTEGER,
    is_disabled INTEGER,
    in_shadow INTEGER,
    above_fold INTEGER,
    newly_appeared INTEGER,
    became_enabled INTEGER,
    href_mutated INTEGER,
    has_signed_token_params INTEGER,
    is_chosen INTEGER NOT NULL DEFAULT 0,
    section_heading TEXT NOT NULL DEFAULT '',
    container_snippet TEXT NOT NULL DEFAULT '',
    aria_label TEXT NOT NULL DEFAULT '',
    title_attr TEXT NOT NULL DEFAULT '',
    size_hint TEXT NOT NULL DEFAULT '',
    FOREIGN KEY(attempt_id, hop_index) REFERENCES v5_hops(attempt_id, hop_index)
);

CREATE INDEX IF NOT EXISTS idx_v5_candidates_attempt_hop
    ON v5_candidates(attempt_id, hop_index);
"""


def redact_url(raw_url: str | None) -> tuple[str, str]:
    """Strip query parameters, fragments, and credentials from a URL.

    Returns ``(redacted_url, normalized_host)``.
    """
    if not isinstance(raw_url, str):
        return "", ""
    s = raw_url.strip()
    if not s or s.startswith("#"):
        return "", ""
    low = s.lower()
    if low.startswith("javascript:"):
        return "javascript:", ""
    if low.startswith(("mailto:", "data:", "blob:")):
        scheme = low.split(":", 1)[0]
        return f"{scheme}:", ""
    try:
        parsed = urllib.parse.urlsplit(s)
    except ValueError:
        return "", ""

    if parsed.scheme and parsed.netloc:
        hostname = (parsed.hostname or "").lower()
        if not hostname:
            return "", ""
        host_norm = hostname[4:] if hostname.startswith("www.") else hostname
        try:
            port = parsed.port
        except ValueError:
            port = None
        default_port = (parsed.scheme.lower() == "http" and port == 80) or (
            parsed.scheme.lower() == "https" and port == 443
        )
        netloc = hostname if (port is None or default_port) else f"{hostname}:{port}"
        redacted = urllib.parse.urlunsplit((parsed.scheme.lower(), netloc, parsed.path or "", "", ""))
        return redacted, host_norm

    # Relative path: keep path only, drop query & fragment.
    return parsed.path or "", ""


def _normalize_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return _WHITESPACE_RE.sub(" ", value).strip().lower()


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _as_opt_bool(value: Any) -> bool | None:
    if value is None:
        return None
    return bool(value)


def _cand_disabled(cand: Mapping[str, Any]) -> bool:
    if "disabled" in cand and cand["disabled"] is not None:
        return bool(cand["disabled"])
    if "is_disabled" in cand and cand["is_disabled"] is not None:
        return bool(cand["is_disabled"])
    return False


def _cand_visible(cand: Mapping[str, Any]) -> bool | None:
    if "visible" in cand and cand["visible"] is not None:
        return bool(cand["visible"])
    if "is_visible" in cand and cand["is_visible"] is not None:
        return bool(cand["is_visible"])
    return None


def _primary_control_key(cand: Mapping[str, Any]) -> tuple[str, str, int, bool] | None:
    elem_id = str(cand.get("id") or cand.get("element_id") or "").strip()
    if not elem_id:
        return None
    tag = str(cand.get("tag") or "").strip().lower()
    frame_index = int(cand.get("frame_index", -1))
    in_shadow = bool(cand.get("in_shadow", False))
    return (tag, elem_id, frame_index, in_shadow)


def _fallback_control_key(cand: Mapping[str, Any]) -> tuple[str, str, str, int, bool]:
    tag = str(cand.get("tag") or "").strip().lower()
    norm_text = _normalize_text(cand.get("text") or "")
    dom_region = str(cand.get("dom_region") or "").strip().lower()
    frame_index = int(cand.get("frame_index", -1))
    in_shadow = bool(cand.get("in_shadow", False))
    return (tag, norm_text, dom_region, frame_index, in_shadow)


def compute_temporal_diffs(
    prev_candidates: Sequence[Mapping[str, Any]] | None,
    cur_candidates: Sequence[Mapping[str, Any]],
    *,
    hop_index: int,
    viewport_height: int | float = 800,
) -> list[dict[str, Any]]:
    """Enrich candidate dicts with cross-hop temporal diff & viewport features.

    Does not mutate input candidate dicts.
    """
    vp_h = _as_finite_float(viewport_height)
    has_prev = hop_index >= 1 and prev_candidates is not None

    prev_by_id: dict[tuple[str, str, int, bool], Mapping[str, Any]] = {}
    prev_by_fallback: dict[tuple[str, str, str, int, bool], Mapping[str, Any]] = {}
    if has_prev and prev_candidates is not None:
        for prev in prev_candidates:
            pkey = _primary_control_key(prev)
            if pkey is not None and pkey not in prev_by_id:
                prev_by_id[pkey] = prev
            fkey = _fallback_control_key(prev)
            if fkey not in prev_by_fallback:
                prev_by_fallback[fkey] = prev

    enriched: list[dict[str, Any]] = []
    for cur in cur_candidates:
        item = dict(cur)
        bbox_top = _as_finite_float(cur.get("bbox_top"))
        above_fold: bool | None = None
        if bbox_top is not None and vp_h is not None and vp_h > 0.0:
            above_fold = 0.0 <= bbox_top < vp_h

        newly_appeared: bool | None = None
        became_enabled: bool | None = None
        href_mutated: bool | None = None

        if has_prev:
            pkey = _primary_control_key(cur)
            if pkey is not None:
                matched = prev_by_id.get(pkey)
            else:
                matched = prev_by_fallback.get(_fallback_control_key(cur))

            if matched is None:
                newly_appeared = True
                became_enabled = None
                href_mutated = None
            else:
                newly_appeared = False
                became_enabled = bool(_cand_disabled(matched) and not _cand_disabled(cur))
                prev_href = str(matched.get("href") or "").strip()
                cur_href = str(cur.get("href") or "").strip()
                href_mutated = bool(cur_href and cur_href != prev_href)

        item["newly_appeared"] = newly_appeared
        item["became_enabled"] = became_enabled
        item["href_mutated"] = href_mutated
        item["above_fold"] = above_fold
        item["hop_index"] = int(hop_index)
        enriched.append(item)

    return enriched


def _bool_to_int(value: bool | None) -> int | None:
    if value is None:
        return None
    return 1 if value else 0


def _int_to_bool(value: int | None) -> bool | None:
    if value is None:
        return None
    return bool(value)


def _clean_snippet(value: Any, max_len: int) -> str:
    if not isinstance(value, str):
        return ""
    return _WHITESPACE_RE.sub(" ", value).strip()[:max_len]


def _url_slug(url: str) -> str:
    if not url:
        return ""
    try:
        path = urllib.parse.urlsplit(url).path or ""
    except ValueError:
        return ""
    segs = [urllib.parse.unquote(s) for s in path.split("/") if s]
    return _clean_snippet(" ".join(segs[-2:]), 120)


def _compute_candidates_digest(cand_keys: Sequence[tuple[str, str, str, str]]) -> str:
    raw = json.dumps(cand_keys, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


class V5HopRecorder:
    """Append-only SQLite recorder for multi-hop browser telemetry & 4-level semantic features."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            att_cols = {r[1] for r in db.execute("PRAGMA table_info(v5_attempts)")}
            for col in ("goal_title", "goal_h1", "goal_url_slug", "goal_filename_hint"):
                if col not in att_cols:
                    db.execute(f"ALTER TABLE v5_attempts ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            hop_cols = {r[1] for r in db.execute("PRAGMA table_info(v5_hops)")}
            if "network_json" not in hop_cols:
                db.execute("ALTER TABLE v5_hops ADD COLUMN network_json TEXT")
            for col in ("page_title", "h1_text", "meta_description", "canonical_url_redacted", "page_state", "candidates_digest"):
                if col not in hop_cols:
                    db.execute(f"ALTER TABLE v5_hops ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            cand_cols = {r[1] for r in db.execute("PRAGMA table_info(v5_candidates)")}
            if "context_json" not in cand_cols:
                db.execute("ALTER TABLE v5_candidates ADD COLUMN context_json TEXT")
            for col in ("section_heading", "container_snippet", "aria_label", "title_attr", "size_hint"):
                if col not in cand_cols:
                    db.execute(f"ALTER TABLE v5_candidates ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            db.commit()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=30)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def start_attempt(
        self,
        attempt_id: str | None = None,
        *,
        site_id: str = "",
        start_url: str = "",
        goal_title: str = "",
        goal_h1: str = "",
        goal_url_slug: str = "",
        goal_filename_hint: str = "",
    ) -> str:
        aid = attempt_id or uuid.uuid4().hex
        redacted, host = redact_url(start_url)
        slug = _clean_snippet(goal_url_slug, 120) or _url_slug(redacted)
        now = time.time_ns()
        with closing(self._connect()) as db, db:
            db.execute(
                """
                INSERT OR IGNORE INTO v5_attempts(
                    attempt_id, site_id, start_url_redacted, start_host, created_ns,
                    goal_title, goal_h1, goal_url_slug, goal_filename_hint
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    site_id,
                    redacted,
                    host,
                    now,
                    _clean_snippet(goal_title, 200),
                    _clean_snippet(goal_h1, 200),
                    slug,
                    _clean_snippet(goal_filename_hint, 160),
                ),
            )
        return aid

    def finish_attempt(self, attempt_id: str, *, outcome: str = "") -> None:
        now = time.time_ns()
        with closing(self._connect()) as db, db:
            db.execute(
                "UPDATE v5_attempts SET outcome = ?, ended_ns = ? WHERE attempt_id = ?",
                (outcome, now, attempt_id),
            )

    def record_hop(
        self,
        attempt_id: str,
        hop_event: Mapping[str, Any],
        *,
        prev_candidates: Sequence[Mapping[str, Any]] | None = None,
        site_id: str = "",
        start_url: str = "",
    ) -> list[dict[str, Any]]:
        """Persist a single hop event and its privacy-minimized candidates."""
        events = hop_event.get("network_v1", [])
        validate_network(events)
        hop_index = int(hop_event.get("hop_index", 0))
        raw_page_url = str(hop_event.get("page_url") or "")
        raw_next_url = str(hop_event.get("next_url") or raw_page_url)
        vp_h_raw = _as_finite_float(hop_event.get("viewport_height"))
        viewport_height = int(vp_h_raw) if (vp_h_raw is not None and vp_h_raw > 0) else 800
        chosen_index = hop_event.get("chosen_index")
        chosen_idx_int = int(chosen_index) if isinstance(chosen_index, int) and not isinstance(chosen_index, bool) else None
        action = str(hop_event.get("action") or "")
        outcome = str(hop_event.get("outcome") or "")
        error = hop_event.get("error")
        error_str = None if error is None else str(error)
        hint_used = 1 if hop_event.get("hint_used") else 0
        raw_candidates = list(hop_event.get("candidates") or [])

        enriched = compute_temporal_diffs(
            prev_candidates,
            raw_candidates,
            hop_index=hop_index,
            viewport_height=viewport_height,
        )

        page_url_redacted, page_host = redact_url(raw_page_url)
        next_url_redacted, _ = redact_url(raw_next_url)
        start_redacted, start_host = redact_url(start_url or raw_page_url)
        canonical_redacted, _ = redact_url(str(hop_event.get("canonical_url") or ""))
        page_title = _clean_snippet(hop_event.get("page_title") or "", 200)
        h1_text = _clean_snippet(hop_event.get("h1_text") or hop_event.get("h1") or "", 200)
        meta_description = _clean_snippet(hop_event.get("meta_description") or "", 300)
        page_state = str(hop_event.get("page_state") or "").strip().lower()
        if page_state not in VALID_PAGE_STATES:
            raise ValueError(f"Invalid page_state {page_state!r}; expected one of {sorted(VALID_PAGE_STATES)}")
        goal_title_ev = _clean_snippet(hop_event.get("goal_title") or (page_title if hop_index == 0 else ""), 200)
        goal_h1_ev = _clean_snippet(hop_event.get("goal_h1") or (h1_text if hop_index == 0 else ""), 200)
        goal_slug_ev = _clean_snippet(hop_event.get("goal_url_slug") or "", 120) or _url_slug(start_redacted)
        goal_fn_ev = _clean_snippet(hop_event.get("goal_filename_hint") or "", 160)
        now = time.time_ns()

        cand_rows: list[tuple[Any, ...]] = []
        digest_keys: list[tuple[str, str, str, str]] = []
        for pos, cand in enumerate(enriched):
            c_idx_raw = cand.get("index")
            c_idx = int(c_idx_raw) if isinstance(c_idx_raw, int) and not isinstance(c_idx_raw, bool) else pos
            raw_href = str(cand.get("href") or "")
            href_redacted, href_host = redact_url(raw_href)
            has_signed: bool | None = None
            if raw_href:
                try:
                    has_signed = bool(_has_signed_token_params(raw_href))
                except ValueError:
                    has_signed = None

            classes_raw = cand.get("classes") or cand.get("element_classes") or []
            classes_list = [str(cl) for cl in classes_raw] if isinstance(classes_raw, (list, tuple)) else []

            is_chosen = 1 if (chosen_idx_int is not None and c_idx == chosen_idx_int) else 0
            is_visible = _cand_visible(cand)
            is_disabled = _as_opt_bool(
                cand.get("disabled") if "disabled" in cand else cand.get("is_disabled")
            )
            in_shadow = _as_opt_bool(cand.get("in_shadow"))

            context_vector(cand.get("context_v1"))
            tag_s = str(cand.get("tag") or "").strip().lower()
            text_s = str(cand.get("text") or "")[:200]
            dom_reg_s = str(cand.get("dom_region") or "").strip().lower()
            digest_keys.append((tag_s, text_s, href_redacted, dom_reg_s))
            cand_rows.append((
                attempt_id,
                hop_index,
                c_idx,
                tag_s,
                text_s,
                href_redacted,
                href_host,
                str(cand.get("id") or cand.get("element_id") or "").strip(),
                json.dumps(classes_list, separators=(",", ":")),
                dom_reg_s,
                _as_finite_float(cand.get("bbox_width")),
                _as_finite_float(cand.get("bbox_height")),
                _as_finite_float(cand.get("bbox_top")),
                _as_finite_float(cand.get("area")),
                int(cand.get("frame_index", -1)),
                _bool_to_int(is_visible),
                _bool_to_int(is_disabled),
                _bool_to_int(in_shadow),
                _bool_to_int(cand.get("above_fold")),
                _bool_to_int(cand.get("newly_appeared")),
                _bool_to_int(cand.get("became_enabled")),
                _bool_to_int(cand.get("href_mutated")),
                _bool_to_int(has_signed),
                is_chosen,
                json.dumps(cand.get("context_v1")),
                _clean_snippet(cand.get("section_heading") or "", 140),
                _clean_snippet(cand.get("container_snippet") or "", 140),
                _clean_snippet(cand.get("aria_label") or "", 140),
                _clean_snippet(cand.get("title_attr") or cand.get("title") or "", 140),
                _clean_snippet(cand.get("size_hint") or "", 40),
            ))

        cands_digest = str(hop_event.get("candidates_digest") or "") or _compute_candidates_digest(digest_keys)

        with closing(self._connect()) as db, db:
            db.execute(
                """
                INSERT OR IGNORE INTO v5_attempts(
                    attempt_id, site_id, start_url_redacted, start_host, created_ns,
                    goal_title, goal_h1, goal_url_slug, goal_filename_hint
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (attempt_id, site_id, start_redacted, start_host, now, goal_title_ev, goal_h1_ev, goal_slug_ev, goal_fn_ev),
            )
            if hop_index == 0 and (goal_title_ev or goal_h1_ev or goal_fn_ev):
                db.execute(
                    """
                    UPDATE v5_attempts
                    SET goal_title = CASE WHEN goal_title = '' THEN ? ELSE goal_title END,
                        goal_h1 = CASE WHEN goal_h1 = '' THEN ? ELSE goal_h1 END,
                        goal_url_slug = CASE WHEN goal_url_slug = '' THEN ? ELSE goal_url_slug END,
                        goal_filename_hint = CASE WHEN goal_filename_hint = '' THEN ? ELSE goal_filename_hint END
                    WHERE attempt_id = ?
                    """,
                    (goal_title_ev, goal_h1_ev, goal_slug_ev, goal_fn_ev, attempt_id),
                )
            db.execute(
                """
                INSERT INTO v5_hops(
                    attempt_id, hop_index, page_url_redacted, page_host, next_url_redacted,
                    viewport_height, chosen_index, action, outcome, error, hint_used,
                    candidate_count, recorded_ns, network_json,
                    page_title, h1_text, meta_description, canonical_url_redacted,
                    page_state, candidates_digest
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    hop_index,
                    page_url_redacted,
                    page_host,
                    next_url_redacted,
                    viewport_height,
                    chosen_idx_int,
                    action,
                    outcome,
                    error_str,
                    hint_used,
                    len(cand_rows),
                    now,
                    json.dumps(events),
                    page_title,
                    h1_text,
                    meta_description,
                    canonical_redacted,
                    page_state,
                    cands_digest,
                ),
            )
            db.executemany(
                """
                INSERT INTO v5_candidates(
                    attempt_id, hop_index, candidate_index, tag, text,
                    href_redacted, href_host, element_id, classes_json, dom_region,
                    bbox_width, bbox_height, bbox_top, area, frame_index,
                    is_visible, is_disabled, in_shadow, above_fold,
                    newly_appeared, became_enabled, href_mutated,
                    has_signed_token_params, is_chosen, context_json,
                    section_heading, container_snippet, aria_label, title_attr, size_hint
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                cand_rows,
            )

        return enriched

    def make_callback(
        self,
        attempt_id: str,
        *,
        site_id: str = "",
        start_url: str = "",
    ) -> Callable[[dict[str, Any]], None]:
        """Return an ``on_hop`` callback for ``button_follower.follow()``."""
        self.start_attempt(attempt_id, site_id=site_id, start_url=start_url)
        state: dict[str, list[dict[str, Any]] | None] = {"prev": None}

        def _on_hop(event: dict[str, Any]) -> None:
            raw_cands = [dict(c) for c in (event.get("candidates") or [])]
            self.record_hop(
                attempt_id,
                event,
                prev_candidates=state["prev"],
                site_id=site_id,
                start_url=start_url,
            )
            state["prev"] = raw_cands

        return _on_hop

    def get_attempt_hops(self, attempt_id: str) -> list[dict[str, Any]]:
        """Replay all stored hops and candidates for an attempt in hop order (with 4-level context)."""
        with closing(self._connect()) as db:
            db.row_factory = sqlite3.Row
            att_row = db.execute(
                """
                SELECT goal_title, goal_h1, goal_url_slug, goal_filename_hint
                FROM v5_attempts
                WHERE attempt_id = ?
                """,
                (attempt_id,),
            ).fetchone()
            goal_ctx = {
                "goal_title": att_row["goal_title"] if att_row else "",
                "goal_h1": att_row["goal_h1"] if att_row else "",
                "goal_url_slug": att_row["goal_url_slug"] if att_row else "",
                "goal_filename_hint": att_row["goal_filename_hint"] if att_row else "",
            }
            hop_rows = db.execute(
                """
                SELECT hop_index, page_url_redacted, page_host, next_url_redacted,
                       viewport_height, chosen_index, action, outcome, error,
                       hint_used, candidate_count, recorded_ns, network_json,
                       page_title, h1_text, meta_description, canonical_url_redacted,
                       page_state, candidates_digest
                FROM v5_hops
                WHERE attempt_id = ?
                ORDER BY hop_index ASC
                """,
                (attempt_id,),
            ).fetchall()

            result: list[dict[str, Any]] = []
            for hr in hop_rows:
                cand_rows = db.execute(
                    """
                    SELECT candidate_index, tag, text, href_redacted, href_host,
                           element_id, classes_json, dom_region,
                           bbox_width, bbox_height, bbox_top, area, frame_index,
                           is_visible, is_disabled, in_shadow, above_fold,
                           newly_appeared, became_enabled, href_mutated,
                           has_signed_token_params, is_chosen, context_json,
                           section_heading, container_snippet, aria_label, title_attr, size_hint
                    FROM v5_candidates
                    WHERE attempt_id = ? AND hop_index = ?
                    ORDER BY id ASC
                    """,
                    (attempt_id, hr["hop_index"]),
                ).fetchall()
                cands = [
                    {
                        "context_v1": json.loads(cr["context_json"] or "null"),
                        "candidate_index": cr["candidate_index"],
                        "tag": cr["tag"],
                        "text": cr["text"],
                        "href_redacted": cr["href_redacted"],
                        "href_host": cr["href_host"],
                        "element_id": cr["element_id"],
                        "classes": json.loads(cr["classes_json"] or "[]"),
                        "dom_region": cr["dom_region"],
                        "bbox_width": cr["bbox_width"],
                        "bbox_height": cr["bbox_height"],
                        "bbox_top": cr["bbox_top"],
                        "area": cr["area"],
                        "frame_index": cr["frame_index"],
                        "is_visible": _int_to_bool(cr["is_visible"]),
                        "is_disabled": _int_to_bool(cr["is_disabled"]),
                        "in_shadow": _int_to_bool(cr["in_shadow"]),
                        "above_fold": _int_to_bool(cr["above_fold"]),
                        "newly_appeared": _int_to_bool(cr["newly_appeared"]),
                        "became_enabled": _int_to_bool(cr["became_enabled"]),
                        "href_mutated": _int_to_bool(cr["href_mutated"]),
                        "has_signed_token_params": _int_to_bool(cr["has_signed_token_params"]),
                        "is_chosen": bool(cr["is_chosen"]),
                        "section_heading": cr["section_heading"],
                        "container_snippet": cr["container_snippet"],
                        "aria_label": cr["aria_label"],
                        "title_attr": cr["title_attr"],
                        "size_hint": cr["size_hint"],
                        "hop_index": hr["hop_index"],
                    }
                    for cr in cand_rows
                ]
                result.append({
                    **goal_ctx,
                    "hop_index": hr["hop_index"],
                    "page_url_redacted": hr["page_url_redacted"],
                    "page_host": hr["page_host"],
                    "next_url_redacted": hr["next_url_redacted"],
                    "viewport_height": hr["viewport_height"],
                    "chosen_index": hr["chosen_index"],
                    "action": hr["action"],
                    "outcome": hr["outcome"],
                    "error": hr["error"],
                    "hint_used": bool(hr["hint_used"]),
                    "candidate_count": hr["candidate_count"],
                    "network_v1": json.loads(hr["network_json"] or "[]"),
                    "page_title": hr["page_title"],
                    "h1_text": hr["h1_text"],
                    "meta_description": hr["meta_description"],
                    "canonical_url_redacted": hr["canonical_url_redacted"],
                    "page_state": hr["page_state"],
                    "candidates_digest": hr["candidates_digest"],
                    "recorded_ns": hr["recorded_ns"],
                    "candidates": cands,
                })
            return result

    def to_feature_candidates(self, attempt_id: str, hop_index: int) -> list[dict[str, Any]]:
        """Convert stored hop candidates into dicts for ``extract_page_features()``."""
        with closing(self._connect()) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """
                SELECT candidate_index, tag, text, href_redacted, href_host,
                       element_id, classes_json, dom_region,
                       bbox_width, bbox_height, bbox_top,
                       is_visible, is_disabled, in_shadow, above_fold,
                       newly_appeared, became_enabled, href_mutated,
                       is_chosen, section_heading, container_snippet,
                       aria_label, title_attr, size_hint
                FROM v5_candidates
                WHERE attempt_id = ? AND hop_index = ?
                ORDER BY id ASC
                """,
                (attempt_id, hop_index),
            ).fetchall()

        out: list[dict[str, Any]] = []
        for r in rows:
            out.append({
                "id": r["element_id"] or f"cand_{r['candidate_index']}",
                "url": r["href_redacted"] or "",
                "text": r["text"] or "",
                "host": r["href_host"] or "",
                "tag": r["tag"] or "a",
                "dom_region": r["dom_region"] or "",
                "section_heading": r["section_heading"] or "",
                "container_snippet": r["container_snippet"] or "",
                "aria_label": r["aria_label"] or "",
                "title_attr": r["title_attr"] or "",
                "size_hint": r["size_hint"] or "",
                "element_classes": json.loads(r["classes_json"] or "[]"),
                "bbox_width": 0.0 if r["bbox_width"] is None else float(r["bbox_width"]),
                "bbox_height": 0.0 if r["bbox_height"] is None else float(r["bbox_height"]),
                "bbox_top": None if r["bbox_top"] is None else float(r["bbox_top"]),
                "above_fold": _int_to_bool(r["above_fold"]),
                "is_visible": True if r["is_visible"] is None else bool(r["is_visible"]),
                "is_disabled": False if r["is_disabled"] is None else bool(r["is_disabled"]),
                "in_shadow": False if r["in_shadow"] is None else bool(r["in_shadow"]),
                "newly_appeared": bool(r["newly_appeared"]) if r["newly_appeared"] is not None else False,
                "became_enabled": bool(r["became_enabled"]) if r["became_enabled"] is not None else False,
                "href_mutated": bool(r["href_mutated"]) if r["href_mutated"] is not None else False,
                "hop_index": int(hop_index),
                "is_chosen": bool(r["is_chosen"]),
            })
        return out

    def feature_coverage_stats(self) -> dict[str, int]:
        """Return non-null / positive feature coverage counts across stored candidates."""
        with closing(self._connect()) as db:
            db.row_factory = sqlite3.Row
            att = db.execute("SELECT COUNT(*) AS n FROM v5_attempts").fetchone()["n"]
            hops = db.execute("SELECT COUNT(*) AS n FROM v5_hops").fetchone()["n"]
            row = db.execute(
                """
                SELECT
                    COUNT(*) AS total_candidates,
                    SUM(CASE WHEN bbox_width IS NOT NULL THEN 1 ELSE 0 END) AS bbox_width_non_null,
                    SUM(CASE WHEN is_visible IS NOT NULL THEN 1 ELSE 0 END) AS is_visible_non_null,
                    SUM(CASE WHEN became_enabled = 1 THEN 1 ELSE 0 END) AS became_enabled_true,
                    SUM(CASE WHEN newly_appeared = 1 THEN 1 ELSE 0 END) AS newly_appeared_true,
                    SUM(CASE WHEN href_mutated = 1 THEN 1 ELSE 0 END) AS href_mutated_true,
                    SUM(CASE WHEN in_shadow = 1 THEN 1 ELSE 0 END) AS in_shadow_true,
                    SUM(CASE WHEN above_fold IS NOT NULL THEN 1 ELSE 0 END) AS above_fold_non_null,
                    SUM(CASE WHEN is_chosen = 1 THEN 1 ELSE 0 END) AS chosen_count
                FROM v5_candidates
                """
            ).fetchone()
            return {
                "total_attempts": int(att or 0),
                "total_hops": int(hops or 0),
                "total_candidates": int(row["total_candidates"] or 0),
                "bbox_width_non_null": int(row["bbox_width_non_null"] or 0),
                "is_visible_non_null": int(row["is_visible_non_null"] or 0),
                "became_enabled_true": int(row["became_enabled_true"] or 0),
                "newly_appeared_true": int(row["newly_appeared_true"] or 0),
                "href_mutated_true": int(row["href_mutated_true"] or 0),
                "in_shadow_true": int(row["in_shadow_true"] or 0),
                "above_fold_non_null": int(row["above_fold_non_null"] or 0),
                "chosen_count": int(row["chosen_count"] or 0),
            }
