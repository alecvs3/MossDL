"""Verified-only per-origin archive password cache and bounded header-probe helper.

Stores ONLY opaque SecretManager refs under ``settings["site_password_origins"]``.
Never writes plaintext passwords to SQLite, events, snapshots, or telemetry.
"""
from __future__ import annotations

import hashlib
import time
from typing import Any

from .errors import NeedsUser
from .password_hints import MAX_PASSWORD_HINTS, MAX_PASSWORD_LEN, normalize_source_origin
from .secrets import InMemorySecretBackend
from .telemetry import telemetry_bus

SITE_PASSWORDS_SETTING = "site_password_origins"
PROBE_TOTAL_BUDGET_S = 15.0
PROBE_PER_CANDIDATE_S = 5.0
MAX_AUTO_PROBE_CANDIDATES = 5


def is_persistent(secrets: Any) -> bool:
    """False when SecretManager fell back to an ephemeral in-memory backend."""
    return not isinstance(getattr(secrets, "backend", None), InMemorySecretBackend)


def origin_for_task(task: Any | None) -> str | None:
    """Resolve source-page origin from task context — never from the mirror download URL."""
    if task is None:
        return None
    ctx = getattr(task, "browser_context", None) or {}
    if isinstance(ctx, dict):
        for key in ("source_origin", "page_origin", "page_url"):
            origin = normalize_source_origin(ctx.get(key))
            if origin:
                return origin
    return normalize_source_origin(getattr(task, "referrer", None))


def _load_map(store: Any) -> dict[str, dict[str, Any]]:
    raw = store.get_setting(SITE_PASSWORDS_SETTING, {})
    return dict(raw) if isinstance(raw, dict) else {}


def _origin_secret_name(origin: str) -> str:
    digest = hashlib.sha256(origin.encode("utf-8")).hexdigest()[:32]
    return f"archive-site-password/{digest}"


def list_origins(store: Any, secrets: Any) -> dict[str, Any]:
    """Return origins with saved verified passwords (no values, no refs)."""
    data = _load_map(store)
    origins = [
        {"origin": origin, "updated_at": int(entry.get("updated_at") or 0)}
        for origin, entry in sorted(data.items())
        if isinstance(entry, dict) and entry.get("ref")
    ]
    return {"persistent": is_persistent(secrets), "origins": origins}


def get_origin_ref(store: Any, origin: str | None) -> str | None:
    norm = normalize_source_origin(origin)
    if not norm:
        return None
    entry = _load_map(store).get(norm)
    ref = entry.get("ref") if isinstance(entry, dict) else None
    return str(ref) if isinstance(ref, str) and ref.startswith(("keychain://", "secret://")) else None


def save_origin_password(store: Any, secrets: Any, origin: str, password_ref: str) -> str | None:
    """Persist a verified password under ``origin`` in SecretManager and record its opaque ref."""
    norm = normalize_source_origin(origin)
    if not norm or not password_ref:
        return None
    secret = secrets.resolve_operation(password_ref)
    if not secret:
        return None
    saved_ref = secrets.put(
        secret,
        kind="archive_site_password",
        name=_origin_secret_name(norm),
    )
    data = _load_map(store)
    prev = data.get(norm)
    if isinstance(prev, dict) and prev.get("ref") and prev["ref"] != saved_ref:
        try:
            secrets.delete(str(prev["ref"]))
        except Exception:
            pass
    data[norm] = {"ref": saved_ref, "updated_at": int(time.time())}
    store.set_setting(SITE_PASSWORDS_SETTING, data)
    telemetry_bus.record(
        level="INFO",
        subsystem="engine:archive",
        message="[ARCHIVE_SITE_PW_SAVED]",
        context={"source_origin": norm, "persistent": is_persistent(secrets)},
        tier="engine",
    )
    return saved_ref


def forget_origin(store: Any, secrets: Any, origin: str) -> bool:
    """Delete the keyring entry and origin index record."""
    norm = normalize_source_origin(origin)
    if not norm:
        return False
    data = _load_map(store)
    entry = data.pop(norm, None)
    if not entry:
        return False
    ref = entry.get("ref") if isinstance(entry, dict) else None
    if ref:
        try:
            secrets.delete(str(ref))
        except Exception:
            pass
    store.set_setting(SITE_PASSWORDS_SETTING, data)
    telemetry_bus.record(
        level="INFO",
        subsystem="engine:archive",
        message="[ARCHIVE_SITE_PW_FORGOTTEN]",
        context={"source_origin": norm},
        tier="engine",
    )
    return True


def store_hint_refs(
    secrets: Any,
    hints: list[str] | tuple[str, ...],
    *,
    max_candidates: int = MAX_PASSWORD_HINTS,
) -> list[str]:
    """Store sanitized unique hint strings in SecretManager and return opaque refs."""
    refs: list[str] = []
    seen: set[str] = set()
    for raw in hints:
        if not isinstance(raw, str):
            continue
        val = raw.strip()
        if not val or len(val) > MAX_PASSWORD_LEN or val in seen:
            continue
        seen.add(val)
        refs.append(secrets.put(val, kind="archive_password_hint"))
        if len(refs) >= max_candidates:
            break
    return refs


def _task_hint_refs(task: Any | None) -> list[str]:
    if task is None:
        return []
    ctx = getattr(task, "browser_context", None) or {}
    refs = ctx.get("password_hint_refs") if isinstance(ctx, dict) else None
    if not isinstance(refs, list):
        return []
    return [r for r in refs if isinstance(r, str) and r.startswith(("keychain://", "secret://"))]


def get_job_suggestions(store: Any, secrets: Any, job: Any) -> dict[str, Any]:
    """Resolve UI suggestion chips for ``ArchivePasswordDialog`` without touching logs."""
    task = store.get(job.task_id) if job.task_id else None
    origin = origin_for_task(task)
    saved_ref = get_origin_ref(store, origin)
    ordered_refs: list[str] = []
    if saved_ref:
        ordered_refs.append(saved_ref)
    ordered_refs.extend(_task_hint_refs(task))
    hints: list[str] = []
    seen: set[str] = set()
    for ref in ordered_refs:
        try:
            val = secrets.resolve_operation(ref)
        except Exception:
            continue
        if not val or val in seen:
            continue
        seen.add(val)
        hints.append(val)
        if len(hints) >= MAX_PASSWORD_HINTS:
            break
    return {
        "source_origin": origin,
        "persistent": is_persistent(secrets),
        "saved_for_origin": bool(saved_ref),
        "hints": hints,
    }


def auto_probe_password(
    backend: Any,
    store: Any,
    secrets: Any,
    job: Any,
    source: str,
    *,
    already_failed_ref: str | None = None,
    total_budget_s: float = PROBE_TOTAL_BUDGET_S,
    per_candidate_s: float = PROBE_PER_CANDIDATE_S,
) -> str | None:
    """Header-probe saved/hinted passwords once each with ``no_external=True`` (no 7z.exe argv)."""
    task = store.get(job.task_id) if job.task_id else None
    origin = origin_for_task(task)
    saved_ref = get_origin_ref(store, origin)
    candidates: list[tuple[str, str]] = []
    if saved_ref and saved_ref != already_failed_ref:
        candidates.append(("saved_origin", saved_ref))
    for ref in _task_hint_refs(task):
        if ref != already_failed_ref and all(existing != ref for _, existing in candidates):
            candidates.append(("hint", ref))
        if len(candidates) >= MAX_AUTO_PROBE_CANDIDATES:
            break
    if not candidates:
        telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:archive",
            message="[ARCHIVE_AUTO_PW_SKIPPED_NO_CANDIDATES]",
            context={"job_id": job.id, "source_origin": origin},
            tier="engine",
        )
        return None

    deadline = time.monotonic() + total_budget_s
    # Only header-encrypted archives can be verified without extracting payload bytes.
    try:
        backend.probe(source, password=None, policy=job.policy, no_external=True, timeout=min(per_candidate_s, total_budget_s))
        telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:archive",
            message="[ARCHIVE_AUTO_PW_SKIPPED_NO_HEADER_ENC]",
            context={"job_id": job.id, "source_origin": origin},
            tier="engine",
        )
        return None
    except NeedsUser as exc:
        if exc.action != "archive_password":
            return None
    except Exception as exc:
        telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:archive",
            message="[ARCHIVE_AUTO_PW_PROBE_ABORTED]",
            context={"job_id": job.id, "reason": type(exc).__name__},
            tier="engine",
        )
        return None

    attempts = 0
    for idx, (label, ref) in enumerate(candidates):
        remaining = deadline - time.monotonic()
        if remaining <= 0.25:
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:archive",
                message="[ARCHIVE_AUTO_PW_MISS]",
                context={"job_id": job.id, "source_origin": origin, "attempts": attempts, "reason": "budget_exhausted"},
                tier="engine",
            )
            return None
        try:
            pw = secrets.resolve_operation(ref)
        except Exception:
            continue
        if not pw:
            continue
        attempts += 1
        try:
            backend.probe(
                source,
                password=pw,
                policy=job.policy,
                no_external=True,
                timeout=min(per_candidate_s, remaining),
            )
        except NeedsUser:
            continue
        except Exception as exc:
            telemetry_bus.record(
                level="DEBUG",
                subsystem="engine:archive",
                message="[ARCHIVE_AUTO_PW_CANDIDATE_ERROR]",
                context={"job_id": job.id, "candidate_index": idx, "reason": type(exc).__name__},
                tier="engine",
            )
            continue
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:archive",
            message="[ARCHIVE_AUTO_PW_MATCHED]",
            context={"job_id": job.id, "source_origin": origin, "candidate_index": idx, "source": label},
            tier="engine",
        )
        return ref

    telemetry_bus.record(
        level="INFO",
        subsystem="engine:archive",
        message="[ARCHIVE_AUTO_PW_MISS]",
        context={"job_id": job.id, "source_origin": origin, "attempts": attempts, "reason": "exhausted"},
        tier="engine",
    )
    return None
