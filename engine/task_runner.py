"""Task execution pipeline and transport helpers extracted from EngineService."""
from __future__ import annotations

from . import captcha_turn
from . import challenge_lifecycle
from . import critical_trace
from . import page_visit
from . import route_http
from . import server_down
from . import task_stops
from . import title_scorer as _title_scorer
from . import transport_fallback
from .archive_joiner import MultiPartDetector
from .captcha import CaptchaChallenge
from .captcha import CaptchaType
from .captcha import solution_token
from .collection import redact
from .download_logger import download_loggers
from .errors import DownloadCanceled
from .errors import DownloadPaused
from .errors import NeedsCaptcha
from .errors import NeedsUser
from .errors import ProviderMappedError
from .errors import is_account_quota
from .failure_reasons import failure_reason
from .file_classifier import category_for_item
from .file_ownership import STAGING_DIR
from .file_ownership import claim_targets
from .file_ownership import free_path
from .file_ownership import path_key
from .file_sniff import named_by_content
from .hashing import file_digest
from .host_refusal import refusal
from .limits import is_local_outcome
from .media_pipeline import parse_media
from .models import DownloadTask
from .models import MediaPlan
from .models import MediaSegment
from .models import ResolutionContext
from .models import ResolvedItem
from .models import TransferLease
from .reliability import FailureClass
from .reliability import RetryPolicy
from .reliability import attempts_for
from .reliability import classify_failure
from .reliability import decide_retry
from .reliability import failure_http_status
from .reliability import is_disk_space_error
from .reliability import verify_file
from .rust_backend import RustTransferBackend
from .service_common import _LONGEST_QUOTA_WAIT
from .service_common import _MOST_QUOTA_WAITS
from .service_common import _TERMINAL_TASK_STATES
from .service_common import _TaskControl
from .service_common import _redact_diagnostic
from .telemetry import telemetry_bus
from .transfer_phase import ItemProgress
from .transfer_phase import TransferPhases
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4
import asyncio
import functools
import hashlib
import json
import os
import re
import shutil
import sys
import time
import urllib.error


def _adopt_file_name(task: Task, item: ResolvedItem, index: int, old: Path, new: Path) -> None:
    """Point a finished item, and a task named after it, at the renamed file."""
    report = task.integrity.get(item.item_id or f"{index}:{item.display_name}")
    if isinstance(report, dict):
        report["path"] = str(new)
    if item.relative_path and Path(item.relative_path).name == old.name:
        item.relative_path = str(Path(item.relative_path).with_name(new.name))
    if task.display_name == item.display_name:
        task.display_name = new.name
    item.display_name = new.name
    if len(task.resolved) == 1:
        task.category = category_for_item(item).category

def _direct_html_rejection(item: ResolvedItem) -> str | None:
    """Reject direct/generic resolved items whose preflight Content-Type is HTML."""
    provider_id = (item.provider or "").strip().lower()
    if provider_id not in {"", "direct", "generic", "http"}:
        return None
    meta = item.metadata or {}
    if meta.get("media_plan") or meta.get("media_hls") or meta.get("media_mux"):
        return None
    if (item.display_name or "").lower().endswith((".html", ".htm", ".xhtml")):
        return None
    raw_ct = str(meta.get("content_type") or "").split(";", 1)[0].strip().lower()
    if raw_ct in {"text/html", "application/xhtml+xml"}:
        return f"Direct URL returned an HTML error page ({raw_ct}) instead of a downloadable file ({item.display_name})"
    return None

def _record_explore_outcome(task: DownloadTask, outcome: str, *, reason: str = "", failure_class: str = "") -> None:
    """Emit structured Explore-to-file outcome telemetry for Explore-originated tasks."""
    ctx = task.browser_context if isinstance(task.browser_context, dict) else {}
    page_url = str(ctx.get("page_url") or task.referrer or "").strip()
    if not page_url:
        return
    host = (urlsplit(task.source_url or "").hostname or "").lower().removeprefix("www.")
    telemetry_bus.record(
        level="INFO",
        subsystem="engine:explore_outcome",
        tier="engine",
        message=f"[EXPLORE_OUTCOME] {outcome} host={host or 'unknown'} provider={task.provider or 'generic'}",
        context={
            "task_id": task.id,
            "page_url": page_url[:200],
            "source_url": str(task.source_url or "")[:200],
            "host": host,
            "provider": task.provider or "generic",
            "outcome": outcome,
            "bytes": int(task.completed_bytes or 0),
            "reason": reason[:160],
            "failure_class": failure_class,
        },
    )


async def run_task_async(self, task_id: str, secrets: dict[str, str], control: _TaskControl,
                          backend_name: str | None) -> None:
    if task_id in self._deleted_task_ids:
        return
    task = self.store.get(task_id)
    if not task or task.id in self._deleted_task_ids:
        return
    leases: list[str] = []
    attempt_provider = task.provider or self.plugins.detect_provider(task.source_url) or "generic"
    attempt_fingerprint = task.source_fingerprint or hashlib.sha256(task.source_url.encode("utf-8")).hexdigest()
    requested_backend = backend_name
    group = (urlsplit(task.source_url).hostname or "unknown").lower()
    metrics = self.transport_metrics.begin(task.id, requested_backend)
    task.attempt_count = max(task.attempt_count, task.retry_count + 1)
    task.telemetry_updated_at = time.time()
    self.store.save(task)
    if task.selected_item_ids is not None:
        secrets = {**secrets, "selected_item_ids": task.selected_item_ids}
    # Resolve account credentials if attached to task or available for provider/host
    acc_ref = task.account_ref or (task.browser_context or {}).get("account_ref")
    if not acc_ref:
        host_lower = (urlsplit(task.source_url).hostname or "").lower()
        prov_cand = "google-drive" if any(h in host_lower for h in ("drive.google.com", "docs.google.com")) else (task.provider or "")
        if not prov_cand:
            try:
                matched_plugin = self.plugins.provider_for(task.source_url)
                if matched_plugin and matched_plugin not in ("generic", "page", "media", "shortlink"):
                    prov_cand = matched_plugin
            except Exception:
                pass
        if prov_cand:
            matched_acc = self.dispatch("select_account", {"provider_id": prov_cand})
            if matched_acc:
                acc_ref = matched_acc.get("credential_ref")
                task.account_ref = matched_acc.get("id")
    if acc_ref:
        try:
            resolved_cred = self.secrets.resolve_operation(acc_ref)
            if resolved_cred:
                if resolved_cred.startswith("{") and resolved_cred.endswith("}"):
                    try:
                        cred_dict = json.loads(resolved_cred)
                        if isinstance(cred_dict, dict):
                            merged = {**secrets, **cred_dict}
                            if secrets.get("password") and "password" in cred_dict and not secrets.get("file_password"):
                                merged["file_password"] = secrets["password"]
                            secrets = merged
                    except Exception:
                        secrets = {**secrets, "api_token": resolved_cred}
                elif "=" in resolved_cred and ";" in resolved_cred:
                    secrets = {**secrets, "cookie": resolved_cred}
                else:
                    secrets = {**secrets, "api_token": resolved_cred, "access_token": resolved_cred}
        except Exception as acc_err:
            self._log_task(task, "debug", "account", f"Account credential resolution notice: {acc_err}")
    try:
        if control.pause.is_set():
            raise DownloadPaused(control.pause_reason or task_stops.PAUSED_BY_USER)
        route_profile = self._usable_route_profile(task.route_profile_id)
        route_http.bind_task_route(route_http.proxy_url_for(route_profile), route_profile["id"])
        await self.vpn_guard.enter(task, control)
        self.routes.record_attempt(task.id, route_profile["id"], "selected", "task route selected")
        self._log_task(task, "info", "route", "Selected route profile", {"profile_id": route_profile["id"]})
        self._transition(task, "resolving", "TaskResolving")
        server_down.raise_handed_over(self, task.id)
        self._log_task(task, "info", "resolve", "Resolving source and intermediate links", {"max_hops": 8})
        def record_hop(hop: int, url: str, provider: str) -> None:
            nonlocal attempt_provider
            if provider:
                attempt_provider = provider
            self.store.save_shortlink_hop(task.id, hop, url, "visited", provider)
            self._log_task(task, "info", "shortlink", f"Visited resolution hop {hop}",
                           {"hop": hop, "provider": provider, "url": url})

        live_url = self._live_task_urls.get(task.id)
        url_to_resolve = live_url or task.source_url
        # A package part's size can be a copy of a sibling's, which says nothing
        # about its own link.
        known_size = bool(task.size and task.size > 0) and not self._is_shortlink_part(task)
        found_on, page_referer = task.referrer or "", ""
        shown_visit = self.page_windows.visit_of(task.source_url)
        skip_shortlink = bool(live_url or shown_visit) or known_size or bool(task.resolved and any(item.direct_url for item in task.resolved))
        if not skip_shortlink:
            try:
                def on_resolver_hop(h: Any) -> None:
                    self.store.save_shortlink_hop(task.id, h.hop_number, h.output_url, h.status, h.strategy)
                    self._log_task(task, "info", "shortlink", f"Bypassed shortlink hop {h.hop_number} via {h.strategy}",
                                   {"hop": h.hop_number, "strategy": h.strategy, "input_url": h.input_url, "output_url": h.output_url})

                bypassed_target, resolver_hops = await self.shortlink_resolver.resolve_chain(
                    task.source_url, task.id, max_hops=8, progress_callback=on_resolver_hop, source_url=found_on,
                    allow_captcha=page_visit.may_check(task),
                )
                page_visit.note(self.store, task, resolver_hops)
                behind_page = await page_visit.press_through(task, bypassed_target, resolver_hops, found_on, service=self)
                if reason := refusal(bypassed_target):
                    raise ProviderMappedError(reason, "provider_rejected")
                if behind_page:
                    # Pages like this hand out one-time links, so a later attempt starts from the original.
                    found_on, url_to_resolve = bypassed_target, behind_page
                elif bypassed_target and bypassed_target != task.source_url:
                    found_on, url_to_resolve = task.source_url, bypassed_target
                    task.source_url = bypassed_target
                    task.source_fingerprint = hashlib.sha256(bypassed_target.encode("utf-8")).hexdigest()
                    self.store.save(task)
                    self._log_task(task, "info", "shortlink", f"Shortlink bypassed to target URL: {url_to_resolve}")
            except (NeedsUser, ProviderMappedError):
                raise
            except Exception as exc:
                self._log_task(task, "warn", "shortlink", f"Shortlink pre-resolution notice: {exc}")

        media_raw = None
        if urlsplit(url_to_resolve).path.lower().split("?", 1)[0].endswith((".m3u8", ".mpd")):
            try:
                media_raw = await asyncio.to_thread(self.plugins.media_metadata, url_to_resolve)
                if media_raw.get("variants") and not media_raw.get("segments"):
                    selected = media_raw.get("selected_variant") or media_raw["variants"][0]
                    variant_url = selected.get("url")
                    if variant_url:
                        import urllib.request
                        with route_http.urlopen(urllib.request.Request(variant_url), timeout=20) as response:
                            variant_body = response.read(8 * 1024 * 1024).decode("utf-8", errors="replace")
                        media_raw = parse_media(variant_url, variant_body).to_dict()
            except Exception as exc:
                self._log_task(task, "debug", "media", f"Media planning fallback: {exc}")
                media_raw = None
        if media_raw:
            media_name = task.display_name or Path(urlsplit(url_to_resolve).path).name or "media"
            if not Path(media_name).suffix:
                media_name += ".mp4"
            task.resolved = [ResolvedItem("media", task.source_url, media_name,
                                          direct_url=None, metadata={"media_plan": media_raw,
                                                                     "content_type": "video/mp4"})]
        else:
            resolution_context = ResolutionContext(
                source_url=url_to_resolve,
                browser_session_ref=(task.browser_context or {}).get("session_ref"),
                account_ref=(task.browser_context or {}).get("account_ref"),
                refresh_policy="on_expiry",
                item_id=",".join(str(x) for x in task.selected_item_ids) if task.selected_item_ids else None,
            )
            target_host = (urlsplit(url_to_resolve).hostname or "").lower()
            cached_session = self.get_host_session(target_host, task.route_profile_id) if target_host else {}
            login_cookies, login_ua = self.get_browser_login_cookies(url_to_resolve) if url_to_resolve else ({}, None)
            from .http_client import clearance_cache as _clearance_cache
            from .explore_visits import cookies_for as _explore_visit_cookies
            explore_clearance = _clearance_cache.find_subdomain_clearance(url_to_resolve) if url_to_resolve else None
            explore_visit_cookies = _explore_visit_cookies(found_on, url_to_resolve) if url_to_resolve else {}
            effective_secrets = {**cached_session, **secrets, "task_id": task.id}
            ephemeral_pre = dict((getattr(self, "_ephemeral_task_headers", None) or {}).get(task.id) or {})
            task_hdrs_pre = {**(task.request_headers or {}), **ephemeral_pre}
            if task_hdrs_pre:
                extra_probe_hdrs: dict[str, str] = {}
                parsed_cookie_hdr: dict[str, str] = {}
                for hk, hv in task_hdrs_pre.items():
                    hkl = str(hk).lower()
                    if hkl == "cookie":
                        for part in str(hv or "").split(";"):
                            if "=" in part:
                                ck, cv = part.split("=", 1)
                                if ck.strip():
                                    parsed_cookie_hdr[ck.strip()] = cv.strip()
                    elif hkl == "referer" and hv:
                        effective_secrets.setdefault("referer", str(hv))
                    elif hkl == "user-agent" and hv:
                        effective_secrets.setdefault("user_agent", str(hv))
                    elif hv:
                        extra_probe_hdrs[str(hk)] = str(hv)
                if parsed_cookie_hdr:
                    effective_secrets["cookies"] = {**(effective_secrets.get("cookies") or {}), **parsed_cookie_hdr}
                if extra_probe_hdrs:
                    effective_secrets["request_headers"] = {**(effective_secrets.get("request_headers") or {}), **extra_probe_hdrs}
            if self.plugins.provider_for(url_to_resolve) in {"generic", "page"}:  # a host's own plugin sets its referrers
                page_referer = route_http.source_referer(found_on, url_to_resolve)
                if page_referer:
                    effective_secrets.setdefault("referer", page_referer)
            if explore_clearance is not None:
                effective_secrets["cookies"] = {**explore_clearance.cookies, **(effective_secrets.get("cookies") or {})}
                if explore_clearance.user_agent and not effective_secrets.get("user_agent"):
                    effective_secrets["user_agent"] = explore_clearance.user_agent
            if explore_visit_cookies:
                effective_secrets["cookies"] = {**explore_visit_cookies, **(effective_secrets.get("cookies") or {})}
            if login_cookies:
                effective_secrets["cookies"] = {**login_cookies, **(effective_secrets.get("cookies") or {})}
            if shown_visit:  # the link belongs to the visit in which the user pressed it
                effective_secrets["cookies"] = {**(effective_secrets.get("cookies") or {}), **shown_visit.cookies}
                effective_secrets["user_agent"] = shown_visit.user_agent or effective_secrets.get("user_agent")
            if login_ua and not effective_secrets.get("user_agent"):
                effective_secrets["user_agent"] = login_ua
            if self.rust_backend.available() and requested_backend in {None, "", "auto", "rust"}:
                effective_secrets["allow_direct_fast_path"] = True
            continuation = self._provider_continuations.get(task.id)
            if continuation:
                expires_ns = int(continuation.get("expires_unix_ns") or 0)
                if expires_ns > time.time_ns():
                    effective_secrets["_provider_continuation"] = continuation
                    critical_trace.mark(
                        "resolve.provider_continuation.injected", event="state",
                        resource="provider", resource_id=target_host,
                    )
                else:
                    self._provider_continuations.pop(task.id, None)
                    telemetry_bus.record(
                        level="INFO", subsystem="engine:resolve",
                        message="[PROVIDER_CONTINUATION_EXPIRED] Suspended provider operation expired before resume",
                        context={"task_id": task.id, "host": target_host}, tier="engine",
                    )
            is_mp_resolve, mp_pkey_resolve, mp_part_resolve = self._task_multipart_info(task)
            trace_identity = {
                "package_id": mp_pkey_resolve if is_mp_resolve else None,
                "task_id": task.id,
                "part_number": mp_part_resolve if is_mp_resolve else None,
                "attempt_id": task.retry_count + 1,
            }
            if is_mp_resolve and mp_pkey_resolve:
                # Providers must not run their own inline browser solve for
                # package members: the package challenge coordinator owns the
                # single solve and shares clearance with every part.
                effective_secrets.update({
                    "multipart_package": mp_pkey_resolve,
                    "multipart_part": mp_part_resolve,
                })

            if task.resolved and any(item.direct_url for item in task.resolved):
                self._log_task(task, "info", "resolve", "Using pre-resolved direct download link (bypassing resolution)")
            else:
                # Stagger start of link resolutions on the same host domain to eliminate HTTP 429 anti-bot triggers
                if target_host and target_host not in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}:
                    if target_host not in self._domain_resolve_locks:
                        self._domain_resolve_locks[target_host] = asyncio.Lock()
                    domain_lock = self._domain_resolve_locks[target_host]
                    with critical_trace.bind(**trace_identity):
                        critical_trace.mark(
                            "resolve.host_gate.queued", event="state",
                            resource="resolve_host", resource_id=target_host,
                        )
                        async with domain_lock:
                            with critical_trace.span(
                                "resolve.host_gate", resource="resolve_host",
                                resource_id=target_host,
                            ):
                                last_ts = self._domain_last_resolved.get(target_host, 0.0)
                                now = time.time()
                                stagger_delay = self.resolve_stagger.delay(target_host)
                                elapsed = now - last_ts
                                python_wait = stagger_delay - elapsed if (elapsed < stagger_delay and last_ts > 0) else 0.0
                                # host_control picks the pacer (engine/_svc.host_control.py). In rust
                                # mode a 0 means the grab is reserved, so ask again after waiting.
                                for _pace_round in range(8):
                                    wait_s = _svc.host_control.resolve_pace(target_host, python_wait)
                                    if wait_s <= 0:
                                        break
                                    critical_trace.mark(
                                        "resolve.host_stagger", event="state",
                                        resource="resolve_host", resource_id=target_host,
                                        wait_seconds=wait_s,
                                    )
                                    await asyncio.sleep(wait_s)
                                    python_wait = 0.0  # Python's gap is satisfied after one wait
                                else:
                                    telemetry_bus.record(
                                        level="WARNING", subsystem="engine:host_control",
                                        message=f"[RESOLVE_PACE_ROUNDS_EXHAUSTED] {target_host}: still asked to wait after 8 rounds; proceeding",
                                        context={"host": target_host, "last_wait_seconds": wait_s},
                                    )
                                _svc.host_control.resolve_started(target_host)
                                self._domain_last_resolved[target_host] = time.time()

                from .provider_wait import resolution_waits
                generation = str(uuid4())
                wait_active = [True]
                def on_wait(data):
                    def apply_wait():
                        current = self.store.get(task_id)
                        if not wait_active[0] or control.cancel.is_set() or control.pause.is_set() or not current:
                            return
                        if current.state not in {'resolving', 'retrying', 'preflight'}:
                            return
                        waiting = data['wait_state'] == 'waiting'
                        stage = 'hoster_wait_timer' if waiting else 'resolving_metadata'
                        self._transition_stage(current, stage, data, source='provider:wait',
                                               refresh_only=current.stage == stage)
                    self._loop.call_soon_threadsafe(apply_wait)
                try:
                    with critical_trace.bind(**trace_identity):
                        with critical_trace.span(
                            "resolve.provider", resource="provider",
                            resource_id=target_host or attempt_provider,
                            source_fingerprint=task.source_fingerprint,
                        ):
                            with resolution_waits(task_id, generation, control, on_wait):
                                from .media_tools import find_ffmpeg, normalize_media_options
                                _media_opts = normalize_media_options(
                                    (task.browser_context or {}).get("media_options"),
                                    self._ui_settings().get("media"),
                                )
                                _ff_bin = find_ffmpeg(_media_opts.get("mediaFfmpegPath", ""))
                                task.resolved = await asyncio.to_thread(
                                    self.resolution_broker.resolve, resolution_context,
                                    lambda source: self.plugins.resolve_chain(
                                        source, effective_secrets, 8, record_hop,
                                        media_options=_media_opts,
                                        ffmpeg_available=bool(_ff_bin),
                                    ))
                            # Getting files out of the site is its acceptance of any answer carried here.
                            self._settle_task_challenge(task, True, "the site served the download")
                            critical_trace.mark(
                                "resolve.direct_urls", event="state",
                                resolved_items=len(task.resolved),
                                direct_items=sum(1 for item in task.resolved if item.direct_url),
                            )
                            next_delay = self.resolve_stagger.observe_success(target_host)
                            critical_trace.mark(
                                "resolve.host_stagger.feedback", event="state",
                                resource="resolve_host", resource_id=target_host,
                                outcome="success", next_delay_seconds=next_delay,
                            )
                            self._provider_continuations.pop(task.id, None)
                finally:
                    wait_active[0] = False
        ephemeral_headers = dict((getattr(self, "_ephemeral_task_headers", None) or {}).get(task.id) or {})
        for item in task.resolved:
            item.metadata = {**item.metadata, "duplicate_strategy": task.duplicate_strategy}
            item.headers = {**task.request_headers, **ephemeral_headers, **item.headers}
            if page_referer and item.headers.get("Referer") == page_referer:
                del item.headers["Referer"]  # it was for the page; the file may be on another site
            if allowed_referer := route_http.source_referer(found_on, item.direct_url or item.source_url):
                item.headers.setdefault("Referer", allowed_referer)
            if cached_session.get("user_agent"):
                item.headers.setdefault("User-Agent", cached_session["user_agent"])
            if cached_session.get("cookies"):
                for ck, cv in cached_session["cookies"].items():
                    item.cookies.setdefault(ck, cv)
            from .http_client import clearance_cache as _item_cl_cache
            _item_url = item.direct_url or item.source_url
            _item_cl = _item_cl_cache.get_clearance(_item_url, user_agent=item.headers.get("User-Agent")) if _item_url else None
            if _item_cl is not None:
                if _item_cl.user_agent:
                    item.headers.setdefault("User-Agent", _item_cl.user_agent)
                for ck, cv in _item_cl.cookies.items():
                    item.cookies.setdefault(ck, cv)
        # No name yet (or only the link): name the task from what the provider found.
        _mux_spec = (
            ((task.resolved[0].metadata or {}).get("media_mux") or (task.resolved[0].postprocess or {}))
            if task.resolved else {}
        )
        if _mux_spec.get("type") == "media_mux" and _mux_spec.get("output_name"):
            # Stage intermediate mux tracks inside a per-task hidden staging folder
            # so downloads/ stays clean and concurrent/retried tasks never collide.
            _staging_rel = f".mossdl-staging/{task.id[:12]}"
            for _idx, _it in enumerate(task.resolved):
                _role = str((_it.metadata or {}).get("media_track") or f"track{_idx}")
                _track_ext = Path(_it.display_name or "").suffix or ".bin"
                _it.relative_path = _staging_rel
                _it.display_name = f"track_{_idx}_{_role}{_track_ext}"
            if not task.display_name or "://" in task.display_name:
                task.display_name = str(_mux_spec["output_name"])
            else:
                # User entered a custom name: keep its stem with the muxed container extension.
                _ext = Path(str(_mux_spec["output_name"])).suffix
                _custom = task.display_name if task.display_name.endswith(_ext) else f"{task.display_name}{_ext}"
                for _it in task.resolved:
                    if isinstance(_it.metadata, dict) and isinstance(_it.metadata.get("media_mux"), dict):
                        _it.metadata["media_mux"]["output_name"] = _custom
                    if isinstance(_it.postprocess, dict) and _it.postprocess.get("type") == "media_mux":
                        _it.postprocess["output_name"] = _custom
                task.display_name = _custom
        else:
            _resolved_name = _title_scorer.name_from_items(task.resolved)
            if not MultiPartDetector.detect(_resolved_name):  # one part alone cannot tell which set it belongs to
                _resolved_name = _title_scorer.readable_name(str((task.browser_context or {}).get("release_name") or ""), _resolved_name)
            _res_first_name = task.resolved[0].display_name if task.resolved else ""
            _res_mp = MultiPartDetector.detect(_res_first_name) if _res_first_name else None
            _cur_mp = MultiPartDetector.detect(task.display_name or "") if task.display_name else None
            _is_explore_part_label = bool(
                task.display_name
                and (
                    re.fullmatch(r"(?:.*-\s*)?Part\s+\d+", task.display_name.strip(), re.I)
                    or (_res_mp and _res_mp.is_multipart and not (_cur_mp and _cur_mp.is_multipart) and not Path(task.display_name).suffix)
                )
            )
            if (
                not task.display_name
                or "://" in task.display_name
                or task.display_name.strip().lower() in _title_scorer._CDN_VARIANT_WORDS
                or _is_explore_part_label
                or _title_scorer.name_beats_link_text(_resolved_name, task.source_url, (task.browser_context or {}).get("name_source", ""))
                or _title_scorer.server_name_is_better(task.display_name, _resolved_name, task.source_url)
            ):
                task.display_name = _resolved_name or task.display_name
                # Settled: a later retry keeps this name, or the one given to avoid an existing file.
                task.browser_context = {k: v for k, v in (task.browser_context or {}).items() if k != "name_source"}
            if len(task.resolved) == 1 and task.display_name:
                # Preserve the resolved file's extension if display_name lacks one
                # (e.g. user typed a clean title or Explore passed an extensionless label).
                _res_ext = Path(task.resolved[0].display_name or "").suffix
                _cur_ext = Path(task.display_name).suffix
                if _res_ext and not _cur_ext and len(_res_ext) <= 8:
                    task.display_name = f"{task.display_name}{_res_ext}"
                _title_scorer.rename_item(task.resolved[0], task.display_name, task.folder_path or "")
        task.provider = task.resolved[0].provider if task.resolved else None
        if task.resolved and not task.category:
            task.category = category_for_item(task.resolved[0]).category
        if task.resolved:
            _pkg_sub_on = self._package_subfolder_enabled([task])
            _is_staged_mux = bool(_mux_spec.get("type") == "media_mux")
            if not _pkg_sub_on:
                for _it in task.resolved:
                    if not _is_staged_mux:
                        _it.relative_path = ""
                    if isinstance(_it.metadata, dict) and isinstance(_it.metadata.get("media_mux"), dict):
                        _it.metadata["media_mux"].pop("output_subfolder", None)
                    if isinstance(_it.postprocess, dict):
                        _it.postprocess.pop("output_subfolder", None)
                _mux_spec = {k: v for k, v in _mux_spec.items() if k != "output_subfolder"}
            relative = str(_mux_spec.get("output_subfolder") or "") if _is_staged_mux else (task.resolved[0].relative_path or "")
            display = task.resolved[0].display_name or ""
            # `relative_path` is sometimes a directory and sometimes the full
            # filename. Resolve the containing directory precisely: taking
            # `.parent` unconditionally made an empty/relative filename yield
            # the task's parent directory, which then diverged the multipart
            # package_key across sibling parts.
            base = Path(task.destination)
            rel_path = Path(relative) if relative else None
            if rel_path is None:
                folder = base
            elif display and rel_path.name == display:
                folder = (base / rel_path).parent
            else:
                folder = base / rel_path
            task.folder_path = str(folder.resolve())
            self._propagate_multipart_size(task)
        if task.provider and not task.account_ref:
            selected_account = self.dispatch("select_account", {"provider_id": task.provider})
            if selected_account:
                task.account_ref = selected_account["id"]
        if task.account_ref:
            for item in task.resolved:
                item.metadata = {**item.metadata, "account_ref": task.account_ref}
        is_mp, pkey, pnum = self._task_multipart_info(task)
        selection_backend, canary_reason = self._canary_backend_override(task.id, requested_backend)
        if is_mp:
            # PIPE / MP: For multipart packages, preserve backend consistency: ensure all parts execute with 'rust'
            # unless explicitly incompatible with the items or route profile.
            # Do not let stale overrides or canary suppress rust for multipart packages.
            rust_selection = self.backend_selector.select_for_items(
                task.resolved, route_profile, self._transfer_backends(), "rust"
            )
            if rust_selection.compatible and rust_selection.backend == "rust":
                selection = rust_selection
                selection_backend = "rust"
                canary_reason = None
            else:
                selection = self.backend_selector.select_for_items(
                    task.resolved, route_profile, self._transfer_backends(), selection_backend,
                    package_backend="rust",
                )
        else:
            selection = self.backend_selector.select_for_items(
                task.resolved, route_profile, self._transfer_backends(), selection_backend
            )
        selection_payload = _redact_diagnostic(selection.to_dict())
        self._log_task(task, "info" if selection.compatible else "warn", "backend_selection",
                       selection.reason, {"selection": selection_payload, "canary": canary_reason})
        if not selection.compatible or not selection.backend:
            if not self.rust_backend.available():
                telemetry_bus.record(
                    level="ERROR",
                    subsystem="engine:transport",
                    message="[RUST_CORE_UNAVAILABLE] Rust transfer-core binary is missing or unavailable",
                    context={"task_id": task.id, "reason": selection.reason, "diagnostics": list(selection.diagnostics)},
                    tier="engine",
                )
                raise RuntimeError(f"[RUST_CORE_UNAVAILABLE] {selection.reason}")
            raise ValueError(selection.reason)
        backend_name = selection.backend
        metrics.selected_backend = backend_name
        metrics.available = selection.available
        metrics.availability_reason = selection.capabilities.availability_reason if selection.capabilities else None
        metrics.start()
        metrics.record_connection()
        self.events.emit("TaskBackendSelected", task.id, {
            "backend": backend_name,
            "automatic": selection.automatic,
            "requested_backend": requested_backend,
            "canary_override": canary_reason,
            "reason": selection.reason,
            "capabilities": selection.capabilities.to_dict() if selection.capabilities else None,
        })
        effective_rate, effective_scope = self._effective_bandwidth_details(
            task.id, task.queue_id, task.provider,
            task.account_ref or ((task.resolved[0].metadata or {}).get("account_ref") if task.resolved else None),
        )
        await self.resources.set_bandwidth_rate(effective_rate)
        self.rust_backend.bandwidth_rate = effective_rate
        self._log_task(task, "info", "throttle", "Applied effective bandwidth profile",
                       {"rate_bytes_per_second": effective_rate, "scope": effective_scope,
                        "unit": "bytes_per_second"})
        attempt_provider = task.provider or "generic"
        self.store.record_provider_attempt(task.id, attempt_fingerprint, attempt_provider,
                                           route_profile["id"], "resolved")
        self.health_monitor.record(attempt_provider, "success", "resolve",
                                   self.plugins.manifests.get(attempt_provider, {}).get("version"))
        task.size = sum(item.size or 0 for item in task.resolved)
        self._log_task(task, "info", "resolve", "Resolved download plan",
                       {"provider": task.provider, "items": len(task.resolved), "bytes": task.size,
                        "items_detail": [{"provider": item.provider, "display_name": item.display_name,
                                          "size": item.size, "direct_url": item.direct_url,
                                          "content_type": (item.metadata or {}).get("content_type")}
                                         for item in task.resolved]})
        if task.size > self.resources.policy.max_package_size:
            raise ValueError(f"package exceeds configured limit ({task.size} bytes)")
        self._transition(task, "preflight", "TaskPreflight")
        first_item = task.resolved[0] if task.resolved else None
        self._transition_stage(task, "direct_link_acquired", {
            "source": "resolver",
            "provider": task.provider,
            "content_length": first_item.size if first_item else None,
            "accept_ranges": bool(first_item.headers.get("Accept-Ranges") or first_item.headers.get("accept-ranges")) if first_item and first_item.headers else None,
            "items": len(task.resolved),
        }, source="resolver:plan", refresh_only=True)
        destination_root = Path(task.destination).resolve()
        destination_root.mkdir(parents=True, exist_ok=True)
        required_space = sum(int(item.size or 0) for item in task.resolved)
        remaining_space = max(0, required_space - int(task.completed_bytes or 0))
        free_space = shutil.disk_usage(destination_root).free
        margin_space = int(self.resources.policy.min_free_space)
        allowed, other_reserved = self.resources.disk_ledger.reserve(
            task.id, destination_root, free_space, remaining_space, margin_space,
        )
        if not allowed:
            need_total = remaining_space + other_reserved + margin_space
            challenge = {
                "kind": "disk_space",
                "destination": str(destination_root),
                "free_bytes": int(free_space),
                "required_bytes": int(remaining_space),
                "reserved_bytes": int(other_reserved),
                "margin_bytes": int(margin_space),
                "needed_bytes": int(need_total),
                "shortfall_bytes": max(0, int(need_total) - int(free_space)),
            }
            raise NeedsUser(
                f"not enough free space for task: need {need_total} bytes "
                f"({free_space} free, {other_reserved} reserved by active downloads)",
                action="disk_space",
                challenge=challenge,
            )
        if not task.resolved:
            raise ValueError("provider returned no downloadable items")
        for resolved_item in task.resolved:
            html_rejection = _direct_html_rejection(resolved_item)
            if html_rejection:
                raise ValueError(html_rejection)
        adopted_files = claim_targets(
            task, destination_root,
            {path_key(path) for path, created in self.store.task_files(task.id).items() if created},
            lambda path: self.resources.disk_ledger.claim_destination(task.id, path),
        )
        for adopted_path in adopted_files:
            self._record_task_file(task, adopted_path, created=False)
        if (
            critical_trace.active()
            and bool((task.browser_context or {}).get("diagnostic_resolution_only"))
        ):
            task.paused_reason = "Resolution benchmark stopped after real preflight"
            self.store.save(task)
            critical_trace.mark(
                "diagnostic.preflight_held",
                event="state",
                identity=critical_trace.TraceIdentity(
                    package_id=pkey if is_mp else None,
                    task_id=task.id,
                    part_number=pnum if is_mp else None,
                    attempt_id=task.retry_count + 1,
                ),
                resolved_items=len(task.resolved),
                direct_items=sum(1 for item in task.resolved if item.direct_url),
            )
            return
        if is_mp:
            await self._await_multipart_transfer_admission(
                task,
                pkey,
                (urlsplit(task.source_url or "").hostname or "").lower(),
            )
        # Reserve quota only after all local preflight checks pass.  A
        # rejected destination must not consume the user's daily budget.
        if not self.store.reserve_daily_quota(task.size or 0, self.resources.policy.daily_byte_quota):
            message = "Daily download byte limit reached. Raise the limit or retry after the daily reset."
            self._log_task(task, "warn", "daily_quota_reached", message,
                           {"limit_bytes": self.resources.policy.daily_byte_quota, "requested_bytes": task.size})
            self._transition(task, "needs_user", "TaskNeedsUser", message)
            return
        self.store.save_plan(task.id, task.provider, task.destination, task.size,
                             self.resources.policy.to_dict(), task.password_ref,
                             {"task_id": task.id, "items": [self.store._persisted_item(item) for item in task.resolved]})
        task.backend = backend_name
        task.attempt_count = max(task.attempt_count, task.retry_count + 1)
        source_host_ok = (urlsplit(task.source_url or "").hostname or "").lower()
        if source_host_ok:
            _svc.host_control.resolve_success(source_host_ok, task.id)
        self._transition(task, "downloading", "TaskResolved")
        self._propagate_multipart_size(task)
        if os.environ.get("MOSSDL_DOWNLOAD_LOGS") == "1":
            display_title = task.display_name or task.source_url.split("/")[-1].split("?")[0] or task.provider or task.id
            sess_logger = download_loggers.create(
                task_id=task.id,
                display_name=display_title,
                source_url=task.source_url,
                provider=task.provider or "generic",
                destination_path=str(task.destination),
                total_size=task.size or 0,
                backend=backend_name or "rust",
                streams_count=max(1, len(task.resolved or [])),
                logs_dir=self.data_dir / "logs" / "downloads",
            )
            sess_logger.log_event("DISPATCH", f"Task waiting for admission with backend {backend_name}")
        completed_before_item = 0

        def publish_phase(phase: str, reason: str | None, first: bool) -> None:
            if task.state != "downloading" or control.pause.is_set() or control.cancel.is_set():
                return
            if phase != "transferring":
                self._stall_watchdog_state.pop(task.id, None)
                self._telemetry_samples.pop(task.id, None)
                self._telemetry_session.pop(task.id, None)
                if self._live_progress.pop(task.id, None) is not None:
                    self._live_progress_rev += 1
                task.speed_bytes_per_second = task.average_speed_bytes_per_second = 0.0
                task.eta_seconds = None
            if first:
                task.started_at = task.started_at or time.time()
            self._transition_stage(task, "downloading", {
                "transfer_phase": phase, "wait_reason": reason,
            }, refresh_only=True)
            if first:
                self.events.emit("TaskAdmitted", task.id, {"expected_bytes": task.size, "provider": task.provider})
                self.events.emit("TaskStarted", task.id, {"backend": backend_name})

        phases = TransferPhases(publish_phase)
        progress_lock = phases.lock
        item_progress_bytes: dict[int, int] = {}

        last_item_speed_sample: dict[int, tuple[float, float, float]] = {}  # index -> (smoothed_speed, timestamp, dip_start_time)

        def item_progress_cb(item_index: int, count: int) -> None:
            with progress_lock:
                previous_count = item_progress_bytes.get(item_index, 0)
                item_progress_bytes[item_index] = count
                delta = max(0, count - previous_count)
                now_mono = time.monotonic()
                if delta:
                    metrics.record_read(delta)
                    metrics.record_write(delta)
                # Update task.size dynamically if item sizes were discovered on the fly
                current_task_size = sum(it.size or item_progress_bytes.get(i, 0) for i, it in enumerate(task.resolved))
                if current_task_size > 0 and task.size != current_task_size:
                    task.size = current_task_size
                    self._propagate_multipart_size(task)
                total_done = sum(item_progress_bytes.values())
                self._progress(task, total_done, item_index, count)

                # Microsecond speed tracking & Concurrency Auditor progress feed
                if item_index < len(task.resolved):
                    it = task.resolved[item_index]
                    h = (urlsplit(it.direct_url or it.source_url).hostname or "").lower()
                    if h:
                        previous_sample = last_item_speed_sample.get(item_index)
                        if previous_sample is None:
                            # The first callback has no valid interval. Treating
                            # its entire prefix as one millisecond fabricated a
                            # multi-GB/s spike and poisoned the following EMA.
                            prev_speed, dip_start = 0.0, 0.0
                            smoothed_speed = 0.0
                        else:
                            prev_speed, prev_time, dip_start = previous_sample
                            time_diff = max(0.001, now_mono - prev_time)
                            inst_speed = delta / time_diff
                            # Exponential moving average (alpha=0.3) to smooth chunk boundaries
                            smoothed_speed = inst_speed if prev_speed <= 0 else (0.3 * inst_speed + 0.7 * prev_speed)

                        # Only treat as a sustained speed dip if smoothed speed remains >50% depressed for >= 2.0s
                        if prev_speed > 2 * 1024 * 1024 and smoothed_speed < prev_speed * 0.5:
                            if dip_start == 0.0:
                                dip_start = now_mono
                            elif now_mono - dip_start >= 2.0:
                                _svc.host_control.record_speed_dip(
                                    h, f"{task.id}:{item_index}", smoothed_speed, prev_speed,
                                    f"Sustained throughput drop (>50% for {now_mono - dip_start:.1f}s) during concurrent transfer on {h}"
                                )
                                dip_start = 0.0
                        else:
                            dip_start = 0.0

                        last_item_speed_sample[item_index] = (smoothed_speed, now_mono, dip_start)
                        _svc.host_control.record_stream_progress(h, f"{task.id}:{item_index}", count, smoothed_speed)
                        self.storage_concurrency.update_stream(h, f"{task.id}:{item_index}", count, smoothed_speed)

        items_downloaded_count = 0

        async def _download_single_item(item_index: int, item: ResolvedItem) -> None:
            nonlocal items_downloaded_count
            if task.state != "downloading":
                self._transition(task, "downloading", "TaskDownloading")
                self.store.save(task)
            self._log_task(task, "info", "download", f"Preparing item {item_index + 1}",
                           {"item_index": item_index, "provider": item.provider,
                            "display_name": item.display_name, "bytes": item.size})
            sess_log = download_loggers.get(task.id)
            attempt_provider = item.provider
            self.store.record_provider_attempt(task.id, attempt_fingerprint, attempt_provider,
                                               route_profile["id"], "started")
            lease_id = str(uuid4())
            host_name = (urlsplit(item.direct_url or item.source_url).hostname or "unknown").lower()
            self.store.create_lease(TransferLease(lease_id, task.id, host_name, item.provider,
                                                  (item.metadata or {}).get("account_ref"), 1, time.time() + 3600))
            leases.append(lease_id)
            stream_id = f"{task.id}:{item_index}"
            def on_start() -> None:
                _svc.host_control.record_stream_started(host_name, stream_id)
                if sess_log:
                    sess_log.log_event("ITEM_START", f"Starting item {item_index + 1}: {item.display_name}", {"bytes": item.size})

            item_progress = ItemProgress(phases, item_index, item_progress_cb, on_start)
            media_plan_raw = (item.metadata or {}).get("media_plan")
            if media_plan_raw:
                media_segments = [MediaSegment(**{key: value for key, value in segment.items()
                                                  if key in MediaSegment.__dataclass_fields__})
                                  for segment in media_plan_raw.get("segments", [])]
                media_plan = MediaPlan(media_plan_raw.get("kind", "hls"),
                                       media_plan_raw.get("manifest_url", media_plan_raw.get("url", task.source_url)),
                                       segments=media_segments, variants=media_plan_raw.get("variants", []),
                                       selected_variant=media_plan_raw.get("selected_variant"),
                                       encrypted=bool(media_plan_raw.get("encrypted")),
                                       output_format=media_plan_raw.get("output_format"),
                                       total_duration=media_plan_raw.get("total_duration"))
                output_path = (Path(task.destination) / (item.relative_path or "") / item.display_name).resolve()
                destination_root = Path(task.destination).resolve()
                if destination_root != output_path and destination_root not in output_path.parents:
                    raise ValueError("media output path escapes task destination")
                item_progress.admit()
                downloaded_path = await asyncio.to_thread(
                    self.media_assembler.assemble, media_plan, output_path,
                    pause=lambda: control.pause.is_set(),
                    progress=lambda done, total: item_progress(done),
                    ffmpeg=secrets.get("ffmpeg_path"))
                downloaded_path = Path(downloaded_path["output"])
            elif isinstance((item.metadata or {}).get("media_hls"), dict):
                from .media_tools import find_ffmpeg, run_hls_download, run_media_postprocess
                from .rust_backend import HlsUnsupportedError
                from .rust_session import CoreUnavailable
                hls_spec = dict((item.metadata or {})["media_hls"])
                _ff_custom = str(((task.browser_context or {}).get("media_options") or {}).get("mediaFfmpegPath")
                                 or self._ui_settings().get("media", {}).get("mediaFfmpegPath") or "")
                _ff_exe = find_ffmpeg(_ff_custom) or secrets.get("ffmpeg_path")
                output_name = str(hls_spec.get("output_name") or item.display_name)
                output_path = (Path(task.destination) / (item.relative_path or "") / output_name).resolve()
                destination_root = Path(task.destination).resolve()
                if destination_root != output_path and destination_root not in output_path.parents:
                    raise ValueError("media output path escapes task destination")
                hls_url = str(hls_spec.get("url") or "").strip()
                hls_headers = hls_spec.get("headers") if isinstance(hls_spec.get("headers"), dict) else {}
                hls_action = str(hls_spec.get("action") or "hls_copy")
                hls_container = str(hls_spec.get("container") or output_path.suffix.lstrip(".")).lower()
                downloaded_path = None
                if hls_url and getattr(self.rust_backend, "available", lambda: False)():
                    raw_rel = str(Path(".mossdl-staging") / task.id / f"{output_path.stem}.hls_raw")
                    needs_post = (hls_action == "audio_convert") or (hls_container in ("mp4", "m4a"))
                    target_rel = raw_rel if (needs_post and _ff_exe) else str(output_path.relative_to(destination_root))
                    try:
                        item_progress.admit()
                        raw_path, hls_meta = await asyncio.to_thread(
                            self.rust_backend.download_hls,
                            hls_url,
                            destination_root,
                            target_rel,
                            headers=hls_headers,
                            route_profile=route_profile,
                            progress=item_progress,
                            control=control,
                        )
                        if needs_post and _ff_exe:
                            post_spec = {
                                "action": "audio_convert" if hls_action == "audio_convert" else "remux",
                                "container": hls_container,
                                "audio_format": hls_spec.get("audio_format"),
                                "audio_bitrate": hls_spec.get("audio_bitrate"),
                                "embed_metadata": hls_spec.get("embed_metadata", True),
                                "title": hls_spec.get("title"),
                                "uploader": hls_spec.get("uploader"),
                            }
                            downloaded_path = await asyncio.to_thread(
                                run_media_postprocess, [raw_path], output_path, post_spec, _ff_exe
                            )
                        else:
                            downloaded_path = raw_path
                        telemetry_bus.record(
                            level="INFO",
                            subsystem="engine:media",
                            message=f"[HLS_RUST_COMPLETE] {output_name}: {hls_meta.get('segments')} segments, {hls_meta.get('container_hint')}",
                            context={"task_id": task.id, "segments": hls_meta.get("segments"), "container_hint": hls_meta.get("container_hint")},
                        )
                    except (HlsUnsupportedError, CoreUnavailable) as exc:
                        telemetry_bus.record(
                            level="INFO",
                            subsystem="engine:media",
                            message=f"[HLS_RUST_FALLBACK] {output_name}: {exc}",
                            context={"task_id": task.id, "reason": str(exc)},
                        )
                if downloaded_path is None:
                    if not _ff_exe:
                        raise RuntimeError("FFmpeg is required to download HLS (m3u8) media streams")
                    item_progress.admit()
                    downloaded_path = await asyncio.to_thread(run_hls_download, hls_spec, output_path, _ff_exe,
                                                              route_http.proxy_url_for(route_profile))
                try:
                    _hls_sz = downloaded_path.stat().st_size
                    if _hls_sz > 0:
                        item.size = _hls_sz
                        item_progress(_hls_sz)
                except OSError:
                    pass
            else:
                storage_host = (urlsplit(item.direct_url or item.source_url or "").hostname or "").lower()
                storage_sem = self.storage_concurrency.get_semaphore(storage_host)
                is_locked = storage_sem.locked() if hasattr(storage_sem, "locked") else (getattr(storage_sem, "_value", 1) <= 0)
                if is_locked:
                    item_progress.waiting("storage")
                    task.user_challenge = {
                        **(task.user_challenge or {}),
                        "waiting_storage_slot": True,
                    }
                    self.store.save(task)
                    self.events.emit("TaskUpdated", task.id, {"user_challenge": task.user_challenge})
                async with storage_sem:
                    if (task.user_challenge or {}).get("waiting_storage_slot"):
                        task.user_challenge = {
                            k: v for k, v in task.user_challenge.items() if k != "waiting_storage_slot"
                        }
                        self.store.save(task)
                        self.events.emit("TaskUpdated", task.id, {"user_challenge": task.user_challenge})
                    # Size lets the stall policy skip files too small to judge
                    # and files already nearly done. Start admitted=False so the
                    # stall clock only starts after TRANSFER_ADMISSION_GRANTED.
                    self.storage_concurrency.register_stream(
                        storage_host, stream_id, expected_bytes=int(item.size or 0), admitted=False)
                    try:
                        _item_attempts = 4 if len(task.resolved) > 1 else 1
                        for _att in range(_item_attempts):
                            try:
                                downloaded_path = await self._download_item_with_refresh(
                                    task, item_index, item, task.destination, item_progress, control,
                                    route_profile, backend_name, secrets, metrics)
                                break
                            except Exception as _item_exc:
                                if classify_failure(_item_exc) == FailureClass.QUOTA:
                                    raise
                                _msg = str(_item_exc).lower()
                                _is_rate_limit = any(
                                    k in _msg for k in ("429", "rate_limit", "throttle", "retry_after", "503", "too many")
                                )
                                if _att + 1 < _item_attempts and _is_rate_limit and not control.canceled:
                                    _delay = min(12.0, 2.0 * (_att + 1))
                                    self._log_task(
                                        task, "info", "retry",
                                        f"Item {item_index + 1} rate-limited; waiting {_delay:.0f}s before retrying item in place",
                                        {"item_index": item_index, "attempt": _att + 1, "delay_s": _delay},
                                    )
                                    item_progress.waiting("rate")
                                    await asyncio.sleep(_delay)
                                    continue
                                raise
                    finally:
                        self.storage_concurrency.unregister_stream(storage_host, stream_id)
            if downloaded_path is not None and STAGING_DIR not in Path(downloaded_path).parts:
                self._record_task_file(task, downloaded_path, created=Path(downloaded_path) not in adopted_files)
            total_items = len(task.resolved) if task.resolved else 1
            with progress_lock:
                items_downloaded_count += 1
                is_last_item = (items_downloaded_count >= total_items)
                if not is_last_item:
                    phases.set(item_index, "done")
            sess_log = download_loggers.get(task.id)
            if sess_log:
                sess_log.phase = "verifying" if is_last_item else "downloading"
                sess_log._stall_start_time = None
            if is_last_item and task.state not in _TERMINAL_TASK_STATES:
                self._transition(task, "verifying", "TaskVerifying")
            if item.checksum and ":" in item.checksum:
                checksum_algorithm, _, expected_checksum = item.checksum.partition(":")
                checksum_algorithm = checksum_algorithm.strip().lower() or "sha256"
                expected_checksum = expected_checksum.strip()
            elif item.checksum:
                checksum_algorithm, expected_checksum = "sha256", item.checksum.strip()
            else:
                checksum_algorithm, expected_checksum = "sha256", None
            rust_verified = (item.metadata or {}).pop("_rust_verified_checksum", None)
            rust_html_checked = bool((item.metadata or {}).pop("_rust_html_checked", False))
            observed_checksum = None
            if (
                isinstance(rust_verified, dict)
                and expected_checksum
                and str(rust_verified.get("algorithm") or "").lower() == checksum_algorithm
                and str(rust_verified.get("path") or "") == str(downloaded_path)
                and downloaded_path is not None
                and downloaded_path.is_file()
                and downloaded_path.stat().st_size == int(rust_verified.get("size") or -1)
            ):
                observed_checksum = str(rust_verified.get("digest") or "").strip() or None
            task.stage_detail = {**(task.stage_detail or {}), "source": "integrity",
                                 "algorithm": checksum_algorithm or "sha256",
                                 "item": item.display_name, "item_index": item_index,
                                 "expected_checksum": expected_checksum is not None}

            integrity = await asyncio.to_thread(
                verify_file,
                downloaded_path,
                expected_size=item.size,
                expected_checksum=expected_checksum,
                algorithm=checksum_algorithm or "sha256",
                content_type=(item.metadata or {}).get("content_type"),
                etag=(item.metadata or {}).get("etag"),
                last_modified=(item.metadata or {}).get("last_modified"),
                observed_checksum=observed_checksum,
                html_checked=rust_html_checked,
            )
            if integrity.state in {"corrupt", "provider_rejected"}:
                raise RuntimeError(integrity.reason or "download integrity validation failed")
            sess_log = download_loggers.get(task.id)
            if sess_log:
                sess_log.log_event("ITEM_VERIFIED", f"Item {item_index + 1} integrity: {integrity.state}", {"reason": integrity.reason})
            with progress_lock:
                task.integrity[item.item_id or f"{item_index}:{item.display_name}"] = integrity.to_dict()
            if downloaded_path and downloaded_path.is_file():
                actual_sz = integrity.observed_size if integrity.observed_size is not None else downloaded_path.stat().st_size
                if item.size is None or item.size != actual_sz:
                    item.size = actual_sz
            with progress_lock:
                item_progress_bytes[item_index] = item.size or item_progress_bytes.get(item_index, 0)
                task.size = sum(it.size or item_progress_bytes.get(i, 0) for i, it in enumerate(task.resolved))
                total_done = sum(item_progress_bytes.values())
                self._progress(task, total_done, item_index, item.size or item_progress_bytes.get(item_index, 0))
            if backend_name != "rust":
                self.store.save_segment(task.id, item_index, 0, 0, item.size or total_done, True, "completed", item.size or total_done)
                self.store.save_item_progress(task.id, item.item_id or f"{item_index}:{item.display_name}",
                                              item.size or 0, "completed")
            if downloaded_path and downloaded_path.is_file():
                if item.checksum:
                    digest = getattr(integrity, "observed_checksum", None)
                    if not digest:
                        digest = await asyncio.to_thread(file_digest, downloaded_path)
                    self.store.save_hash(task.id, item.item_id or f"{item_index}:{item.display_name}", "sha256", digest, str(downloaded_path))
            self.store.record_provider_attempt(task.id, attempt_fingerprint, attempt_provider,
                                               route_profile["id"], "completed")
            self.health_monitor.record(attempt_provider, "success", "download",
                                       self.plugins.manifests.get(attempt_provider, {}).get("version"))
            if downloaded_path and not item.checksum:
                named = await asyncio.to_thread(named_by_content, downloaded_path)
                if named != downloaded_path:
                    with progress_lock:
                        _adopt_file_name(task, item, item_index, downloaded_path, named)
                    self._log_task(task, "info", "naming", f"Named {named.name} after its content",
                                   {"from": downloaded_path.name, "to": named.name})

        provider_limit = self.resources.policy.provider_limits.get(task.provider or "", self.resources.policy.per_provider_transfers)
        global_item_cap = max(provider_limit, int(self.resources.policy.max_active_tasks))
        host_for_task = (urlsplit(task.source_url).hostname or "").lower()
        if host_for_task:
            effective_item_limit = _svc.host_control.item_admission_width(
                host_for_task, provider_limit, global_cap=global_item_cap
            )
        else:
            effective_item_limit = provider_limit

        # Check item target and storage hosts for single-stream limits
        for it in task.resolved:
            it_host = (urlsplit(it.direct_url or it.source_url or "").hostname or "").lower()
            if it_host:
                st_lim = self.storage_concurrency.get_limit(it_host)
                if st_lim <= 1:
                    effective_item_limit = 1
                    break
                if _svc.host_control.item_admission_width(it_host, provider_limit, global_cap=global_item_cap) <= 1:
                    effective_item_limit = 1
                    break

        # Authoritative pressure-breaker ceiling for this host (if any).
        breaker_limit = _svc.host_control.admission_limit(host_for_task) if host_for_task else None
        if breaker_limit is not None:
            effective_item_limit = max(1, min(effective_item_limit, breaker_limit))

        item_concurrency = max(1, min(len(task.resolved), effective_item_limit))
        sem = asyncio.Semaphore(item_concurrency)

        async def _worker(idx: int, item_obj: ResolvedItem) -> None:
            async with sem:
                host_nm = (urlsplit(item_obj.direct_url or item_obj.source_url).hostname or "unknown").lower()
                stream_key = f"{task.id}:{idx}"
                if item_concurrency > 1:
                    # The breaker verdict is authoritative: wait out its
                    # cooldown instead of proceeding after a single sleep.
                    # A bounded total wait prevents an infinite stall if the
                    # host never reopens; the frozen-window backstops in the
                    # resource layer still gate the actual transfer permits.
                    gate_deadline = time.monotonic() + 300.0
                    while True:
                        active_on_host = len(self.storage_concurrency._active_streams.get(host_nm, {}))
                        allowed, _target, reason = _svc.host_control.admission_decision(
                            host_nm, task_id=stream_key, active=active_on_host, max_global=provider_limit)
                        if allowed:
                            break
                        remaining_s, breaker_state = _svc.host_control.cooldown_remaining(host_nm)
                        wait_s = min(max(remaining_s or 1.0, 0.5), 30.0)
                        self._log_task(task, "info", "backpressure",
                                       f"Host {host_nm} pressure gate: {reason}",
                                       {"host": host_nm, "reason": reason, "wait_seconds": wait_s,
                                        "state": breaker_state})
                        if control.cancel.is_set() or control.pause.is_set():
                            return
                        if time.monotonic() + wait_s > gate_deadline:
                            self._log_task(task, "warn", "backpressure",
                                           f"Host {host_nm} still gated after bounded wait; proceeding",
                                           {"host": host_nm, "reason": reason,
                                            "state": breaker_state})
                            break
                        phases.set(idx, "waiting_slot", "host")
                        await asyncio.sleep(wait_s)
                finished_ok = False
                try:
                    await _download_single_item(idx, item_obj)
                    finished_ok = True
                finally:
                    _svc.host_control.transfer_finished(host_nm, stream_key, ok=finished_ok)

        worker_tasks = [asyncio.create_task(_worker(i, it)) for i, it in enumerate(task.resolved)]
        try:
            await asyncio.gather(*worker_tasks)
        except BaseException:
            for wt in worker_tasks:
                if not wt.done():
                    wt.cancel()
            await asyncio.gather(*worker_tasks, return_exceptions=True)
            raise
        integrity_states = [str(value.get("state", "unverifiable")) for value in task.integrity.values()]
        # A task is only "verified" when every item's CONTENT was proven by a
        # checksum. If any item was merely length-checked the task reports
        # `size_verified`, which is weaker on purpose: providers that publish
        # no checksum cannot give us content proof, and claiming otherwise is
        # how a corrupt volume reached the extractor wearing a verified badge.
        if integrity_states and all(state == "verified" for state in integrity_states):
            task.integrity_state = "verified"
        elif integrity_states and all(
            state in {"verified", "size_verified"} for state in integrity_states
        ):
            task.integrity_state = "size_verified"
        else:
            task.integrity_state = "unverifiable"
        metrics.set_integrity(task.integrity_state)
        if task.state != "verifying":
            self._transition(task, "verifying", "TaskVerifying")
        if control.cancel.is_set() or task.id in self._deleted_task_ids:
            raise DownloadCanceled("transfer canceled")
        # Mux DASH video+audio tracks or convert audio via FFmpeg after verification.
        _mux_pp = (
            ((task.resolved[0].metadata or {}).get("media_mux") or (task.resolved[0].postprocess or {}))
            if task.resolved else {}
        )
        if _mux_pp.get("type") == "media_mux" and _mux_pp.get("output_name"):
            from .media_tools import find_ffmpeg, run_media_postprocess
            _ff_custom = str(((task.browser_context or {}).get("media_options") or {}).get("mediaFfmpegPath")
                             or self._ui_settings().get("media", {}).get("mediaFfmpegPath") or "")
            _ff_exe = find_ffmpeg(_ff_custom) or secrets.get("ffmpeg_path")
            if not _ff_exe:
                raise RuntimeError("FFmpeg is required to finalize this media download")
            self._transition(task, "postprocessing", "TaskPostprocessing")
            _dest_root = Path(task.destination).resolve()
            _track_files = [
                (_dest_root / (it.relative_path or "") / it.display_name).resolve()
                for it in task.resolved
            ]
            _out_sub = str(_mux_pp.get("output_subfolder") or "").strip("/\\")
            _final_out = (
                (_dest_root / _out_sub / str(_mux_pp["output_name"])).resolve()
                if _out_sub else (_dest_root / str(_mux_pp["output_name"])).resolve()
            )
            if _dest_root != _final_out and _dest_root not in _final_out.parents:
                raise ValueError("media output path escapes task destination")
            _owned = {path_key(path) for path, created in self.store.task_files(task.id).items() if created}
            if task.duplicate_strategy != "overwrite" and path_key(_final_out) not in _owned:
                _final_out = free_path(_final_out)
            _muxed = await asyncio.to_thread(
                run_media_postprocess, _track_files, _final_out, _mux_pp, _ff_exe
            )
            if control.cancel.is_set() or task.id in self._deleted_task_ids:
                self._safe_unlink(_muxed)
                raise DownloadCanceled("transfer canceled")
            self._record_task_file(task, _muxed, created=True)
            # Clean up the per-task staging folder (and parent if empty).
            _staging_dir = (_dest_root / ".mossdl-staging" / task.id[:12]).resolve()
            try:
                if _staging_dir.is_dir():
                    shutil.rmtree(_staging_dir, ignore_errors=True)
                _staging_root = (_dest_root / ".mossdl-staging").resolve()
                if _staging_root.is_dir() and not any(_staging_root.iterdir()):
                    _staging_root.rmdir()
            except OSError:
                pass
            task.display_name = _muxed.name
            try:
                _muxed_size = _muxed.stat().st_size
                if _muxed_size > 0:
                    task.size = _muxed_size
                    task.completed_bytes = _muxed_size
            except OSError:
                pass
            self._log_task(task, "info", "postprocess", f"FFmpeg {_mux_pp.get('action', 'mux')} completed",
                           {"output": str(_muxed), "action": _mux_pp.get("action")})
            _tag_target_path: Path | None = _muxed
        else:
            _tag_target_path = None
            if task.resolved and len(task.resolved) == 1:
                _single_item = task.resolved[0]
                _tag_target_path = (
                    Path(task.destination).resolve() / (_single_item.relative_path or "") / _single_item.display_name
                ).resolve()

        # Apply Spotify/Apple Music-ready mutagen metadata + cover art tags on media outputs.
        _first_meta = (task.resolved[0].metadata or {}) if task.resolved else {}
        _raw_media_tags = _first_meta.get("media_tags")
        if _tag_target_path is not None and _tag_target_path.is_file() and _first_meta.get("cut_ranges"):
            from .media_tools import find_ffmpeg
            from .sponsor_segments import cut_ranges
            _cut_ffmpeg = find_ffmpeg(str(((task.browser_context or {}).get("media_options") or {}).get("mediaFfmpegPath")
                                          or self._ui_settings().get("media", {}).get("mediaFfmpegPath") or ""))
            if _cut_ffmpeg and await asyncio.to_thread(
                    cut_ranges, _tag_target_path, _first_meta["cut_ranges"], float(_first_meta["duration"]), _cut_ffmpeg):
                task.size = task.completed_bytes = _tag_target_path.stat().st_size
                self._log_task(task, "info", "postprocess", "Sponsor segments removed",
                               {"ranges": _first_meta["cut_ranges"]})
        if (
            _tag_target_path is not None
            and _tag_target_path.is_file()
            and isinstance(_raw_media_tags, dict)
            and _first_meta.get("embed_metadata", True)
        ):
            try:
                from .media_classifier import MediaTagRecord
                from .media_tagger import fetch_and_cache_cover, tag_media_file
                from .media_tools import find_ffmpeg

                _tag_rec = MediaTagRecord(**{
                    k: v for k, v in _raw_media_tags.items()
                    if k in MediaTagRecord.__dataclass_fields__
                })
                _route_http = getattr(self, "route_http", None)

                def _fetch_cover_via_route(thumb_url: str) -> bytes | None:
                    if _route_http is not None:
                        try:
                            resp = _route_http.get(thumb_url, route_profile=route, timeout=8)
                            if getattr(resp, "status_code", 0) == 200 and getattr(resp, "content", None):
                                return bytes(resp.content)
                        except Exception:
                            pass
                    return None

                _cover_bytes = await asyncio.to_thread(
                    fetch_and_cache_cover,
                    _tag_rec.thumbnail_url,
                    _tag_target_path.parent,
                    content_class=_tag_rec.content_class,
                    http_get=_fetch_cover_via_route if _route_http is not None else None,
                )
                _ff_custom = str(((task.browser_context or {}).get("media_options") or {}).get("mediaFfmpegPath")
                                 or self._ui_settings().get("media", {}).get("mediaFfmpegPath") or "")
                _tagged = await asyncio.to_thread(
                    tag_media_file,
                    _tag_target_path,
                    _tag_rec,
                    cover_bytes=_cover_bytes,
                    ffmpeg_path=find_ffmpeg(_ff_custom),
                )
                if _tagged:
                    self._log_task(task, "info", "postprocess", "Embedded media metadata and cover art",
                                   {"output": str(_tag_target_path), "class": _tag_rec.content_class, "cover": bool(_cover_bytes)})
            except Exception as _tag_exc:
                self._log_task(task, "warning", "postprocess", f"Metadata tagging skipped: {_tag_exc}", {})
        for lease_id in leases:
            self.store.release_lease(lease_id)
        # Publish the terminal transport snapshot before committing the
        # completed state.  Consumers may observe the state transition
        # immediately, so the durable outbox must already contain the
        # matching metrics event when that state becomes visible.
        self.events.emit("TaskTransportMetrics", task.id, metrics.finish(task.id, task.integrity_state) or {})
        log_files = download_loggers.finalize(task.id, status="completed", integrity_state=task.integrity_state)
        if log_files:
            self._log_task(task, "info", "benchmark_log", f"Download diagnostic log saved to {log_files['readable_log']}", log_files)
        # EOF-03: For indeterminate streams the Rust backend reports the
        # actual byte count only after transfer completes.  Accumulate
        # across all items and back-fill both task.size and each
        # ResolvedItem.size so the DB record is internally consistent.
        final_bytes = max(task.completed_bytes or 0, sum(item_progress_bytes.values()))
        if not (task.size and task.size > 0):
            task.size = final_bytes
            task.completed_bytes = final_bytes
            for _it in task.resolved or []:
                if _it.size is None or _it.size == 0:
                    _it.size = final_bytes // max(1, len(task.resolved))
        elif task.completed_bytes != task.size:
            task.completed_bytes = task.size
        self._transition(task, "completed", "TaskCompleted")
        (getattr(self, "_ephemeral_task_headers", None) or {}).pop(task.id, None)
        await self._on_download_completed(task)
        self._log_task(task, "info", "complete", "Download completed", {"bytes": task.completed_bytes})
        _record_explore_outcome(task, "completed")
    except (NeedsCaptcha, NeedsUser) as exc:
        # Stopped while the provider was asking: opening a challenge now would start a solver.
        if control.pause.is_set():
            self._finish_paused(task, control, metrics)
            return
        if control.cancel.is_set() or task.id in self._deleted_task_ids:
            metrics.set_integrity("canceled")
            download_loggers.finalize(task.id, status="canceled", integrity_state="canceled")
            return
        action = getattr(exc, "action", "")
        raw_challenge = dict(getattr(exc, "challenge", {}) or {})
        continuation = raw_challenge.pop("_engine_continuation", None)
        exc.challenge = raw_challenge
        if isinstance(continuation, dict):
            self._provider_continuations[task.id] = continuation
            # Public, non-sensitive capability flag. The browser solver may
            # return immediately with a token because the engine retained the
            # provider's original step-two operation in private memory.
            raw_challenge["provider_resume"] = True
            exc.challenge = raw_challenge
            critical_trace.mark(
                "resolve.provider_continuation.saved", event="state",
                resource="provider", resource_id=(urlsplit(task.source_url).hostname or "").lower(),
            )
        else:
            # A provider that raises a new challenge without replacement has
            # invalidated the prior suspended operation.
            self._provider_continuations.pop(task.id, None)
        rejection_reason = str(raw_challenge.get("response_reason") or "")
        rejection_status = raw_challenge.get("response_status")
        if rejection_reason:
            host_name = (urlsplit(task.source_url).hostname or "").lower()
            next_delay = self.resolve_stagger.observe_rejection(
                host_name,
                status_code=int(rejection_status) if rejection_status is not None else None,
                reason=rejection_reason,
            )
            _svc.host_control.resolve_rejected(
                host_name,
                status_code=int(rejection_status) if rejection_status is not None else None,
                reason=rejection_reason,
            )
            critical_trace.mark(
                "resolve.host_stagger.feedback", event="state",
                resource="resolve_host", resource_id=host_name,
                outcome="rejection", reason=rejection_reason,
                next_delay_seconds=next_delay,
            )
        is_captcha = (
            isinstance(exc, NeedsCaptcha) or
            action in task_stops.CAPTCHA_ACTIONS or
            (isinstance(raw_challenge, dict) and ("sitekey" in raw_challenge or "site_key" in raw_challenge))
        )
        if is_captcha:
            trace_mp, trace_package, trace_part = self._task_multipart_info(task)
            critical_trace.mark(
                "captcha.challenge_detected",
                event="state",
                identity=critical_trace.TraceIdentity(
                    package_id=trace_package if trace_mp else None,
                    task_id=task.id,
                    part_number=trace_part if trace_mp else None,
                    attempt_id=task.retry_count + 1,
                ),
                action=action or "captcha",
                provider=task.provider or attempt_provider,
            )
            # Asked again right after carrying an answer: the site rejected it.
            was_verifying_captcha = isinstance(task.user_challenge, dict) and bool(task.user_challenge.get("verifying"))
            rej_counts = getattr(self, "_captcha_rejection_counts", None)
            if rej_counts is None:
                rej_counts = {}
                self._captcha_rejection_counts = rej_counts
            if was_verifying_captcha:
                rej_counts[task.id] = rej_counts.get(task.id, 0) + 1
            else:
                rej_counts.pop(task.id, None)
            consecutive_rejections = rej_counts.get(task.id, 0)
            self._settle_task_challenge(task, False, "the site asked for a captcha again")
            c_params = exc.params if isinstance(exc, NeedsCaptcha) else dict(raw_challenge if isinstance(raw_challenge, dict) else {})
            if "sitekey" in c_params and "site_key" not in c_params:
                c_params["site_key"] = c_params["sitekey"]
            if "url" in c_params and "page_url" not in c_params:
                c_params["page_url"] = c_params["url"]
            elif "url" not in c_params and "page_url" in c_params:
                c_params["url"] = c_params["page_url"]
            elif "url" not in c_params and "page_url" not in c_params:
                c_params["url"] = task.source_url
                c_params["page_url"] = task.source_url

            if action in {"turnstile", "cloudflare"} or "turnstile" in str(exc).lower() or ("site_key" in c_params and "turnstile" in str(raw_challenge).lower()):
                default_type = CaptchaType.TURNSTILE
            elif action in {"hcaptcha"} or "hcaptcha" in str(exc).lower():
                default_type = CaptchaType.HCAPTCHA
            elif action in {"recaptcha", "recaptcha_v2", "recaptcha_v3"}:
                default_type = CaptchaType.RECAPTCHA_V2
            else:
                default_type = CaptchaType.IMAGE_TEXT

            c_type = exc.captcha_type if isinstance(exc, NeedsCaptcha) else getattr(exc, "challenge", {}).get("captcha_type", default_type)
            c_timeout = exc.timeout if isinstance(exc, NeedsCaptcha) else float(getattr(exc, "challenge", {}).get("timeout_seconds", 90.0))
            c_id = getattr(exc, "challenge_id", None) or getattr(exc, "challenge", {}).get("challenge_id") or str(uuid4())
            is_mp, pkey, pnum = self._task_multipart_info(task)
            captcha_host = (urlsplit(task.source_url or "").hostname or "").lower()
            challenge_group_key = pkey if (is_mp and pkey) else (
                task.package_key if (task.package_key and captcha_host and task.package_key.startswith("collection:")) else ""
            )
            if challenge_group_key:
                # Exactly one durable challenge per (package_key, host): reuse the
                # pending package challenge instead of prompting once per part/item.
                challenge, _challenge_created = self._ensure_package_challenge(
                    task, challenge_group_key, captcha_host, c_params, c_type, c_timeout, c_id)
            else:
                challenge = CaptchaChallenge(
                    id=c_id,
                    task_id=task.id,
                    provider_id=task.provider or "generic",
                    captcha_type=c_type,
                    params=c_params,
                    timeout_seconds=c_timeout,
                )
                self.store.save_captcha_challenge(challenge)
                self.captcha._challenges[challenge.id] = challenge
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:captcha",
                message=(
                    f"[CAPTCHA_CHALLENGE] {task.display_name or task.source_url} requires "
                    f"{challenge.captcha_type} verification (Provider: {challenge.provider_id}, SiteKey: {c_params.get('site_key', 'none')})"
                ),
                context={
                    "task_id": task.id,
                    "challenge_id": challenge.id,
                    "provider": challenge.provider_id,
                    "captcha_type": str(challenge.captcha_type),
                    "page_url": c_params.get("page_url") or c_params.get("url"),
                    "site_key": c_params.get("site_key"),
                },
                tier="engine",
            )
            solving = (
                bool(pkey) and (pkey in self._armed_packages() or self._captcha_auto_solve_enabled()) if is_mp
                else consecutive_rejections < 2 and captcha_turn.app_solves(self, challenge))
            if solving:
                challenge.params = {**(challenge.params or {}), "coordinator_state": captcha_turn.PENDING}
            task.user_action = "turnstile" if challenge.captcha_type == CaptchaType.TURNSTILE else "captcha"
            task.user_challenge = {**challenge.to_dict(), "solver_active": solving}
            self.store.save(task)
            self._transition(task, "needs_user", "TaskCaptchaSolving" if solving else "TaskNeedsUser",
                             f"Waiting for {challenge.captcha_type} verification")
            self._transition_stage(task, "captcha_challenge_detected", {
                "source": "provider",
                "challenge_id": challenge.id,
                "captcha_type": str(challenge.captcha_type),
                "provider": challenge.provider_id,
                "site_key": c_params.get("site_key"),
            }, source="provider:challenge")

            if is_mp:
                # PIPE-02: For multipart packages, suppress automated headless solver cascade.
                # Parent package/task is held in 'needs_user' and CaptchaChallengeRequired is emitted once per package.
                if not solving:
                    self.events.emit("CaptchaChallengeRequired", task.id, {
                        "groupId": pkey,
                        "group_id": pkey,
                        "displayName": task.display_name or task.source_url,
                        "host": captcha_host,
                        "pageUrl": c_params.get("page_url") or c_params.get("url") or task.source_url,
                        "part": pnum,
                    }, dedupe_key=f"package_captcha_required:{pkey}")
                if solving:
                    self._autosolve_armed_package(
                        pkey, captcha_host,
                        c_params.get("page_url") or c_params.get("url") or task.source_url or "",
                        challenge_id=challenge.id)
                return

            if consecutive_rejections >= 2:
                loop_msg = (
                    f"Site still requested verification after {consecutive_rejections} automated attempts; "
                    "solve manually or switch VPN/route."
                )
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:captcha",
                    message=f"[CAPTCHA_LOOP_GUARD] Stopping auto-solve loop for task {task.id}: {loop_msg}",
                    context={"task_id": task.id, "consecutive_rejections": consecutive_rejections, "url": task.source_url},
                    tier="engine",
                )
                task.user_challenge = {
                    **(task.user_challenge if isinstance(task.user_challenge, dict) else {}),
                    "solver_error": loop_msg,
                    "auto_solve_halted": True,
                }
                task.error = loop_msg
                self.store.save(task)
                self._transition(task, "needs_user", "TaskNeedsUser", loop_msg)
                return

            # D-03: Do NOT block inside the transfer worker slot while waiting for solver/user!
            # Release scheduler concurrency permit immediately by returning from _run_task_async,
            # and handle solver cascade in a detached background task.
            async def _solve_in_background(bg_challenge: CaptchaChallenge, bg_task_id: str,
                                          bg_secrets: dict[str, Any], bg_control: _TaskControl,
                                          bg_backend: str, bg_group: str, bg_fingerprint: str,
                                          bg_provider: str) -> None:
                try:
                    # Registered first, so a pause from here on finds the challenge and cancels it.
                    self.captcha.register_challenge(bg_challenge)
                    if task_stops.drop_answer(self, bg_task_id, bg_challenge, bg_control):
                        return
                    # Parked: the transfer slot is already free; the solve waits its turn.
                    solution = await self.challenge_scheduler.run(
                        bg_challenge, lambda: self.captcha.request_solution(bg_challenge))
                    bg_task = self.store.get(bg_task_id)
                    if not bg_task or task_stops.drop_answer(self, bg_task_id, bg_challenge, bg_control):
                        return
                    self._log_task(bg_task, "info", "captcha_answered",
                                   "Captcha answered; resuming to let the site check the answer",
                                   {"solver": bg_challenge.solver_used})
                    token_val = solution_token(solution) or (solution.get("text", "") if isinstance(solution, dict) else "")
                    # The site has not ruled yet: the task carries the answer to it,
                    # and its next outcome settles the challenge (_settle_task_challenge).
                    bg_task.user_action, bg_task.user_challenge = None, {
                        "challenge_id": bg_challenge.id,
                        "captcha_type": str(bg_challenge.captcha_type),
                        "verifying": True,
                        "generation": challenge_lifecycle.generation_of(bg_challenge),
                        "token_received": bool(solution_token(solution)),
                    }
                    self.store.save(bg_task)
                    self._transition(bg_task, "queued", "TaskQueued", "Captcha answered, checking it with the site")

                    solved_cookies = solution.get("cookies") if isinstance(solution, dict) and isinstance(solution.get("cookies"), dict) else {}
                    merged_cookies = {**(bg_secrets.get("cookies") or {}), **solved_cookies} if (bg_secrets.get("cookies") or solved_cookies) else None
                    resumed_secrets = {
                        **bg_secrets,
                        "captcha_solution": solution,
                        "turnstile_token": token_val,
                        "cf-turnstile-response": token_val,
                        "cf_clearance": solution.get("cf_clearance") if isinstance(solution, dict) else None,
                        "user_agent": solution.get("user_agent") if isinstance(solution, dict) else None,
                        **({"cookies": merged_cookies} if merged_cookies else {}),
                    }
                    self._futures[bg_task.id] = asyncio.run_coroutine_threadsafe(
                        self._enqueue_task(bg_task.id, resumed_secrets, bg_control, bg_backend, bg_group),
                        self._loop,
                    )
                except asyncio.CancelledError:
                    task_stops.drop_answer(self, bg_task_id, bg_challenge, bg_control)
                    raise
                except Exception as solve_err:
                    if task_stops.drop_answer(self, bg_task_id, bg_challenge, bg_control):
                        return
                    if isinstance(solve_err, server_down.SiteNotAnswering):
                        server_down.hand_over(self, bg_task_id, solve_err.status_code, bg_secrets)
                        return
                    bg_task = self.store.get(bg_task_id)
                    if bg_task:
                        bg_task.user_action = "captcha"
                        bg_task.user_challenge = {**bg_challenge.to_dict(), "solver_active": False}
                        self.store.record_provider_attempt(bg_task.id, bg_fingerprint, bg_provider,
                                                           bg_task.route_profile_id or "direct", "needs_user", error=str(solve_err)[:500])
                        self._log_task(bg_task, "warn", "user_action", str(solve_err), {"action": "captcha", "challenge": bg_challenge.to_dict()})
                        self._transition(bg_task, "needs_user", "TaskNeedsUser", str(solve_err))

            asyncio.create_task(_solve_in_background(
                challenge, task.id, secrets, control, backend_name, group, attempt_fingerprint, attempt_provider
            ))
            return
        else:
            task.user_action, task.user_challenge = exc.action, exc.challenge
            if exc.action in {"disk_space", "destination_conflict"}:
                task.paused_reason = (
                    "Not enough disk space"
                    if exc.action == "disk_space"
                    else "Another active download is writing to the same file"
                )
                self._log_task(task, "warn", exc.action, str(exc), exc.challenge)
                self._transition(task, "needs_user", "TaskNeedsUser", str(exc))
                metrics.set_integrity("paused")
                download_loggers.finalize(task.id, status="paused", integrity_state="paused")
                self.events.emit("TaskTransportMetrics", task.id, metrics.finish(task.id, "paused") or {})
            else:
                self.store.record_provider_attempt(task.id, attempt_fingerprint, attempt_provider,
                                                   task.route_profile_id or "direct", "needs_user", error=str(exc)[:500])
                self._log_task(task, "warn", "user_action", str(exc), {"action": exc.action, "challenge": exc.challenge})
                self._transition(task, "needs_user", "TaskNeedsUser", str(exc))
    except DownloadPaused:
        self._finish_paused(task, control, metrics)
    except route_http.VpnOff as exc:
        if not control.cancel.is_set():
            control.pause_for(str(exc))
            task_stops.stop_solving(self, task.id, str(exc))
            self._log_task(task, "warn", "route", f"[VPN_OFF_HELD] {exc}", {"route": task.route_profile_id})
            self._finish_paused(task, control, metrics)
    except DownloadCanceled:
        latest = self.store.get(task.id)
        if latest and (latest.state == "queued" or (latest.error and "starved" in latest.error)):
            # Task was dropped by stall watchdog (e.g. STORAGE_HOST_STALL_DROPPED)
            # and re-queued for retry. Do not overwrite state to canceled,
            # do not trigger fallback.
            task.state = latest.state
            task.error = latest.error
            download_loggers.finalize(task.id, status="queued", integrity_state="unverifiable")
            return
        metrics.set_integrity("canceled")
        download_loggers.finalize(task.id, status="canceled", integrity_state="canceled")
        self._transition(task, "canceled", "TaskCanceled", "Canceled by user")
        self.events.emit("TaskTransportMetrics", task.id, metrics.finish(task.id, "canceled") or {})
    except Exception as exc:
        latest = self.store.get(task.id)
        is_stalled_drop = bool(
            latest and (
                latest.state == "queued"
                or (latest.error and ("starved" in latest.error or "STORAGE_HOST_STALL_DROPPED" in latest.error))
            )
        )
        if is_stalled_drop:
            # Task was already dropped and re-queued by stall watchdog.
            # Do NOT trigger backend fallback; the Rust backend did not fail,
            # the server starved the connection.
            if latest:
                task.state = latest.state
                task.error = latest.error
            download_loggers.finalize(task.id, status="queued", integrity_state="unverifiable")
            return

        if task.id in self._deleted_task_ids:
            metrics.set_integrity("canceled")
            download_loggers.finalize(task.id, status="canceled", integrity_state="canceled")
            return

        if control.cancel.is_set():
            # Task was explicitly canceled. Do NOT trigger backend fallback.
            metrics.set_integrity("canceled")
            download_loggers.finalize(task.id, status="canceled", integrity_state="canceled")
            self._transition(task, "canceled", "TaskCanceled", "Canceled by user")
            self.events.emit("TaskTransportMetrics", task.id, metrics.finish(task.id, "canceled") or {})
            return

        if task.id in self._deleted_task_ids:
            return

        if control.pause.is_set():
            self._finish_paused(task, control, metrics)
            return

        # Any non-NeedsUser failure invalidates any suspended provider
        # continuation so neither auto-retries nor subsequent resumes replay
        # a poisoned continuation.
        self._provider_continuations.pop(task.id, None)

        text = str(exc).lower()
        status = failure_http_status(exc)
        failure_class = classify_failure(exc, status)
        if failure_class not in {FailureClass.QUOTA, FailureClass.AUTHENTICATION} and not is_disk_space_error(exc) \
                and await asyncio.to_thread(self.vpn_guard.connection_changed, task, control):
            # The VPN went off or came back and took the sockets with it: not the site's
            # fault and not one of the download's retries. The partial file is kept.
            self._log_task(task, "info", "route", "[VPN_CONNECTION_CHANGED] The VPN went off or came back; continuing",
                           {"route": task.route_profile_id, "vpn_off": control.vpn_off,
                            "error": _redact_diagnostic(str(exc))[:300]})
            self._live_task_urls.pop(task.id, None)
            task.error = None
            self._transition(task, "queued", "TaskQueued", "The connection changed; continuing")
            download_loggers.finalize(task.id, status="queued", integrity_state="unverifiable")
            self._requeue_task_later(task.id, secrets, control, backend_name, group, delay=1.0)
            return
        if is_disk_space_error(exc):
            try:
                destination_root = Path(task.destination).resolve()
                usage_root = destination_root if destination_root.exists() else destination_root.parent
                free_space = int(shutil.disk_usage(usage_root).free) if usage_root.exists() else 0
            except OSError:
                destination_root = Path(task.destination)
                free_space = 0
            required_space = sum(int(item.size or 0) for item in (task.resolved or [])) or int(task.size or 0)
            remaining_space = max(0, required_space - int(task.completed_bytes or 0))
            margin_space = int(self.resources.policy.min_free_space)
            need_total = remaining_space + margin_space
            challenge = {
                "kind": "disk_space",
                "destination": str(destination_root),
                "free_bytes": free_space,
                "required_bytes": remaining_space,
                "reserved_bytes": 0,
                "margin_bytes": margin_space,
                "needed_bytes": need_total,
                "shortfall_bytes": max(0, need_total - free_space),
            }
            task.user_action = "disk_space"
            task.user_challenge = challenge
            task.paused_reason = "Not enough disk space"
            self._log_task(task, "warn", "disk_space", str(exc), challenge)
            self._transition(task, "needs_user", "TaskNeedsUser", str(exc))
            metrics.set_integrity("paused")
            download_loggers.finalize(task.id, status="paused", integrity_state="paused")
            self.events.emit("TaskTransportMetrics", task.id, metrics.finish(task.id, "paused") or {})
            return

        is_mp, pkey, pnum = self._task_multipart_info(task)

        # Differentiate network/storage stalls and server starvation from actual binary/engine failures.
        # Server starvation, timeouts, and connection resets are network/host issues, NOT Rust backend failures.
        is_stall_or_network = (
            failure_class in {
                FailureClass.TRANSIENT_NETWORK,
                FailureClass.RATE_LIMITED,
                FailureClass.QUOTA,
                FailureClass.EXPIRED_URL,
                FailureClass.EXPIRED_SESSION,
            }
            or any(m in text for m in (
                "starved", "stall", "timeout", "timed out", "connection reset",
                "connection aborted", "connection refused", "reset by peer",
                "broken pipe", "remotedisconnected", "remote end closed",
                "storage_host_stall_dropped", "unexpected eof", "read timed out",
                "incomplete read",
            ))
        )

        # Only trigger backend fallback for genuine engine/binary failures on non-multipart tasks.
        # Multipart tasks must maintain consistency with 'rust' unless incompatible.
        # Stalls, timeouts, rate limits, and watchdog drops must retry with rust, not fall back to custom.
        if not is_mp and not is_stall_or_network:
            canary_state = self._record_canary_failure(task.id, backend_name or "", failure_class, str(exc))
            safe_fallback_backend = (canary_state or {}).get("fallback_backend", "rust")
            if (
                requested_backend is None
                and backend_name
                and backend_name != safe_fallback_backend
                and safe_fallback_backend in self._transfer_backends()
            ):
                durable_progress = bool(task.completed_bytes) or any(
                    bool(segment.get("completed_bytes")) or bool(segment.get("completed"))
                    for segment in self.store.list_segments(task.id)
                )
                if not durable_progress:
                    old_backend = backend_name
                    backend_name = safe_fallback_backend
                    task.backend = backend_name
                    metrics.selected_backend = backend_name
                    self._log_task(task, "warn", "backend_fallback",
                                   f"Falling back from {old_backend} to {backend_name} before durable transfer progress",
                                   {"from_backend": old_backend, "to_backend": backend_name,
                                    "failure_class": failure_class.value, "checkpoint": "pre-transfer",
                                    "canary": bool(canary_state)})
                    self.events.emit("TaskBackendFallback", task.id, {
                        "from_backend": old_backend,
                        "to_backend": backend_name,
                        "failure_class": failure_class.value,
                        "checkpoint": "pre-transfer",
                        "canary": bool(canary_state),
                    })
                    task.state = "queued"
                    task.error = None
                    self.store.save(task)
                    fallback_ctrl = _TaskControl() if control.cancel.is_set() else control
                    self._controls[task.id] = fallback_ctrl
                    self._requeue_task_later(task.id, secrets, fallback_ctrl, backend_name, group)
                    return
                self._log_task(task, "warn", "backend_fallback",
                               "Refused backend fallback after transfer progress was written",
                               {"from_backend": backend_name, "to_backend": safe_fallback_backend,
                                "failure_class": failure_class.value, "checkpoint": "unsafe",
                                "canary": bool(canary_state)})
        # Confirmed host pressure (429/Retry-After/403-throttle/Cloudflare
        # idle/abort-after-partial-chunk) must reach the breaker even when
        # the quota path could also match; explicit quota types are excluded
        # because an account quota is not host pressure.
        source_host_nm = (urlsplit(task.source_url).hostname or "").lower()
        # Attribute data-plane transfer errors to the actual storage CDN host
        # rather than conflating CDN 429s onto the landing host.
        transfer_host_nm = ""
        if task.state in {"downloading", "verifying"} and task.resolved:
            for resolved_it in task.resolved:
                dh = (urlsplit(resolved_it.direct_url or "").hostname or "").lower()
                if dh:
                    transfer_host_nm = dh
                    break
        host_nm = transfer_host_nm or source_host_nm
        is_quota = failure_class == FailureClass.QUOTA
        if source_host_nm and not transfer_host_nm and not is_quota:
            next_delay = self.resolve_stagger.observe_rejection(
                source_host_nm,
                status_code=int(status) if status is not None else None,
                reason=str(getattr(exc, "category", "") or text[:128]),
            )
            _svc.host_control.resolve_rejected(
                source_host_nm,
                status_code=int(status) if status is not None else None,
                reason=str(getattr(exc, "category", "") or text[:128]),
                retry_after=float(getattr(exc, "retry_after", 0.0) or 0.0),
            )
            critical_trace.mark(
                "resolve.host_stagger.feedback", event="state",
                resource="resolve_host", resource_id=source_host_nm,
                outcome="failure", status=int(status) if status is not None else None,
                next_delay_seconds=next_delay,
            )
        pressure_reason: str | None = None
        if host_nm and not is_quota:
            pressure_reason = _svc.host_control.pressure_failure(
                host_nm, task.id,
                stage="data" if transfer_host_nm else "resolve",
                status_code=int(status) if status is not None else None,
                retry_after=float(getattr(exc, "retry_after", 0.0) or 0.0),
                response_text=str(exc)[:512],
                error_text=text[:512],
                partial_chunks=int(getattr(exc, "partial_chunks", 0) or 0),
            )
        if is_quota:
            attempt_provider = getattr(exc, "provider_id", None) or attempt_provider
            route_id = task.route_profile_id or "direct"
            account_quota = is_account_quota(exc)
            signal = {"provider": attempt_provider, "route_profile_id": route_id,
                      "status_code": status, "retry_after": getattr(exc, "retry_after", None),
                      "scope": "account" if account_quota else "provider_or_ip"}
            if not account_quota:
                self.routes.record_attempt(task.id, route_id, "quota_exceeded", attempt_provider)
            self.fallback.lock_quota(
                task.id,
                attempt_provider,
                task.source_url,
                route_profile_id=route_id,
                retry_after=getattr(exc, "retry_after", None),
                status_code=status, error=str(_redact_diagnostic(redact(str(exc), secrets)))[:500],
            )
            self._log_task(task, "warn", "quota_locked", f"Provider {attempt_provider} hit quota. Excluded from future task attempts.",
                           signal)
            self.events.emit("TaskQuotaExceeded", task.id, signal)

            # 2. Check for alternative mirror URLs that have not been quota'd
            self.fallback._detect_provider = self.plugins.detect_provider
            alternate_candidates = self.fallback.candidates(
                task.id,
                task.alternate_urls or [],
                route_profile_id=route_id,
                strict_quota_exclusion=True,
            )

            if alternate_candidates:
                from . import other_hosts as _other_hosts
                next_cand = alternate_candidates[0]
                next_url = next_cand["url"]
                next_prov = self.plugins.detect_provider(next_url) or next_cand.get("provider_id", "generic")
                self._log_task(task, "info", "provider_failover",
                               f"Failing over from {attempt_provider} to alternate mirror {next_prov}",
                               {"from_provider": attempt_provider, "to_provider": next_prov, "next_url": next_url})
                self.events.emit("TaskProviderFailover", task.id, {
                    "failed_provider": attempt_provider,
                    "next_provider": next_prov,
                    "next_url": next_url,
                    "reason": "quota_exceeded",
                })
                _other_hosts.move_to(self, task, next_url, referrer=next_cand.get("found_on"))
                self._transition(task, "queued", "TaskQueued", "Failing over to alternate mirror after quota")
                self._requeue_task_later(
                    task.id, secrets, control, backend_name,
                    (urlsplit(next_url).hostname or "unknown").lower(), delay=0.0,
                )
                return

            # 3. If no alternative mirrors exist, attempt VPN route rotation (new IP address)
            route_settings = self._ui_settings().get("routes", {})
            next_route_id: str | None = None
            if account_quota:
                self._log_task(task, "info", "route_rotation_skipped", "Account quota applies across routes", signal)
            elif route_settings.get("autoSwitchOnQuota", True):
                prior_attempts = len(self.store.list_route_attempts(task.id))
                if prior_attempts >= 5:
                    self._log_task(task, "warn", "route_rotation_cap", f"Stopped auto-rotation after {prior_attempts} route attempts", {"attempts": prior_attempts})
                else:
                    tried_routes = {
                        row["profile_id"] for row in self.store.list_route_attempts(task.id)
                        if row.get("outcome") in {"failed", "unreachable", "blocked", "quota_exceeded"}
                    }
                    rot = await asyncio.to_thread(
                        self.vpn_orchestrator.rotate,
                        self,
                        current_id=route_id,
                        include_proxies=bool(route_settings.get("switchIncludesProxies", True)),
                        allow_direct=not self._vpn_required(),
                        activate=False,
                        switch_system_vpn=False,
                        exclude_routes=tried_routes,
                    )
                    cand = rot.get("route")
                    if cand and bool(rot.get("ip_changed")):
                        next_route_id = str(cand["id"])
                    else:
                        self._log_task(task, "warn", "route_rotation_exhausted", "No distinct healthy route or exit IP available", {"strategy": rot.get("strategy"), "ip_changed": rot.get("ip_changed")})
            else:
                self._log_task(task, "info", "route_rotation_disabled",
                               "Quota hit; switching routes is turned off in Connections settings", {})
            if next_route_id:
                self._log_task(task, "info", "route_rotation",
                               f"Rotating route profile from {task.route_profile_id} to {next_route_id} to bypass IP quota",
                               {"old_route": task.route_profile_id, "new_route": next_route_id})
                self.events.emit("TaskRouteRotated", task.id, {
                    "from_route": task.route_profile_id,
                    "to_route": next_route_id,
                    "reason": "ip_quota_bypassed",
                })
                task.route_profile_id = next_route_id
                task.error = None
                self.store.save(task)
                self._transition(task, "queued", "TaskQueued", f"Retrying on new route {next_route_id}")
                self._requeue_task_later(task.id, secrets, control, backend_name, group, delay=0.0)
                return

            # 4. A host that says when its free limit ends is waited for. The time is saved: after a restart,
            # Resume goes on waiting, and Retry starts at once.
            wait = float(getattr(exc, "retry_after", None) or 0.0)
            waits = sum(row.get("outcome") == "quota_exceeded" for row in self.store.list_route_attempts(task.id))
            if not account_quota and 0 < wait <= _svc._LONGEST_QUOTA_WAIT and waits <= _svc._MOST_QUOTA_WAITS:
                task.scheduled_at, task.user_action = time.time() + wait, None
                task.user_challenge = {"free_limit_until": task.scheduled_at}
                self._transition(task, "queued", "TaskQueued")
                self._log_task(task, "info", "quota_wait", f"Waiting {round(wait / 60)} minutes for the free limit to end",
                               {**signal, "starts_at": task.scheduled_at, "waits": waits})
                # Propagate host+route IP-quota wait to unstarted siblings of the same package
                # so parts 2..N do not each burn Turnstile solves against the same IP quota.
                if task.package_key:
                    for sib in self.store.list():
                        if (sib.id != task.id and sib.package_key == task.package_key
                                and (sib.route_profile_id or "direct") == route_id
                                and sib.state in {"queued", "pending_probe"}):
                            sib.scheduled_at = max(float(sib.scheduled_at or 0.0), float(task.scheduled_at))
                            sib.user_challenge = {**(sib.user_challenge or {}), "free_limit_until": task.scheduled_at}
                            self.store.save(sib)
                return

            # 5. If no alternative mirror or route rotation is available, transition to needs_user with clear guidance
            prov_label = "Google" if "google" in str(attempt_provider).lower() or "gdrive" in str(attempt_provider).lower() else str(attempt_provider)
            quota_msg = (f"{prov_label} account quota reached. Change accounts or wait for the quota to reset."
                         if account_quota else f"Download quota reached: Add a {prov_label} account or switch VPN to retry")
            task.error = quota_msg
            task.user_action = "quota"
            task.user_challenge = {
                "action": "quota",
                "provider": prov_label,
                "message": quota_msg,
                "scope": "account" if account_quota else "ip",
                "retry_after": getattr(exc, "retry_after", None),
            }
            self.store.save(task)
            self._transition(task, "needs_user", "TaskNeedsUser", quota_msg)
            self._log_task(task, "warn", "quota_needs_user", quota_msg)
            _record_explore_outcome(task, "quota", reason=quota_msg)
            return

        # Central retry handling.  The specialized quota branch above gets
        # first chance to select a mirror or route; this bounded fallback
        # handles transport, expiry, and session failures consistently for
        # every downloader backend.
        retry_policy = RetryPolicy(max_attempts=attempts_for(status, self.resources.policy.max_retries, int(task.completed_bytes or 0)))
        decision = decide_retry(exc, task.retry_count, retry_policy, status, getattr(exc, "retry_after", None))
        if decision.retry:
            # The classifier already had first pass above; unclassified but
            # explicit rate/concurrency language still clamps the ladder.
            if host_nm and pressure_reason is None and (
                status in {429, 503}
                or any(marker in text for marker in ("rate", "concurr", "too many", "wait"))
            ):
                _svc.host_control.record_stream_denied(
                    host_nm, task.id, status_code=int(status) if status is not None else None,
                    response_text=str(exc)[:180],
                    cooldown_seconds=decision.delay_seconds or 180.0,
                )
            if host_nm:
                _svc.host_control.note_item_retry(host_nm)
            task.retry_count += 1
            metrics.record_retry()
            safe_error = _redact_diagnostic(str(exc))
            self.store.record_retry(task.id, decision.failure.value, str(safe_error),
                                    status_code=int(status) if status is not None else None,
                                    delay_seconds=decision.delay_seconds)
            self.store.record_provider_attempt(task.id, attempt_fingerprint, attempt_provider,
                                               task.route_profile_id or "direct", "retrying",
                                               status_code=int(status) if status is not None else None,
                                               retry_after=decision.delay_seconds,
                                               error=str(safe_error)[:500])
            self.health_monitor.record(attempt_provider, "failed", "transfer", error=str(safe_error)[:500])
            self._transition(task, "retrying", "TaskRetrying",
                             f"{decision.failure.value}: retry {task.retry_count}/{retry_policy.max_attempts}")
            sess_log = download_loggers.get(task.id)
            if sess_log:
                sess_log.log_event("RETRY_SCHEDULED", f"{decision.failure.value}: retry {task.retry_count}/{retry_policy.max_attempts} (delay={decision.delay_seconds}s)")
            task.error = None
            self._transition(task, "queued", "TaskQueued", decision.reason)
            self._requeue_task_later(
                task.id, secrets, control, backend_name,
                (urlsplit(task.source_url).hostname or "unknown").lower(),
                delay=min(60.0, decision.delay_seconds),
            )
            return

        self.fallback._detect_provider = self.plugins.detect_provider
        mirror, why = self.fallback.after_dead_link(
            task.id, task.source_url, attempt_provider, task.alternate_urls or [],
            saved_bytes=int(task.completed_bytes or 0), status_code=int(status) if status is not None else None,
            switchable=decision.failure in {FailureClass.TRANSIENT_NETWORK, FailureClass.EXPIRED_URL,
                                            FailureClass.PROVIDER_REJECTED, FailureClass.INVALID_CONTENT},
            route_profile_id=task.route_profile_id or "direct")
        if mirror is None and task.alternate_urls:
            self._log_task(task, "info", "mirror_not_used", f"Did not switch to a mirror: {why}", {"reason": why})
        if mirror is not None:
            from . import other_hosts as _other_hosts
            next_url = mirror["url"]
            self._log_task(task, "info", "provider_failover", "Link failed; trying the next mirror",
                           {"from_provider": attempt_provider, "next_url": next_url, "failure_class": decision.failure.value})
            self.events.emit("TaskProviderFailover", task.id, {
                "failed_provider": attempt_provider, "next_provider": mirror["provider_id"],
                "next_url": next_url, "reason": "link_failed"})
            _other_hosts.move_to(self, task, next_url, referrer=mirror.get("found_on"))
            self._transition(task, "queued", "TaskQueued", "Trying the next mirror")
            self._requeue_task_later(task.id, secrets, control, backend_name,
                                     (urlsplit(next_url).hostname or "unknown").lower(), delay=0.0)
            return

        # Standard terminal failure handling
        task.retry_count += 1
        metrics.set_integrity("failed")
        safe_error = _redact_diagnostic(str(exc))
        self.store.record_retry(task.id, decision.failure.value, str(safe_error),
                                status_code=int(status) if status is not None else None)
        self.store.record_provider_attempt(task.id, attempt_fingerprint, attempt_provider,
                                           task.route_profile_id or "direct", "failed",
                                           status_code=int(status) if status is not None else None,
                                           error=str(safe_error)[:500])
        self.health_monitor.record(attempt_provider, "failed", "transfer", error=str(safe_error)[:500])
        self._log_task(task, "error", "failure", "Task failed", {"error": safe_error, "retry_count": task.retry_count,
                                                                    "failure_class": decision.failure.value})
        _record_explore_outcome(task, "failed", reason=str(safe_error)[:160], failure_class=decision.failure.value)
        try:
            print(
                f"\n[DOWNLOAD FAILED] Task: {task.id} | Name: {task.display_name or 'unnamed'} | Provider: {attempt_provider}\n"
                f"  URL: {task.source_url}\n"
                f"  Failure Class: {decision.failure.value} | Status: {status}\n"
                f"  Reason: {safe_error}\n"
                f"  Retry count: {task.retry_count}\n",
                file=sys.stderr,
                flush=True,
            )
        except Exception:
            pass
        download_loggers.finalize(task.id, status="failed", error=str(safe_error), integrity_state="failed")
        self._transition(task, "failed", "TaskFailed", str(safe_error),
                         failure_code=failure_reason(exc, int(status) if status is not None else None))
        self.events.emit("TaskTransportMetrics", task.id, metrics.finish(task.id, "failed") or {})
    finally:
        self._clear_canary_operation(task.id)
        for lease_id in leases:
            self.store.release_lease(lease_id)
        pending_cleanup = getattr(self, "_pending_file_cleanup", None)
        if pending_cleanup:
            entry = pending_cleanup.pop(task.id, None)
            if entry is not None:
                snap_task, inc_final, file_records = entry
                try:
                    self._delete_task_files(snap_task, include_final=inc_final, records=file_records)
                except Exception:
                    pass
        latest = self.store.get(task.id)
        if latest and (latest.state == "queued" or (latest.error and "starved" in latest.error)):
            pass
        else:
            self.store.save(task)

async def download_external_item(self, download, item, destination, progress, control,
                                  task_id: str | None = None):
    """Apply the same provider/account/host admission to opaque backends."""
    provider = str(getattr(item, "provider", "") or "").lower()
    default_width = (
        self.resources.policy.max_active_tasks
        if provider == "generic"
        else self.resources.policy.per_provider_transfers
    )
    requested_width = self.resources.policy.provider_limits.get(provider, default_width)
    tracker = progress if isinstance(progress, ItemProgress) else None
    if tracker:
        tracker.waiting("host")
    host = await self.resources.prepare_segment_window(
        item.direct_url or item.source_url,
        requested_width,
    )
    await host.acquire()
    success: bool | None = False
    slot_started = time.monotonic()
    try:
        if tracker:
            tracker.waiting("provider")
        async with self.resources.item_slot(item):
            if provider != "generic":
                if tracker:
                    tracker.waiting("rate")
                await self.resources.acquire_request(item.direct_url or item.source_url)
            target_host = (urlsplit(item.direct_url or item.source_url).hostname or "unknown").lower()
            if target_host and target_host != "unknown":
                if not hasattr(self, "_active_host_provider"):
                    self._active_host_provider = {}
                self._active_host_provider[target_host] = provider
            adaptive_key = (
                f"{provider}:{(item.metadata or {}).get('account_ref') or '-'}:{target_host}"
            )
            adaptive_snapshot = next(
                (row for row in self.resources.adaptive.snapshot()
                 if row.get("key") == adaptive_key),
                None,
            )
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:concurrency",
                message="[TRANSFER_ADMISSION_GRANTED] Backend transport is starting",
                context={
                    "task_id": task_id,
                    "provider": provider,
                    "host": target_host,
                    "requested_width": requested_width,
                    "provider_slot_width": self.resources.provider_slot_widths.get(provider),
                    "host_window": host.snapshot(),
                    "adaptive_permit": adaptive_snapshot,
                },
                tier="engine",
            )
            if tracker:
                tracker.admit()
            if task_id and target_host and getattr(self, "storage_concurrency", None) is not None:
                for active_stream_id in list(self.storage_concurrency._active_streams.get(target_host, {}).keys()):
                    if (active_stream_id == f"{task_id}:{tracker.index}" if tracker else
                            active_stream_id == task_id or active_stream_id.startswith(f"{task_id}:")):
                        self.storage_concurrency.mark_stream_admitted(target_host, active_stream_id)
            result = await asyncio.to_thread(download, item, destination, progress, control)
            success = True
            return result
    except BaseException as exc:
        # A pause, cancel or lost sidecar must not narrow the host window.
        success = None if is_local_outcome(exc) else False
        raise
    finally:
        # Whole-file transfer: its size over the slot's lifetime is the slot's throughput.
        await host.release(success, bytes_transferred=int(item.size or 0) if success else 0,
                           seconds=time.monotonic() - slot_started)

def finish_paused(self, task: DownloadTask, control: _TaskControl, metrics: Any) -> None:
    """The attempt has stopped for a pause; say why it was paused."""
    reason = control.pause_reason or task_stops.PAUSED_BY_USER
    metrics.set_integrity("paused")
    download_loggers.finalize(task.id, status="paused", integrity_state="paused")
    task.paused_reason = reason
    self._transition(task, "paused", "TaskPaused", reason)
    self.events.emit("TaskTransportMetrics", task.id, metrics.finish(task.id, "paused") or {})

def requeue_task_later(
    self,
    task_id: str,
    secrets: dict[str, str],
    control: "_TaskControl",
    backend_name: str,
    group: str,
    delay: float = 0.0,
) -> None:
    """Re-dispatch a task without blocking the current scheduler worker.

    Backoff and requeue run on a detached coroutine so the worker slot is
    released immediately; awaiting ``_enqueue_task`` from inside a worker
    would self-deadlock the bounded pool (each retry consuming another slot).
    """
    async def _later() -> None:
        if task_id in self._deleted_task_ids:
            return
        effective_delay = max(0.0, delay)
        task = self.store.get(task_id)
        host = (urlsplit(task.source_url).hostname or "").lower() if task else ""
        if host:
            remaining, breaker_state = _svc.host_control.cooldown_remaining(host)
            if remaining > effective_delay:
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:transfer",
                    message="[RETRY_BACKOFF_EXTENDED] Retry delayed to cover host pressure cooldown",
                    context={"task_id": task_id, "host": host, "planned": effective_delay,
                             "cooldown_remaining": remaining, "state": breaker_state},
                )
                effective_delay = remaining
        try:
            if effective_delay > 0:
                planned_until = time.monotonic() + max(0.0, delay)
                wait_until = time.monotonic() + effective_delay
                while (left := wait_until - time.monotonic()) > 0:
                    if control.cancel.is_set() or control.pause.is_set():
                        break
                    await asyncio.sleep(min(left, 5.0))
                    # A manual retry clears the host's cooldown: stop waiting for it.
                    if host and time.monotonic() >= planned_until and not float(
                            _svc.host_control.breaker_snapshot(host).get("cooldown_remaining") or 0.0):
                        break
            elif self._scheduler is not None:
                # Wait for the finishing worker's finally-block to clear
                # _inflight_keys so immediate requeues are never dropped by dedupe.
                await self._scheduler.wait_until_idle(f"task:{task_id}", timeout=2.0)
        except asyncio.CancelledError:
            return
        if control.cancel.is_set() or task_id in self._deleted_task_ids:
            return
        if control.pause.is_set():
            task = self.store.get(task_id)
            if task and task.state != "paused":
                task.state, task.paused_reason = "paused", control.pause_reason or "Paused during retry backoff"
                self.store.save(task)
            return
        try:
            if self._scheduler is not None:
                await self._scheduler.wait_until_idle(f"task:{task_id}", timeout=2.0)
            await self._enqueue_task(task_id, secrets, control, backend_name, group)
        except Exception as exc:
            task = self.store.get(task_id)
            if task:
                self._log_task(task, "error", "requeue",
                               f"Failed to requeue task: {_redact_diagnostic(str(exc))}",
                               {"error": _redact_diagnostic(str(exc))})

    self._futures[task_id] = asyncio.run_coroutine_threadsafe(_later(), self._loop)

async def run_transport(self, backend_name: str, task: DownloadTask, item, destination,
                         progress, control, route_profile):
    """Move one item's bytes through the named transport."""
    await asyncio.to_thread(self.vpn_guard.check, task.route_profile_id)
    live_url = getattr(self, "_live_task_urls", {}).get(task.id)
    effective_direct = (
        live_url
        if (live_url and (not item.direct_url or item.direct_url == item.source_url))
        else item.direct_url
    )
    target_url = effective_direct or item.source_url or ""
    login_cookies, login_ua = self.get_browser_login_cookies(target_url) if target_url else ({}, None)
    if login_cookies or login_ua or effective_direct != item.direct_url:
        merged_cookies = {**login_cookies, **(item.cookies or {})}
        merged_headers = dict(item.headers or {})
        if login_ua and not any(k.lower() == "user-agent" for k in merged_headers):
            merged_headers["User-Agent"] = login_ua
        item = replace(item, direct_url=effective_direct, cookies=merged_cookies, headers=merged_headers)
    if backend_name == "rust":
        if not self.rust_backend.available():
            telemetry_bus.record(
                level="ERROR",
                subsystem="engine:transport",
                message="[RUST_CORE_UNAVAILABLE] Rust transfer-core binary is missing or unavailable",
                context={"task_id": task.id, "backend": backend_name},
                tier="engine",
            )
            raise RuntimeError("[RUST_CORE_UNAVAILABLE] Rust transfer-core binary is unavailable")
        host = (urlsplit(item.direct_url or item.source_url or "").hostname or "").lower()
        origin_files, origin_bytes = getattr(self, "_origin_queue_counts", {}).get(
            host, (1, int(item.size or 0)),
        )
        # The route profile is bound here rather than threaded through
        # _download_external_item, which stays a generic admission wrapper.
        rust_kwargs: dict[str, Any] = {
            "route_profile": route_profile,
            "planner_priority": task.priority,
        }
        if isinstance(self.rust_backend, RustTransferBackend):
            rust_kwargs["origin_queue_files"] = origin_files
            rust_kwargs["origin_queue_bytes"] = origin_bytes
        transfer = functools.partial(self.rust_backend.download, **rust_kwargs)
        outcome = await self._download_external_item(
            transfer, item, destination, progress, control, task.id)
        # Report the ranges the core actually used. The session log's
        # "streams_allocated" was the resolved-item count, which is
        # always 1 for a package part, so a single-connection transfer
        # and an 8-way segmented one looked identical in diagnostics.
        sess_logger = download_loggers.get(task.id)
        if sess_logger is not None:
            sess_logger.streams_count = max(
                1, int(getattr(self.rust_backend, "last_segments", 1) or 1))
        return outcome
    telemetry_bus.record(
        level="ERROR",
        subsystem="engine:transport",
        message="[RUST_CORE_UNAVAILABLE] Legacy Python transport backend has been retired",
        context={"task_id": task.id, "backend": backend_name},
        tier="engine",
    )
    raise RuntimeError(
        f"[RUST_CORE_UNAVAILABLE] Legacy backend {backend_name!r} has been retired; transfer-core is required"
    )

def fallback_candidate(self, item, route_profile, primary: str) -> str | None:
    """Name a transport that could take this item if ``primary`` fails.

    Choosing a fallback must never be able to fail louder than the transfer
    it is reacting to: any problem here means no alternate, so the original
    transport error is what the caller sees.
    """
    try:
        backends = self._transfer_backends()
    except Exception:
        return None
    compatible = {}
    for name in backends:
        if name == primary:
            continue
        try:
            compatible[name] = self.backend_selector.select(
                item, route_profile, backends, name).compatible
        except Exception:
            compatible[name] = False
    return transport_fallback.fallback_backend(primary, compatible)

def record_transport_attempt(self, task: DownloadTask, item, backend: str, outcome: str,
                              reason: str = "", rescued_by: str | None = None) -> None:
    """One durable line per transport attempt, for the backend-share report."""
    telemetry_bus.record(
        level="INFO" if outcome != "failed" else "WARN",
        subsystem="engine:transport",
        message=f"[TRANSPORT_ATTEMPT] {backend} {outcome}: {item.display_name}",
        context={
            "task_id": task.id,
            "provider": getattr(item, "provider", None),
            "backend": backend,
            "outcome": outcome,
            "reason": reason,
            "rescued_by": rescued_by,
            "route_kind": (task.route_profile_id or "direct"),
        },
        tier="engine",
    )

async def transfer_with_fallback(self, task: DownloadTask, item, destination, progress,
                                  control, route_profile, backend_name: str):
    """Run the selected transport, retrying once on the other one.

    The Rust core carries almost all traffic, which leaves the Python
    transport exercised only by the test suite -- and tests never meet the
    servers that actually break a client. Retrying real failures on it keeps
    the second path honest against real traffic and produces the evidence
    for whether it still earns its place.

    The two transports fail differently on purpose: rustls refuses the
    legacy TLS that Python's stack accepts, and each has its own range and
    retry behaviour. That is what makes the second attempt worth making
    rather than a slower repeat of the first.
    """
    try:
        path = await self._run_transport(
            backend_name, task, item, destination, progress, control, route_profile)
    except Exception as exc:
        decision = transport_fallback.classify_failure(exc)
        alternate = self._fallback_candidate(item, route_profile, backend_name) if decision.should_fallback else None
        if alternate is None:
            self._record_transport_attempt(task, item, backend_name, "failed", decision.reason)
            raise
        self._record_transport_attempt(task, item, backend_name, "failed", decision.reason)
        self._log_task(task, "warn", "transport",
                       f"{backend_name} transport failed; retrying on {alternate}",
                       {"reason": decision.reason, "fallback_backend": alternate})
        self.events.emit("TaskTransportFallback", task.id, {
            "from_backend": backend_name,
            "to_backend": alternate,
            "reason": decision.reason,
        })
        try:
            path = await self._run_transport(
                alternate, task, item, destination, progress, control, route_profile)
        except Exception as fallback_exc:
            self._record_transport_attempt(task, item, alternate, "failed",
                                           transport_fallback.classify_failure(fallback_exc).reason)
            # Surface the fallback failure, but keep the original cause
            # attached: the first failure is what explains the retry.
            raise fallback_exc from exc
        self._record_transport_attempt(task, item, alternate, "rescued",
                                       f"after {backend_name}: {decision.reason}",
                                       rescued_by=alternate)
        return path
    self._record_transport_attempt(task, item, backend_name, "completed")
    return path

async def download_item_with_refresh(self, task: DownloadTask, item_index: int, item, destination,
                                      progress, control, route_profile, backend_name: str, secrets,
                                      metrics=None):
    """Download once, refreshing only provider-classified expired URLs."""
    from .segment_budget import segment_budget

    is_multipart, package_key, _part_number = self._task_multipart_info(task)
    budget = segment_budget(getattr(item, "provider", ""), is_multipart=is_multipart)
    if budget is not None:
        item.metadata = {
            **(item.metadata or {}),
            "max_segments": budget.max_segments,
            "segment_budget_reason": budget.reason,
        }
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:transfer",
            message="[TRANSFER_SEGMENT_BUDGET] Per-file connection budget selected",
            context={
                "task_id": task.id,
                "provider": item.provider,
                "package_key": package_key,
                "max_segments": budget.max_segments,
                "reason": budget.reason,
            },
        )
    for attempt in range(2):
        try:
            return await self._transfer_with_fallback(
                task, item, destination, progress, control, route_profile, backend_name)
        except Exception as exc:
            status = (
                getattr(exc, "status_code", None)
                or getattr(exc, "code", None)
                or getattr(exc, "status", None)
            )
            text = str(exc).lower()
            expired = status in {401, 403, 410} and ("expired" in text or status in {403, 410})
            if attempt or not expired:
                raise
            host = (urlsplit(item.direct_url or item.source_url).hostname or "").lower()
            cached = self.get_host_session(host, task.route_profile_id) if host else {}
            effective_secrets = {**cached, **secrets}
            refreshed = await asyncio.to_thread(self.plugins.refresh, item, "expired_url", effective_secrets, status)
            if not refreshed:
                raise
            if metrics is not None:
                metrics.record_refresh()
            replacement = next((candidate for candidate in refreshed if candidate.item_id == item.item_id), refreshed[0])
            ephemeral_headers = dict((getattr(self, "_ephemeral_task_headers", None) or {}).get(task.id) or {})
            replacement.headers = {**task.request_headers, **ephemeral_headers, **(item.headers or {}), **(replacement.headers or {})}
            replacement.cookies = {**(item.cookies or {}), **(replacement.cookies or {})}
            replacement.metadata = {**replacement.metadata, "duplicate_strategy": task.duplicate_strategy}
            task.resolved[item_index] = replacement
            item = replacement
    raise AssertionError("unreachable")


from . import service as _svc  # noqa: E402
