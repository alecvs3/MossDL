"""Failure classifier and VCR cassette auto-diff for MossDL Sentinel Layer 3."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from engine.challenge_classifier import classify as classify_challenge
from engine.challenge_classifier import response_observation
from engine.errors import NeedsCaptcha, NeedsUser, ProviderMappedError, ProviderUnavailable, QuotaExceeded
from engine.provider_sdk import ProviderContractError
from tests.canary.vcr.cassette import CASSETTES_DIR, VCRCassette, cassette_path, load_cassette

DEAD_FIXTURE = "DEAD_FIXTURE"
BOT_CHALLENGE = "BOT_CHALLENGE"
TRANSPORT_REJECTED = "TRANSPORT_REJECTED"
PARSER_BROKEN = "PARSER_BROKEN"
NEEDS_AUTH = "NEEDS_AUTH"

ALL_FAILURE_CATEGORIES = (DEAD_FIXTURE, BOT_CHALLENGE, TRANSPORT_REJECTED, PARSER_BROKEN, NEEDS_AUTH)
HANDOFF_CATEGORIES = frozenset({BOT_CHALLENGE, TRANSPORT_REJECTED})

_OFFLINE_RE = re.compile(
    r"(?i)(file\s+(?:not\s+found|was\s+deleted|has\s+been\s+(?:deleted|removed)|expired|no\s+longer\s+available|does\s+not\s+exist)"
    r"|not\s+found|item\s+was\s+not\s+found|no\s+such\s+file|link\s+(?:is\s+)?dead|taken\s+down|dmca|http\s+(?:404|410)\b"
    r"|transfer\.it\s+api\s+error\s*-8\b)"
)
_CHALLENGE_RE = re.compile(
    r"(?i)(cloudflare|turnstile|cf-turnstile|cf-mitigated|just\s+a\s+moment|attention\s+required"
    r"|client\s+challenge|hcaptcha|g-recaptcha|recaptcha|captcha|too\s+many\s+requests)"
)
_TRANSPORT_RE = re.compile(
    r"(?i)(winerror\s*10054|os\s+error\s+10054|connectionreset|connection\s+reset|ssl|tls|alpn"
    r"|http/?2|remotedisconnected|timed\s+out|timeout|curl_cffi|impersonat|html\s+payload|returned\s+html"
    r"|connection\s+refused|name\s+or\s+service\s+not\s+known|getaddrinfo)"
)
_AUTH_RE = re.compile(
    r"(?i)(password|login\s+required|authentication|unauthorized|api[_ ]key|token\s+required|account\s+required|gated\s+access|http\s+401\b)"
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def _extract_title(html_text: str) -> str:
    m = _TITLE_RE.search(html_text or "")
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def _top_json_keys(text: str) -> list[str]:
    try:
        parsed = json.loads(text)
    except Exception:
        return []
    if isinstance(parsed, dict):
        return sorted(str(k) for k in parsed.keys())
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        return [f"[0].{k}" for k in sorted(str(k) for k in parsed[0].keys())]
    return []


def _last_entry_facts(har_entries: list[dict[str, Any]], stage: str | None = None) -> dict[str, Any]:
    candidates = [e for e in har_entries if not stage or e.get("_mossdl", {}).get("stage") == stage]
    if not candidates:
        candidates = har_entries
    if not candidates:
        return {"status": 0, "headers": {}, "body": "", "url": "", "mime": "", "error": ""}
    last = candidates[-1]
    resp = last.get("response") or {}
    hdrs = {str(h["name"]).lower(): str(h["value"]) for h in (resp.get("headers") or []) if "name" in h}
    content = resp.get("content") or {}
    return {
        "status": int(resp.get("status") or 0),
        "headers": hdrs,
        "body": str(content.get("text") or ""),
        "url": str(last.get("request", {}).get("url") or ""),
        "mime": str(content.get("mimeType") or hdrs.get("content-type", "")),
        "error": str((last.get("_mossdl") or {}).get("error") or ""),
    }


def classify_failure(
    *,
    stage: str,
    exc: BaseException | None = None,
    message: str = "",
    har_entries: list[dict[str, Any]] | None = None,
    manifest_entry: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Classify a canary failure into one of the 5 Sentinel failure classes."""
    entries = har_entries or []
    facts = _last_entry_facts(entries, stage=stage)
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None) or facts["status"]
    err_text = " | ".join(part for part in (message, str(exc) if exc else "", facts["error"]) if part)
    body = facts["body"]
    headers = facts["headers"]
    live_status = str((manifest_entry or {}).get("live_status") or "active")

    if live_status == NEEDS_AUTH:
        return NEEDS_AUTH, "manifest marked NEEDS_AUTH"

    if isinstance(exc, NeedsCaptcha):
        return BOT_CHALLENGE, f"NeedsCaptcha ({getattr(exc, 'captcha_type', 'unknown')}): {exc}"

    if isinstance(exc, NeedsUser):
        action = str(getattr(exc, "action", "") or "").lower()
        if action == "mega_key" or "mega url has no decryption key" in err_text.lower():
            return DEAD_FIXTURE, f"NeedsUser({action or 'mega_key'}): {exc}"
        if action in {"captcha", "turnstile", "browser_handoff", "challenge"}:
            return BOT_CHALLENGE, f"NeedsUser({action}): {exc}"
        if action in {"password", "login", "account", "auth", "authentication", "api_key", "oauth", "user_input"}:
            return NEEDS_AUTH, f"NeedsUser({action}): {exc}"
        if _CHALLENGE_RE.search(str(exc)):
            return BOT_CHALLENGE, f"NeedsUser challenge: {exc}"
        if _AUTH_RE.search(str(exc)):
            return NEEDS_AUTH, f"NeedsUser auth: {exc}"
        return BOT_CHALLENGE, f"NeedsUser({action or 'interactive'}): {exc}"

    if "transfer.it api error -8" in err_text.lower():
        return DEAD_FIXTURE, f"Transfer.it invalid/expired handle: {err_text[:140]}"

    if isinstance(exc, ProviderMappedError):
        cat = str(getattr(exc, "category", "") or "").lower()
        if cat == "not_found" or status in {404, 410}:
            return DEAD_FIXTURE, f"ProviderMappedError(not_found/{status}): {exc}"
        if cat in {"authentication_required", "auth_required", "authentication"} or status in {401, 407}:
            return NEEDS_AUTH, f"ProviderMappedError({cat}/{status}): {exc}"
        if status in {403, 429, 503}:
            verdict = classify_challenge(response_observation(
                status=status, headers=headers, final_url=facts["url"], body_prefix=body.encode("utf-8", "ignore"),
            ))
            if verdict.outcome in {"challenge", "rate_limited"} or _CHALLENGE_RE.search(body + err_text):
                return BOT_CHALLENGE, f"ProviderMappedError({status}) challenge: {exc}"
            if status == 403:
                return TRANSPORT_REJECTED, f"HTTP 403 WAF/transport rejection without challenge: {exc}"

    if isinstance(exc, QuotaExceeded):
        return BOT_CHALLENGE, f"Quota/rate-limit exceeded: {exc}"

    if live_status == DEAD_FIXTURE and not entries:
        return DEAD_FIXTURE, "manifest marked DEAD_FIXTURE"

    # Passive HTTP/body challenge observation
    if status or body:
        verdict = classify_challenge(response_observation(
            status=status or None, headers=headers, final_url=facts["url"], body_prefix=body.encode("utf-8", "ignore"),
        ))
        if verdict.outcome in {"challenge", "rate_limited"}:
            return BOT_CHALLENGE, f"challenge_classifier={verdict.outcome} ({verdict.family or verdict.challenge_type or status})"
        if verdict.outcome == "authentication" or status in {401, 407}:
            return NEEDS_AUTH, f"HTTP {status} authentication required"

    if status in {404, 410} or _OFFLINE_RE.search(err_text) or (status in {200, 404, 410} and _OFFLINE_RE.search(body)):
        return DEAD_FIXTURE, f"offline/not-found ({status or 'body marker'}): {err_text[:140]}"

    if status in {403, 429, 503} and _CHALLENGE_RE.search(body + err_text):
        return BOT_CHALLENGE, f"HTTP {status} challenge marker detected"

    if stage in {"FIRST_64K", "RESUME_PROOF"}:
        if status == 403 and not _CHALLENGE_RE.search(body):
            return TRANSPORT_REJECTED, f"HTTP 403 during {stage} (WAF/hotlink block)"
        if (
            _TRANSPORT_RE.search(err_text)
            or status in {403, 406, 416, 502, 504}
            or "html" in err_text.lower()
            or (stage == "RESUME_PROOF" and ("expected http 206" in err_text.lower() or status == 200))
        ):
            return TRANSPORT_REJECTED, f"{stage} transport/content failure (status={status}): {err_text[:140]}"

    if status == 403:
        return TRANSPORT_REJECTED, f"HTTP 403 without HTML challenge markers: {err_text[:140]}"

    if exc is not None and isinstance(exc, (ProviderContractError, KeyError, AttributeError, IndexError, ValueError, TypeError, json.JSONDecodeError)):
        return PARSER_BROKEN, f"{type(exc).__name__}: {exc}"

    if _TRANSPORT_RE.search(err_text) or (exc is not None and isinstance(exc, (TimeoutError, ConnectionError, OSError))):
        return TRANSPORT_REJECTED, f"transport error: {err_text[:160]}"

    if isinstance(exc, ProviderUnavailable) or status == 200 or "empty" in err_text.lower():
        return PARSER_BROKEN, f"parser/selector failure (status={status}): {err_text[:160]}"

    if live_status == DEAD_FIXTURE:
        return DEAD_FIXTURE, err_text or "manifest marked DEAD_FIXTURE"

    return PARSER_BROKEN, err_text or f"unclassified failure at {stage} (status={status})"


def diff_against_cassette(
    plugin_id: str,
    har_entries: list[dict[str, Any]],
    cassettes_dir: Path | None = None,
) -> dict[str, Any]:
    """Compare live HAR trace entries against the plugin's VCR cassette (if present)."""
    cpath = cassette_path(plugin_id, cassettes_dir or CASSETTES_DIR)
    if not cpath.is_file():
        return {"has_cassette": False, "matched": True, "diffs": [], "summary": "no cassette"}

    try:
        cassette: VCRCassette = load_cassette(cpath)
    except Exception as exc:
        return {"has_cassette": True, "matched": False, "diffs": [f"cassette load error: {exc}"], "summary": "cassette error"}

    if not cassette.interactions:
        return {"has_cassette": True, "matched": True, "diffs": [], "summary": "empty cassette"}

    resolve_entries = [e for e in har_entries if (e.get("_mossdl") or {}).get("stage") == "RESOLVE"] or har_entries
    if not resolve_entries:
        return {"has_cassette": True, "matched": False, "diffs": ["no live RESOLVE HTTP entries captured"], "summary": "no live trace"}

    diffs: list[str] = []
    expected_inter = cassette.interactions[0]
    live = resolve_entries[0]
    exp_resp = expected_inter.response
    live_resp = live.get("response") or {}
    live_status = int(live_resp.get("status") or 0)
    if live_status != exp_resp.status:
        diffs.append(f"status {exp_resp.status} -> {live_status}")

    exp_ct = (exp_resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    live_ct = str((live_resp.get("content") or {}).get("mimeType") or "").split(";", 1)[0].strip().lower()
    if exp_ct and live_ct and exp_ct != live_ct:
        diffs.append(f"content-type {exp_ct!r} -> {live_ct!r}")

    exp_text = exp_resp.body_text or ""
    live_text = str((live_resp.get("content") or {}).get("text") or "")
    if "html" in exp_ct or "<html" in exp_text.lower():
        exp_title = _extract_title(exp_text)
        live_title = _extract_title(live_text)
        if exp_title and live_title and exp_title.lower() != live_title.lower():
            diffs.append(f"title {exp_title!r} -> {live_title!r}")
    elif "json" in exp_ct or exp_text.lstrip().startswith(("{", "[")):
        exp_keys = _top_json_keys(exp_text)
        live_keys = _top_json_keys(live_text)
        if exp_keys and live_keys and set(exp_keys) != set(live_keys):
            missing = sorted(set(exp_keys) - set(live_keys))
            added = sorted(set(live_keys) - set(exp_keys))
            diffs.append(f"json keys drift (missing={missing[:5]}, added={added[:5]})")

    return {
        "has_cassette": True,
        "matched": not diffs,
        "diffs": diffs,
        "summary": "; ".join(diffs) if diffs else "matches cassette",
        "cassette_source": cassette.source,
    }
