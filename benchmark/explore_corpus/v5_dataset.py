"""MossDL V5 Unified Trajectory Dataset Schema (``v5_trajectory_v1``).

Defines an iron-hard, privacy-minimized JSONL dataset schema that supports
**both** V5 training and evaluation targets from a single canonical record per
site attempt:

1. **Per-hop candidate ranking (GBDT)** via ``hops[*].candidates`` (with live
   Clearcote geometry, visibility, shadow DOM, and cross-hop temporal diffs),
   ``candidates_digest`` (SHA-256 binding labels to exact candidate bytes), and
   multi-valid / decoy / unknown ``labels`` + optional ``candidate_ranks``.
2. **Final-link discovery & route ranking** via ``terminal`` (``status``,
   ``terminal_links`` with equivalence groups & route ranks, and
   ``route_summary``).
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import os
import json
import math
from pathlib import Path
import re
from typing import Any, Iterable, Mapping, Sequence
import urllib.parse

from engine.explore_features import (
    FEATURE_COUNT,
    ExploreFeaturePageContext,
    extract_page_features,
)
from .split_audit import SplitAudit, audit_snapshots
from scripts.data_factory.store import extract_root_domain
from .v5_hop_recorder import redact_url
from .v5_evidence import context_vector, validate_network

SCHEMA_VERSION = "v5_trajectory_v1"

VALID_SPLITS: frozenset[str] = frozenset({"train", "val", "frozen_holdout", "development"})
VALID_METHOD_TIERS: frozenset[str] = frozenset({"static_http", "clearcote", "camoufox", "plugin"})
VALID_HOP_ACTIONS: frozenset[str] = frozenset({"click", "wait_countdown", "stop", "handoff"})
VALID_TERMINAL_STATUSES: frozenset[str] = frozenset({
    "verified_download",
    "observed_download",
    "provider_handoff",
    "multipart_package",
    "captcha_gate",
    "login_gate",
    "blocked_gate",
    "dead_or_empty",
    "budget_exhausted",
    "error",
})

REQUIRED_CANDIDATE_FIELDS: tuple[str, ...] = (
    "index",
    "tag",
    "text",
    "href_host",
    "href_path_shape",
    "dom_region",
    "is_visible",
    "is_disabled",
    "in_shadow",
    "frame_index",
    "bbox_width",
    "bbox_height",
    "bbox_top",
    "above_fold",
    "newly_appeared",
    "became_enabled",
    "href_mutated",
    "hop_index",
)

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{16,}$")
_LONG_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{24,}$")
_NUMERIC_SEG_RE = re.compile(r"^\d{4,}$")
_FILE_EXT_TAIL_RE = re.compile(r"(\.[a-z0-9]{1,8})$", re.I)
_SECRET_QUERY_RE = re.compile(
    r"(?:^|[?&])(?:token|sig|signature|key|auth|expires|exp|hash|password|passwd|secret|"
    r"access_token|x-amz-signature|x-amz-credential|x-goog-signature|dl_token|download_token)=",
    re.I,
)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 ``Z`` format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _opt_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    return None


def _opt_bool(value: Any) -> bool | None:
    if value is None:
        return None
    return bool(value)


def normalize_href_path_shape(raw_url: str | None) -> str:
    """Compute a privacy-minimized URL path shape preserving file extensions.

    Strips scheme, host, query parameters, fragments, and replaces long
    opaque/hex/numeric tokens with ``<token>`` / ``<num>`` while keeping
    structural path segments and file extensions intact.
    """
    if not isinstance(raw_url, str):
        return ""
    redacted, _ = redact_url(raw_url)
    if not redacted:
        return ""
    if redacted.endswith(":") and "://" not in redacted:
        return redacted

    try:
        parsed = urllib.parse.urlsplit(redacted)
    except ValueError:
        return ""
    path = parsed.path or ""
    if not path:
        return ""

    parts = path.split("/")
    shaped: list[str] = []
    for seg in parts:
        if not seg:
            shaped.append("")
            continue
        ext_match = _FILE_EXT_TAIL_RE.search(seg)
        ext = ext_match.group(1).lower() if ext_match else ""
        stem = seg[: -len(ext)] if ext else seg

        if _NUMERIC_SEG_RE.fullmatch(stem):
            shaped.append(f"<num>{ext}")
        elif _HEX_TOKEN_RE.fullmatch(stem) or _LONG_TOKEN_RE.fullmatch(stem):
            shaped.append(f"<token>{ext}")
        else:
            shaped.append(seg[:64])

    result = "/".join(shaped)
    return result[:160]


def url_redaction_errors(url_str: Any, field_name: str) -> list[str]:
    """Validate that a ``*_redacted`` URL contains no query tokens, fragments, or credentials."""
    errs: list[str] = []
    if not isinstance(url_str, str):
        return [f"{field_name}: must be a string"]
    if not url_str:
        return errs
    if "?" in url_str:
        errs.append(f"{field_name}: contains unredacted query string ('?')")
    if "#" in url_str:
        errs.append(f"{field_name}: contains unredacted fragment ('#')")
    if _SECRET_QUERY_RE.search(url_str):
        errs.append(f"{field_name}: contains secret/token query key")
    try:
        parsed = urllib.parse.urlsplit(url_str)
    except ValueError:
        errs.append(f"{field_name}: malformed URL")
        return errs
    if parsed.username is not None or parsed.password is not None:
        errs.append(f"{field_name}: contains embedded credentials")
    if parsed.query:
        errs.append(f"{field_name}: non-empty URL query")
    if parsed.fragment:
        errs.append(f"{field_name}: non-empty URL fragment")
    return errs


def compute_candidates_digest(candidates: Sequence[Mapping[str, Any]]) -> str:
    """Deterministic SHA-256 digest over canonical candidate JSON bytes."""
    canonical = json.dumps(
        list(candidates),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def compute_record_id(
    *,
    schema_version: str,
    site_id: str,
    source: str,
    split: str,
    start_url_redacted: str,
    method_tier: str,
    annotator: str,
    hops: Sequence[Mapping[str, Any]],
    terminal: Mapping[str, Any],
) -> str:
    """Compute a deterministic SHA-256 ``record_id`` from canonical record identity."""
    payload = {
        "schema_version": schema_version,
        "site_id": site_id,
        "source": source,
        "split": split,
        "start_url_redacted": start_url_redacted,
        "method_tier": method_tier,
        "annotator": annotator,
        "hop_digests": [
            {
                "hop_index": h.get("hop_index"),
                "action": h.get("action"),
                "chosen_index": h.get("chosen_index"),
                "candidates_digest": h.get("candidates_digest"),
            }
            for h in hops
        ],
        "terminal_status": terminal.get("status"),
        "terminal_urls": [
            str(link.get("url_redacted") or "")
            for link in (terminal.get("terminal_links") or [])
            if isinstance(link, Mapping)
        ],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_candidate(
    raw: Mapping[str, Any],
    *,
    index: int | None = None,
    hop_index: int = 0,
) -> dict[str, Any]:
    """Normalize a raw Clearcote or V5HopRecorder candidate into canonical schema."""
    idx_val = index
    if idx_val is None:
        raw_idx = raw.get("index", raw.get("candidate_index", 0))
        idx_val = int(raw_idx) if _is_int(raw_idx) else 0

    raw_href = str(raw.get("href") or raw.get("href_redacted") or raw.get("url") or "")
    _, derived_host = redact_url(raw_href)
    href_host = str(raw.get("href_host") or derived_host or "").strip().lower()
    if href_host.startswith("www."):
        href_host = href_host[4:]

    path_shape = str(raw.get("href_path_shape") or "").strip()
    if not path_shape and raw_href:
        path_shape = normalize_href_path_shape(raw_href)

    is_visible = _opt_bool(raw["is_visible"] if "is_visible" in raw else raw.get("visible"))
    is_disabled = _opt_bool(raw["is_disabled"] if "is_disabled" in raw else raw.get("disabled"))
    in_shadow = _opt_bool(raw.get("in_shadow"))

    frame_raw = raw.get("frame_index", -1)
    frame_index = int(frame_raw) if _is_int(frame_raw) else -1

    cand: dict[str, Any] = {
        "index": int(idx_val),
        "tag": str(raw.get("tag") or "a").strip().lower(),
        "text": str(raw.get("text") or "")[:200],
        "href_host": href_host,
        "href_path_shape": path_shape,
        "dom_region": str(raw.get("dom_region") or "").strip().lower(),
        "is_visible": is_visible,
        "is_disabled": is_disabled,
        "in_shadow": in_shadow,
        "frame_index": frame_index,
        "bbox_width": _opt_float(raw.get("bbox_width")),
        "bbox_height": _opt_float(raw.get("bbox_height")),
        "bbox_top": _opt_float(raw.get("bbox_top")),
        "above_fold": _opt_bool(raw.get("above_fold")),
        "newly_appeared": _opt_bool(raw.get("newly_appeared")),
        "became_enabled": _opt_bool(raw.get("became_enabled")),
        "href_mutated": _opt_bool(raw.get("href_mutated")),
        "hop_index": int(raw.get("hop_index", hop_index)),
    }

    # Optional privacy-safe metadata helpful for feature parity & oracle labeling.
    elem_id = str(raw.get("element_id") or raw.get("id") or "").strip()
    if elem_id:
        cand["element_id"] = elem_id[:120]
    classes = raw.get("element_classes") or raw.get("classes")
    if isinstance(classes, (list, tuple)) and classes:
        cand["element_classes"] = [str(c)[:64] for c in classes[:20]]
    if "has_signed_token_params" in raw and raw["has_signed_token_params"] is not None:
        cand["has_signed_token_params"] = bool(raw["has_signed_token_params"])

    if raw.get("context_v1") is not None:
        context_vector(raw["context_v1"])
        cand["context_v1"] = dict(raw["context_v1"])
    return cand


def build_labels(
    *,
    valid_indices: Sequence[int] = (),
    decoy_indices: Sequence[int] = (),
    unknown_indices: Sequence[int] = (),
    candidate_ranks: Mapping[str | int, int] | None = None,
) -> dict[str, Any]:
    """Construct a canonical per-hop ``labels`` block."""
    labels: dict[str, Any] = {
        "valid_indices": [int(i) for i in valid_indices],
        "decoy_indices": [int(i) for i in decoy_indices],
        "unknown_indices": [int(i) for i in unknown_indices],
    }
    if candidate_ranks is not None:
        labels["candidate_ranks"] = {str(k): int(v) for k, v in candidate_ranks.items()}
    return labels


def build_hop(
    *,
    hop_index: int,
    page_url: str,
    viewport_height: int = 800,
    action: str = "click",
    chosen_index: int | None = None,
    outcome: str = "",
    candidates: Sequence[Mapping[str, Any]] = (),
    labels: Mapping[str, Any] | None = None,
    already_normalized: bool = False,
) -> dict[str, Any]:
    """Construct a canonical hop dict with SHA-256 ``candidates_digest``."""
    page_url_redacted, _ = redact_url(page_url)
    norm_cands = (
        [dict(c) for c in candidates]
        if already_normalized
        else [build_candidate(c, hop_index=hop_index) for c in candidates]
    )
    digest = compute_candidates_digest(norm_cands)
    return {
        "hop_index": int(hop_index),
        "page_url_redacted": page_url_redacted,
        "viewport_height": int(viewport_height) if viewport_height and viewport_height > 0 else 800,
        "action": str(action),
        "chosen_index": None if chosen_index is None else int(chosen_index),
        "outcome": str(outcome or ""),
        "candidates_digest": digest,
        "candidates": norm_cands,
        "labels": dict(labels) if labels is not None else None,
    }


def build_terminal_link(
    *,
    url: str,
    host: str | None = None,
    filename: str | None = None,
    content_type: str | None = None,
    size_bytes: int | None = None,
    sha256: str | None = None,
    equivalence_group: str = "primary",
    verified: bool = False,
    route_rank: int = 1,
) -> dict[str, Any]:
    """Construct a canonical ``terminal_links[*]`` entry with redacted URL."""
    url_redacted, derived_host = redact_url(url)
    resolved_host = (host or derived_host or "").strip().lower()
    if resolved_host.startswith("www."):
        resolved_host = resolved_host[4:]
    return {
        "url_redacted": url_redacted,
        "host": resolved_host,
        "filename": filename,
        "content_type": content_type,
        "size_bytes": None if size_bytes is None else int(size_bytes),
        "sha256": sha256,
        "equivalence_group": str(equivalence_group or "primary"),
        "verified": bool(verified),
        "route_rank": int(route_rank),
    }


def build_terminal(
    *,
    status: str,
    terminal_links: Sequence[Mapping[str, Any]] = (),
    total_hops: int = 0,
    consequential_clicks: int = 0,
    needed_browser: bool | None = True,
    notes: str = "",
) -> dict[str, Any]:
    """Construct a canonical ``terminal`` block."""
    return {
        "status": str(status),
        "terminal_links": [dict(link) for link in terminal_links],
        "route_summary": {
            "total_hops": int(total_hops),
            "consequential_clicks": int(consequential_clicks),
            "needed_browser": None if needed_browser is None else bool(needed_browser),
            "notes": str(notes or ""),
        },
    }


def build_record(
    *,
    site_id: str,
    source: str,
    split: str = "train",
    start_url: str,
    method_tier: str = "clearcote",
    annotator: str = "harness_oracle",
    hops: Sequence[Mapping[str, Any]] = (),
    terminal: Mapping[str, Any],
    elapsed_ms: float = 0.0,
    recorded_at_utc: str | None = None,
    record_id: str | None = None,
) -> dict[str, Any]:
    """Construct a canonical ``v5_trajectory_v1`` record with deterministic ``record_id``."""
    start_url_redacted, _ = redact_url(start_url)
    hops_list = [dict(h) for h in hops]
    terminal_dict = dict(terminal)
    rid = record_id or compute_record_id(
        schema_version=SCHEMA_VERSION,
        site_id=site_id,
        source=source,
        split=split,
        start_url_redacted=start_url_redacted,
        method_tier=method_tier,
        annotator=annotator,
        hops=hops_list,
        terminal=terminal_dict,
    )
    return {
        "record_id": rid,
        "schema_version": SCHEMA_VERSION,
        "site_id": str(site_id),
        "source": str(source),
        "split": str(split),
        "start_url_redacted": start_url_redacted,
        "method_tier": str(method_tier),
        "annotator": str(annotator),
        "recorded_at_utc": recorded_at_utc or utc_now_iso(),
        "elapsed_ms": round(max(0.0, float(elapsed_ms)), 3),
        "hops": hops_list,
        "terminal": terminal_dict,
    }


def hop_to_feature_candidates(hop: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Convert a ``v5_trajectory_v1`` hop's candidates for ``extract_page_features()``."""
    out: list[dict[str, Any]] = []
    hop_idx = int(hop.get("hop_index", 0))
    for cand in hop.get("candidates") or ():
        host = str(cand.get("href_host") or "").strip()
        path_shape = str(cand.get("href_path_shape") or "").strip()
        if host:
            synthetic_url = f"https://{host}{path_shape}" if path_shape.startswith("/") else f"https://{host}/{path_shape}" if path_shape else f"https://{host}"
        else:
            synthetic_url = path_shape

        out.append({
            "id": str(cand.get("element_id") or f"cand_{cand.get('index', len(out))}"),
            "url": synthetic_url,
            "text": str(cand.get("text") or ""),
            "host": host,
            "tag": str(cand.get("tag") or "a"),
            "dom_region": str(cand.get("dom_region") or ""),
            "element_classes": list(cand.get("element_classes") or []),
            "bbox_width": 0.0 if cand.get("bbox_width") is None else float(cand["bbox_width"]),
            "bbox_height": 0.0 if cand.get("bbox_height") is None else float(cand["bbox_height"]),
            "bbox_top": None if cand.get("bbox_top") is None else float(cand["bbox_top"]),
            "above_fold": cand.get("above_fold"),
            "is_visible": True if cand.get("is_visible") is None else bool(cand["is_visible"]),
            "is_disabled": False if cand.get("is_disabled") is None else bool(cand["is_disabled"]),
            "newly_appeared": bool(cand.get("newly_appeared")) if cand.get("newly_appeared") is not None else False,
            "became_enabled": bool(cand.get("became_enabled")) if cand.get("became_enabled") is not None else False,
            "href_mutated": bool(cand.get("href_mutated")) if cand.get("href_mutated") is not None else False,
            "hop_index": int(cand.get("hop_index", hop_idx)),
        })
    return out


def extract_hop_features(hop: Mapping[str, Any], *, page_title: str = "") -> list[list[float]]:
    """Run the canonical 36-feature extractor on a ``v5_trajectory_v1`` hop."""
    from .v5_teacher import preserved_rows
    live = preserved_rows(hop.get("candidates") or [])
    if live is not None:
        return live
    cands = hop_to_feature_candidates(hop)
    if not cands:
        return []
    vp_h = hop.get("viewport_height", 800)
    ctx = ExploreFeaturePageContext(
        page_title=page_title,
        source_url=str(hop.get("page_url_redacted") or ""),
        viewport_height=float(vp_h) if _is_finite_number(vp_h) and float(vp_h) > 0 else 800.0,
    )
    return extract_page_features(cands, ctx)


def extract_context_features(hop: Mapping[str, Any], *, page_title: str = "") -> list[list[float]]:
    """Experimental, never feed post-click evidence or labels to the ranker."""
    return with_context(hop, extract_hop_features(hop, page_title=page_title))


def with_context(hop, rows):
    return [list(row) + context_vector(c.get("context_v1"))
            for row, c in zip(rows, hop["candidates"], strict=True)]


def extract_goal_features(hop):
    """Explicit 54-column experiment. Legacy snapshots cannot acquire a goal retroactively."""
    rows = extract_context_features(hop)
    if not hop.get("goal_v1") or any("goal_v1" not in c for c in hop["candidates"]):
        raise ValueError("Missing live goal evidence")
    return [row + c["goal_v1"] for row, c in zip(rows, hop["candidates"], strict=True)]


def check_train_identity(site_id: str, start_host: str, audit: SplitAudit) -> list[str]:
    errs: list[str] = []
    if site_id and site_id in audit.blocked_train_ids:
        errs.append(f"split_audit: site_id {site_id!r} is in blocked_train_ids")

    if start_host and "." in start_host:
        root = extract_root_domain(start_host)
        if root in audit.blocked_roots:
            errs.append(f"split_audit: start root domain {root!r} overlaps held-out split")
    return errs


def validate_record(
    rec: Mapping[str, Any],
    *,
    train_only: bool = False,
    check_split_audit: bool = False,
    audit: SplitAudit | None = None,
    feature_rows: dict[int, list] | None = None,
) -> list[str]:
    """Strictly validate a ``v5_trajectory_v1`` record.

    Returns a list of human-readable error strings (empty list == valid).
    """
    errors: list[str] = []
    if not isinstance(rec, Mapping):
        return ["record must be a mapping"]

    # 1. Top-level metadata & provenance
    if rec.get("schema_version") != SCHEMA_VERSION:
        errors.append(
            f"schema_version: expected {SCHEMA_VERSION!r}, got {rec.get('schema_version')!r}"
        )

    rid = rec.get("record_id")
    if not isinstance(rid, str) or not _SHA256_HEX_RE.fullmatch(rid):
        errors.append("record_id: must be a 64-char lowercase hex SHA-256 digest")

    for req_str in ("site_id", "source", "annotator", "recorded_at_utc"):
        val = rec.get(req_str)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"{req_str}: must be a non-empty string")

    split = rec.get("split")
    if split not in VALID_SPLITS:
        errors.append(f"split: invalid value {split!r}; expected one of {sorted(VALID_SPLITS)}")
    elif train_only and split != "train":
        errors.append(f"split: training records must have split='train', got {split!r}")

    method_tier = rec.get("method_tier")
    if method_tier not in VALID_METHOD_TIERS:
        errors.append(
            f"method_tier: invalid value {method_tier!r}; expected one of {sorted(VALID_METHOD_TIERS)}"
        )

    if "start_url_redacted" not in rec or not isinstance(rec.get("start_url_redacted"), str):
        errors.append("start_url_redacted: must be a string")
    else:
        errors.extend(url_redaction_errors(rec["start_url_redacted"], "start_url_redacted"))

    elapsed = rec.get("elapsed_ms")
    if not _is_finite_number(elapsed) or float(elapsed) < 0.0:
        errors.append("elapsed_ms: must be a finite non-negative number")

    if (check_split_audit or train_only) and split == "train":
        _, host = redact_url(str(rec.get("start_url_redacted") or ""))
        errors.extend(check_train_identity(str(rec.get("site_id") or "").strip(), host,
                                           audit if audit is not None else audit_snapshots()))

    # 2. Per-hop candidate data & labels
    hops = rec.get("hops")
    if not isinstance(hops, list):
        errors.append("hops: must be a list")
    else:
        seen_hop_indices: set[int] = set()
        for h_pos, hop in enumerate(hops):
            prefix = f"hops[{h_pos}]"
            if not isinstance(hop, Mapping):
                errors.append(f"{prefix}: must be a mapping")
                continue

            try:
                validate_network(hop.get("network_v1", []))
                if "goal_v1" in rec or "goal_v1" in hop:
                    goal = rec.get("goal_v1")
                    if not isinstance(goal, str) or not goal.strip() or hop.get("goal_v1") != goal:
                        errors.append(f"{prefix}: goal does not match the pinned artifact")
                    if "network_v1" not in hop:
                        errors.append(f"{prefix}: missing network evidence")
            except ValueError as exc:
                errors.append(f"{prefix}: {exc}")
            h_idx = hop.get("hop_index")
            if not _is_int(h_idx) or h_idx < 0:
                errors.append(f"{prefix}.hop_index: must be a non-negative int")
            elif h_idx in seen_hop_indices:
                errors.append(f"{prefix}.hop_index: duplicate hop_index {h_idx}")
            else:
                seen_hop_indices.add(h_idx)

            if not isinstance(hop.get("page_url_redacted"), str):
                errors.append(f"{prefix}.page_url_redacted: must be a string")
            else:
                errors.extend(
                    url_redaction_errors(hop["page_url_redacted"], f"{prefix}.page_url_redacted")
                )

            vp_h = hop.get("viewport_height")
            if not _is_int(vp_h) or vp_h <= 0:
                errors.append(f"{prefix}.viewport_height: must be a positive int")

            action = hop.get("action")
            if action not in VALID_HOP_ACTIONS:
                errors.append(
                    f"{prefix}.action: invalid value {action!r}; expected one of {sorted(VALID_HOP_ACTIONS)}"
                )

            if not isinstance(hop.get("outcome"), str):
                errors.append(f"{prefix}.outcome: must be a string")

            cands = hop.get("candidates")
            cand_indices: set[int] = set()
            if not isinstance(cands, list):
                errors.append(f"{prefix}.candidates: must be a list")
            else:
                expected_digest = compute_candidates_digest(cands)
                actual_digest = hop.get("candidates_digest")
                if not isinstance(actual_digest, str) or actual_digest != expected_digest:
                    errors.append(
                        f"{prefix}.candidates_digest: mismatch (expected {expected_digest[:12]}..., "
                        f"got {str(actual_digest)[:12]}...)"
                    )

                for c_pos, cand in enumerate(cands):
                    cp = f"{prefix}.candidates[{c_pos}]"
                    if not isinstance(cand, Mapping):
                        errors.append(f"{cp}: must be a mapping")
                        continue
                    for req_f in REQUIRED_CANDIDATE_FIELDS:
                        if req_f not in cand:
                            errors.append(f"{cp}: missing required field {req_f!r}")
                    if "goal_v1" in rec:
                        if any(cand.get(k) is None for k in ("context_v1", "goal_v1", "policy_v1")):
                            errors.append(f"{cp}: incomplete teacher evidence")
                    elif "goal_v1" in cand or "policy_v1" in cand:
                        errors.append(f"{cp}: teacher inputs require a pinned goal")
                    c_idx = cand.get("index")
                    if not _is_int(c_idx) or c_idx < 0:
                        errors.append(f"{cp}.index: must be a non-negative int")
                    elif c_idx in cand_indices:
                        errors.append(f"{cp}.index: duplicate candidate index {c_idx}")
                    else:
                        cand_indices.add(c_idx)

                    try:
                        context_vector(cand.get("context_v1"))
                    except ValueError as exc:
                        errors.append(f"{cp}: {exc}")
                    if not _is_int(cand.get("frame_index")):
                        errors.append(f"{cp}.frame_index: must be an int")
                    if not _is_int(cand.get("hop_index")) or cand.get("hop_index", -1) < 0:
                        errors.append(f"{cp}.hop_index: must be a non-negative int")

                    path_shape = cand.get("href_path_shape")
                    if not isinstance(path_shape, str):
                        errors.append(f"{cp}.href_path_shape: must be a string")
                    elif "?" in path_shape or _SECRET_QUERY_RE.search(path_shape):
                        errors.append(f"{cp}.href_path_shape: contains unredacted query string")

                chosen = hop.get("chosen_index")
                if chosen is not None:
                    if not _is_int(chosen):
                        errors.append(f"{prefix}.chosen_index: must be an int or None")
                    elif cands and chosen not in cand_indices:
                        errors.append(
                            f"{prefix}.chosen_index: {chosen} not in candidate indices {sorted(cand_indices)}"
                        )

                # Validate labels (nullable)
                labels = hop.get("labels")
                if labels is not None:
                    if not isinstance(labels, Mapping):
                        errors.append(f"{prefix}.labels: must be a mapping or None")
                    else:
                        sets_by_name: dict[str, set[int]] = {}
                        for lname in ("valid_indices", "decoy_indices", "unknown_indices"):
                            raw_list = labels.get(lname)
                            if not isinstance(raw_list, list):
                                errors.append(f"{prefix}.labels.{lname}: must be a list")
                                sets_by_name[lname] = set()
                                continue
                            seen_l: set[int] = set()
                            for val in raw_list:
                                if not _is_int(val):
                                    errors.append(f"{prefix}.labels.{lname}: non-int entry {val!r}")
                                    continue
                                if val in seen_l:
                                    errors.append(f"{prefix}.labels.{lname}: duplicate index {val}")
                                seen_l.add(val)
                                if val not in cand_indices:
                                    errors.append(
                                        f"{prefix}.labels.{lname}: index {val} out of bounds for hop candidates"
                                    )
                            sets_by_name[lname] = seen_l

                        v_set = sets_by_name["valid_indices"]
                        d_set = sets_by_name["decoy_indices"]
                        u_set = sets_by_name["unknown_indices"]
                        if v_set & d_set:
                            errors.append(
                                f"{prefix}.labels: valid_indices and decoy_indices overlap on {sorted(v_set & d_set)}"
                            )
                        if v_set & u_set:
                            errors.append(
                                f"{prefix}.labels: valid_indices and unknown_indices overlap on {sorted(v_set & u_set)}"
                            )
                        if d_set & u_set:
                            errors.append(
                                f"{prefix}.labels: decoy_indices and unknown_indices overlap on {sorted(d_set & u_set)}"
                            )

                        ranks = labels.get("candidate_ranks")
                        if ranks is not None:
                            if not isinstance(ranks, Mapping):
                                errors.append(f"{prefix}.labels.candidate_ranks: must be a mapping")
                            else:
                                for rk_key, rk_val in ranks.items():
                                    if not isinstance(rk_key, str) or not rk_key.isdigit():
                                        errors.append(
                                            f"{prefix}.labels.candidate_ranks: key {rk_key!r} must be a numeric string"
                                        )
                                        continue
                                    rk_idx = int(rk_key)
                                    if rk_idx not in cand_indices:
                                        errors.append(
                                            f"{prefix}.labels.candidate_ranks: index {rk_idx} out of bounds"
                                        )
                                    elif v_set and rk_idx not in v_set:
                                        errors.append(
                                            f"{prefix}.labels.candidate_ranks: index {rk_idx} must be in valid_indices"
                                        )
                                    if not _is_int(rk_val) or rk_val < 1:
                                        errors.append(
                                            f"{prefix}.labels.candidate_ranks[{rk_key!r}]: rank must be int >= 1"
                                        )

                # 36-feature compatibility check via engine.explore_features
                if cands and not any(e.startswith(f"{prefix}.candidates[") for e in errors):
                    try:
                        feats = extract_hop_features(hop)
                        if feature_rows is not None:
                            feature_rows[h_pos] = with_context(hop, feats)
                        if len(feats) != len(cands):
                            errors.append(
                                f"{prefix}.features: expected {len(cands)} rows, got {len(feats)}"
                            )
                        else:
                            for r_i, row in enumerate(feats):
                                if len(row) != FEATURE_COUNT:
                                    errors.append(
                                        f"{prefix}.features[{r_i}]: expected {FEATURE_COUNT} features, got {len(row)}"
                                    )
                                    break
                                if not all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in row):
                                    errors.append(
                                        f"{prefix}.features[{r_i}]: contains non-finite feature value"
                                    )
                                    break
                    except Exception as exc:
                        errors.append(f"{prefix}.features: extract_page_features failed ({exc})")

    # 3. Terminal link & route data
    terminal = rec.get("terminal")
    if not isinstance(terminal, Mapping):
        errors.append("terminal: must be a mapping")
    else:
        t_status = terminal.get("status")
        if t_status not in VALID_TERMINAL_STATUSES:
            errors.append(
                f"terminal.status: invalid value {t_status!r}; expected one of {sorted(VALID_TERMINAL_STATUSES)}"
            )

        t_links = terminal.get("terminal_links")
        if not isinstance(t_links, list):
            errors.append("terminal.terminal_links: must be a list")
        else:
            for l_pos, link in enumerate(t_links):
                lp = f"terminal.terminal_links[{l_pos}]"
                if not isinstance(link, Mapping):
                    errors.append(f"{lp}: must be a mapping")
                    continue
                for req_k in (
                    "url_redacted",
                    "host",
                    "filename",
                    "content_type",
                    "size_bytes",
                    "sha256",
                    "equivalence_group",
                    "verified",
                    "route_rank",
                ):
                    if req_k not in link:
                        errors.append(f"{lp}: missing required field {req_k!r}")

                if isinstance(link.get("url_redacted"), str):
                    errors.extend(url_redaction_errors(link["url_redacted"], f"{lp}.url_redacted"))
                else:
                    errors.append(f"{lp}.url_redacted: must be a string")

                if not isinstance(link.get("host"), str):
                    errors.append(f"{lp}.host: must be a string")
                if not isinstance(link.get("equivalence_group"), str) or not link["equivalence_group"].strip():
                    errors.append(f"{lp}.equivalence_group: must be a non-empty string")
                if not isinstance(link.get("verified"), bool):
                    errors.append(f"{lp}.verified: must be a bool")
                rr = link.get("route_rank")
                if not _is_int(rr) or rr < 1:
                    errors.append(f"{lp}.route_rank: must be an int >= 1")
                sb = link.get("size_bytes")
                if sb is not None and (not _is_int(sb) or sb < 0):
                    errors.append(f"{lp}.size_bytes: must be None or non-negative int")
                sha = link.get("sha256")
                if sha is not None and (not isinstance(sha, str) or not _SHA256_HEX_RE.fullmatch(sha)):
                    errors.append(f"{lp}.sha256: must be None or 64-char hex SHA-256")

        rs = terminal.get("route_summary")
        if not isinstance(rs, Mapping):
            errors.append("terminal.route_summary: must be a mapping")
        else:
            for int_k in ("total_hops", "consequential_clicks"):
                v = rs.get(int_k)
                if not _is_int(v) or v < 0:
                    errors.append(f"terminal.route_summary.{int_k}: must be a non-negative int")
            nb = rs.get("needed_browser")
            if nb is not None and not isinstance(nb, bool):
                errors.append("terminal.route_summary.needed_browser: must be bool or None")
            if not isinstance(rs.get("notes"), str):
                errors.append("terminal.route_summary.notes: must be a string")

    return errors


def _write_line(fh, rec):
    fh.write(json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n")


class CaptureShard:
    """Single-writer train shard. Each completed capture survives a later failed task."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.audit = audit_snapshots()
        self.ids = set()

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("x", encoding="utf-8", newline="\n")
        return self

    def append(self, record):
        errors = validate_record(record, train_only=True, audit=self.audit)
        if errors:
            raise ValueError("; ".join(errors))
        if record["record_id"] in self.ids:
            raise ValueError("Duplicate record in capture shard")
        _write_line(self.file, record)
        self.file.flush()
        os.fsync(self.file.fileno())
        self.ids.add(record["record_id"])

    def __exit__(self, *exc):
        self.file.close()


def write_jsonl(
    path: Path | str,
    records: Iterable[Mapping[str, Any]],
    *,
    validate: bool = True,
    train_only: bool = False,
    append: bool = False,
) -> int:
    """Write ``v5_trajectory_v1`` records to a JSONL file.

    Raises ``ValueError`` if ``validate=True`` and any record fails validation.
    Returns the number of records written.
    """
    audit = audit_snapshots() if train_only else None
    items = [dict(r) for r in records]
    if validate or train_only:
        all_errs: list[str] = []
        for idx, rec in enumerate(items):
            errs = validate_record(rec, train_only=train_only, audit=audit)
            if errs:
                all_errs.append(f"record[{idx}] ({rec.get('site_id', '?')}): " + "; ".join(errs))
        if all_errs:
            raise ValueError("v5_trajectory_v1 validation failed:\n" + "\n".join(all_errs))

    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with out_path.open(mode, encoding="utf-8", newline="\n") as fh:
        for rec in items:
            _write_line(fh, rec)
    return len(items)


def read_jsonl(
    path: Path | str,
    *,
    validate: bool = False,
    train_only: bool = False,
) -> list[dict[str, Any]]:
    """Read ``v5_trajectory_v1`` records from a JSONL file."""
    audit = audit_snapshots() if train_only else None
    in_path = Path(path)
    records: list[dict[str, Any]] = []
    with in_path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            line = raw_line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if validate or train_only:
                errs = validate_record(rec, train_only=train_only, audit=audit)
                if errs:
                    raise ValueError(f"{in_path}:{line_no}: " + "; ".join(errs))
            records.append(rec)
    return records


def summarize_dataset(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute comprehensive dataset statistics, live feature coverage, and 36-feature parity."""
    valid_records = 0
    invalid_records = 0
    total_hops = 0
    total_candidates = 0
    labeled_hops = 0
    valid_labels = 0
    decoy_labels = 0
    unknown_labels = 0
    labeled_pairs = 0
    feature_parity_pass_hops = 0
    feature_parity_total_hops = 0

    terminal_status_counts: Counter[str] = Counter()
    split_counts: Counter[str] = Counter()
    method_tier_counts: Counter[str] = Counter()
    coverage: dict[str, int] = {
        "bbox_width_non_null": 0,
        "is_visible_non_null": 0,
        "above_fold_non_null": 0,
        "newly_appeared_true": 0,
        "became_enabled_true": 0,
        "href_mutated_true": 0,
        "in_shadow_true": 0,
    }

    for rec in records:
        errs = validate_record(rec)
        if not errs:
            valid_records += 1
        else:
            invalid_records += 1

        split_counts[str(rec.get("split") or "unknown")] += 1
        method_tier_counts[str(rec.get("method_tier") or "unknown")] += 1
        term = rec.get("terminal") or {}
        if isinstance(term, Mapping):
            terminal_status_counts[str(term.get("status") or "unknown")] += 1

        for hop in rec.get("hops") or ():
            if not isinstance(hop, Mapping):
                continue
            total_hops += 1
            cands = hop.get("candidates") or []
            total_candidates += len(cands)

            for c in cands:
                if not isinstance(c, Mapping):
                    continue
                if c.get("bbox_width") is not None:
                    coverage["bbox_width_non_null"] += 1
                if c.get("is_visible") is not None:
                    coverage["is_visible_non_null"] += 1
                if c.get("above_fold") is not None:
                    coverage["above_fold_non_null"] += 1
                if c.get("newly_appeared") is True:
                    coverage["newly_appeared_true"] += 1
                if c.get("became_enabled") is True:
                    coverage["became_enabled_true"] += 1
                if c.get("href_mutated") is True:
                    coverage["href_mutated_true"] += 1
                if c.get("in_shadow") is True:
                    coverage["in_shadow_true"] += 1

            labels = hop.get("labels")
            if isinstance(labels, Mapping):
                labeled_hops += 1
                nv = len(labels.get("valid_indices") or [])
                nd = len(labels.get("decoy_indices") or [])
                nu = len(labels.get("unknown_indices") or [])
                valid_labels += nv
                decoy_labels += nd
                unknown_labels += nu
                labeled_pairs += nv * nd

            if cands:
                feature_parity_total_hops += 1
                try:
                    feats = extract_hop_features(hop)
                    if (
                        len(feats) == len(cands)
                        and all(
                            len(row) == FEATURE_COUNT
                            and all(math.isfinite(float(v)) for v in row)
                            for row in feats
                        )
                    ):
                        feature_parity_pass_hops += 1
                except Exception:
                    pass

    return {
        "schema_version": SCHEMA_VERSION,
        "total_records": len(records),
        "valid_records": valid_records,
        "invalid_records": invalid_records,
        "total_hops": total_hops,
        "total_candidates": total_candidates,
        "labeled_hops": labeled_hops,
        "valid_candidate_labels": valid_labels,
        "decoy_candidate_labels": decoy_labels,
        "unknown_candidate_labels": unknown_labels,
        "labeled_pairs": labeled_pairs,
        "terminal_status_counts": dict(sorted(terminal_status_counts.items())),
        "split_counts": dict(sorted(split_counts.items())),
        "method_tier_counts": dict(sorted(method_tier_counts.items())),
        "live_feature_coverage": coverage,
        "feature_parity_pass_hops": feature_parity_pass_hops,
        "feature_parity_total_hops": feature_parity_total_hops,
    }


def format_dataset_summary(summary: Mapping[str, Any]) -> str:
    """Render ``summarize_dataset()`` output as a clean, human-readable summary."""
    cov = summary.get("live_feature_coverage") or {}
    lines = [
        f"=== MossDL {summary.get('schema_version', SCHEMA_VERSION)} Dataset Summary ===",
        f"Records:        {summary['total_records']} (valid={summary['valid_records']}, invalid={summary['invalid_records']})",
        f"Hops / Cands:   {summary['total_hops']} hops, {summary['total_candidates']} candidates",
        f"Labels:         {summary['labeled_hops']} labeled hops | valid={summary['valid_candidate_labels']}, decoy={summary['decoy_candidate_labels']}, unknown={summary['unknown_candidate_labels']} | pairs={summary['labeled_pairs']}",
        f"36-Feat Parity: {summary['feature_parity_pass_hops']}/{summary['feature_parity_total_hops']} candidate hops passed",
        f"Splits:         {summary['split_counts']}",
        f"Method Tiers:   {summary['method_tier_counts']}",
        f"Terminal:       {summary['terminal_status_counts']}",
        (
            "Live Coverage:  "
            f"bbox={cov.get('bbox_width_non_null', 0)}, "
            f"visible={cov.get('is_visible_non_null', 0)}, "
            f"above_fold={cov.get('above_fold_non_null', 0)}, "
            f"newly_appeared={cov.get('newly_appeared_true', 0)}, "
            f"became_enabled={cov.get('became_enabled_true', 0)}, "
            f"href_mutated={cov.get('href_mutated_true', 0)}, "
            f"in_shadow={cov.get('in_shadow_true', 0)}"
        ),
    ]
    return "\n".join(lines)


def verified_mirror_labels(attempts, *, expected_sha256: str, position: int = 0):
    """Combine separate replays of one decision for review, leaving all other options unknown."""
    if not attempts or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256) or position < 0:
        raise ValueError("Require replays and a pinned SHA-256")
    valid = set()
    key = None
    for attempt in attempts:
        hops = attempt["hops"]
        if position >= len(hops) or validate_record(attempt):
            raise ValueError("Invalid replay")
        hop = hops[position]
        identity = (attempt["split"], attempt["site_id"], attempt["start_url_redacted"],
                    tuple((h["page_url_redacted"], h["candidates_digest"], h["chosen_index"])
                          for h in hops[:position]), hop["page_url_redacted"], hop["candidates_digest"])
        if key is not None and key != identity:
            raise ValueError("Different replay snapshot or split")
        key = identity
        terminal = attempt["terminal"]
        links = terminal["terminal_links"]
        if (terminal["status"] == "verified_download" and len(links) == 1
                and links[0]["verified"] is True and links[0]["sha256"] == expected_sha256
                and hop["action"] == "click" and hop["chosen_index"] is not None
                and hop["outcome"] not in ("click_missed", "click_error")):
            valid.add(hop["chosen_index"])
    indices = {c["index"] for c in hop["candidates"]}
    return build_labels(valid_indices=sorted(valid), unknown_indices=sorted(indices - valid),
                        candidate_ranks={i: 1 for i in sorted(valid)})
