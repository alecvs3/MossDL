"""A host stopped a download with a check, a sign-in or a refusal: which other hosts have the same file?

The app only offers them; the user decides (`fallback.after_dead_link` keeps switching by itself for dead links only).
The offer is `user_challenge["other_hosts"]`, best host first. While the app is still solving a check the UI shows none
of it, and `switch` refuses.
"""
from __future__ import annotations

import hashlib
import time
from typing import Any
from urllib.parse import urlsplit

from .explore_mirror_choice import effort, recognised
from .fallback import source_fingerprint
from .file_types import is_file_link
from .host_control import host_control
from .task_stops import CAPTCHA_ACTIONS, stop_solving
from .telemetry import telemetry_bus

_ACTIONS = {**dict.fromkeys(CAPTCHA_ACTIONS, "captcha"), "browser_handoff": "browser",
            "login": "sign_in", "account": "sign_in", "session_required": "sign_in"}
_FAILURES = {"login": "sign_in", "denied": "refused"}
# "retrying" is not here: the same address may be tried again.
_OVER = frozenset({"blocked", "failed", "needs_user", "quota_exceeded", "unavailable"})
_RECENT = 3600  # seconds a stopped download says something about its host


def _log(message: str, **context: Any) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:other_hosts", tier="engine", message=f"[OTHER_HOSTS] {message}",
                         context=context)


def host_of(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def why_stopped(task: Any) -> str | None:
    """What the host asks for: "captcha", "browser", "sign_in" or "refused". None when something else stopped the task."""
    if task.state == "needs_user":
        return _ACTIONS.get(task.user_action or "")
    if task.state == "failed":
        return _FAILURES.get(str((task.stage_detail or {}).get("failure_code") or ""))
    return None


def app_is_solving(task: Any) -> bool:
    challenge = task.user_challenge or {}
    return task.state == "needs_user" and bool(challenge.get("solver_active") or challenge.get("verifying"))


def choices(service: Any, task: Any) -> dict[str, str]:
    """Host -> address of the same file there, for hosts that can be used now, least trouble first."""
    if task.selected_item_ids:
        _log("none offered: the task takes chosen files out of a folder", task_id=task.id)
        return {}
    attempts = [row for row in service.store.list_provider_attempts(task.id) if row.get("outcome") in _OVER]
    tried = {row["source_fingerprint"] for row in attempts}
    refused = {row["provider_id"] for row in attempts if row["provider_id"] != "generic"}
    here, found, left_out = host_of(task.source_url), {}, {}
    for other in task.alternate_urls or []:
        url = str(other.get("url") or "").strip()
        host = host_of(url)
        hint_host = str(other.get("host") or other.get("mirror_host") or "").lower().removeprefix("www.")
        display_host = hint_host if (hint_host and recognised(hint_host)) else host
        provider = service.plugins.detect_provider(url) or "generic"
        is_wrapped_mirror = bool(hint_host and recognised(hint_host)) or bool(other.get("followable"))
        if urlsplit(url).scheme not in {"http", "https"} or not host:
            why = "not a web address"
        elif display_host == here or host == here and not is_wrapped_mirror:
            why = "the host that stopped"
        elif display_host in found:
            why = "a second address on this host"
        elif tried & {source_fingerprint(url), hashlib.sha256(url.encode("utf-8")).hexdigest()} or provider in refused:
            why = "already failed for this download"
        elif provider == "generic" and not is_file_link(url) and not is_wrapped_mirror:
            why = "no plugin downloads from it"
        elif _cooldown(display_host):
            why = "cooling down"
        else:
            found[display_host] = url
            continue
        left_out[display_host or url[:60]] = why
    if left_out:
        _log("left out", task_id=task.id, hosts=left_out)
    return dict(sorted(found.items(), key=lambda pair: effort(pair[0])))


def note(service: Any, task: Any) -> None:
    """Keep the offer on the task in step with its state. Called for every state change."""
    challenge = task.user_challenge or {}
    hosts = list(choices(service, task)) if task.alternate_urls and why_stopped(task) else []
    if hosts:
        task.user_challenge = {**challenge, "other_hosts": hosts}
    elif "other_hosts" in challenge:
        task.user_challenge = {key: value for key, value in challenge.items() if key != "other_hosts"}


def switch(service: Any, task_id: str, host: str) -> dict[str, Any]:
    """The user chose `host`: the same task goes on from there, with none of the old host's data."""
    task = service.store.get(task_id)
    if task is None:
        raise KeyError("task not found")
    if why_stopped(task) is None:
        raise ValueError("this download is not stopped by its host")
    if app_is_solving(task):
        raise ValueError("MossDL is still working on the check")
    url = choices(service, task).get(host)
    if url is None:
        raise ValueError(f"{host} cannot be used for this download now")
    stop_solving(service, task.id, "the user chose another host")
    task = service.store.get(task_id) or task
    before, provider = task.source_url, task.provider or service.plugins.detect_provider(task.source_url) or "generic"
    service.fallback.record(task.id, before, provider, task.route_profile_id or "direct", "blocked")
    found_on = next(
        (str(o.get("found_on")) for o in (task.alternate_urls or [])
         if str(o.get("url") or "").strip() == url and o.get("found_on")),
        None,
    )
    move_to(service, task, url, referrer=found_on)
    service.events.emit("TaskProviderFailover", task.id, {"failed_provider": provider, "next_provider": task.provider,
                                                          "next_url": url, "reason": "user_choice"})
    _log("the user chose another host", task_id=task.id, from_host=host_of(before), to_host=host)
    return service.dispatch("retry_task", {"id": task.id})


def move_to(service: Any, task: Any, url: str, *, referrer: str | None = None) -> None:
    """Give a stopped task another address, with none of the old host's data."""
    service._delete_task_files(task, include_final=False)  # two hosts' bytes must never meet in one file
    task.source_url = url
    task.source_fingerprint = hashlib.sha256(url.encode("utf-8")).hexdigest()
    task.provider = service.plugins.detect_provider(url) or "generic"
    if referrer is not None:
        task.referrer = referrer or None
    task.resolved, task.completed_bytes, task.size, task.retry_count = [], 0, None, 0
    task.state, task.error, task.user_action, task.user_challenge = "queued", None, None, {}
    # Headers, cookies and accounts were for the old host only.
    task.request_headers, task.account_ref = {}, None
    task.browser_context = {key: value for key, value in (task.browser_context or {}).items()
                            if key not in {"account_ref", "session_ref", "cookies"}}
    getattr(service, "_captcha_rejection_counts", {}).pop(task.id, None)
    service.store.save(task)


def failover_package_siblings(service: Any, package_key: str, failed_host: str, reason: str) -> list[str]:
    """Fail over unstarted sibling parts of a package onto their best healthy alternate mirror."""
    if not package_key:
        return []
    failed_host_norm = (failed_host or "").lower().removeprefix("www.")
    switched: list[str] = []
    for task in service.store.list():
        if task.package_key != package_key or task.state not in {"pending_probe", "queued"}:
            continue
        if not task.alternate_urls:
            continue
        best = sorted(
            (
                o for o in task.alternate_urls
                if str(o.get("url") or "").strip().startswith(("http://", "https://"))
                and host_of(str(o.get("url") or "")) != failed_host_norm
                and not _cooldown(str(o.get("host") or host_of(str(o.get("url") or ""))))
            ),
            key=lambda o: effort(str(o.get("host") or host_of(str(o.get("url") or "")))),
        )
        if not best:
            continue
        chosen = best[0]
        next_url = str(chosen["url"]).strip()
        move_to(service, task, next_url, referrer=chosen.get("found_on"))
        switched.append(task.id)
    if switched:
        _log("switched unstarted package siblings to alternate mirror",
             package_key=package_key, failed_host=failed_host_norm, reason=reason, count=len(switched))
    return switched


def _cooldown(host: str) -> float:
    """Seconds until the host may be asked again; 0 when it may be asked now."""
    return max((status.remaining_seconds for name in (host, f"www.{host}")
                if (status := host_control.cooldown(name)).in_cooldown), default=0.0)


def refusing(service: Any, hosts: list[str]) -> dict[str, dict[str, Any]]:
    """Of these hosts, those that ask for something or want a pause right now: {host: {"why", "until"}}."""
    now, stopped = time.time(), {}
    for task in service.store.list():
        why = why_stopped(task)
        # One refused file says nothing about the host's other files.
        if why and why != "refused" and not app_is_solving(task) and now - float(task.stage_entered_at or now) < _RECENT:
            stopped[host_of(task.source_url)] = why
    found: dict[str, dict[str, Any]] = {}
    for name in hosts:
        host = str(name).lower().removeprefix("www.")
        if wait := _cooldown(host):
            found[name] = {"why": "cooldown", "until": now + wait}
        elif host in stopped:
            found[name] = {"why": stopped[host], "until": None}
    return found
