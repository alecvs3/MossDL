"""Factored resolution-only boundary for the Rust orchestrator (Step 6B).

Resolves a task's URL using Python's provider/plugin chain (including volatile
scrapers, shortlink unwrapping, and session cookies) WITHOUT starting a Python
transfer and WITHOUT persisting signed URLs, cookies, or auth headers to SQLite
(ORCH-G2). The Rust orchestrator caches the returned link strictly in memory
and hands it directly to `transfer-core`.
"""
from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

from . import route_http
from .errors import (
    NeedsCaptcha,
    NeedsUser,
    ProviderMappedError,
    ProviderUnavailable,
    QuotaExceeded,
    classify_provider_failure,
)
from .task_credentials import task_secrets
from .telemetry import telemetry_bus


def _needs_python_transport(item: Any) -> bool:
    """True when an item requires Python-owned transport (yt-dlp mux/HLS or encrypted stream)."""
    meta = getattr(item, "metadata", None) or {}
    if meta.get("media_plan") or meta.get("media_hls") or meta.get("media_mux"):
        return True
    if meta.get("mega_key") or meta.get("transform") or getattr(item, "postprocess", None):
        return True
    url = str(getattr(item, "direct_url", None) or getattr(item, "source_url", None) or "")
    if not url.startswith(("http://", "https://")):
        return True
    return False


def _serialize_ephemeral_item(item: Any) -> dict[str, Any]:
    meta = dict(getattr(item, "metadata", None) or {})
    headers = {str(k): str(v) for k, v in (getattr(item, "headers", None) or {}).items() if v is not None}
    cookies = {str(k): str(v) for k, v in (getattr(item, "cookies", None) or {}).items() if v is not None}
    return {
        # Empty when none was found: the page's own address would be saved as the file.
        "direct_url": getattr(item, "direct_url", None) or "",
        "source_url": getattr(item, "source_url", None) or "",
        "display_name": getattr(item, "display_name", None) or "",
        "relative_path": getattr(item, "relative_path", None) or getattr(item, "display_name", None) or "",
        "size": getattr(item, "size", None),
        "provider": getattr(item, "provider", None) or "generic",
        "headers": headers,
        "cookies": cookies,
        "checksum": getattr(item, "checksum", None) or "",
        "accept_ranges": bool(meta.get("accept_ranges", True)),
        "requires_python_transport": _needs_python_transport(item),
    }


def resolve_task_for_rust(service: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Resolve `params['id']` (or `params['url']`) in memory and return FoundLinks to Rust.

    Never mutates a Rust-leased row in SQLite, never persists cookies/signed URLs,
    and never enqueues a Python download.
    """
    task_id = str(params.get("id") or "").strip()
    task = service.store.get(task_id) if task_id else None
    source_url = str(params.get("url") or (task.source_url if task else "")).strip()
    if not source_url:
        raise ValueError("resolve_task_for_rust requires task id or url")

    # The route Rust will download on; a task without one follows the setting Rust read.
    route_id = str(params.get("route_profile_id") or (task.route_profile_id if task else None) or "direct")
    host = (urlsplit(source_url).hostname or "").lower()

    try:
        from .media_tools import find_ffmpeg, normalize_media_options

        ui_media = service._ui_settings().get("media") if hasattr(service, "_ui_settings") else {}
        media_opts = normalize_media_options(
            ((task.browser_context or {}).get("media_options") if task else None),
            ui_media,
        )
        ff_bin = find_ffmpeg(media_opts.get("mediaFfmpegPath", ""))
        secrets = dict(params.get("secrets") or {})
        if task:
            secrets = task_secrets(service, task, secrets)
        # Bound for this call only: RPC threads are shared with other work.
        route_profile = service._usable_route_profile(route_id)
        with route_http.task_route(route_profile):
            service.vpn_guard.check(route_profile["id"])
            items = service.plugins.resolve_chain(
                source_url,
                secrets,
                8,
                None,
                media_options=media_opts,
                ffmpeg_available=bool(ff_bin),
            )
    except route_http.VpnOff as exc:
        return {"outcome": "held", "task_id": task_id, "message": str(exc)}
    except NeedsCaptcha as exc:
        return {
            "outcome": "needs_user",
            "task_id": task_id,
            "action": "captcha",
            "message": str(exc),
            "challenge": dict(exc.challenge or {}),
        }
    except NeedsUser as exc:
        return {
            "outcome": "needs_user",
            "task_id": task_id,
            "action": exc.action,
            "message": str(exc),
            "challenge": dict(exc.challenge or {}),
        }
    except (QuotaExceeded, ProviderMappedError, ProviderUnavailable) as exc:
        policy = classify_provider_failure(
            exc,
            status_code=getattr(exc, "status_code", None),
            retry_after=getattr(exc, "retry_after", None),
        )
        if policy.category in {"rate_limited", "quota"} and host:
            cd_secs = float(policy.retry_after or 30.0)
            try:
                service.store.save_host_concurrency_profile(
                    host=host,
                    verified_ceiling=1,
                    denied_at_ceiling=1,
                    cooldown_until=time.time() + cd_secs,
                    last_probe_at=time.time(),
                    rejection_reasons=[policy.category],
                )
            except Exception:
                pass
            return {
                "outcome": "retry_later",
                "task_id": task_id,
                "category": policy.category,
                "status_code": getattr(exc, "status_code", 429),
                "retry_after_seconds": cd_secs,
                "message": str(exc),
            }
        return {
            "outcome": "failed",
            "task_id": task_id,
            "category": policy.category,
            "retryable": policy.retryable,
            "retry_after_seconds": policy.retry_after,
            "message": str(exc),
        }
    except Exception as exc:
        telemetry_bus.record(
            level="WARN",
            subsystem="engine:resolve_handback",
            message=f"[RESOLVE_FOR_RUST_ERROR] {exc}",
            context={"task_id": task_id, "url": source_url[:200]},
        )
        return {
            "outcome": "failed",
            "task_id": task_id,
            "category": "resolver_error",
            "retryable": True,
            "message": str(exc),
        }

    serialized = [_serialize_ephemeral_item(item) for item in (items or [])]
    if not serialized:
        return {
            "outcome": "failed",
            "task_id": task_id,
            "category": "empty_result",
            "retryable": False,
            "message": "Resolver returned no downloadable items",
        }

    # Apply clearance cache cookies/UA in memory without writing to SQLite.
    try:
        from .http_client import clearance_cache

        for entry in serialized:
            target = entry["direct_url"] or entry["source_url"]
            ua = entry["headers"].get("User-Agent")
            cl = clearance_cache.get_clearance(target, user_agent=ua) if target else None
            if cl is not None:
                if cl.user_agent:
                    entry["headers"].setdefault("User-Agent", cl.user_agent)
                for ck, cv in (cl.cookies or {}).items():
                    entry["cookies"].setdefault(ck, cv)
            if allowed_ref := route_http.source_referer(source_url, target):
                entry["headers"].setdefault("Referer", allowed_ref)
    except Exception:
        pass

    hand_back = len(serialized) > 1 or any(entry["requires_python_transport"] for entry in serialized)
    return {
        "outcome": "resolved",
        "task_id": task_id,
        "provider": serialized[0]["provider"],
        "hand_back_to_python": hand_back,
        "items": serialized,
    }
