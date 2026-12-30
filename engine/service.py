from __future__ import annotations

import functools
import math
import random
import re

import json
import hashlib
import hmac
import secrets as std_secrets
import sys
import threading
import asyncio
import time
import shutil
import subprocess
import os
import urllib.error
from uuid import uuid4
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .db import EngineInstanceLock, EngineInstanceLockedError, RevisionConflict, TaskStore
from .transfer_phase import ItemProgress, TransferPhases
from .archive_backend import ArchiveBackend, ArchiveNoSpace, ArchiveStalled, completion_sentinel_path
from .errors import (DownloadCanceled, DownloadPaused, LeaseOwnershipError, NeedsCaptcha, NeedsUser, is_rust_lease,
                     ProviderMappedError, ProviderUnavailable, classify_provider_failure, is_account_quota)
from .captcha import CaptchaChallenge, CaptchaManager, CaptchaStatus, CaptchaType, solution_token
from .failure_reasons import failure_reason
from . import recycle_bin, rust_handover
from .file_ownership import PARTIAL_SUFFIXES, STAGING_DIR, claim_targets, file_digest, files_to_delete, free_path, path_key
from .archive_joiner import ArchiveOrchestrator, BinaryPartJoiner, MultiPartDetector, produced_file_manifest
from . import archive_policy, archive_preview, inner_archives, integrity_check, multipart_check, remote_extract
from .shortlink_resolver import RecursiveShortlinkResolver
from .flaresolverr_client import FlareSolverrClient
from .limits import ResourceManager, SchedulerPolicy, is_local_outcome, normalize_bandwidth_rate
from .host_refusal import refusal
from . import page_visit
from .page_window import PageWindows
from .host_control import DEFAULT_MODE as _HOST_CONTROL_DEFAULT, MODES as _HOST_CONTROL_MODES, host_control
from .settings_schema import ui_setting_defaults as _schema_ui_setting_defaults, validate_ui_setting as _validate_ui_setting
from .storage_concurrency import StorageHostConcurrencyManager
from .rust_backend import RustTransferBackend
from .models import ArchiveJob, DownloadTask, TransferLease
from .hashing import file_digest
from .events import EventPublisher
from .plugins import PluginRegistry
from .scheduler import FairAsyncScheduler
from . import duplicates, other_hosts
from .paths import effective_directory, validate_directory, validate_save_directory
from .routes import RouteManager
from . import captcha_turn, challenge_lifecycle, route_http, task_stops
from .wg_tunnels import HostTunnels, TunnelSupervisor
from .fallback import ProviderFallback
from . import activity_history
from . import host_link
from . import intake_analysis
from . import multipart_gate
from .provider_widths import ServerSample, update_provider_widths
from .browser_bridge import validate_capture
from .capture import canonical_source, normalize_candidate, rank_candidates, public_candidate, redacted_url
from .collection import CollectionPlanner, redact, public_url
from .container_import import normalize_import, records_as_graph
from .media_pipeline import MediaAssembler, parse_media
from .helper_sidecar import HelperSupervisor
from .models import CaptureBatch, CaptureCandidate, CollectionPlan, MediaPlan, MediaSegment, ResolutionContext, ResolvedItem
from .protocols import resolve_protocol
from .provider_health import ProviderHealthMonitor
from .provider_sdk import generate_fixture_bundle, run_contract_suite, sign_catalog, verify_catalog
from .resolution import ResolutionBroker, SessionBroker, public_item
from .resolve_stagger import ResolveStaggerController
from .universal_resolver import UniversalResolver
from .notifications import deliver
from .url_cleanup import strip_tracking_params
from .linkgrabber import ClipboardWatcher, extract_urls, new_link
from .autostart import get_user_autostart, set_user_autostart
from .reliability import FailureClass, RetryPolicy, attempts_for, classify_failure, decide_retry, failure_http_status, is_disk_space_error, verify_file
from .download_logger import download_loggers
from .backend_selection import BackendSelector, capability_snapshot
from . import transport_fallback
from .transport_metrics import TransportMetricsSink
from .file_classifier import category_for_item
from .file_sniff import named_by_content
from .file_types import is_file_link
from .secrets import SecretManager
from .platform import API_VERSION, api_description, request_hash, worker_hello
from .workflows import make_job, transition as workflow_transition
from .telemetry import (
    bind_log_context,
    extract_correlation_task_id,
    install_telemetry_hooks,
    spawn_thread_with_context,
    telemetry_bus,
)
from . import critical_trace
from . import lifecycle, missing_volumes
from .lifecycle import TaskStage
from . import title_scorer as _title_scorer


import logging

logger = logging.getLogger(__name__)

from .service_common import (
    _ACTIVATABLE_TASK_STATES,
    _API_SCOPES,
    _ARCHIVE_OUTCOME_CODES,
    _ARCHIVE_RETRYABLE_STATES,
    _ARCHIVE_USER_FAILURE_PREFIXES,
    _DEFAULT_MAX_CONCURRENT,
    _DIAGNOSTIC_SECRET_KEYS,
    _INTEGRITY_PASS_STATES,
    _LONGEST_QUOTA_WAIT,
    _MOST_QUOTA_WAITS,
    _MULTIPART_ADMISSION_TIMEOUT_SECONDS,
    _MULTIPART_PART1_RELEASED_STATES,
    _MULTIPART_PROBE_STAGGER_COLD_MULTIPLIER,
    _MULTIPART_PROBE_STAGGER_JITTER_RATIO,
    _MULTIPART_PROBE_STAGGER_SECONDS,
    _NotifyingEvent,
    _RUNNING_TASK_STATES,
    _TERMINAL_TASK_STATES,
    _TaskControl,
    _normalize_input_url,
    _redact_diagnostic,
    _waits_for_free_limit,
)
_CANARY_SETTING = "transfer_canary_policy"
_CANARY_SCOPES = {"operation", "session", "global"}
_CANARY_BACKENDS = {"custom", "rust"}
_CANARY_DEFAULT_FAILURE_CLASSES = {
    "transient_network", "rate_limited", "invalid_content", "unsupported", "unknown",
}
_CAPTURE_EXTENSION_SCHEMES = {"chrome-extension", "edge-extension", "moz-extension"}
_CAPTURE_PAGE_SCHEMES = {"http", "https"}
_CAPTURE_MAX_CANDIDATES = 256
_CAPTURE_MAX_HEADER_COUNT = 32
_CAPTURE_MAX_HEADER_BYTES = 16 * 1024



_HEADLESS_OPERATION_SCOPES = {
    "browser_capture_batch": "read", "capture_batch": "read", "capture_candidates": "read",
    "browser_capture": "read", "capture_review_list": "read", "capture_inbox_list": "read",
    "capture_review_get": "read", "capture_batch_get": "read", "capture_import": "enqueue",
    "capture_review_import": "enqueue", "browser_import": "enqueue",
    "browser_sessions_list": "read", "browser_session_clear": "account_admin",
    "crawl_get": "read", "crawl_snapshot": "read", "crawl_list": "read", "crawl_status": "read",
    "crawl_events": "read", "container_import": "enqueue", "import_container": "enqueue", "crawl_import": "enqueue",
    "media_plan": "enqueue", "media_assemble": "enqueue", "media_metadata": "read",
    "helper_invoke": "worker_control", "helper_status": "worker_control", "helper_cancel": "worker_control",
    "archive_inspect": "read", "archive_submit": "enqueue", "archive_status": "read",
    "archive_retry": "enqueue", "archive_cancel": "enqueue", "archive_extract_job": "enqueue",
    "schedule_get": "read", "schedule_set": "account_admin", "queue_pause": "account_admin", "queue_resume": "account_admin",
    "collection_select": "enqueue", "collection_enqueue": "enqueue", "task_cancel": "enqueue",
    "events_since": "read", "event_acknowledge": "read", "list_events": "read", "ack_event": "read",
    "api_info": "read", "ui_snapshot": "read", "task_status": "read", "list_archive_jobs": "read",
    "add_task": "enqueue", "download_task": "enqueue", "retry_task": "enqueue",
    "client_register": "account_admin", "client_list": "account_admin", "client_revoke": "account_admin",
    "provider_health_snapshot": "read", "provider_admission": "read", "migration_status": "diagnostics",
    "operational_report": "diagnostics", "crawl_page_matrix": "read", "explore_search_cancel": "read", "explore_file_details": "read",
    "shortlink_resolve": "read", "shortlink_resolve_recursive": "read",
    "logs_query": "read", "logs_clear": "account_admin", "logs_export": "diagnostics",
    "log_event": "read",
}

_HEADLESS_METHOD_ALIASES = {
    "archive_inspect": "archive_detect_package", "archive_submit": "archive_enqueue_extract",
    "archive_status": "list_archive_jobs", "archive_retry": "retry_archive_job",
    "archive_cancel": "cancel_archive_job", "events_since": "list_events",
    "event_acknowledge": "ack_event", "task_cancel": "cancel_task",
    "schedule_get": "list_queues", "schedule_set": "save_queue",
    "queue_pause": "pause_queue", "queue_resume": "resume_queue",
    "container_import": "container_import", "import_container": "container_import",
    "crawl_import": "container_import",
}
_HEADLESS_MUTATIONS = {
    "container_import", "import_container", "crawl_import",
    "media_plan", "media_assemble",
    "helper_invoke", "helper_cancel",
    "archive_submit", "archive_retry", "archive_cancel", "archive_extract_job",
    "schedule_set", "queue_pause", "queue_resume",
    "collection_select", "collection_enqueue",
    "task_cancel",
    "add_task", "download_task", "retry_task",
    "client_register", "client_revoke",
    "capture_import", "capture_review_import", "browser_import",
}
_HEADLESS_FORBIDDEN_KEYS = {
    "authorization", "cookie", "cookies", "password", "secret", "secrets", "token", "direct_url",
    "completed_bytes", "lease_id", "state", "task_state", "engine_state",
}


def headless_required_scope(method: str) -> str | None:
    """Return a scope only for the explicit, supported headless method matrix."""
    return _HEADLESS_OPERATION_SCOPES.get(str(method))


def authenticate_headless_token(service: "EngineService", token: str | None,
                                bootstrap_token: str | None = None) -> dict[str, Any] | None:
    presented = str(token or "")
    if not presented:
        return None
    client = service.store.find_api_client_by_hash(hashlib.sha256(presented.encode("utf-8")).hexdigest())
    if client:
        return {"client_id": str(client["id"]), "scopes": set(client.get("scopes", []))}
    if bootstrap_token and hmac.compare_digest(presented, bootstrap_token):
        return {"client_id": "bootstrap", "scopes": set(_API_SCOPES)}
    return None



def pre_dispatch(service: Any, request: Any = None,
                 auth_context: Any = None, *extra: Any, **kwargs: Any) -> Any:
    """Authenticate, authorize, validate, and replay one headless request before dispatch."""
    # Handle pre_dispatch(method, params, auth_context)
    if isinstance(service, str):
        method = service
        params = request if isinstance(request, dict) else {}
        auth = auth_context if isinstance(auth_context, dict) else {}
        actual_service = auth.get("service") or kwargs.get("service")
        if actual_service is None:
            raise ValueError("service instance is required for pre_dispatch")
        req = {"jsonrpc": "2.0", "method": method, "params": params,
               "client_id": auth.get("client_id"),
               "idempotency_key": kwargs.get("idempotency_key") or params.get("idempotency_key")}
        return pre_dispatch(actual_service, req, auth)

    # Handle pre_dispatch(service, method, params, auth_context)
    if isinstance(request, str):
        method = request
        params = auth_context if isinstance(auth_context, dict) else {}
        auth = extra[0] if extra and isinstance(extra[0], dict) else kwargs.get("auth_context", {})
        req = {"jsonrpc": "2.0", "method": method, "params": params,
               "client_id": auth.get("client_id") if isinstance(auth, dict) else None,
               "idempotency_key": kwargs.get("idempotency_key") or params.get("idempotency_key")}
        return pre_dispatch(service, req, auth)

    if not isinstance(request, dict) or request.get("jsonrpc", "2.0") != "2.0":
        raise ValueError("jsonrpc 2.0 envelope is required")
    method = str(request.get("method") or "")
    if not method:
        raise ValueError("method is required")
    required = headless_required_scope(method)
    if required is None:
        raise ValueError(f"unknown method: {method}")
    if not auth_context or not isinstance(auth_context, dict):
        raise PermissionError("unauthorized: missing authentication context")
    scopes = set(auth_context.get("scopes", []))
    if required not in scopes:
        raise PermissionError(f"insufficient scope: required {required}")
    params = request.get("params", {})
    if not isinstance(params, dict):
        raise ValueError("params must be an object")

    def forbidden_keys(value: Any) -> set[str]:
        if isinstance(value, dict):
            found = {str(key).casefold() for key in value} & _HEADLESS_FORBIDDEN_KEYS
            for child in value.values():
                found.update(forbidden_keys(child))
            return found
        if isinstance(value, list):
            found: set[str] = set()
            for child in value:
                found.update(forbidden_keys(child))
            return found
        return set()

    forbidden = sorted(forbidden_keys(params))
    if forbidden:
        raise ValueError("operation-scoped credentials and engine state are not accepted at the RPC boundary")
    client_id = str(request.get("client_id") or auth_context.get("client_id") or "")
    if not client_id or client_id != str(auth_context.get("client_id") or ""):
        raise PermissionError("client identity does not match authenticated session")
    target = _HEADLESS_METHOD_ALIASES.get(method, method)
    dispatch_params = dict(params)
    envelope_idem = request.get("idempotency_key")
    param_idem = dispatch_params.pop("idempotency_key", None)
    idem = str(envelope_idem or param_idem or "")
    if envelope_idem and param_idem and str(envelope_idem) != str(param_idem):
        raise ValueError("idempotency keys do not match")
    if method in _HEADLESS_MUTATIONS and not idem:
        raise ValueError("mutating headless operations require idempotency_key")
    if not idem:
        return _redact_diagnostic(service.dispatch(target, dispatch_params))
    key = f"{client_id}:{idem}"
    payload_hash = request_hash({"method": method, "params": dispatch_params})
    existing = service.store.get_idempotency_record(key, method)
    if existing:
        if existing["request_hash"] != payload_hash:
            raise ValueError("idempotency key was reused with different parameters")
        return json.loads(existing["response_json"])
    result = _redact_diagnostic(service.dispatch(target, dispatch_params))
    service.store.save_idempotent(key, method, payload_hash, result)
    return result






class EngineService:
    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        from .media_components import MediaComponents
        self.media_components = MediaComponents(self.data_dir / "media-tools")
        self._managed_by_rust = os.environ.get("TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE") == "1"
        self._scheduler_owner = os.environ.get("MOSSDL_SCHEDULER_OWNER", "python").strip().lower()
        self._browser_bridge_sessions: dict[str, Any] = {}
        self._instance_lock = EngineInstanceLock(self.data_dir / "engine.lock")
        try:
            self._is_primary_instance = self._instance_lock.acquire()
        except EngineInstanceLockedError:
            if not self._managed_by_rust:
                raise
            self._is_primary_instance = False
            logger.info("[EngineService] Running in secondary lock mode under Rust Control Plane")
        install_telemetry_hooks()
        telemetry_bus.set_log_file(self.data_dir / "logs" / "engine.jsonl")
        from . import explore_trace
        explore_trace.configure(self.data_dir)
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:boot",
            message="EngineService initializing",
            context={"data_dir": str(self.data_dir), "pid": os.getpid()},
        )
        try:
            self.store = TaskStore(self.data_dir / "downloads.sqlite3")
        except Exception:
            self._instance_lock.release()
            raise
        self._ui_settings_write = threading.RLock()
        self._ui_settings_cache: dict[str, dict[str, Any]] | None = None
        self._ui_settings_cache_sig: tuple[int, int, int, int] | None = None
        self._archive_reconcile_needed = True
        self._pump_event: asyncio.Event | None = None
        if hasattr(self.store, "set_setting"):
            _orig_set_setting = self.store.set_setting

            def _tracked_set_setting(key: str, value: Any) -> None:
                _orig_set_setting(key, value)
                if key in {"ui_settings", "download_directory", "active_route_profile"}:
                    self._invalidate_ui_settings_cache()

            self.store.set_setting = _tracked_set_setting  # type: ignore[method-assign]
        host_control.attach_store(self.store, self.data_dir / "logs")
        host_control.configure(lambda: self._ui_settings()["general"].get("hostControl", _HOST_CONTROL_DEFAULT))
        host_control.hydrate_item_ceilings()

        if self.store.get_setting("download_directory") is None:
            self.store.set_setting("download_directory", effective_directory("downloads", self.data_dir, create=True))
        if self.store.get_setting("archive_directory") is None:
            self.store.set_setting("archive_directory", effective_directory("archives", self.data_dir, create=True))
        self.plugins = PluginRegistry(health_store=self.store)
        self.secrets = SecretManager()
        self.routes = RouteManager(self.store)
        from . import vpn_providers
        from .vpn_orchestrator import VpnRotationOrchestrator
        self.tunnels = (HostTunnels if self._managed_by_rust else TunnelSupervisor)(
            lambda ref: self.secrets.resolve_operation(ref),
            prepare_config=vpn_providers.prepare_tunnel_config,
        )
        self.vpn_orchestrator = VpnRotationOrchestrator()
        from .vpn_guard import VpnGuard
        self.vpn_guard = VpnGuard(self)
        self.vpn_guard.install()
        self.routes.tunnel_address = self.tunnels.ensure
        self.routes.resolve_secret = lambda ref: self.secrets.resolve_operation(ref)
        # The browser asks per solve, so turning blocking off applies at once.
        from .browser_solver import set_ad_blocker
        set_ad_blocker(lambda: self._adblock() if self._ui_settings()["network"].get("adblock", True) else None)
        self._restore_proxy_route()
        self.fallback = ProviderFallback(self.store)
        self.archive_backend = ArchiveBackend(
            password_resolver=lambda ref: self.secrets.resolve_operation(ref),
        )
        initial_ui_settings = self._ui_settings()
        general = initial_ui_settings["general"]
        network = initial_ui_settings["network"]
        # The UI setting is the source of truth.  Do not resurrect an old
        # override after a restart when the user has disabled the speed limit.
        configured_rate = normalize_bandwidth_rate(
            network.get("speedLimitVal", 0) if bool(network.get("speedLimit", False)) else 0,
            unit="mebibytes_per_second",
        )
        self.resources = ResourceManager(SchedulerPolicy(
            max_active_tasks=int(general.get("maxConcurrent", _DEFAULT_MAX_CONCURRENT)),
            max_retries=int(general.get("retryCount", 3)) if general.get("retryFailed", True) else 0,
            max_segments_per_file=int(network.get("connectionsPerFile", 8)),
            request_timeout_seconds=int(network.get("timeoutSeconds", 30)),
            bandwidth_bytes_per_second=max(0, configured_rate),
        ))
        self.resources.policy.provider_limits["generic"] = self.resources.policy.max_active_tasks
        self.plugins.set_resource_manager(self.resources)
        for provider_id, manifest in self.plugins.manifests.items():
            limits = manifest.get("limits", {}) or {}
            self.resources.configure_provider(
                provider_id,
                concurrency=limits.get("max_concurrent_items"),
                requests_per_second=limits.get("requests_per_second"),
            )
        planner_mode = os.environ.get("TRANSFER_RANGE_PLANNER", "static").lower().strip()
        if planner_mode not in {"static", "shadow", "adaptive"}:
            telemetry_bus.record(
                level="WARN", subsystem="engine:concurrency",
                message="[RANGE_PLANNER_MODE_REJECTED] Unknown range planner mode",
                context={"fallback": "static"},
            )
            planner_mode = "static"
        self.rust_backend = RustTransferBackend(
            max_segments=self.resources.policy.max_segments_per_file,
            min_segment_size=self.resources.policy.min_segment_size,
            max_retries=self.resources.policy.max_retries,
            bandwidth_rate=self.resources.policy.bandwidth_bytes_per_second,
            planner_mode=planner_mode,
            planner_global_limit=self.resources.policy.max_active_segments,
            planner_origin_limit=self.resources.policy.per_host_transfers,
        )
        self.backend_selector = BackendSelector()
        self.transport_metrics = TransportMetricsSink()
        # Keep the name obvious for diagnostics/integration callers while
        # retaining a single sink as the source of transport metrics.
        self.metrics_sink = self.transport_metrics
        self._canary_operations: dict[str, dict[str, Any]] = {}
        self._initialize_canary_policy()
        self.events = EventPublisher(self.store)
        # Helper sidecars are admitted from the engine-owned catalog setting.
        # The supervisor is created lazily so an absent optional helper catalog
        # cannot prevent the ordinary download engine from starting.
        self._helper_supervisor: HelperSupervisor | None = None
        self._helper_controls: dict[str, threading.Event] = {}
        self.captcha = CaptchaManager(self.store, self.events)
        self.captcha.verifier.on_accept = self._share_verified_clearance
        self.captcha.verifier.on_reject = self._quarantine_clearance
        self.captcha.recover_after_restart()
        from .challenge_scheduler import ChallengeScheduler
        self.challenge_scheduler = ChallengeScheduler(limit=3)
        from .challenge_handoff import HandoffBroker
        self.handoffs = HandoffBroker(self.captcha)
        self.page_windows = PageWindows(self.plugins)
        self.captcha.set_coordinator_callback(self._on_captcha_coordinator)
        self.captcha.set_manual_required_callback(
            self._on_captcha_manual_required, lambda challenge: captcha_turn.second_try(self, challenge) is None)
        self._captcha_auto_solve_attempted: set[str] = set()
        self.captcha.restore_config(lambda: self.secrets)
        self.archive_orchestrator = ArchiveOrchestrator(self.archive_backend)
        stored_flare = str(self.store.get_setting("flaresolverr_endpoint", "http://127.0.0.1:8191"))
        self.flaresolverr = FlareSolverrClient(endpoint=stored_flare)
        self.shortlink_resolver = RecursiveShortlinkResolver(
            self.captcha, flaresolverr=self.flaresolverr, plugins=self.plugins
        )
        self.resolution_broker = ResolutionBroker(self.store)
        self.session_broker = SessionBroker()
        self._host_sessions: dict[str, dict[str, Any]] = {}
        try:
            persisted_sessions = self.store.get_setting("provider_host_sessions", {}) or {}
            now = time.time()
            self._host_sessions = {h: s for h, s in persisted_sessions.items() if isinstance(s, dict) and s.get("expires_at", 0) > now}
        except Exception:
            self._host_sessions = {}
        self.collection_planner = CollectionPlanner()
        self.health_monitor = ProviderHealthMonitor(self.store)
        self.universal_resolver = UniversalResolver()
        self.media_assembler = MediaAssembler()
        self._controls: dict[str, _TaskControl] = {}
        self._archive_controls: dict[str, _TaskControl] = {}
        self._archive_inflight: set[str] = set()
        self._futures: dict[str, Any] = {}
        self._archive_futures: set[asyncio.Future[Any]] = set()
        self._domain_resolve_locks: dict[str, asyncio.Lock] = {}
        self._domain_last_resolved: dict[str, float] = {}
        self.resolve_stagger = ResolveStaggerController()
        # Suspended provider operations are engine-private and intentionally
        # ephemeral: task persistence and the UI receive only the challenge.
        self._provider_continuations: dict[str, dict[str, Any]] = {}
        self._telemetry_samples: dict[str, deque[tuple[float, int]]] = {}
        self._telemetry_session: dict[str, tuple[float, int]] = {}
        self._stall_watchdog_state: dict[str, tuple[str, float, float]] = {}
        self._active_host_provider: dict[str, str] = {}
        self._host_cooldown_warned: dict[str, float] = {}
        # Packages whose CAPTCHA the user has already authorised solving. Hosts
        # like DataNodes issue a Turnstile per FILE, so a multipart package
        # raises a fresh challenge for every sibling; without this, each one
        # parked in needs_user and demanded another click. One click arms the
        # package and the rest solve themselves.
        self._package_autosolve_armed: set[str] = set()
        self._last_progress_save: dict[str, float] = {}
        self._last_multipart_probe: dict[str, float] = {}
        self._multipart_probe_delays: dict[str, float] = {}
        # package -> (member ids and states, when that last changed)
        self._multipart_settled: dict[str, tuple[tuple, float]] = {}
        self._package_solve_inflight: set[str] = set()
        self._package_solve_lock = threading.Lock()
        # DataNodes invalidates or withholds a sibling's step-two response once
        # another package member starts consuming payload. Each package event
        # wakes tasks waiting at preflight when a real engine transition occurs;
        # persisted task state remains the readiness source of truth.
        self._multipart_transfer_events: dict[str, asyncio.Event] = {}
        self._origin_queue_counts: dict[str, tuple[int, int]] = {}
        self._live_progress: dict[str, dict[str, Any]] = {}
        self._live_progress_rev = 0
        # In the snapshot's change numbers, which start at 1 in every run and in the Rust
        # control plane too. Without it the window can take a new state for the old one.
        self._run_id = f"py{std_secrets.token_hex(4)}"
        # Why each queued task is being held back this pump tick (shown instead of
        # a bare "Starting"). Rebuilt every tick; a change bumps the tasks revision.
        self._queue_waits: dict[str, dict[str, Any]] = {}
        self._last_progress_db_save: dict[str, float] = {}
        self._live_capture_urls: dict[tuple[str, str], str] = {}
        self._live_task_urls: dict[str, str] = {}
        self._terminal_listeners: list[Callable[[str, str, str | None], None]] = []
        self.storage_concurrency = StorageHostConcurrencyManager(
            self.data_dir, default_limit=self.resources.policy.max_active_tasks,
        )
        self._deleted_task_ids: set[str] = set()
        self._volume_rebuilds: set[frozenset[str]] = set()
        try:
            from .browser_solver import solver_daemon
            solver_daemon.set_stage_callback(self._on_solver_stage_threadsafe)
            solver_daemon.set_stopped_callback(lambda task_id: task_stops.why_stopped(self, task_id))
        except Exception as err:
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:captcha",
                message="[SOLVER_STAGE_CALLBACK_FAILED] Solver stage updates will not reach task lifecycle",
                context={"error": str(err)[:300]},
            )
        self._loop = asyncio.new_event_loop()
        self._scheduler: FairAsyncScheduler | None = None
        self._pump_task: asyncio.Task | None = None
        self._engine_paused = bool(self.store.get_setting("engine_paused", False))
        self._clipboard_watcher = ClipboardWatcher(self._ingest_clipboard)
        if not self._managed_by_rust and bool(self.store.get_setting("clipboard_watcher_enabled", False)):
            self._clipboard_watcher.start()
        self._cnl_server_instance: Any = None
        if not self._managed_by_rust and bool(initial_ui_settings["general"].get("clickNLoad", False)):
            self._ensure_cnl_server().start()
        self._loop_ready = threading.Event()
        # Before the work loop starts, so nothing can pick a task up mid-recovery.
        # Only the primary process owner runs startup crash-recovery; a secondary
        # in-process handle (e.g., CLI RPC helper) must never pause live tasks.
        if self._is_primary_instance:
            released_leases = self.store.release_all_active_leases()
            if released_leases:
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:boot",
                    message=f"[BOOT_LEASES_RELEASED] Released {released_leases} orphaned transfer lease(s)",
                    context={"released_leases": released_leases},
                )
            if not self._managed_by_rust and bool(initial_ui_settings["general"].get("clearOnStartup", False)):
                cleared_count = 0
                for task in self.store.list():
                    if task.state != "completed":
                        self._delete_task_files(task, include_final=False)
                    self.store.delete(task.id)
                    cleared_count += 1
                if cleared_count:
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:boot",
                        message=f"[BOOT_CLEAR_ON_STARTUP] Cleared {cleared_count} task(s) on launch",
                        context={"cleared_count": cleared_count},
                    )
            for task in self.store.list():
                # Rust reconciles interrupted native tasks before this lazy engine starts,
                # and any task carrying a live rust:* lease belongs strictly to Rust.
                if is_rust_lease(task.lease_id) or (
                    self._managed_by_rust
                    and task.backend == "rust-direct"
                    and task.state in {"downloading", "resolving", "queued", "retrying"}
                ) or (task.state == "queued" and rust_handover.rust_schedules(self)):
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:boot",
                        message="[BOOT_PRESERVED_RUST_TASK] Preserving Rust-owned task on Python boot",
                        context={"task_id": task.id, "state": task.state, "lease_id": task.lease_id, "backend": task.backend},
                    )
                elif task.state in {"queued", "pending_probe", "resolving", "preflight", "downloading", "verifying",
                                  "postprocessing", "retrying"}:
                    # Nothing starts on its own after a relaunch: unfinished downloads
                    # come back paused with their progress (partial file, segment
                    # checkpoint, completed bytes) kept, and resume when the user says so.
                    task.state, task.error = "paused", None
                    task.paused_reason = task.paused_reason or "Paused when MossDL closed; press Resume to continue"
                    task.recovery_reason = "application_restart"
                    self.store.save_with_event(task, "TaskRecovered", {"reason": task.paused_reason}, f"recovered:{task.id}")
                elif task.state == "needs_user":
                    # Ephemeral continuations and in-flight browser solves cannot survive
                    # process exit: clear stale flags so the challenge can be re-solved cleanly.
                    uc = dict(task.user_challenge or {})
                    changed = False
                    if uc.get("solver_active"):
                        uc["solver_active"] = False
                        changed = True
                    if uc.get("provider_resume"):
                        uc["provider_resume"] = False
                        changed = True
                    if uc.get("verifying"):
                        uc["verifying"] = False
                        changed = True
                    if changed:
                        task.user_challenge = uc
                        self.store.save(task)
                elif task.state in {"paused", "failed", "canceled"}:
                    # Ensure paused and terminal states are strictly preserved
                    pass
        self._loop_thread = threading.Thread(target=self._loop_runner, daemon=True, name="transfer-async-loop")
        self._loop_thread.start()
        self._loop_ready.wait(timeout=2)
        self._apply_captcha_preferences(initial_ui_settings["captcha"])
        if not self.store.get_setting("history_backfilled", False):
            for task in self.store.list():
                if task.state in {"completed", "failed", "canceled"}:
                    self.store.record_history(task.to_dict())
            self.store.set_setting("history_backfilled", True)
        # Self-heal multipart package keys and link leaders
        all_init_tasks = self.store.list()
        for task in all_init_tasks:
            if is_rust_lease(task.lease_id):
                continue
            is_mp, canonical_key, pnum = self._task_multipart_info(task)
            if is_mp:
                changed = False
                if task.package_part_number != pnum:
                    task.package_part_number = pnum
                    changed = True
                if task.package_key != canonical_key and not os.path.isabs(canonical_key):
                    task.package_key = canonical_key
                    changed = True
                if changed:
                    self.store.save(task)
        # Normalize interrupted archive jobs, then schedule each queued job once.
        self.store.recover_archive_jobs()
        scheduled_archive_ids: set[str] = set()
        for job in self.store.list_archive_jobs_for_boot():
            if job.id in scheduled_archive_ids:
                continue
            scheduled_archive_ids.add(job.id)
            self._schedule_archive_job(job.id)
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:boot",
            message="EngineService initialization complete",
            context={
                "data_dir": str(self.data_dir),
                "plugins_count": len(self.plugins.manifests),
                "loaded_plugins": sorted(list(self.plugins.manifests.keys())),
                "max_active_tasks": self.resources.policy.max_active_tasks,
            },
        )
        # Note: transfer-core boots in ~5 ms on demand; avoid eager prewarm so
        # non-transfer Python wakeups do not pin an extra process + 13 threads.

    def close(self) -> None:
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:teardown",
            message="EngineService teardown started",
            context={"data_dir": str(self.data_dir)},
        )
        self.vpn_guard.uninstall()
        for control in self._helper_controls.values():
            control.set()
        for future in self._futures.values():
            future.cancel()
        for future in list(self._archive_futures):
            future.cancel()
        for control in self._archive_controls.values():
            control.cancel.set()
        if self._scheduler and self._loop.is_running():
            if self._pump_task:
                self._loop.call_soon_threadsafe(self._pump_task.cancel)
                self._loop.call_soon_threadsafe(self._vpn_watch_task.cancel)
            shutdown = asyncio.run_coroutine_threadsafe(self._scheduler.close(), self._loop)
            try:
                shutdown.result(timeout=2)
            except Exception:
                pass
        self.page_windows.close()
        self.plugins.close()
        try:
            from .timer_scheduler import timer_scheduler
            timer_scheduler.close()
        except Exception as err:
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:teardown",
                message="[TIMER_SCHEDULER_CLOSE_FAILED] TimerScheduler did not shut down cleanly",
                context={"error": str(err)[:300]},
            )
        self.captcha.loopback_solver.stop()
        self._clipboard_watcher.stop()
        if self._cnl_server_instance is not None:
            self._cnl_server_instance.stop()
        try:
            browser_solver_mod = sys.modules.get("engine.browser_solver")
            if browser_solver_mod is not None:
                daemon = getattr(browser_solver_mod, "solver_daemon", None)
                if daemon is not None and getattr(daemon, "_actor_thread", None) is not None:
                    daemon.close()
        except Exception as err:
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:teardown",
                message="[SOLVER_DAEMON_CLOSE_FAILED] BrowserSolverDaemon did not shut down cleanly",
                context={"error": str(err)[:300]},
            )
        host_control.close()
        try:
            from . import rust_session
            rust_session.session().close()
        except Exception:
            pass
        telemetry_bus.flush(close=True)
        try:
            from .http_client import close_sessions
            close_sessions()
        except Exception:
            pass
        if bool(self._ui_settings()["general"].get("clearOnExit", False)):
            for task in self.store.list():
                if task.state == "completed":
                    self.store.delete(task.id)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._loop_thread.join(timeout=2)
        if not self._loop.is_running() and not self._loop.is_closed():
            self._loop.close()
        host_control.save_all_profiles()
        self.store.close()
        lock = getattr(self, "_instance_lock", None)
        if lock is not None:
            lock.release()
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:teardown",
            message="EngineService teardown completed",
            context={"data_dir": str(self.data_dir)},
        )
        telemetry_bus.clear_log_file(self.data_dir / "logs" / "engine.jsonl")


    @property
    def _cnl_server(self) -> Any:
        return self._ensure_cnl_server()

    def _ensure_cnl_server(self) -> Any:
        if self._cnl_server_instance is None:
            from .cnl_server import ClickNLoadServer
            self._cnl_server_instance = ClickNLoadServer(self._ingest_cnl_batch)
        return self._cnl_server_instance

    def _cnl_status(self) -> dict[str, Any]:
        if self._cnl_server_instance is not None:
            return self._cnl_server_instance.status()
        return {
            "enabled": False,
            "running": False,
            "state": "stopped",
            "host": "127.0.0.1",
            "port": 9666,
            "ipv6": False,
            "error": None,
            "received_batches": 0,
            "received_links": 0,
        }

    def _wake_pump(self) -> None:
        """Wake the scheduler pump immediately from any thread."""
        loop = getattr(self, "_loop", None)
        ev = getattr(self, "_pump_event", None)
        if loop is None or ev is None or loop.is_closed() or not loop.is_running():
            return
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:
            pass

    def _loop_runner(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._scheduler = FairAsyncScheduler(self.resources.policy.max_active_tasks)
        self._scheduler.set_error_handler(self._on_scheduler_error)
        self._loop.run_until_complete(self._scheduler.start())
        self._pump_event = asyncio.Event()
        self._pump_task = self._loop.create_task(self._pump(), name="transfer-dispatcher")
        self._vpn_watch_task = self._loop.create_task(self.vpn_guard.watch(), name="vpn-watch")
        self._loop_ready.set()
        self._loop.run_forever()

    def _ingest_clipboard(self, text: str) -> None:
        for url in extract_urls(text):
            try:
                entry = self.store.save_link(new_link(url, "clipboard", "system clipboard"))
                self.events.emit("LinkGrabberAdded", None, {"link_id": entry["id"], "host": urlsplit(url).hostname})
            except Exception:
                continue

    def _ingest_cnl_batch(self, batch: CnlBatch) -> list[dict[str, Any]]:
        """Stage Click'N'Load links into LinkGrabber (never auto-downloading)."""
        details = json.dumps({
            "package": batch.package, "origin": batch.origin, "source_url": batch.source_url,
            "referrer": batch.referrer, "passwords": list(batch.passwords or ()),
        })
        added: list[dict[str, Any]] = []
        for url in batch.urls:
            try:
                entry = self.store.save_link(new_link(url, "cnl", details))
                self.events.emit(
                    "LinkGrabberAdded",
                    None,
                    {"link_id": entry["id"], "host": urlsplit(url).hostname, "source": "cnl"},
                )
                added.append(entry)
            except Exception as err:
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:cnl",
                    message="[CNL_LINK_STAGE_FAILED] Skipped CNL URL during LinkGrabber staging",
                    context={"host": urlsplit(url).hostname, "error": str(err)[:200]},
                )
        if added:
            self.events.emit(
                "CnlBatchReceived",
                None,
                {
                    "count": len(added),
                    "origin": batch.origin,
                    "package": batch.package,
                    "protocol": batch.protocol,
                    "skipped_urls": batch.skipped_urls,
                    "has_password": bool(batch.passwords),
                },
            )
        return added

    @staticmethod
    def _account_public(account: dict[str, Any]) -> dict[str, Any]:
        """Account resources contain references, never keychain values."""
        value = dict(account)
        for key in ("secret", "secrets", "password", "token", "cookies", "oauth", "access_token", "refresh_token"):
            value.pop(key, None)
        return value

    def _effective_bandwidth_rate(self, task_id: str | None = None, queue_id: str | None = None,
                                  provider_id: str | None = None, account_id: str | None = None) -> int:
        candidates: list[tuple[str, dict[str, Any]]] = []
        if task_id:
            task = self.store.get(task_id)
            if task:
                candidates.extend(("task", profile) for profile in self.store.list_bandwidth_profiles("task", task.id))
                queue_id = queue_id or task.queue_id
                provider_id = provider_id or task.provider
        if queue_id:
            candidates.extend(("queue", profile) for profile in self.store.list_bandwidth_profiles("queue", queue_id))
        if provider_id:
            candidates.extend(("provider", profile) for profile in self.store.list_bandwidth_profiles("provider", provider_id))
        if account_id:
            candidates.extend(("account", profile) for profile in self.store.list_bandwidth_profiles("account", account_id))
        candidates.extend(("global", profile) for profile in self.store.list_bandwidth_profiles("global", None))
        now = time.localtime()
        minutes = now.tm_hour * 60 + now.tm_min
        for _scope, profile in candidates:
            if not profile.get("enabled", True):
                continue
            windows = profile.get("windows") or []
            if windows and not any(self._window_matches(window, minutes) for window in windows):
                continue
            return normalize_bandwidth_rate(profile.get("rate_bytes_per_second", 0))
        return normalize_bandwidth_rate(self.resources.policy.bandwidth_bytes_per_second)

    def _effective_bandwidth_details(self, task_id: str | None = None, queue_id: str | None = None,
                                     provider_id: str | None = None, account_id: str | None = None) -> tuple[int, str]:
        candidates: list[tuple[str, dict[str, Any]]] = []
        if task_id:
            task = self.store.get(task_id)
            if task:
                candidates.extend(("task", profile) for profile in self.store.list_bandwidth_profiles("task", task.id))
                queue_id = queue_id or task.queue_id
                provider_id = provider_id or task.provider
        if queue_id:
            candidates.extend(("queue", profile) for profile in self.store.list_bandwidth_profiles("queue", queue_id))
        if provider_id:
            candidates.extend(("provider", profile) for profile in self.store.list_bandwidth_profiles("provider", provider_id))
        if account_id:
            candidates.extend(("account", profile) for profile in self.store.list_bandwidth_profiles("account", account_id))
        candidates.extend(("global", profile) for profile in self.store.list_bandwidth_profiles("global", None))
        now = time.localtime()
        minutes = now.tm_hour * 60 + now.tm_min
        for scope, profile in candidates:
            if not profile.get("enabled", True):
                continue
            windows = profile.get("windows") or []
            if windows and not any(self._window_matches(window, minutes) for window in windows):
                continue
            return normalize_bandwidth_rate(profile.get("rate_bytes_per_second", 0)), scope
        return normalize_bandwidth_rate(self.resources.policy.bandwidth_bytes_per_second), "global"

    @staticmethod
    def _ui_setting_defaults() -> dict[str, dict[str, Any]]:
        defaults = _schema_ui_setting_defaults()
        defaults["general"]["maxConcurrent"] = _DEFAULT_MAX_CONCURRENT
        defaults["general"]["hostControl"] = _HOST_CONTROL_DEFAULT
        return defaults

    def _invalidate_ui_settings_cache(self) -> None:
        self._ui_settings_cache = None
        self._ui_settings_cache_sig = None

    def _db_file_signature(self) -> tuple[int, int, int, int] | None:
        db_path = getattr(self.store, "path", None)
        if not db_path:
            return None
        try:
            st = os.stat(db_path)
            db_mtime, db_size = st.st_mtime_ns, st.st_size
        except OSError:
            return None
        try:
            wst = os.stat(f"{db_path}-wal")
            wal_mtime, wal_size = wst.st_mtime_ns, wst.st_size
        except OSError:
            wal_mtime, wal_size = 0, 0
        return (db_mtime, db_size, wal_mtime, wal_size)

    def _ui_settings(self, *, force_reload: bool = False) -> dict[str, dict[str, Any]]:
        sig = self._db_file_signature()
        cached = self._ui_settings_cache
        if not force_reload and cached is not None and sig is not None and sig == self._ui_settings_cache_sig:
            return {section: dict(values) for section, values in cached.items()}
        defaults = self._ui_setting_defaults()
        stored = self.store.get_setting("ui_settings", {}) or {}
        for section, values in defaults.items():
            if isinstance(stored.get(section), dict):
                values.update(stored[section])
        legacy_network = stored.get("network") if isinstance(stored.get("network"), dict) else {}
        migrated = False
        for key in ("maxConcurrent", "retryFailed", "retryCount"):
            if key in legacy_network and key not in (stored.get("general") or {}):
                defaults["general"][key] = legacy_network[key]
                migrated = True
            if key in defaults["network"]:
                defaults["network"].pop(key, None)
                migrated = True
        if migrated:
            self.store.set_setting("ui_settings", {**defaults, "general": dict(defaults["general"]), "network": dict(defaults["network"])})
        defaults["general"]["savePath"] = self.store.get_setting("download_directory", defaults["general"]["savePath"])
        defaults["routes"]["activeLocation"] = self.store.get_setting("active_route_profile", defaults["routes"]["activeLocation"])
        self._ui_settings_cache = {section: dict(values) for section, values in defaults.items()}
        self._ui_settings_cache_sig = self._db_file_signature()
        return defaults

    def _save_ui_settings(self, changes: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], list[str], int]:
        # Two changes at once must both stay: each one writes all settings back.
        with self._ui_settings_write:
            settings = self._ui_settings()
            changed: list[str] = []
            route_changed = False
            for section, values in changes.items():
                if section not in settings or not isinstance(values, dict):
                    raise ValueError(f"unknown UI settings section: {section}")
                for key, value in values.items():
                    if key not in settings[section]:
                        raise ValueError(f"unknown UI setting: {section}.{key}")
                    _validate_ui_setting(section, key, value)
                    if key == "hostControl" and value not in _HOST_CONTROL_MODES:
                        raise ValueError(f"{section}.{key} must be one of {', '.join(_HOST_CONTROL_MODES)}")
                    settings[section][key] = value
                    changed.append(f"{section}.{key}")
            self._validate_proxy_settings(settings)
            self._canonicalize_route_settings(settings, changes)
            self.store.set_setting("ui_settings", settings)
            if "general" in changes and "savePath" in changes["general"]:
                self.store.set_setting("download_directory", changes["general"]["savePath"])
            if "routes" in changes and ("activeLocation" in changes["routes"] or "routeType" in changes["routes"]):
                prev_route = str(self.store.get_setting("active_route_profile", "direct") or "direct")
                next_route = settings["routes"]["activeLocation"]
                if prev_route != next_route or "routeType" in changes["routes"]:
                    self.store.set_setting("active_route_profile", next_route)
                    route_changed = True
            revision = int(self.store.get_setting("ui_settings_revision", 0) or 0) + 1
            self.store.set_setting("ui_settings_revision", revision)
            self._invalidate_ui_settings_cache()
        # Requests blocked while the VPN was off may go once the normal connection is allowed.
        if route_changed or (changes.get("routes", {}).get("allowDirectFallback") and route_http.blocked_route()):
            self._sync_active_route()
        self._apply_runtime_settings(self._ui_settings(), changed)  # with what another change saved meanwhile
        self._wake_pump()
        telemetry_bus.record(
            level="INFO",
            subsystem="settings:update",
            message=f"UI settings updated ({len(changed)} keys changed, rev {revision})",
            context={"changed": changed, "revision": revision},
        )
        return settings, changed, revision

    @staticmethod
    def _sanitize_host_session_data(data: dict[str, Any]) -> dict[str, Any]:
        """Keep only what may cross tasks: clearance cookies, the user agent they
        were earned with, and the route they are bound to (challenge_artifacts).
        A positive allowlist: tokens, form cookies and URLs never get in."""
        from .challenge_artifacts import CLEARANCE_COOKIES
        if not isinstance(data, dict):
            return {}
        clean = {k: data[k] for k in ("cf_clearance", "user_agent", "route_profile_id", "updated_at", "expires_at")
                 if data.get(k) is not None}
        cookies = {ck: cv for ck, cv in (data.get("cookies") or {}).items() if ck in CLEARANCE_COOKIES and cv}
        if cookies:
            clean["cookies"] = cookies
        return clean

    def set_host_session(self, host: str, session_data: dict[str, Any], ttl: float = 7200.0) -> None:
        """Stores clearance tokens/cookies for a host so sibling tasks share the warm session."""
        clean_host = host.lower().strip()
        if not clean_host:
            return
        sanitized = self._sanitize_host_session_data(session_data)
        now = time.time()
        record = {
            **sanitized,
            "updated_at": now,
            "expires_at": now + ttl,
        }
        self._host_sessions[clean_host] = record
        try:
            active = {h: self._sanitize_host_session_data(s) for h, s in self._host_sessions.items() if isinstance(s, dict) and s.get("expires_at", 0) > now}
            self.store.set_setting("provider_host_sessions", active)
        except Exception:
            pass

    def get_host_session(self, host: str, route_profile_id: str | None = None) -> dict[str, Any]:
        """Valid clearance for a host, earned on the same route; otherwise empty.

        Cloudflare binds clearance to the address that earned it, so clearance
        from one route is useless (and a fingerprint) on another."""
        clean_host = host.lower().strip()
        if not clean_host:
            return {}
        now = time.time()
        session = self._host_sessions.get(clean_host)
        if not session:
            try:
                persisted = self.store.get_setting("provider_host_sessions", {}) or {}
                if clean_host in persisted and isinstance(persisted[clean_host], dict) and persisted[clean_host].get("expires_at", 0) > now:
                    clean_entry = self._sanitize_host_session_data(persisted[clean_host])
                    clean_entry["updated_at"] = persisted[clean_host].get("updated_at", now)
                    clean_entry["expires_at"] = persisted[clean_host].get("expires_at", now + 7200.0)
                    self._host_sessions[clean_host] = clean_entry
                    session = clean_entry
            except Exception:
                pass
        if session and session.get("expires_at", 0) > now:
            earned_on = session.get("route_profile_id")
            if earned_on and (route_profile_id or "direct") != earned_on:
                telemetry_bus.record(level="INFO", subsystem="engine:captcha",
                                     message=f"[CLEARANCE_NOT_REUSED] {clean_host}: earned on {earned_on}, requested on {route_profile_id or 'direct'}",
                                     context={"host": clean_host, "reason": "route_mismatch"}, tier="engine")
                return {}
            return self._sanitize_host_session_data(session)
        return {}

    def clear_host_session(self, host: str) -> None:
        """Removes clearance session for a host when expired or explicitly challenged."""
        clean_host = host.lower().strip()
        if clean_host in self._host_sessions:
            del self._host_sessions[clean_host]
            try:
                now = time.time()
                active = {h: s for h, s in self._host_sessions.items() if isinstance(s, dict) and s.get("expires_at", 0) > now}
                self.store.set_setting("provider_host_sessions", active)
            except Exception:
                pass

    @staticmethod
    def _remember_live_url(mapping: dict[Any, str], key: Any, url: str, limit: int) -> None:
        mapping.pop(key, None)
        while len(mapping) >= limit:
            oldest = next(iter(mapping))
            mapping.pop(oldest, None)
        mapping[key] = url

    @staticmethod
    def _clean_cookie_field(value: Any) -> str:
        return str(value or "").replace("\t", " ").replace("\r", "").replace("\n", "")

    @staticmethod
    def _cookie_domain_matches(cookie_domain: str, target_host: str, fallback_host: str) -> bool:
        raw = (cookie_domain or "").strip().lower()
        if not raw:
            return target_host == fallback_host.lower()
        if raw.startswith("."):
            bare = raw.lstrip(".")
            return bool(bare) and (target_host == bare or target_host.endswith("." + bare))
        return target_host == raw

    def save_browser_login_session(
        self,
        domain: str,
        cookies: list[dict[str, Any]],
        user_agent: str | None = None,
    ) -> dict[str, Any]:
        """Store user-confirmed browser login cookies in SecretManager (never SQLite) and update clearance cache."""
        from .explore_auth import ExploreAuth, domain_key

        clean_domain = str(domain or "").lower().strip()
        if not clean_domain:
            return {"domain": "", "cookie_count": 0, "reference": ""}
        now = time.time()
        secret_key = domain_key(f"https://{clean_domain}/")

        existing = self.secrets.get_provider_secrets(secret_key)
        merged_records: dict[tuple[str, str, str], tuple[str, str, str, str, int, str, str]] = {}
        if existing.get("cookies"):
            for rec in ExploreAuth(cookies=str(existing["cookies"])).parse_cookie_records():
                rec_dom = self._clean_cookie_field(rec.get("domain") or clean_domain).lower()
                rec_path = self._clean_cookie_field(rec.get("path") or "/") or "/"
                rec_name = self._clean_cookie_field(rec.get("name")).strip()
                if not rec_name:
                    continue
                sub_flag = "TRUE" if rec_dom.startswith(".") else "FALSE"
                sec_flag = "TRUE" if rec.get("secure") else "FALSE"
                merged_records[(rec_dom, rec_path, rec_name)] = (
                    rec_dom, sub_flag, rec_path, sec_flag, 0, rec_name, self._clean_cookie_field(rec.get("value")),
                )

        flat_cookies: dict[str, str] = {}
        shared_count = 0
        for item in cookies or []:
            if not isinstance(item, dict):
                continue
            name = self._clean_cookie_field(item.get("name")).strip()
            if not name:
                continue
            val = self._clean_cookie_field(item.get("value"))
            raw_dom = self._clean_cookie_field(item.get("domain") or clean_domain).strip().lower() or clean_domain
            bare_dom = raw_dom.lstrip(".")
            if not bare_dom or not (
                clean_domain == bare_dom
                or clean_domain.endswith("." + bare_dom)
                or bare_dom.endswith("." + clean_domain)
            ):
                continue
            exp_raw = item.get("expirationDate")
            exp_int = 0
            if exp_raw is not None:
                try:
                    exp_num = float(exp_raw)
                    if exp_num > 0 and exp_num < now:
                        continue
                    if exp_num > 0:
                        exp_int = int(exp_num)
                except (TypeError, ValueError):
                    pass
            path = self._clean_cookie_field(item.get("path") or "/").strip() or "/"
            sub_flag = "TRUE" if raw_dom.startswith(".") else "FALSE"
            sec_flag = "TRUE" if item.get("secure") else "FALSE"
            merged_records[(raw_dom, path, name)] = (raw_dom, sub_flag, path, sec_flag, exp_int, name, val)
            flat_cookies[name] = val
            shared_count += 1

        if merged_records:
            lines = ["# Netscape HTTP Cookie File"]
            for rec in merged_records.values():
                lines.append("\t".join((rec[0], rec[1], rec[2], rec[3], str(rec[4]), rec[5], rec[6])))
            payload = dict(existing)
            payload["cookies"] = "\n".join(lines)
            if user_agent:
                payload["user_agent"] = str(user_agent)[:512]
            self.secrets.set_provider_secrets(secret_key, payload)

            meta = dict(self.store.get_setting("browser_shared_sessions", {}) or {})
            meta[clean_domain] = {
                "domain": clean_domain,
                "cookie_count": len(merged_records),
                "updated_at": now,
            }
            self.store.set_setting("browser_shared_sessions", meta)

        self.set_host_session(clean_domain, {
            "cookies": flat_cookies,
            "cf_clearance": flat_cookies.get("cf_clearance"),
            "user_agent": user_agent or None,
            "route_profile_id": "direct",
        }, ttl=86400.0)
        return {
            "domain": clean_domain,
            "cookie_count": shared_count,
            "reference": f"browser-session:{clean_domain}",
        }

    def get_browser_login_cookies(self, url: str) -> tuple[dict[str, str], str | None]:
        """Return keyring-saved cookies matching url's host/path/scheme plus saved user_agent."""
        from .explore_auth import ExploreAuth

        parsed = urlsplit(url or "")
        host = (parsed.hostname or "").lower()
        if not host:
            return {}, None
        req_path = parsed.path or "/"
        is_https = parsed.scheme.lower() == "https"
        labels = host.split(".")
        candidate_hosts: list[str] = []
        for idx in range(len(labels)):
            cand = ".".join(labels[idx:])
            if cand:
                candidate_hosts.append(cand)
        parent_suffixes = [cand for cand in candidate_hosts if "." in cand]
        try:
            shared_meta = self.store.get_setting("browser_shared_sessions", {}) or {}
        except Exception:
            shared_meta = {}
        sibling_hosts = [
            str(dom).lower().strip()
            for dom in (shared_meta.keys() if isinstance(shared_meta, dict) else [])
            if any(
                str(dom).lower().strip() == suf or str(dom).lower().strip().endswith("." + suf)
                for suf in parent_suffixes
            )
        ]
        lookup_order: list[str] = []
        for cand in sibling_hosts + list(reversed(candidate_hosts)):
            lookup = cand[4:] if cand.startswith("www.") else cand
            if lookup and lookup not in lookup_order:
                lookup_order.append(lookup)
        merged: dict[str, str] = {}
        saved_ua: str | None = None
        secrets_mgr = getattr(self, "secrets", None)
        if secrets_mgr is None:
            return {}, None
        for lookup in lookup_order:
            saved = secrets_mgr.get_provider_secrets(f"explore:{lookup}")
            if not saved:
                continue
            if saved.get("user_agent") and not saved_ua:
                saved_ua = str(saved["user_agent"])
            raw_cookies = str(saved.get("cookies") or "")
            if not raw_cookies:
                continue
            for rec in ExploreAuth(cookies=raw_cookies).parse_cookie_records():
                if not self._cookie_domain_matches(str(rec.get("domain") or ""), host, lookup):
                    continue
                cookie_path = str(rec.get("path") or "/")
                if cookie_path != "/" and not req_path.startswith(cookie_path):
                    continue
                if rec.get("secure") and not is_https:
                    continue
                merged[str(rec["name"])] = str(rec["value"])
        return merged, saved_ua

    def list_browser_login_sessions(self) -> list[dict[str, Any]]:
        meta = self.store.get_setting("browser_shared_sessions", {}) or {}
        if not isinstance(meta, dict):
            return []
        return sorted(
            [v for v in meta.values() if isinstance(v, dict) and v.get("domain")],
            key=lambda item: float(item.get("updated_at") or 0),
            reverse=True,
        )

    def clear_browser_login_session(self, domain: str) -> dict[str, Any]:
        from .explore_auth import domain_key

        clean_domain = str(domain or "").lower().strip()
        if not clean_domain:
            return {"cleared": False, "domain": ""}
        secret_key = domain_key(f"https://{clean_domain}/")
        existing = self.secrets.get_provider_secrets(secret_key)
        if existing:
            if existing.get("username") or existing.get("password"):
                existing.pop("cookies", None)
                existing.pop("user_agent", None)
                self.secrets.set_provider_secrets(secret_key, existing)
            else:
                self.secrets.delete_provider_secrets(secret_key)
        meta = dict(self.store.get_setting("browser_shared_sessions", {}) or {})
        meta.pop(clean_domain, None)
        self.store.set_setting("browser_shared_sessions", meta)
        self.clear_host_session(clean_domain)
        return {"cleared": True, "domain": clean_domain}


    @staticmethod
    def _validate_proxy_settings(settings: dict[str, dict[str, Any]]) -> None:
        network = settings.get("network", {})
        if not network.get("proxy"):
            return
        value = str(network.get("proxyAddr", "")).strip()
        if "://" not in value:
            value = f"http://{value}"
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or not parsed.port:
            raise ValueError("proxyAddr must be a host:port or http(s)://host:port address")

    def _canonicalize_route_settings(self, settings: dict[str, dict[str, Any]], changes: dict[str, Any]) -> None:
        routes = settings.get("routes", {})
        route_profiles = self.routes.profiles()
        labels = {"Direct": "direct", "SOCKS5": "socks5", "HTTP Proxy": "http_proxy",
                  "System VPN": "system_vpn", "WireGuard": "wireguard"}
        canonical_kinds = set(labels.values())
        if "routes" in changes and "routeType" in changes["routes"]:
            raw_route = str(routes.get("routeType"))
            kind = raw_route if raw_route in canonical_kinds else labels.get(raw_route)
            profile = next((item for item in route_profiles if item.get("kind") == kind and item.get("enabled", True)), None)
            if profile is None:
                raise ValueError(f"no enabled {routes.get('routeType')} route profile is configured")
            routes["activeLocation"] = profile["id"]
        if "routes" in changes and "activeLocation" in changes["routes"]:
            profile = next((item for item in route_profiles if item.get("id") == routes.get("activeLocation")), None)
            if profile is None:
                raise ValueError("active route profile is not configured")
            routes["routeType"] = next((label for label, kind in labels.items() if kind == profile.get("kind")), "Direct")

    def _apply_runtime_settings(self, settings: dict[str, dict[str, Any]], changed: list[str]) -> None:
        general, network = settings["general"], settings["network"]
        self.resources.policy.max_active_tasks = int(general.get("maxConcurrent", _DEFAULT_MAX_CONCURRENT))
        self.resources.policy.provider_limits["generic"] = self.resources.policy.max_active_tasks
        self.storage_concurrency.set_default_limit(self.resources.policy.max_active_tasks)
        self.resources.policy.max_retries = int(general.get("retryCount", 3)) if general.get("retryFailed", True) else 0
        self.resources.policy.max_segments_per_file = int(network.get("connectionsPerFile", 8))
        self.resources.policy.request_timeout_seconds = int(network.get("timeoutSeconds", 30))
        self.rust_backend.max_segments = self.resources.policy.max_segments_per_file
        self.rust_backend.max_retries = self.resources.policy.max_retries
        if self._scheduler and "general.maxConcurrent" in changed:
            asyncio.run_coroutine_threadsafe(
                self._scheduler.set_workers(self.resources.policy.max_active_tasks), self._loop
            ).result(timeout=5)
        if any(key in changed for key in ("network.speedLimit", "network.speedLimitVal")):
            enabled = bool(network.get("speedLimit", False))
            rate = normalize_bandwidth_rate(network.get("speedLimitVal", 0) if enabled else 0,
                                            unit="mebibytes_per_second")
            asyncio.run_coroutine_threadsafe(self.resources.set_bandwidth_rate(rate), self._loop).result(timeout=5)
            self.rust_backend.bandwidth_rate = rate
            self.store.set_setting("bandwidth_rate_override", rate)
        if any(key.startswith("network.adblock") for key in changed):
            self._refresh_filter_lists_if_due()
        if any(key.startswith("network.proxy") for key in changed):
            self._sync_proxy_route(network)
        if any(key.startswith("captcha.") for key in changed):
            self._apply_captcha_preferences(settings["captcha"])
        if not self._managed_by_rust and "general.clickNLoad" in changed:
            if bool(general.get("clickNLoad", False)):
                self._ensure_cnl_server().start()
            elif self._cnl_server_instance is not None:
                self._cnl_server_instance.stop()

    def _restore_proxy_route(self) -> None:
        """Apply a proxy that was switched on but never activated, or block; never go direct.

        Versions up to 0.4.2 could store the setting while the engine was asleep.
        """
        settings = self._ui_settings()
        active = str(self.store.get_setting("active_route_profile", "direct") or "direct")
        if settings["network"].get("proxy") and active in {"direct", "settings-proxy"}:
            try:
                self._validate_proxy_settings(settings)
                self._sync_proxy_route(settings["network"])
                return
            except ValueError as exc:
                self.store.delete_route_profile("settings-proxy")
                self.store.set_setting("active_route_profile", "settings-proxy")
                telemetry_bus.record(
                    level="WARN", subsystem="engine:route_http",
                    message=f"[PROXY_SETTING_INVALID] The proxy is on but unusable, so requests are blocked: {exc}",
                    context={}, tier="engine",
                )
        self._sync_active_route()

    def _sync_proxy_route(self, network: dict[str, Any]) -> None:
        enabled = bool(network.get("proxy", False))
        if enabled:
            endpoint = str(network.get("proxyAddr", "")).strip()
            if "://" not in endpoint:
                endpoint = f"http://{endpoint}"
            self.routes.save({"id": "settings-proxy", "kind": "http_proxy", "endpoint": endpoint, "enabled": True})
            self.store.set_setting("active_route_profile", "settings-proxy")
        elif self.store.get_setting("active_route_profile") == "settings-proxy":
            self.store.set_setting("active_route_profile", "direct")
        self._sync_active_route()

    def _own_express_region(self) -> str | None:
        """The ExpressVPN location MossDL connected; the app remembers it when it runs this engine."""
        if self._managed_by_rust:
            return self.tunnels.vpn_started()
        return getattr(self, "_express_region", None)

    def _remember_express_region(self, region: str | None) -> None:
        if self._managed_by_rust:
            self.tunnels.vpn_started(region)
        else:
            self._express_region = region

    def _vpn_required(self) -> bool:
        """The user turned off going without the VPN (vpn_guard)."""
        return self.vpn_guard.holding()

    def _bind_route_of(self, task: DownloadTask | None) -> None:
        """Solve on the download's own route; an RPC thread would use the app-wide one."""
        if task is not None:
            route_profile = self._usable_route_profile(task.route_profile_id)
            route_http.bind_task_route(route_http.proxy_url_for(route_profile), route_profile["id"])

    def _usable_route_profile(self, profile_id: str | None) -> dict[str, Any]:
        """A route profile ready to use: credentials resolved for this call only,
        and a WireGuard route's tunnel started in the core."""
        route_profile = next((profile for profile in self.routes.profiles()
                              if profile["id"] == (profile_id or "direct")), None)
        if route_profile is None:
            raise ValueError(f"route profile {profile_id!r} is no longer configured")
        if route_profile.get("credential_ref") and route_profile.get("kind") in {"http_proxy", "socks5", "docker_socks5"}:
            from .routes import with_proxy_credentials
            route_profile = {**route_profile, "endpoint": with_proxy_credentials(
                str(route_profile.get("endpoint") or ""), self.secrets.resolve_operation(route_profile["credential_ref"]))}
        if TunnelSupervisor.uses_core(route_profile):
            route_profile = {**route_profile, "local_proxy": self.tunnels.ensure(route_profile)}
        return route_profile

    def _sync_active_route(self) -> None:
        """Point crawls, favicons and resolvers at the active route, or block them."""
        profile_id = str(self.store.get_setting("active_route_profile", "direct") or "direct")
        raw = next((p for p in self.routes.profiles() if p["id"] == profile_id), None)
        self._retain_tunnels(profile_id)
        if raw is not None and TunnelSupervisor.uses_core(raw):
            # The first handshake takes a moment; until it completes, requests
            # wait on "connecting" rather than going out direct.
            route_http.set_active_route(profile_id, None, error="connecting the WireGuard tunnel")
            spawn_thread_with_context(self._connect_active_tunnel, args=(profile_id,),
                                      daemon=True, name="tunnel-connect")
            return
        try:
            route_http.set_active_route(profile_id, route_http.proxy_url_for(self._usable_route_profile(profile_id)))
        except Exception as exc:  # an unusable route blocks requests; it never falls back to direct
            route_http.set_active_route(profile_id, None, error=str(exc))

    def _resume_after_answer(self, task: DownloadTask, challenge: Any, solution: dict[str, Any]) -> None:
        """Resume the one task an answer belongs to, carrying it to the site.

        Nothing is shared yet: siblings get clearance only once the site accepts
        the answer (_share_verified_clearance), and never its token or URLs."""
        if task_stops.drop_answer(self, task.id, challenge):
            return
        leader = self.store.get(task.id) or task
        leader.user_challenge = {**(leader.user_challenge or {}), "challenge_id": challenge.id if challenge else None,
                                 "verifying": True, "solver_active": False,
                                 "generation": challenge_lifecycle.generation_of(challenge) if challenge else None}
        self.store.save(leader)
        if leader.state not in _ACTIVATABLE_TASK_STATES:
            # The solver landed while a resolve is still running; that resolve carries on.
            self._log_task(leader, "debug", "captcha", f"[SOLVE_RESUME_SKIPPED] answer arrived in state '{leader.state}'",
                           {"state": leader.state})
            return
        token_val = solution_token(solution) or str(solution.get("text") or "")
        secrets = {"captcha_solution": solution, "turnstile_token": token_val, "cf-turnstile-response": token_val}
        for key in ("cf_clearance", "cookies", "user_agent", "direct_url"):
            if solution.get(key):
                secrets[key] = solution[key]
        self.dispatch("resume_task", {"id": leader.id, "secrets": secrets})

    def _settle_task_challenge(self, task: DownloadTask, accepted: bool, evidence: str) -> None:
        """The resumed task's outcome is the site's verdict on the answer it carried."""
        pending = task.user_challenge if isinstance(task.user_challenge, dict) else {}
        if not pending.get("verifying") or not pending.get("challenge_id"):
            return
        verifier = self.captcha.verifier
        (verifier.accept if accepted else verifier.reject)(str(pending["challenge_id"]), evidence)
        task.user_challenge = {**pending, "verifying": False, "verified": accepted}
        self.store.save(task)

    def _share_verified_clearance(self, challenge: Any) -> None:
        """An accepted answer's reusable clearance goes to siblings on the same host
        and route only; tokens, URLs and form state stay with the task that earned them."""
        from .challenge_artifacts import shareable_session
        task = self.store.get(challenge.task_id) if challenge.task_id else None
        if task is None:
            return
        host = (urlsplit(task.source_url).hostname or (challenge.params or {}).get("host") or "").lower()
        session = {k: v for k, v in shareable_session(challenge.solution).items() if v}
        if not host or not session.get("cookies"):
            return
        route_id = task.route_profile_id or "direct"
        self.set_host_session(host, {**session, "route_profile_id": route_id})
        for sibling in self.store.list():
            if sibling.id == task.id or sibling.state != "needs_user" or sibling.user_action not in {"turnstile", "captcha"}:
                continue
            if (urlsplit(sibling.source_url).hostname or "").lower() != host or (sibling.route_profile_id or "direct") != route_id:
                continue
            # Never yank a sibling that is actively solving its own per-file
            # Turnstile challenge, waiting on a provider continuation, or requires
            # a per-file Turnstile widget (site_key): a shared cf_clearance cookie
            # alone cannot satisfy a per-file Turnstile token.
            sib_uc = sibling.user_challenge if isinstance(sibling.user_challenge, dict) else {}
            if (
                sib_uc.get("solver_active")
                or sib_uc.get("provider_resume")
                or sibling.id in self._provider_continuations
                or (sibling.user_action == "turnstile" and bool(sib_uc.get("site_key")))
            ):
                continue
            # Queued again, it picks the clearance up from the host session when dispatched.
            sibling.user_action = None
            self.store.save(sibling)
            self._transition(sibling, "queued", "TaskQueued", "Resumed with clearance another download earned")

    def _quarantine_clearance(self, challenge: Any) -> None:
        """A rejected answer's clearance is not trusted again, here or in the HTTP cache."""
        from .http_client import clearance_cache
        task = self.store.get(challenge.task_id) if challenge.task_id else None
        host = (urlsplit(task.source_url).hostname if task else "") or (challenge.params or {}).get("host") or ""
        if host:
            self.clear_host_session(host.lower())
            clearance_cache.quarantine(host.lower())

    def _mullvad_account(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Native VPN provider account sign-in, server refresh, and sign-out."""
        from . import vpn_providers
        provider = str(params.get("provider") or "mullvad").strip().lower()
        if provider not in vpn_providers.SUPPORTED_ACCOUNT_PROVIDERS:
            raise ValueError(f"native sign-in is not supported for provider {provider!r}")
        existing = [p for p in self.routes.profiles() if p["id"].startswith(f"wg-{provider}-")
                    and p.get("peer_public_key") and p.get("credential_ref")]
        ref = existing[0]["credential_ref"] if existing else None
        if method == "provider_account_logout":
            existing_ids = {p["id"] for p in existing}
            active_id = str(self.store.get_setting("active_route_profile", "direct") or "direct")
            if active_id in existing_ids or route_http._active.profile_id in existing_ids:
                self.store.set_setting("active_route_profile", "direct")
                route_http.set_active_route("direct", None)
            for profile in existing:
                self.tunnels.stop(profile["id"])
            if ref:
                device_text = self.secrets.resolve_operation(ref)
                if device_text:
                    try:
                        vpn_providers.unregister(provider, json.loads(device_text))
                    except Exception as exc:
                        telemetry_bus.record(
                            level="WARN", subsystem=f"engine:{provider}", tier="engine",
                            message=f"{provider} device unregister failed during sign-out (continuing local cleanup): {exc}",
                            context={"provider": provider},
                        )
            for profile in existing:
                self.routes.delete(profile["id"])
            if ref:
                self.secrets.delete(ref)
            self._sync_active_route()
            return {"removed": len(existing)}
        if method == "provider_account_login":
            old_ref = ref
            if old_ref:
                old_text = self.secrets.resolve_operation(old_ref)
                if old_text:
                    try:
                        vpn_providers.unregister(provider, json.loads(old_text))
                    except Exception as exc:
                        telemetry_bus.record(
                            level="WARN", subsystem=f"engine:{provider}", tier="engine",
                            message=f"Previous {provider} device unregister failed before re-login: {exc}",
                            context={"provider": provider},
                        )
            device = vpn_providers.register(provider, params)
            ref = self.secrets.put(json.dumps(device), kind="wireguard_device")
            if old_ref and old_ref != ref:
                self.secrets.delete(old_ref)
        elif not ref:
            raise ValueError(f"not signed in to {provider}")
        else:
            device = json.loads(self.secrets.resolve_operation(ref) or "{}")
        fresh = vpn_providers.fetch_routes(provider, device, ref)
        for route in fresh:
            self.routes.save(route)
        fresh_ids = {route["id"] for route in fresh}
        for profile in existing:
            if profile["id"] not in fresh_ids:
                self.routes.delete(profile["id"])
            self.tunnels.stop(profile["id"])
        self._sync_active_route()
        saved_device = json.loads(self.secrets.resolve_operation(ref) or "{}")
        return {"locations": len(fresh), "device_name": saved_device.get("device_name")}

    def _connect_active_tunnel(self, profile_id: str) -> None:
        try:
            proxy, error = route_http.proxy_url_for(self._usable_route_profile(profile_id)), None
        except Exception as exc:
            proxy, error = None, str(exc)
        # The user may have picked another route while this one was connecting.
        active_id = str(self.store.get_setting("active_route_profile", "direct") or "direct")
        if active_id == profile_id:
            route_http.set_active_route(profile_id, proxy, error=error)
        else:
            # Tear down the newly finished tunnel if no running task needs it.
            self._retain_tunnels(active_id)

    def _retain_tunnels(self, active_id: str) -> None:
        """Stop tunnels that neither the active route nor a running task uses."""
        keep = {active_id}
        for task_id in list(getattr(self, "_controls", {})):  # none yet during startup
            task = self.store.get(task_id)
            if task is not None and task.route_profile_id:
                keep.add(task.route_profile_id)
        self.tunnels.retain(keep)

    def _apply_captcha_preferences(self, captcha: dict[str, Any]) -> None:
        self.store.set_setting("captcha_ui_preferences", dict(captcha))
        config = {"solvers": [
            {"id": "audio_speech", "enabled": bool(captcha.get("captchaAudio", True))},
            {"id": "flaresolverr", "enabled": bool(captcha.get("captchaFlare", False))},
            {"id": "twocaptcha", "enabled": bool(captcha.get("captcha2captcha", False))},
        ], "sound_enabled": bool(captcha.get("captchaSound", False)),
            "auto_skip_timeout": bool(captcha.get("captchaAutoSkip", True)),
            "auto_open_browser": bool(captcha.get("captchaAutoOpenManual", True))}
        self.captcha.set_config(config)

    def _task_public(self, task: DownloadTask) -> dict[str, Any]:
        payload = task.to_dict()
        live = self._live_progress.get(task.id)
        if live and payload.get("state") in {"downloading", "preflight", "retrying"}:
            payload.update(live)
        wait = self._queue_waits.get(task.id)
        if wait and payload.get("state") == "queued":
            payload["queue_wait"] = dict(wait)
        return payload

    def _ui_snapshot(
        self,
        sections: list[str] | None = None,
        known_revisions: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        all_sections = (
            "tasks", "linkgrabber", "queues", "accounts", "routes", "providers",
            "captcha_pending", "bandwidth", "notifications", "capabilities",
            "transfer_canary", "health", "settings",
        )
        requested = [s for s in sections if s in all_sections] if sections else list(all_sections)
        known = known_revisions if isinstance(known_revisions, dict) else {}
        settings_rev = int(self.store.get_setting("ui_settings_revision", 0) or 0)
        db_ver = (
            self.store.sync_external_revisions()
            if hasattr(self.store, "sync_external_revisions")
            else (self.store.db_data_version() if hasattr(self.store, "db_data_version") else 0)
        )

        result: dict[str, Any] = {"revision": settings_rev}
        section_revisions: dict[str, str | int] = {}
        unchanged: list[str] = []

        def _check_static_section(name: str, rev: str | int, builder: Any) -> None:
            section_revisions[name] = rev
            if known.get(name) == rev:
                unchanged.append(name)
                return
            result[name] = builder()

        def _check_hashed_section(name: str, builder: Any) -> None:
            data = builder()
            digest = hashlib.blake2b(
                json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8"),
                digest_size=8,
            ).hexdigest()
            section_revisions[name] = digest
            if known.get(name) == digest:
                unchanged.append(name)
                return
            result[name] = data

        for sec in requested:
            if sec == "tasks":
                tasks_rev = f"{self._run_id}:{getattr(self.store, 'tasks_revision', 0)}:{self._live_progress_rev}"
                _check_static_section("tasks", tasks_rev, lambda: [self._task_public(task) for task in self.store.list()])
            elif sec == "linkgrabber":
                links_rev = f"{self._run_id}:{getattr(self.store, 'links_revision', 0)}"
                _check_static_section("linkgrabber", links_rev, self.store.list_links)
            elif sec == "settings":
                _check_static_section("settings", f"{settings_rev}:{db_ver}", self._ui_settings)
            elif sec == "captcha_pending":
                pending = self.captcha.list_pending_challenges()
                cap_rev = hashlib.blake2b(
                    json.dumps(
                        [(c.get("id"), c.get("status"), c.get("lifecycle"),
                          (c.get("params") or {}).get("coordinator_state")) for c in pending],
                        separators=(",", ":"),
                    ).encode("utf-8"),
                    digest_size=8,
                ).hexdigest() if pending else "empty"
                section_revisions["captcha_pending"] = cap_rev
                if known.get("captcha_pending") == cap_rev:
                    unchanged.append("captcha_pending")
                else:
                    result["captcha_pending"] = pending
            elif sec == "routes":
                _check_hashed_section("routes", self.routes.profiles)
            elif sec == "providers":
                _check_hashed_section("providers", self.plugins.provider_catalog)
            elif sec == "queues":
                result["queues"] = self.store.list_queues()
            elif sec == "accounts":
                result["accounts"] = [self._account_public(item) for item in self.store.list_accounts()]
            elif sec == "bandwidth":
                result["bandwidth"] = self.store.list_bandwidth_profiles()
            elif sec == "notifications":
                result["notifications"] = [
                    {**item, "endpoint": _redact_diagnostic(item.get("endpoint"))}
                    for item in self.store.list_notification_sinks()
                ]
            elif sec == "capabilities":
                result["capabilities"] = self._backend_capability_snapshot()
            elif sec == "transfer_canary":
                result["transfer_canary"] = self._canary_status()
            elif sec == "health":
                result["health"] = {
                    "ok": True,
                    "engine_paused": self._engine_paused,
                    "active_tasks": sum(1 for future in self._futures.values() if not future.done()),
                    "plugins": self.plugins.list_health(),
                    "provider_health": self.health_monitor.snapshots(),
                    "cnl": self._cnl_status(),
                }

        if section_revisions:
            result["section_revisions"] = section_revisions
        if unchanged:
            result["unchanged_sections"] = unchanged
        return result

    def _transfer_backends(self) -> dict[str, Any]:
        return {
            "rust": self.rust_backend,
        }

    def _backend_capability_snapshot(self) -> dict[str, dict[str, Any]]:
        return capability_snapshot(self._transfer_backends())

    @staticmethod
    def _default_canary_policy() -> dict[str, Any]:
        return {
            "enabled": False,
            "scope": "operation",
            "fallback_backend": "custom",
            "failure_classes": sorted(_CANARY_DEFAULT_FAILURE_CLASSES),
            "disabled_until": None,
            "reason": None,
        }

    def _normalize_canary_policy(self, raw: Any = None) -> dict[str, Any]:
        policy = self._default_canary_policy()
        if isinstance(raw, dict):
            policy.update({key: raw[key] for key in policy if key in raw})
        policy["enabled"] = bool(policy["enabled"])
        policy["scope"] = str(policy["scope"]).strip().lower()
        if policy["scope"] not in _CANARY_SCOPES:
            raise ValueError("canary scope must be operation, session, or global")
        policy["fallback_backend"] = str(policy["fallback_backend"]).strip().lower()
        if policy["fallback_backend"] not in _CANARY_BACKENDS:
            raise ValueError("canary fallback_backend must be custom or rust")
        classes = policy.get("failure_classes", [])
        if isinstance(classes, str):
            classes = [classes]
        if not isinstance(classes, (list, tuple, set)):
            raise ValueError("canary failure_classes must be a list")
        policy["failure_classes"] = sorted({str(value).strip().lower() for value in classes if str(value).strip()})
        if not policy["failure_classes"]:
            policy["failure_classes"] = sorted(_CANARY_DEFAULT_FAILURE_CLASSES)
        disabled_until = policy.get("disabled_until")
        if disabled_until is None or disabled_until == "":
            policy["disabled_until"] = None
        else:
            try:
                policy["disabled_until"] = float(disabled_until)
            except (TypeError, ValueError):
                raise ValueError("canary disabled_until must be a timestamp or null") from None
        policy["reason"] = _redact_diagnostic(policy.get("reason")) if policy.get("reason") else None
        return policy

    def _initialize_canary_policy(self) -> None:
        """Create the durable contract and clear session-only runtime state."""
        raw = self.store.get_setting(_CANARY_SETTING)
        policy = self._normalize_canary_policy(raw)
        if raw is None or policy != raw:
            self.store.set_setting(_CANARY_SETTING, policy)
        if policy["scope"] == "session" and policy["disabled_until"] is not None:
            policy["disabled_until"] = None
            policy["reason"] = None
            self.store.set_setting(_CANARY_SETTING, policy)

    def _canary_policy(self) -> dict[str, Any]:
        policy = self._normalize_canary_policy(self.store.get_setting(_CANARY_SETTING))
        if policy["disabled_until"] is not None and policy["disabled_until"] <= time.time():
            policy["disabled_until"] = None
            policy["reason"] = None
            self.store.set_setting(_CANARY_SETTING, policy)
        return policy

    def _canary_status(self) -> dict[str, Any]:
        policy = self._canary_policy()
        operations = {
            task_id: {key: value for key, value in state.items() if key != "task_id"}
            for task_id, state in self._canary_operations.items()
        }
        return {**policy, "active_operations": operations}

    def _update_canary_policy(self, changes: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(changes, dict):
            raise ValueError("canary policy must be an object")
        current = self._canary_policy()
        requested_scope = str(changes.get("scope", current["scope"])).strip().lower()
        if requested_scope not in {"operation", "session", "global"}:
            raise ValueError("canary scope must be operation, session, or global")
        if requested_scope != current["scope"] and requested_scope != "operation" \
                and not bool(changes.get("authorize_broader_scope", False)):
            raise ValueError("session/global canary scope requires authorize_broader_scope=true")
        merged = {**current, **{key: value for key, value in changes.items()
                                if key in {"enabled", "scope", "fallback_backend", "failure_classes",
                                           "disabled_until", "reason"}}}
        policy = self._normalize_canary_policy(merged)
        if not policy["enabled"]:
            policy["disabled_until"] = None
            policy["reason"] = None
        self.store.set_setting(_CANARY_SETTING, policy)
        return self._canary_status()

    def _reset_canary_policy(self) -> dict[str, Any]:
        policy = self._canary_policy()
        policy["disabled_until"] = None
        policy["reason"] = None
        self.store.set_setting(_CANARY_SETTING, policy)
        self._canary_operations.clear()
        return self._canary_status()

    def _canary_backend_override(self, task_id: str, requested_backend: str | None) -> tuple[str | None, str | None]:
        if requested_backend is not None:
            return requested_backend, None
        policy = self._canary_policy()
        disabled = self._canary_operations.get(task_id) if policy["scope"] == "operation" else None
        if disabled is None and policy["scope"] in {"session", "global"} and policy["disabled_until"]:
            disabled = policy
        if not policy["enabled"] or disabled is None:
            return requested_backend, None
        return policy["fallback_backend"], f"canary disabled: {disabled.get('reason') or 'classified failure'}"

    def _record_canary_failure(self, task_id: str, backend: str, failure_class: Any,
                               error: str) -> dict[str, Any] | None:
        policy = self._canary_policy()
        if not policy["enabled"] or backend == policy["fallback_backend"]:
            return None
        value = getattr(failure_class, "value", str(failure_class)).lower()
        if value not in set(policy["failure_classes"]):
            return None
        state = {
            "task_id": task_id,
            "backend": backend,
            "fallback_backend": policy["fallback_backend"],
            "failure_class": value,
            "reason": _redact_diagnostic(str(error)),
            "disabled_until": time.time() + 300.0,
        }
        if policy["scope"] == "operation":
            self._canary_operations[task_id] = state
        else:
            policy["disabled_until"] = state["disabled_until"]
            policy["reason"] = state["reason"]
            self.store.set_setting(_CANARY_SETTING, policy)
        self.events.emit("BackendCanaryDisabled", task_id, {
            "backend": backend,
            "fallback_backend": policy["fallback_backend"],
            "scope": policy["scope"],
            "failure_class": value,
            "reason": state["reason"],
            "disabled_until": state["disabled_until"],
        })
        return state

    def _clear_canary_operation(self, task_id: str) -> None:
        self._canary_operations.pop(task_id, None)

    def _check_task_revision(self, task_id: str, expected_revision: Any = None):
        task = self.store.get(task_id)
        if not task:
            raise KeyError("task not found")
        if expected_revision is not None and int(task.revision) != int(expected_revision):
            raise RevisionConflict(f"task revision conflict: expected {expected_revision}, got {task.revision}")
        return task

    @staticmethod
    def _assert_task_not_terminal(task: DownloadTask) -> None:
        if task.state in _TERMINAL_TASK_STATES:
            raise ValueError(f"terminal download state {task.state} cannot be changed; retry a failed download or add it again")

    @classmethod
    def _assert_task_can_activate(cls, task: DownloadTask) -> None:
        if task.state in _TERMINAL_TASK_STATES:
            raise ValueError(f"{task.state} downloads cannot be started or resumed; retry a failed download or add it again")
        if task.state not in _ACTIVATABLE_TASK_STATES:
            raise ValueError(f"downloads in state {task.state} cannot be started or resumed")

    @staticmethod
    def _window_matches(window: dict[str, Any], minutes: int) -> bool:
        try:
            start, end = int(window["start_minute"]), int(window["end_minute"])
        except (KeyError, TypeError, ValueError):
            return False
        return start <= minutes < end if start <= end else minutes >= start or minutes < end

    @staticmethod
    def _capture_origin(params: dict[str, Any]) -> tuple[str, str]:
        origin = params.get("origin") if isinstance(params.get("origin"), dict) else {}
        extension_origin = str(origin.get("extension_origin") or params.get("extension_origin") or "").strip()
        page_origin = str(origin.get("page_origin") or params.get("page_origin") or "").strip()
        return extension_origin, page_origin

    def _validate_capture_admission(self, params: dict[str, Any]) -> tuple[str, str, str | None]:
        extension_origin, page_origin = self._capture_origin(params)
        extension = urlsplit(extension_origin)
        page = urlsplit(page_origin)
        if extension.scheme not in _CAPTURE_EXTENSION_SCHEMES or not extension.netloc or extension.path not in {"", "/"}:
            raise ValueError("capture extension origin is not admitted")
        if page.scheme not in _CAPTURE_PAGE_SCHEMES or not page.hostname or page.path not in {"", "/"}:
            raise ValueError("capture page origin is not admitted")
        page_value = params.get("page") if isinstance(params.get("page"), dict) else {}
        page_url = str(page_value.get("url") or params.get("page_url") or "")
        if not page_url:
            raise ValueError("capture page URL is required")
        parsed_page_url = urlsplit(page_url)
        if parsed_page_url.scheme not in _CAPTURE_PAGE_SCHEMES or (parsed_page_url.hostname or "").lower() != (page.hostname or "").lower():
            raise ValueError("capture page URL does not match its admitted origin")
        session_ref = str(params.get("session_ref") or "").strip()
        if not session_ref:
            raise ValueError("capture session reference is required")
        session = self.session_broker.status(session_ref)
        if not session or session.get("state") != "active":
            raise ValueError("capture session reference is expired or unknown")
        candidates = params.get("candidates")
        if not isinstance(candidates, list) or not candidates or len(candidates) > _CAPTURE_MAX_CANDIDATES:
            raise ValueError("capture candidate batch is invalid or too large")
        for candidate in candidates:
            if not isinstance(candidate, dict):
                raise ValueError("capture candidates must be objects")
            headers = candidate.get("headers", {})
            if not isinstance(headers, dict) or len(headers) > _CAPTURE_MAX_HEADER_COUNT:
                raise ValueError("capture headers are invalid or too large")
            if sum(len(str(key).encode("utf-8")) + len(str(value).encode("utf-8")) for key, value in headers.items()) > _CAPTURE_MAX_HEADER_BYTES:
                raise ValueError("capture headers exceed the size limit")
        return extension_origin, page_origin, session_ref

    def _handle_browser_bridge_frame(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle a browser-capture/1 frame forwarded by the Rust shell bridge."""
        from .browser_bridge import NativeProtocolSession

        conn_id = str(params.get("connection_id") or "").strip()
        if not conn_id:
            raise ValueError("connection_id is required")
        if params.get("close"):
            session = self._browser_bridge_sessions.pop(conn_id, None)
            if session is not None:
                session.close()
            return {"closed": True}

        session = self._browser_bridge_sessions.get(conn_id)
        if session is None:
            hello = params.get("hello")
            if not isinstance(hello, dict):
                raise ValueError("hello envelope is required to initialize browser bridge session")
            if len(self._browser_bridge_sessions) >= 128:
                oldest = next(iter(self._browser_bridge_sessions))
                self._browser_bridge_sessions.pop(oldest).close()
            session = NativeProtocolSession(self.dispatch, connection_id=conn_id)
            try:
                session.handle(hello)
            except Exception as exc:
                session.close()
                return session.error(exc, hello)
            self._browser_bridge_sessions[conn_id] = session

        message = params.get("message")
        if not isinstance(message, dict):
            raise ValueError("message object is required")
        try:
            return session.handle(message)
        except Exception as exc:
            return session.error(exc, message)

    def _capture_batch(self, params: dict[str, Any]) -> dict[str, Any]:
        from .browser_bridge import PROTOCOL_VERSION

        if params.get("version") != PROTOCOL_VERSION or params.get("type") != "candidate_batch":
            raise ValueError("unsupported browser capture protocol version")
        batch_id, request_id = str(params.get("batch_id") or "").strip(), str(params.get("request_id") or "").strip()
        if not batch_id or not request_id:
            raise ValueError("capture batch_id and request_id are required")
        existing = self.store.get_capture_batch(batch_id=batch_id) or self.store.get_capture_batch(request_id=request_id)
        if existing:
            if existing["batch_id"] != batch_id or existing["request_id"] != request_id:
                raise ValueError("capture batch identity was reused with different request data")
            extension_origin, page_origin = self._capture_origin(params)
            if extension_origin != existing["extension_origin"] or page_origin != existing["page_origin"]:
                raise ValueError("capture batch origin does not match the admitted batch")
            if str(params.get("session_ref") or "") != str(existing.get("session_ref") or ""):
                raise ValueError("capture batch session does not match the admitted batch")
            return {"batch": existing, "replayed": True}
        extension_origin, page_origin, session_ref = self._validate_capture_admission(params)
        page = params.get("page") if isinstance(params.get("page"), dict) else {}
        page_url = str(page.get("url") or params.get("page_url") or "") or None
        values = []
        raw_urls_by_redacted: dict[str, str] = {}
        for raw in list(params.get("candidates") or []):
            if not isinstance(raw, dict):
                raise ValueError("capture candidates must be objects")
            raw_url = str(raw.get("url") or "").strip()
            if raw_url:
                red_key = redacted_url(strip_tracking_params(raw_url))
                if raw_url != red_key and red_key not in raw_urls_by_redacted:
                    raw_urls_by_redacted[red_key] = raw_url
            values.append({**raw, "page_url": page_url, "page_origin": page_origin,
                           "session_ref": session_ref, "request_id": raw.get("request_id") or request_id})
        ranked = rank_candidates(values, page_url=page_url, limit=min(128, len(values) or 1))
        if not ranked:
            raise ValueError("browser capture did not contain a usable candidate")
        candidates = []
        for candidate in ranked:
            public = public_candidate(candidate)
            public["candidate_id"] = hashlib.sha256(
                f"{batch_id}:{public.get('source_fingerprint') or public.get('url')}".encode("utf-8")
            ).hexdigest()[:24]
            live_raw = raw_urls_by_redacted.get(str(public.get("url") or ""))
            if live_raw:
                self._remember_live_url(self._live_capture_urls, (batch_id, public["candidate_id"]), live_raw, 1024)
            candidates.append(public)
        batch = CaptureBatch(batch_id=batch_id, request_id=request_id, protocol_version=PROTOCOL_VERSION,
                             extension_origin=extension_origin, page_origin=page_origin, page_url=page_url,
                             session_ref=session_ref,
                             candidates=candidates, acknowledged=True)
        saved = self.store.save_capture_batch(batch)
        self.events.emit("CaptureBatchReceived", None, {"batch_id": batch_id, "request_id": request_id,
                                                         "candidate_count": len(candidates), "state": saved["state"]},
                         f"capture-batch:{batch_id}")
        return {"batch": saved, "replayed": False}

    def _capture_import(self, params: dict[str, Any]) -> dict[str, Any]:
        batch_id = str(params.get("batch_id") or "")
        batch = self.store.get_capture_batch(batch_id=batch_id)
        if not batch:
            raise KeyError("capture batch not found")
        candidates = batch.get("candidates") or []
        candidate_id = params.get("candidate_id")
        index = params.get("candidate_index", 0)
        if candidate_id is not None:
            selected = next((item for item in candidates if item.get("candidate_id") == candidate_id), None)
        else:
            try:
                selected = candidates[int(index)]
            except (IndexError, TypeError, ValueError):
                selected = None
        if not selected:
            raise KeyError("capture candidate not found")
        add_anyway = bool(params.get("add_anyway")) or str(params.get("duplicate_strategy", "skip")) == "add_anyway"
        task_params = {"url": selected["url"], "destination": params.get("destination"),
                       "display_name": selected.get("filename"), "priority": params.get("priority", 0),
                       "queue_id": params.get("queue_id", "default"), "category": params.get("category"),
                       "duplicate_strategy": "rename" if add_anyway else params.get("duplicate_strategy", "skip"),
                       "add_anyway": add_anyway,
                       **({"idempotency_key": params["idempotency_key"]} if params.get("idempotency_key") else {}),
                       "request_headers": selected.get("headers", {}), "referrer": selected.get("referrer"),
                       "browser_context": {"capture_source": "browser", "batch_id": batch_id,
                                           "candidate_id": selected.get("candidate_id"), "page_url": batch.get("page_url"),
                                           "page_origin": batch.get("page_origin"), "session_ref": batch.get("session_ref")}}
        task = self.dispatch("add_task", task_params)
        if known := task.get("duplicate"):
            self.store.update_capture_batch(batch_id, state="duplicate")
            return {"status": "duplicate", "existing_task_id": known["existing_task_id"], "task": task,
                    "batch_id": batch_id, "candidate_id": selected.get("candidate_id"), "add_anyway_available": True}
        live_url = self._live_capture_urls.get((batch_id, str(selected.get("candidate_id") or "")))
        if live_url:
            self._remember_live_url(self._live_task_urls, task["id"], live_url, 512)
        imported = list(batch.get("imported_task_ids") or []) + [task["id"]]
        self.store.update_capture_batch(batch_id, state="imported", imported_task_ids=imported)
        return {"status": "imported", "task": task, "batch_id": batch_id,
                "candidate_id": selected.get("candidate_id"),
                "existing_task_id": None, "add_anyway": add_anyway}

    def _helper_supervisor_instance(self) -> HelperSupervisor:
        if self._helper_supervisor is None:
            catalog = self.store.get_setting("helper_catalog", [])
            self._helper_supervisor = HelperSupervisor(
                catalog,
                secret_manager=self.secrets,
                resource_manager=self.resources,
                event_publisher=self.events,
                max_active=1,
            )
        return self._helper_supervisor

    def _helper_invoke(self, params: dict[str, Any]) -> dict[str, Any]:
        helper_id = str(params.get("helper_id") or "")
        operation = str(params.get("operation") or "")
        host = _normalize_input_url(params.get("url") or params.get("host") or "")
        operation_id = str(params.get("operation_id") or uuid4())
        job = make_job("helper", [{"operation": operation, "helper_id": helper_id}], operation_id)
        self.store.save_workflow(job)
        workflow_transition(job, "running")
        self.store.save_workflow(job)
        cancel_event = threading.Event()
        self._helper_controls[operation_id] = cancel_event
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._helper_supervisor_instance().run_async(
                    helper_id, operation, host, params.get("params") or {},
                    credential_ref=params.get("credential_ref"), cancel_event=cancel_event,
                    task_id=operation_id, version=params.get("version")),
                self._loop,
            )
            outcome = future.result(timeout=float(params.get("timeout_seconds", 45)) + 5)
            if outcome.status == "completed":
                workflow_transition(job, "completed")
            elif outcome.status == "cancelled":
                workflow_transition(job, "canceled", error=outcome.error)
            else:
                workflow_transition(job, "failed", error=outcome.error or outcome.status)
            job.progress = 1.0
            self.store.save_workflow(job)
            return {"operation_id": operation_id, "job": job.to_dict(), "outcome": outcome.to_dict()}
        except Exception as exc:
            if job.state == "running":
                workflow_transition(job, "failed", error=_redact_diagnostic(str(exc)))
                self.store.save_workflow(job)
            raise
        finally:
            self._helper_controls.pop(operation_id, None)

    def _helper_status(self, params: dict[str, Any]) -> dict[str, Any]:
        operation_id = params.get("operation_id") or params.get("id")
        if operation_id:
            job = self.store.get_workflow(str(operation_id))
            if not job or job.get("kind") != "helper":
                raise KeyError("helper operation not found")
            events = self.store.events_since(int(params.get("after_id", 0)), int(params.get("limit", 100)))
            events = [event for event in events if event.get("task_id") == str(operation_id)]
            return {"operation_id": str(operation_id), "job": job, "events": self._public_events(events)}
        jobs = [job for job in self.store.list_workflows() if job.get("kind") == "helper"]
        return {"operations": jobs}

    def _helper_cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        operation_id = str(params.get("operation_id") or params.get("id") or "")
        if not operation_id:
            raise ValueError("operation_id is required")
        job = self.store.get_workflow(operation_id)
        if not job or job.get("kind") != "helper":
            raise KeyError("helper operation not found")
        if job["state"] in {"completed", "failed", "canceled"}:
            return job
        control = self._helper_controls.get(operation_id)
        if control is not None:
            control.set()
        if job["state"] == "queued":
            workflow = make_job("helper", job.get("steps", []), operation_id)
            workflow.state = "queued"
            workflow.revision = int(job.get("revision", 0))
            workflow.created_at = float(job.get("created_at", time.time()))
            workflow_transition(workflow, "canceled", error="canceled by client")
            job = self.store.save_workflow(workflow)
        return job

    @staticmethod
    def _public_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{
            "id": int(event["id"]), "event_id": str(event["id"]),
            "event_type": event.get("event_type"), "task_id": event.get("task_id"),
            "resource_id": event.get("task_id"), "created_at": event.get("created_at"),
            "payload": _redact_diagnostic(event.get("payload") or (
                json.loads(event.get("payload_json") or "{}") if event.get("payload_json") else {})),
        } for event in events]

    def pre_dispatch(self, request_or_method: Any, *args: Any, **kwargs: Any) -> Any:
        return pre_dispatch(self, request_or_method, *args, **kwargs)

    def dispatch(self, method: str, params: dict[str, Any] | None = None) -> Any:
        start_time = time.time()
        # Generic "value" fields carry plaintext for secret RPCs; password hints stay unlogged.
        if method.startswith("secret_") or method in {
            "archive_retry", "retry_archive_job",
            "archive_password_suggestions", "list_site_password_origins", "forget_site_password",
        }:
            log_params = None
        elif method == "add_task" and isinstance(params, dict) and "password_hints" in params:
            hints = params.get("password_hints")
            log_params = {k: v for k, v in params.items() if k != "password_hints"}
            log_params["password_hint_count"] = len(hints) if isinstance(hints, list) else 0
        else:
            log_params = params
        try:
            progress_id = (params or {}).get("explore_progress_id")
            if progress_id and method in {"crawl_page_matrix", "follow_download", "shortlink_resolve"}:
                from .explore_captcha import report_verification
                with report_verification(self, progress_id):
                    result = self._dispatch_internal(method, params)
            else:
                result = self._dispatch_internal(method, params)
            duration_ms = (time.time() - start_time) * 1000
            _POLL_METHODS = {
                "page_window_look",
                "logs_query", "list_events", "list_collection_plans",
                "capture_review_list", "get_download_directory", "ui_snapshot",
                "get_settings", "list_tasks", "list_queues"
            }
            if method not in _POLL_METHODS or duration_ms > 250:
                telemetry_bus.record(
                    level="WARN" if duration_ms > 500 else "DEBUG",
                    subsystem="engine:rpc",
                    message=f"RPC {method} completed in {duration_ms:.1f}ms",
                    context={"method": method, "params": log_params, "slow": duration_ms > 250},
                    duration_ms=duration_ms,
                )
            return result

        except Exception as exc:
            duration_ms = (time.time() - start_time) * 1000
            import traceback
            tb = traceback.format_exc()
            telemetry_bus.record(
                level="ERROR",
                subsystem="engine:rpc",
                message=f"RPC {method} failed: {type(exc).__name__}: {exc}",
                context={"method": method, "params": log_params},
                error={"type": type(exc).__name__, "message": str(exc), "stack": tb},
                duration_ms=duration_ms,
            )
            raise

    def _dispatch_internal(self, method: str, params: dict[str, Any] | None = None) -> Any:
        from .rpc import dispatch_rpc
        return dispatch_rpc(self, method, params)

    @staticmethod
    def _completed_task_primary_path(task: DownloadTask) -> Path | None:
        base = Path(task.folder_path or task.destination) if (task.folder_path or task.destination) else None
        if base is None:
            return None
        if task.resolved:
            first = task.resolved[0]
            rel = (first.relative_path or "").strip()
            name = (first.display_name or "").strip()
            if rel and ".." not in Path(rel).parts and not Path(rel).is_absolute():
                p = base / rel
                if name and not p.is_file() and p.name != name:
                    return p / name
                return p
            if name and ".." not in Path(name).parts and not Path(name).is_absolute():
                return base / name
        if task.display_name:
            name = task.display_name.strip()
            if name and ".." not in Path(name).parts and not Path(name).is_absolute():
                return base / name
        return None

    @staticmethod
    def _safe_unlink(path: Path) -> bool:
        """Safely unlink a file or symlink with backoff for Windows file locks."""
        if not path.is_file() and not path.is_symlink():
            return False
        for attempt in range(5):
            try:
                path.unlink(missing_ok=True)
                return True
            except (PermissionError, OSError):
                if attempt < 4:
                    time.sleep(0.08 * (attempt + 1))
                else:
                    try:
                        trash = path.with_name(f"{path.name}.del_{uuid4().hex[:6]}")
                        path.rename(trash)
                        trash.unlink(missing_ok=True)
                        return True
                    except Exception:
                        pass
        return False

    def _record_task_file(self, task: DownloadTask, path: str | Path, *, created: bool) -> None:
        self.store.record_task_file(task.id, os.path.abspath(str(path)), created=created)
        pending = (getattr(self, "_pending_file_cleanup", None) or {}).get(task.id)
        if pending is not None and created:
            # Deleted while the last bytes were being published: let the cleanup pass find it.
            pending[2][os.path.abspath(str(path))] = True

    def _delete_task_files(self, task: DownloadTask, *, include_final: bool = True,
                           records: dict[str, bool] | None = None, recycle: bool = False) -> list[Path]:
        """Remove a task's partial files and, when include_final, the finished files it created.

        With ``recycle`` the finished files go to the Recycle Bin. Returns those that could not be moved there.
        """
        if not task.destination:
            return []
        if records is None:
            records = self.store.task_files(task.id)
        dest = Path(task.destination).expanduser().resolve()
        candidate_dirs: list[Path] = [dest] if dest.is_dir() else []
        if task.folder_path:
            fp = Path(task.folder_path).expanduser().resolve()
            if fp.is_dir():
                candidate_dirs.append(fp)
        targets = files_to_delete(task, records, include_final=include_final)
        left: list[Path] = []
        if recycle:
            finished = {path for path in targets if not path.name.endswith(PARTIAL_SUFFIXES)}
            targets -= finished
            left = recycle_bin.recycle(finished)
            if left:
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:delete_task",
                    message=f"[RECYCLE_FAILED] {len(left)} file(s) could not be moved to the Recycle Bin and were kept",
                    context={"task_id": task.id, "files": len(left)},
                )
        for target in targets:
            self._safe_unlink(target)

        # Clean per-task DASH staging directory (<dest>/.mossdl-staging/<id[:12]>)
        # and any FFmpeg .<stem>.muxing<ext> temporary output files.
        if dest.is_dir():
            staging_dir = (dest / ".mossdl-staging" / task.id[:12]).resolve()
            try:
                if staging_dir.is_dir() and dest in staging_dir.parents:
                    shutil.rmtree(staging_dir, ignore_errors=True)
                staging_root = (dest / ".mossdl-staging").resolve()
                if staging_root.is_dir() and not any(staging_root.iterdir()):
                    staging_root.rmdir()
            except OSError:
                pass
            if task.display_name:
                dn = Path(task.display_name)
                self._safe_unlink(dest / f".{dn.stem}.muxing{dn.suffix}")

        if include_final:
            for d in candidate_dirs:
                dl_dir = self.store.get_setting("download_directory")
                if dl_dir and d == Path(str(dl_dir)).expanduser().resolve():
                    continue
                if d == self.data_dir or self.data_dir in d.parents or d in self.data_dir.parents:
                    continue
                try:
                    if d.is_dir() and not any(d.iterdir()):
                        d.rmdir()
                except Exception:
                    pass
        return left

    def _progress(self, task: DownloadTask, count: int, item_index: int | None = None, item_bytes: int | None = None) -> None:
        if task.size and count > task.size:
            count = task.size
        now = time.time()
        prev_bytes = task.completed_bytes
        prev_telemetry_at = task.telemetry_updated_at or 0.0
        task.completed_bytes = count
        task.heartbeat_at = now
        session = self._telemetry_session.get(task.id)
        if session is None or count < session[1]:
            if prev_bytes == 0 and task.started_at and 0.0 < (now - task.started_at) < 30.0:
                session = (task.started_at, 0)
            else:
                session = (now, prev_bytes if prev_bytes <= count else count)
            self._telemetry_session[task.id] = session
        window = self._telemetry_samples.get(task.id)
        if isinstance(window, tuple):
            t0, b0 = window[0], window[1]
            window = deque([(t0, b0)], maxlen=40)
            self._telemetry_samples[task.id] = window
        elif window is None:
            window = deque(maxlen=40)
            self._telemetry_samples[task.id] = window
        window.append((now, count))
        cutoff = now - 2.0
        while len(window) > 2 and window[0][0] < cutoff:
            window.popleft()

        if len(window) >= 2:
            oldest_time, oldest_bytes = window[0]
            if count < oldest_bytes:
                window.clear()
                window.append((now, count))
            else:
                elapsed = now - oldest_time
                delta_bytes = count - oldest_bytes
                if elapsed >= 0.20:
                    window_rate = max(0.0, delta_bytes / elapsed)
                    prev_speed = task.speed_bytes_per_second or 0.0
                    dt = (now - prev_telemetry_at) if prev_telemetry_at > 0 else elapsed
                    if prev_speed > 0.0 and 0.0 < dt < 5.0:
                        alpha = 1.0 - math.exp(-dt / 0.6)
                        task.speed_bytes_per_second = max(0.0, (prev_speed * (1.0 - alpha)) + (window_rate * alpha))
                    else:
                        task.speed_bytes_per_second = window_rate
        elif not task.speed_bytes_per_second:
            task.speed_bytes_per_second = 0.0
        session_elapsed = now - session[0]
        session_bytes = count - session[1]
        if session_elapsed >= 0.20 and session_bytes >= 0:
            task.average_speed_bytes_per_second = session_bytes / session_elapsed
        elif not task.average_speed_bytes_per_second:
            task.average_speed_bytes_per_second = task.speed_bytes_per_second
        eta_rate = task.speed_bytes_per_second if task.speed_bytes_per_second > 0 else task.average_speed_bytes_per_second
        task.eta_seconds = ((task.size - count) / eta_rate
                            if task.size and eta_rate > 0 and task.size >= count else None)
        task.telemetry_updated_at = now
        sess_logger = download_loggers.get(task.id)
        if sess_logger:
            sess_logger.record_progress(
                completed_bytes=count,
                current_speed_bps=float(task.speed_bytes_per_second or 0.0),
                average_speed_bps=float(task.average_speed_bytes_per_second or 0.0),
                eta_seconds=task.eta_seconds,
            )
        task.attempt_count = max(task.attempt_count, task.retry_count + 1)
        self._live_progress[task.id] = {
            "completed_bytes": task.completed_bytes,
            "size": task.size,
            "speed_bytes_per_second": task.speed_bytes_per_second,
            "average_speed_bytes_per_second": task.average_speed_bytes_per_second,
            "eta_seconds": task.eta_seconds,
            "telemetry_updated_at": task.telemetry_updated_at,
        }
        self._live_progress_rev += 1
        last_saved = self._last_progress_save.get(task.id, 0.0)
        is_complete = bool(task.size and count >= task.size)
        if (now - last_saved >= 2.0) or is_complete:
            self._last_progress_save[task.id] = now
            if item_index is not None and task.backend != "rust":
                item = task.resolved[item_index] if item_index < len(task.resolved) else None
                if item:
                    self.store.save_item_progress(task.id, item.item_id or f"{item_index}:{item.display_name}",
                                                  item_bytes or 0, "downloading")
                self.store.save_segment(task.id, item_index, 0, 0, item.size if item else None, False,
                                        "downloading", item_bytes or 0,
                                        (item.metadata or {}).get("validator") if item else None)
            if not is_complete or last_saved == 0.0:
                if not is_complete:
                    self.store.save_progress(task)
                # Push live progress fields to the frontend via the event outbox.
                # No revision bump â€” progress ticks are informational and must not race with state transitions.
                self.events.emit("TaskUpdated", task.id, {
                    "completed_bytes": task.completed_bytes,
                    "size": task.size,
                    "speed_bytes_per_second": task.speed_bytes_per_second,
                    "average_speed_bytes_per_second": task.average_speed_bytes_per_second,
                    "eta_seconds": task.eta_seconds,
                }, dedupe_key=f"progress:{task.id}")

    def _bulk_transfer_action(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Apply a global action without deleting task history or partial files."""
        action = {"tasks_pause_all": "pause", "tasks_resume_all": "resume", "tasks_stop_all": "stop"}[method]
        # Downloads the desktop shell runs itself and has already dealt with; it reports those.
        handled = set(params.get("handled_ids") or ())
        affected: list[str] = []
        skipped: list[dict[str, str]] = []
        active_states = {"resolving", "preflight", "downloading", "verifying", "retrying"}
        for task in self.store.list():
            if task.id in handled:
                continue
            if action == "pause":
                if task.state in active_states or task_stops.captcha_open(task):
                    reason = "Paused by global control"
                    self._controls.setdefault(task.id, _TaskControl()).pause_for(reason)
                    task_stops.stop_solving(self, task.id, reason)
                    previous = task.state
                    task.state, task.paused_reason = "paused", reason
                    rust_handover.ended(self, task)
                    self.store.save_with_event(task, "TaskPaused", task.to_dict(), from_state=previous)
                    affected.append(task.id)
                elif task.state == "queued":
                    task.paused_reason = "Waiting for global resume"
                    task.state = "paused"
                    rust_handover.ended(self, task)
                    self.store.save_with_event(task, "TaskPaused", task.to_dict(), from_state="queued")
                    affected.append(task.id)
                else:
                    skipped.append({"id": task.id, "reason": f"state {task.state} is not pausable"})
            elif action == "resume":
                if task.state == "paused":
                    control = self._controls.get(task.id)
                    if control:
                        control.pause.clear()
                    task.state, task.error, task.paused_reason = "queued", None, None
                    self.store.save_with_event(task, "TaskResumed", task.to_dict(), from_state="paused")
                    self.dispatch("download_task", {"id": task.id})
                    affected.append(task.id)
                elif task.state == "needs_user":
                    skipped.append({"id": task.id, "reason": "user action required"})
                else:
                    skipped.append({"id": task.id, "reason": f"state {task.state} is not globally resumable"})
            else:
                if task.state in active_states or task.state in {"queued", "paused", "needs_user"}:
                    control = self._controls.get(task.id)
                    if control:
                        control.cancel.set()
                    task_stops.stop_solving(self, task.id, "all downloads stopped")
                    previous = task.state
                    task.state, task.error, task.paused_reason = "canceled", "Canceled by global stop", None
                    rust_handover.ended(self, task)
                    self.store.save_with_event(task, "TaskCanceled", task.to_dict(), from_state=previous)
                    affected.append(task.id)
                else:
                    skipped.append({"id": task.id, "reason": f"state {task.state} is already terminal"})
        if action == "resume":
            self._engine_paused = False
            self.store.set_setting("engine_paused", False)
        return {"action": action, "affected_ids": affected, "skipped": skipped,
                "affected_count": len(affected), "skipped_count": len(skipped)}

    def _set_state(self, task_id: str, state: str, expected_revision: int | None = None,
                   *, paused_reason: str | None = None) -> dict[str, Any]:
        if task_id in self._deleted_task_ids:
            raise KeyError("task not found")
        task = self.store.get(task_id)
        if not task:
            raise KeyError("task not found")
        previous = task.state
        if previous in _TERMINAL_TASK_STATES and state == previous:
            return task.to_dict()
        if previous in _TERMINAL_TASK_STATES and state != previous:
            raise ValueError(f"terminal download state {previous} cannot transition to {state}")
        if previous == "failed" and state in {"downloading", "verifying", "postprocessing"}:
            self._log_task(task, "debug", "state",
                           f"Ignoring stale transition {previous} -> {state} (TaskStateChanged)",
                           {"event": "TaskStateChanged"})
            return task.to_dict()
        if paused_reason and not (previous == state == "paused" and task.paused_reason):
            task.paused_reason = paused_reason
        task.state = state
        if expected_revision is None:
            self.store.save(task)
        else:
            self.store.save_if_revision(task, int(expected_revision))
        rust_handover.ended(self, task)
        self.store.record_transition(task.id, task.revision, previous, state, "TaskStateChanged")
        return task.to_dict()

    def add_terminal_listener(self, listener: Callable[[str, str, str | None], None]) -> None:
        """Register a callback invoked as ``listener(task_id, state, error)`` on terminal transitions."""
        self._terminal_listeners.append(listener)

    def _transition(self, task: DownloadTask, state: str, event_type: str, error: str | None = None,
                    *, failure_code: str | None = None) -> None:
        if task.id in self._deleted_task_ids:
            return
        control = self._controls.get(task.id)
        if control and control.pause.is_set() and state not in {"paused", "canceled", "completed"}:
            return
        previous = task.state
        if previous in _TERMINAL_TASK_STATES and state == previous:
            self._log_task(task, "debug", "state",
                           f"Task already in terminal state {state}; skipping duplicate {event_type}",
                           {"event": event_type})
            return
        if previous in _TERMINAL_TASK_STATES and state != previous:
            raise ValueError(f"terminal download state {previous} cannot transition to {state}")
        if previous == "failed" and state in {"downloading", "verifying", "postprocessing"}:
            self._log_task(task, "debug", "state",
                           f"Ignoring stale transition {previous} -> {state} ({event_type})",
                           {"event": event_type})
            return
        task.state, task.error = state, error
        rust_handover.ended(self, task)
        if state == "downloading":
            task.backend = task.backend or "rust"
            task.attempt_count = max(task.attempt_count, task.retry_count + 1)
            task.integrity_state = "unverified"
        if state in {"resolving", "preflight", "downloading", "verifying", "postprocessing", "retrying"}:
            task.lease_id = task.lease_id or str(uuid4())
            task.heartbeat_at = time.time()
        elif state in {"completed", "failed", "canceled", "paused", "queued", "needs_user"}:
            task.lease_id, task.heartbeat_at = None, None
        if state in {"downloading", "resolving", "preflight", "verifying", "postprocessing", "completed", "failed", "canceled"}:
            task.paused_reason = None
        task.finished_at = time.time() if state in {"completed", "failed", "canceled"} else None
        # Fold canonical state->stage sync into the same single SQLite transaction
        # instead of firing a second save_with_event("TaskStageChanged") commit.
        sync_stage = lifecycle.STATE_STAGE_SYNC.get(state)
        if sync_stage and task.stage != sync_stage:
            prev_stage = task.stage
            entered_at = lifecycle.now_us()
            forced = not lifecycle.is_legal_transition(prev_stage, sync_stage)
            task.stage = sync_stage
            task.stage_entered_at = entered_at
            task.stage_detail = {}
            task.stage_history = (task.stage_history or [])[-(lifecycle.MAX_STAGE_HISTORY - 1):] + [
                lifecycle.history_entry(prev_stage, sync_stage, {}, entered_at, forced, f"state:{state}")]
        if state == "downloading" and previous != state:
            task.stage_detail = {"transfer_phase": "waiting_slot", "wait_reason": "scheduler"}
            task.speed_bytes_per_second = task.average_speed_bytes_per_second = 0.0
            task.eta_seconds = None
        else:
            if state in {"paused", "failed", "canceled", "needs_user", "queued"}:
                task.speed_bytes_per_second = task.average_speed_bytes_per_second = 0.0
                task.eta_seconds = None
            if state != "downloading" and "transfer_phase" in (task.stage_detail or {}):
                task.stage_detail = {k: v for k, v in task.stage_detail.items()
                                     if k not in {"transfer_phase", "wait_reason"}}
        if state == "failed":
            task.stage_detail = {**(task.stage_detail or {}), "failure_code": failure_code or failure_reason(error or "")}
        other_hosts.note(self, task)
        task_dict = task.to_dict()
        self.store.save_with_event(task, event_type, {**task_dict, "reason": error}, from_state=previous)
        if state in {"completed", "failed", "canceled", "paused", "queued", "needs_user"}:
            if self._live_progress.pop(task.id, None) is not None:
                self._live_progress_rev += 1
            self._telemetry_samples.pop(task.id, None)
            self._telemetry_session.pop(task.id, None)
        if state in {"completed", "failed", "canceled"}:
            self.store.record_history(task_dict)
            for listener in list(self._terminal_listeners):
                try:
                    listener(task.id, state, error)
                except Exception:
                    pass
        self._signal_multipart_transfer_events()
        if state == "failed" and missing_volumes.belongs_to_set(task) and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._rebuild_after_failure(task), self._loop)
        from .collection_packages import is_collection_package
        if state == "completed" and not is_collection_package(task) and (task.package_key or self._task_multipart_info(task)[0]):
            self._archive_reconcile_needed = True
        self._wake_pump()
        self._log_task(task, "info" if state not in {"failed", "needs_user"} else "warn",
                       "state", f"Task state changed to {state}", {"event": event_type, "error": error})

    def _transition_stage(self, task: DownloadTask, stage: TaskStage,
                           detail: dict[str, Any] | None = None, source: str = "engine",
                           *, refresh_only: bool = False) -> None:
        """Deterministic lifecycle stage transition with microsecond telemetry.

        A stage change persists a durable ``TaskStageChanged`` event. Detail
        refreshes on the same stage (e.g. per-second countdown ticks) avoid
        revision churn by writing progress and emitting ``TaskUpdated``.
        """
        previous_stage = task.stage
        previous_entered_at = task.stage_entered_at
        entered_at = lifecycle.now_us()
        forced = False
        if previous_stage != stage:
            if not lifecycle.is_legal_transition(previous_stage, stage):
                forced = True
                self._log_task(
                    task, "warn", "lifecycle",
                    f"Illegal stage transition {previous_stage} -> {stage} rejected by table; starting new lifecycle epoch",
                    {"from_stage": previous_stage, "to_stage": stage, "source": source})
            task.stage = stage
            task.stage_entered_at = entered_at
            task.stage_detail = lifecycle._safe_detail(detail or {})
            task.stage_history = (task.stage_history or [])[-(lifecycle.MAX_STAGE_HISTORY - 1):] + [
                lifecycle.history_entry(previous_stage, stage, task.stage_detail, entered_at, forced, source)]
        else:
            task.stage_detail = {**(task.stage_detail or {}), **lifecycle._safe_detail(detail or {})}
        if refresh_only and previous_stage == stage:
            self.store.save_progress(task)
            self.events.emit("TaskUpdated", task.id, {
                "stage": task.stage, "stage_detail": task.stage_detail, "stage_entered_at": task.stage_entered_at})
            return
        held_seconds = round(entered_at - previous_entered_at, 3) if previous_entered_at and previous_stage != stage else None
        self.store.save_with_event(task, "TaskStageChanged", {
            "stage": task.stage, "previous_stage": previous_stage,
            "stage_detail": task.stage_detail, "stage_entered_at": task.stage_entered_at,
            "held_seconds": held_seconds, "forced": forced, "source": source, "reason": None,
        }, from_state=task.state)
        self._log_task(
            task, "info", "lifecycle",
            f"[{str(stage).upper()}] {lifecycle.stage_label(stage)}"
            + (f" (previous stage held {held_seconds}s)" if held_seconds is not None else ""),
            {"from_stage": previous_stage, "to_stage": task.stage, "entered_at_us": lifecycle.format_ts_us(entered_at),
             "held_seconds": held_seconds, "forced": forced, "source": source, "stage_detail": task.stage_detail})

    def _on_solver_stage_threadsafe(self, task_id: str, stage: str, data: dict[str, Any]) -> None:
        """Schedule solver stage handling onto the engine loop (never do DB I/O on the actor thread)."""
        if not task_id or self._loop is None or not self._loop.is_running():
            return
        try:
            self._loop.call_soon_threadsafe(self._on_solver_stage, task_id, stage, data)
        except Exception as err:
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:captcha",
                message="[SOLVER_STAGE_DROPPED] Could not schedule solver stage onto the engine loop",
                context={"task_id": task_id, "stage": stage, "error": str(err)[:200]},
            )

    def _on_solver_stage(self, task_id: str, stage: str, data: dict[str, Any]) -> None:
        if not task_id:
            return
        task = self.store.get(task_id)
        if not task or task.state not in {"resolving", "queued", "preflight", "downloading", "needs_user", "retrying"}:
            return
        challenge_update = dict(task.user_challenge or {})
        challenge_update["solver_stage"] = stage
        if stage == "solver_queued" or data.get("engine"):
            challenge_update["solver_engine"] = activity_history.solver_label(data.get("engine"))
        if "countdown_seconds" in data:
            challenge_update["countdown_seconds"] = data["countdown_seconds"]
        if "direct_url" in data:
            challenge_update["primed"] = True
        task.user_challenge = challenge_update
        canonical = lifecycle.SOLVER_STAGE_MAP.get(stage)
        if canonical is None:
            if stage in lifecycle.SOLVER_DETAIL_STEPS and task.stage:
                # Progress INSIDE a solve. Refresh the detail so the UI can say
                # what the solver is doing, but leave the task's stage alone:
                # rewriting it per micro-step is what made a single CAPTCHA look
                # like solving -> getting metadata -> solving -> waiting timer.
                detail = {**(task.stage_detail or {}), "source": "solver", "solver_step": stage,
                          "solver_engine": challenge_update.get("solver_engine")}
                if data.get("countdown_seconds") is not None:
                    detail["countdown_seconds"] = int(data["countdown_seconds"])
                self._transition_stage(task, task.stage, detail,
                                       source=f"solver:{stage}", refresh_only=True)
                self.events.emit("TaskUpdated", task.id, {"user_challenge": challenge_update})
                return
            self._log_task(task, "debug", "lifecycle",
                           f"Unmapped solver stage '{stage}' recorded without lifecycle transition",
                           {"solver_stage": stage})
            return
        detail = lifecycle.solver_stage_detail(canonical, data)
        if canonical == "hoster_wait_timer":
            countdown = data.get("countdown_seconds")
            if countdown is not None:
                detail["countdown_seconds"] = int(countdown)
            if task.stage == canonical:
                # Per-second countdown ticks refresh detail without revision churn.
                self._transition_stage(task, canonical, detail, source=f"solver:{stage}", refresh_only=True)
                self.events.emit("TaskUpdated", task.id, {"user_challenge": challenge_update})
                return
            self._transition_stage(task, canonical, detail, source=f"solver:{stage}")
            self.events.emit("TaskUpdated", task.id, {"user_challenge": challenge_update})
            return
        if canonical == "direct_link_acquired":
            first = task.resolved[0] if task.resolved else None
            if first is not None:
                detail["content_length"] = first.size
                detail["accept_ranges"] = bool(first.headers.get("Accept-Ranges") or first.headers.get("accept-ranges")) if first.headers else None
        self._transition_stage(task, canonical, detail, source=f"solver:{stage}")
        self.events.emit("TaskUpdated", task.id, {"user_challenge": challenge_update})

    def _on_captcha_coordinator(self, task_id: str | None, coordinator_state: str,
                                params: dict[str, Any]) -> None:
        """Maps durable CAPTCHA coordinator phases onto the task lifecycle stage."""
        if not task_id:
            return
        task = self.store.get(task_id)
        if not task or task.state not in {"resolving", "queued", "preflight", "downloading", "needs_user", "retrying"}:
            return
        canonical = lifecycle.COORDINATOR_STAGE_MAP.get(coordinator_state)
        if canonical is None:
            self._log_task(task, "debug", "lifecycle",
                           f"Unmapped coordinator state '{coordinator_state}' recorded without lifecycle transition",
                           {"coordinator_state": coordinator_state})
            return
        detail: dict[str, Any] = {
            "source": "captcha_coordinator",
            "coordinator_state": coordinator_state,
            "challenge_id": params.get("challenge_id") or params.get("id"),
            "solver": params.get("solver"),
            "solver_step": None, "solver_engine": None,
        }
        if coordinator_state == "manual_required":
            detail["manual_required"] = True
            detail["manual_reason"] = params.get("manual_reason", "Automatic verification did not finish")
        users_turn = captcha_turn.follow(task, coordinator_state, params)
        self._transition_stage(task, canonical, detail, source=f"captcha:{coordinator_state}")
        if users_turn:  # said only now: nobody is told about a check the app handles itself
            self.events.emit("TaskNeedsUser", task.id, {**task.to_dict(), "reason": detail["manual_reason"]})

    def _captcha_auto_solve_enabled(self) -> bool:
        """The user opted in to solving every challenge without a click."""
        try:
            return bool(self._ui_settings()["captcha"].get("captchaAutoSolve", False))
        except Exception:
            return False

    def _on_captcha_manual_required(self, challenge: Any) -> None:
        """Take the dashboard's "Solve CAPTCHA" action on the user's behalf.

        Fires once per challenge: if the automatic solve fails, the challenge
        stays parked for a manual click instead of looping.
        """
        if why := captcha_turn.second_try(self, challenge):
            telemetry_bus.record(level="INFO", subsystem="engine:captcha", tier="engine",
                                 message=f"[CAPTCHA_AUTOSOLVE_SKIPPED] {challenge.id} waits for the user: {why}",
                                 context={"challenge_id": challenge.id, "task_id": challenge.task_id, "reason": why})
            return
        if task_stops.drop_answer(self, challenge.task_id, challenge):
            return
        attempted = getattr(self, "_captcha_auto_solve_attempted", None)
        if attempted is None:
            attempted = self._captcha_auto_solve_attempted = set()
        attempted.add(challenge.id)
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:captcha",
            message=f"[CAPTCHA_AUTOSOLVE] Auto-solving challenge {challenge.id} (auto-solve enabled)",
            context={"challenge_id": challenge.id, "task_id": challenge.task_id},
            tier="engine",
        )

        def _run() -> None:
            try:
                self.dispatch("captcha_solve", {"challenge_id": challenge.id})
            except Exception as exc:
                telemetry_bus.record(
                    level="WARNING",
                    subsystem="engine:captcha",
                    message=(f"[CAPTCHA_AUTOSOLVE_FAILED] Auto-solve for {challenge.id} failed: {exc}; "
                             "the challenge stays parked for a manual solve"),
                    context={"challenge_id": challenge.id, "error": str(exc)},
                    tier="engine",
                )

        spawn_thread_with_context(_run, daemon=True, name="captcha-auto-solve")

    def _log_task(self, task: DownloadTask, level: str, stage: str, message: str,
                  details: dict[str, Any] | None = None) -> None:
        safe_details = _redact_diagnostic(details or {})
        safe_message = _redact_diagnostic(message)
        self.store.record_diagnostic(task.id, level, stage, str(safe_message), safe_details)
        lvl_map = {"debug": "DEBUG", "info": "INFO", "warn": "WARN", "warning": "WARN", "error": "ERROR", "fatal": "FATAL"}
        telemetry_bus.record(
            level=lvl_map.get(level.lower(), "INFO"),
            subsystem="engine:transfer",
            message=f"[{task.id[:8]}] ({stage}) {safe_message}",
            context={"task_id": task.id, "display_name": task.display_name, "provider": task.provider, "stage": stage, **safe_details},
        )


    def _on_scheduler_error(self, exc: BaseException) -> None:
        """Record a worker exception that would otherwise vanish into a completion future."""
        try:
            telemetry_bus.record(
                level="ERROR",
                subsystem="engine:transfer",
                message=f"[SCHEDULER_WORKER_ERROR] {_redact_diagnostic(str(exc))}",
                context={"error": _redact_diagnostic(str(exc)), "type": type(exc).__name__},
            )
        except Exception:
            pass

    @staticmethod
    def _diagnostic_recommendations(task: DownloadTask) -> list[str]:
        recommendations: list[str] = []
        if task.state == "needs_user":
            recommendations.append("Complete the requested browser, password, login, or CAPTCHA action, then resume the task.")
        if task.provider == "generic" and task.size and task.completed_bytes == 0:
            recommendations.append("Inspect the shortlink chain and response type; an HTML result should be browser-assisted rather than downloaded.")
        if task.state == "failed":
            recommendations.append("Review the latest error log and retry after correcting the provider or destination issue.")
        return recommendations

    @staticmethod
    def _task_multipart_info(task: DownloadTask) -> tuple[bool, str, int]:
        from .multipart_service import task_multipart_info
        return task_multipart_info(task)

    @staticmethod
    def _package_key_base(pkey: str) -> str:
        from .multipart_service import package_key_base
        return package_key_base(pkey)

    def _multipart_intake_identity(self, task: DownloadTask) -> tuple[bool, str, int, DownloadTask | None]:
        from .multipart_service import multipart_intake_identity
        return multipart_intake_identity(self, task)

    def _usable_package_leader(self, task: DownloadTask, pkey: str, pnum: int) -> DownloadTask | None:
        from .multipart_service import usable_package_leader
        return usable_package_leader(self, task, pkey, pnum)

    def _package_settled(self, pkey: str, members: list[multipart_gate.Member], now: float) -> bool:
        from .multipart_service import package_settled
        return package_settled(self, pkey, members, now)

    def _hold_package_siblings_for_leader(self, leader: DownloadTask, pkey: str) -> None:
        from .multipart_service import hold_package_siblings_for_leader
        return hold_package_siblings_for_leader(self, leader, pkey)

    def _package_members(self, pkey: str, host: str = "") -> list[DownloadTask]:
        from .multipart_service import package_members
        return package_members(self, pkey, host)

    def _signal_multipart_transfer_events(self) -> None:
        from .multipart_service import signal_multipart_transfer_events
        return signal_multipart_transfer_events(self)

    @staticmethod
    def _requires_atomic_package_preflight(task: DownloadTask) -> bool:
        from .multipart_service import requires_atomic_package_preflight
        return requires_atomic_package_preflight(task)

    async def _await_multipart_transfer_admission(
        self,
        task: DownloadTask,
        package_key: str,
        host: str,
    ) -> None:
        from .multipart_service import await_multipart_transfer_admission
        return await await_multipart_transfer_admission(self, task, package_key, host)

    def _resolve_package_reference(self, package_ref: str, host: str = "") -> tuple[str, list[DownloadTask]]:
        from .multipart_service import resolve_package_reference
        return resolve_package_reference(self, package_ref, host)

    @staticmethod
    def _package_host_hint(members: list[DownloadTask]) -> str:
        from .multipart_service import package_host_hint
        return package_host_hint(members)

    @staticmethod
    def _package_page_url(members: list[DownloadTask], pkey: str) -> str:
        from .multipart_service import package_page_url
        return package_page_url(members, pkey)

    def _package_leader_id(self, task: DownloadTask | None, pkey: str, host: str = "") -> str | None:
        from .multipart_service import package_leader_id
        return package_leader_id(self, task, pkey, host)

    def _find_package_challenge(self, pkey: str, host: str = "") -> CaptchaChallenge | None:
        from .multipart_service import find_package_challenge
        return find_package_challenge(self, pkey, host)

    def _package_challenge_is_reusable(self, existing: CaptchaChallenge, task: DownloadTask,
                                       pkey: str) -> bool:
        from .multipart_service import package_challenge_is_reusable
        return package_challenge_is_reusable(self, existing, task, pkey)

    def _ensure_package_challenge(self, task: DownloadTask, pkey: str, host: str,
                                  c_params: dict[str, Any], c_type: Any, c_timeout: float,
                                  challenge_id: str) -> tuple[CaptchaChallenge, bool]:
        from .multipart_service import ensure_package_challenge
        return ensure_package_challenge(self, task, pkey, host, c_params, c_type, c_timeout, challenge_id)

    def _prune_multipart_probe_state(self, pkey: str | None = None,
                                     members: list[DownloadTask] | None = None) -> None:
        from .multipart_service import prune_multipart_probe_state
        return prune_multipart_probe_state(self, pkey, members)

    @staticmethod
    def _multipart_probe_stagger(has_active_transfer: bool) -> float:
        from .multipart_service import multipart_probe_stagger
        return multipart_probe_stagger(has_active_transfer)

    def _part1_proven(self, part1: DownloadTask) -> bool:
        from .multipart_service import part1_proven
        return part1_proven(self, part1)

    def _armed_packages(self) -> set[str]:
        from .multipart_service import armed_packages
        return armed_packages(self)

    def _autosolve_armed_package(self, pkey: str, host: str, page_url: str,
                                 *, challenge_id: str | None = None) -> None:
        from .multipart_service import autosolve_armed_package
        return autosolve_armed_package(self, pkey, host, page_url, challenge_id=challenge_id)

    def _solve_package_captcha(self, package_ref: str, host: str = "", page_url: str = "",
                               *, solution: dict[str, Any] | str | None = None,
                               solver_id: str = "clearcote",
                               challenge_id: str | None = None) -> dict[str, Any]:
        from .multipart_service import solve_package_captcha
        return solve_package_captcha(self, package_ref, host, page_url, solution=solution, solver_id=solver_id, challenge_id=challenge_id)

    def _apply_package_captcha_clearance(self, pkey: str, host: str, solution: dict[str, Any] | str,
                                         solver_id: str, *, members: list[DownloadTask] | None = None,
                                         leader_id: str | None = None,
                                         challenge: CaptchaChallenge | None = None) -> bool:
        from .multipart_service import apply_package_captcha_clearance
        return apply_package_captcha_clearance(self, pkey, host, solution, solver_id, members=members, leader_id=leader_id, challenge=challenge)

    def _package_challenge_summary(self, pkey: str) -> dict[str, Any]:
        from .multipart_service import package_challenge_summary
        return package_challenge_summary(self, pkey)

    def _fail_package_captcha(self, pkey: str, host: str, reason: str, *,
                              challenge: CaptchaChallenge | None = None,
                              members: list[DownloadTask] | None = None,
                              leader_id: str | None = None) -> None:
        from .multipart_service import fail_package_captcha
        return fail_package_captcha(self, pkey, host, reason, challenge=challenge, members=members, leader_id=leader_id)

    def _is_shortlink_part(self, task: DownloadTask) -> bool:
        from .multipart_service import is_shortlink_part
        return is_shortlink_part(self, task)

    def _propagate_multipart_size(self, task: DownloadTask) -> None:
        from .multipart_service import propagate_multipart_size
        return propagate_multipart_size(self, task)

    @staticmethod
    def _queue_in_window(queue: dict[str, Any]) -> bool:
        from .scheduler_pump import queue_in_window
        return queue_in_window(queue)

    def _multipart_package_map(self, tasks: list[DownloadTask]) -> dict[str, list[DownloadTask]]:
        from .multipart_service import multipart_package_map
        return multipart_package_map(self, tasks)

    def _release_multipart_probe_lanes(self, pkg_map: dict[str, list[DownloadTask]], now: float) -> None:
        from .multipart_service import release_multipart_probe_lanes
        return release_multipart_probe_lanes(self, pkg_map, now)

    async def _pump(self) -> None:
        from .scheduler_pump import pump
        return await pump(self)

    def _check_stall_watchdog(self, tasks: list[DownloadTask], now: float) -> None:
        from .scheduler_pump import check_stall_watchdog
        return check_stall_watchdog(self, tasks, now)


    async def _run_task_async(self, task_id: str, secrets: dict[str, str], control: _TaskControl,
                              backend_name: str | None) -> None:
        from .task_runner import run_task_async
        return await run_task_async(self, task_id, secrets, control, backend_name)

    @staticmethod
    def _archive_package_key(task: DownloadTask, path: Path, info: Any) -> str:
        from .archive_service import archive_package_key
        return archive_package_key(task, path, info)

    def _archive_event(
        self,
        event_type: str,
        job: ArchiveJob,
        *,
        reason: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        from .archive_service import archive_event
        return archive_event(self, event_type, job, reason=reason, extra=extra)

    def _archive_stage_target(self, job: ArchiveJob) -> DownloadTask | None:
        from .archive_service import archive_stage_target
        return archive_stage_target(self, job)

    def _apply_archive_stage(
        self,
        event_type: str,
        job: ArchiveJob,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        from .archive_service import apply_archive_stage
        return apply_archive_stage(self, event_type, job, extra=extra)

    def _report_incomplete_package(self, task: DownloadTask, candidate: Path, info: Any) -> None:
        from .archive_service import report_incomplete_package
        return report_incomplete_package(self, task, candidate, info)

    @staticmethod
    def _package_folder_name(base_name: str) -> str:
        from .archive_service import package_folder_name
        return package_folder_name(base_name)

    @classmethod
    def _already_in_package_folder(cls, dest: Path, base_name: str) -> bool:
        from .archive_service import already_in_package_folder
        return already_in_package_folder(cls, dest, base_name)

    def _auto_extract_enabled(self, tasks: list[DownloadTask]) -> bool:
        from .archive_service import auto_extract_enabled
        return auto_extract_enabled(self, tasks)

    def _package_subfolder_enabled(self, tasks: list[DownloadTask]) -> bool:
        from .archive_service import package_subfolder_enabled
        return package_subfolder_enabled(self, tasks)

    def _extract_root_path(self, tasks: list[DownloadTask]) -> str:
        from .archive_service import extract_root_path
        return extract_root_path(self, tasks)

    def _direct_unpack_mode(self, tasks: list[DownloadTask]) -> str:
        from .archive_service import direct_unpack_mode
        return direct_unpack_mode(self, tasks)

    def _delete_archives_after_extract_enabled(self, tasks: list[DownloadTask]) -> bool:
        from .archive_service import delete_archives_after_extract_enabled
        return delete_archives_after_extract_enabled(self, tasks)

    def _apply_archive_cleanup_result(self, job: ArchiveJob, deleted_count: int) -> None:
        from .archive_service import apply_archive_cleanup_result
        return apply_archive_cleanup_result(self, job, deleted_count)

    @staticmethod
    def _archive_source_paths(job: ArchiveJob) -> set[str]:
        from .archive_service import archive_source_paths
        return archive_source_paths(job)

    def _archive_produced_files(self, output: Path, job: ArchiveJob) -> list[Path]:
        from .archive_service import archive_produced_files
        return archive_produced_files(self, output, job)

    async def _cleanup_archive_sources(self, job: ArchiveJob) -> int | None:
        from .archive_service import cleanup_archive_sources
        return await cleanup_archive_sources(self, job)

    @staticmethod
    async def _unlink_with_retry(path: Path, attempts: int = 5) -> bool:
        from .archive_service import unlink_with_retry
        return await unlink_with_retry(path, attempts)

    def _refresh_archive_manifest(self, job: ArchiveJob) -> ArchiveJob | None:
        from .archive_service import refresh_archive_manifest
        return refresh_archive_manifest(self, job)

    def _schedule_archive_job(self, job_id: str) -> None:
        from .archive_service import schedule_archive_job
        return schedule_archive_job(self, job_id)

    async def _enqueue_archive_job(self, job_id: str) -> None:
        from .archive_service import enqueue_archive_job
        return await enqueue_archive_job(self, job_id)

    async def _reconcile_stranded_archives(self) -> None:
        from .archive_service import reconcile_stranded_archives
        return await reconcile_stranded_archives(self)

    def _retry_stranded_archive_job(self, job: dict[str, Any], parts: int) -> None:
        from .archive_service import retry_stranded_archive_job
        return retry_stranded_archive_job(self, job, parts)

    @staticmethod
    def _is_tutorial_demo_task(task: DownloadTask) -> bool:
        from .archive_service import is_tutorial_demo_task
        return is_tutorial_demo_task(task)

    async def _on_download_completed(self, task: DownloadTask) -> None:
        from .archive_service import on_download_completed
        return await on_download_completed(self, task)

    async def _repair_archive_parts(self, job: ArchiveJob, source: Path, control: _TaskControl,
                                    damage: Exception | None = None) -> bool:
        from .archive_service import repair_archive_parts
        return await repair_archive_parts(self, job, source, control, damage)

    async def _rebuild_after_failure(self, task: DownloadTask) -> None:
        from .archive_service import rebuild_after_failure
        return await rebuild_after_failure(self, task)

    def _retry_archives_after_par2(self, task: DownloadTask) -> None:
        from .archive_service import retry_archives_after_par2
        return retry_archives_after_par2(self, task)

    async def _run_archive_job(self, job_id: str) -> None:
        from .archive_service import run_archive_job
        return await run_archive_job(self, job_id)

    async def _download_external_item(self, download, item, destination, progress, control,
                                      task_id: str | None = None):
        from .task_runner import download_external_item
        return await download_external_item(self, download, item, destination, progress, control, task_id)

    def _finish_paused(self, task: DownloadTask, control: _TaskControl, metrics: Any) -> None:
        from .task_runner import finish_paused
        return finish_paused(self, task, control, metrics)

    async def _enqueue_task(
        self,
        task_id: str,
        secrets: dict[str, str],
        control: _TaskControl,
        backend_name: str,
        group: str,
    ) -> None:
        from .scheduler_pump import enqueue_task
        return await enqueue_task(self, task_id, secrets, control, backend_name, group)

    def _requeue_task_later(
        self,
        task_id: str,
        secrets: dict[str, str],
        control: "_TaskControl",
        backend_name: str,
        group: str,
        delay: float = 0.0,
    ) -> None:
        from .task_runner import requeue_task_later
        return requeue_task_later(self, task_id, secrets, control, backend_name, group, delay)

    async def _run_transport(self, backend_name: str, task: DownloadTask, item, destination,
                             progress, control, route_profile):
        from .task_runner import run_transport
        return await run_transport(self, backend_name, task, item, destination, progress, control, route_profile)

    def _fallback_candidate(self, item, route_profile, primary: str) -> str | None:
        from .task_runner import fallback_candidate
        return fallback_candidate(self, item, route_profile, primary)

    def _record_transport_attempt(self, task: DownloadTask, item, backend: str, outcome: str,
                                  reason: str = "", rescued_by: str | None = None) -> None:
        from .task_runner import record_transport_attempt
        return record_transport_attempt(self, task, item, backend, outcome, reason, rescued_by)

    async def _transfer_with_fallback(self, task: DownloadTask, item, destination, progress,
                                      control, route_profile, backend_name: str):
        from .task_runner import transfer_with_fallback
        return await transfer_with_fallback(self, task, item, destination, progress, control, route_profile, backend_name)

    async def _download_item_with_refresh(self, task: DownloadTask, item_index: int, item, destination,
                                          progress, control, route_profile, backend_name: str, secrets,
                                          metrics=None):
        from .task_runner import download_item_with_refresh
        return await download_item_with_refresh(self, task, item_index, item, destination, progress, control, route_profile, backend_name, secrets, metrics)

    def _intake_analyze(self, raw_url: str) -> dict[str, Any]:
        """Classify a pasted link for the Add window (file, hoster, folder, page, ...)."""
        from dataclasses import asdict
        from .shortlinks import is_catalogued, load_catalog, reads_like_page

        raw_url = raw_url.strip()
        if not raw_url:
            raise ValueError("Paste a link to check")
        url = raw_url if raw_url.lower().startswith("magnet:") else _normalize_input_url(raw_url)
        catalog = getattr(self, "_shortlink_catalog_cache", None)
        if catalog is None:
            catalog = self._shortlink_catalog_cache = load_catalog()

        def unwrap(target: str) -> tuple[str, list[dict[str, Any]]]:
            coro = self.shortlink_resolver.resolve_chain(target, None)
            if self._loop and self._loop.is_running():
                final_url, hops = asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=30)
            else:
                final_url, hops = asyncio.run(coro)
            return final_url, [asdict(hop) for hop in hops]

        return intake_analysis.analyze_link(
            url,
            inspect=self.plugins.inspect_url,
            provider_for=self.plugins.provider_for,
            is_shortlink=lambda target: is_catalogued(target, catalog) and not reads_like_page(target, catalog),
            unwrap_shortlink=unwrap,
            probe=intake_analysis.probe_url,
        )

    def _favicons(self):
        """Lazily created so engines that never show icons never touch the disk."""
        cache = getattr(self, "_favicon_cache", None)
        if cache is None:
            from .favicons import FaviconCache
            cache = self._favicon_cache = FaviconCache(self.data_dir / "favicons")
        return cache

    def _adblock(self):
        """Lazily created; the first use compiles the lists in the core."""
        blocker = getattr(self, "_ad_blocker", None)
        if blocker is None:
            from .adblock import AdBlocker
            blocker = self._ad_blocker = AdBlocker(self.data_dir)
        return blocker

    def _wipe_explore_on_launch(self) -> None:
        """Explore starts empty each launch: earlier captures are marked dismissed
        (kept so a re-sent capture is still recognised) and pasted links removed.
        Downloads and History are untouched."""
        dismissed = self.store.dismiss_all_capture_batches()
        links = self.store.list_links()
        for link in links:
            self.store.delete_link(link["id"])
        telemetry_bus.record(level="INFO", subsystem="engine:explore",
                             message=f"[EXPLORE_WIPED] {dismissed} captures dismissed, {len(links)} pasted links cleared on launch",
                             context={"dismissed": dismissed, "links": len(links)}, tier="engine")

    def _refresh_filter_lists_if_due(self) -> None:
        """Fetch the full lists in the background when enabled and a week old (or missing)."""
        network = self._ui_settings()["network"]
        if network.get("adblock", True) and network.get("adblockFullLists", True) and self._adblock().stale():
            threading.Thread(target=self._adblock().update, daemon=True, name="filter-lists").start()

    def crawl_page_matrix(
        self,
        url: str,
        force_headless: bool = False,
        auth: dict[str, Any] | None = None,
        source_url: str = "",
        request: str = "",
        search_id: str = "",
    ) -> dict[str, Any]:
        from .browser_solver import solver_daemon
        from .explore_auth import resolve_effective_auth
        from .explore_orchestrator import orchestrate_explore
        from .explore_visits import visit_for
        from .media_extractor import MediaExtractor

        eff_auth = resolve_effective_auth(url, auth, self.secrets)
        eff_auth.visit = visit_for(source_url, url)
        media_extractor = getattr(self, "_media_extractor", None)
        if media_extractor is None:
            media_extractor = self._media_extractor = MediaExtractor()
        adblock = self._adblock() if self._ui_settings()["network"].get("adblock", True) else None
        from .explore_captcha import CODE_SECONDS, ask_for_code, may_pass_check, run_with_verification

        code_deadline = time.monotonic() + CODE_SECONDS

        def crawl(verified_url: str, page: str = "") -> dict[str, Any]:
            side_page = bool(page)
            return orchestrate_explore(
                page or url,
                source_url=url if side_page else source_url,
                verified_url=verified_url,
                force_headless=force_headless and not side_page,
                auth=page_auth(url, page, auth, eff_auth, self.secrets) if side_page else eff_auth,
                plugins=self.plugins,
                media_extractor=media_extractor,
                solver_daemon=solver_daemon,
                flaresolverr=self.flaresolverr,
                event_loop=self._loop,
                adblock=adblock,
                favicons=self._favicons(),
                # A search opens many pages on its own; only a page the user chose may ask for a code.
                read_code=None if side_page else functools.partial(ask_for_code, self, url, code_deadline),
                # Its other pages wait for the search's solve budget, which grants `verified_url`.
                pass_check=(not side_page or bool(verified_url)) and may_pass_check(self, page or url),
            )

        if request:
            from .explore_request import SolveBudget, page_auth, search_page
            budget = SolveBudget()
            return search_page(self, request, url, lambda: run_with_verification(self, url, eff_auth, crawl),
                               lambda page: run_with_verification(
                                   self, page, page_auth(url, page, auth, eff_auth, self.secrets),
                                   lambda verified: crawl(verified, page), budget), search_id)
        return run_with_verification(self, url, eff_auth, crawl)

    def _logs_query(self, params: dict[str, Any]) -> dict[str, Any]:
        since_id = params.get("engine_since_id")
        if since_id is None:
            since_id = params.get("since_id")
        min_level = params.get("min_level")
        subsystem = params.get("subsystem")
        limit = int(params.get("limit", 200))
        events = telemetry_bus.query(
            since_id=int(since_id) if since_id is not None else None,
            min_level=str(min_level) if min_level else None,
            subsystem=str(subsystem) if subsystem else None,
            limit=limit,
        )
        for ev in events:
            ev.setdefault("source", "engine")
        engine_max_id = max((int(e.get("id") or 0) for e in events), default=int(since_id or 0))
        return {
            "events": events,
            "count": len(events),
            "engine_max_id": engine_max_id,
            "sources": ["engine"],
        }

    def _logs_clear(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        telemetry_bus.clear()
        return {"cleared": True}

    def _logs_export(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        target = params.get("target_path")
        path = telemetry_bus.export_snapshot(target)
        return {"export_path": str(path)}

    def _log_event(self, params: dict[str, Any]) -> dict[str, Any]:
        level = str(params.get("level", "INFO"))
        subsystem = str(params.get("subsystem", "ui:general"))
        message = str(params.get("message", ""))
        context = params.get("context") if isinstance(params.get("context"), dict) else None
        error = params.get("error") if isinstance(params.get("error"), dict) else None
        duration_ms = float(params["duration_ms"]) if "duration_ms" in params and params["duration_ms"] is not None else None
        tier = str(params.get("tier", "ui"))
        req_id = str(params["req_id"]) if isinstance(params.get("req_id"), str) and params["req_id"] else None
        task_id = str(params["task_id"]) if isinstance(params.get("task_id"), str) and params["task_id"] else None
        interaction_id = (
            str(params["interaction_id"])
            if isinstance(params.get("interaction_id"), str) and params["interaction_id"]
            else None
        )
        seq_id = telemetry_bus.record(
            level=level,
            subsystem=subsystem,
            message=message,
            context=context,
            error=error,
            duration_ms=duration_ms,
            tier=tier,
            req_id=req_id,
            task_id=task_id,
            interaction_id=interaction_id,
        )
        return {"recorded": True, "seq_id": seq_id}


from .task_runner import _adopt_file_name  # noqa: E402,F401


from .task_runner import _direct_html_rejection  # noqa: E402,F401


def _explore_preserve_reason(data_dir: str | Path) -> str | None:
    """Return the dev-mode reason to preserve Explore state on launch, or None to wipe."""
    if os.environ.get("MOSSDL_WIPE_EXPLORE_ON_LAUNCH") == "1":
        return None
    if os.environ.get("MOSSDL_KEEP_EXPLORE_ON_LAUNCH") == "1":
        return "MOSSDL_KEEP_EXPLORE_ON_LAUNCH=1"
    if os.environ.get("TRANSFER_DEV_RELOAD") == "1":
        return "TRANSFER_DEV_RELOAD=1"
    if Path(data_dir).name.endswith("-dev"):
        return "dev_data_dir"
    return None


def serve(data_dir: str, *, input_stream: Any | None = None, output_stream: Any | None = None,

          service: EngineService | None = None, token: str | None = None) -> None:
    """Serve authenticated JSON-RPC over stdio using the same headless gate as HTTP."""
    owned_service = service is None
    link = host_link.open_stdio() if owned_service and input_stream is None and output_stream is None and host_link.managed() else None
    service = service or EngineService(data_dir)
    bridge_server = None
    if owned_service:
        # The app itself (not a test harness): refresh week-old filter lists in
        # the background, on the active route, and expose the authenticated
        # local browser-extension bridge for the lightweight Rust native host.
        service.media_components.initialize()
        service._refresh_filter_lists_if_due()
        preserve_reason = _explore_preserve_reason(data_dir)
        if preserve_reason is not None:
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:explore",
                message=f"[EXPLORE_PRESERVED] Skipping launch wipe ({preserve_reason})",
                context={"reason": preserve_reason, "data_dir": str(data_dir)},
                tier="engine",
            )
        else:
            service._wipe_explore_on_launch()
        bridge_server = None
        if not service._managed_by_rust:
            try:
                from .browser_bridge import BrowserBridgeServer
                bridge_server = BrowserBridgeServer(data_dir, service.dispatch)
                bridge_port = bridge_server.start()
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:browser_bridge",
                    message=f"Browser bridge IPC listening on 127.0.0.1:{bridge_port}",
                    context={"port": bridge_port, "info_path": str(bridge_server.info_path)},
                    tier="engine",
                )
            except Exception as exc:
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:browser_bridge",
                    message=f"Could not start browser bridge IPC server: {exc}",
                    context={"error": str(exc)},
                    tier="engine",
                )
                bridge_server = None
    if link is None and input_stream is None and hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if output_stream is None and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    input_stream = input_stream or sys.stdin
    output_stream = output_stream or sys.stdout
    bootstrap_token = token or os.environ.get("TRANSFER_MANAGER_API_TOKEN")
    session: dict[str, Any] | None = None

    def token_from(request: dict[str, Any]) -> str:
        auth = request.get("auth")
        if isinstance(auth, dict):
            return str(auth.get("token") or auth.get("bearer") or "")
        return str(request.get("token") or "")

    emit_lock = link.write_lock if link else threading.Lock()

    def emit(response: dict[str, Any]) -> None:
        try:
            line_out = json.dumps(response, separators=(",", ":"), allow_nan=False) + "\n"
        except (TypeError, ValueError) as exc:
            # Without an answer the window would wait for this request until it times out.
            telemetry_bus.record(level="ERROR", subsystem="engine:rpc", message=f"[RPC_REPLY_NOT_JSON] {exc}",
                                 context={"id": response.get("id")})
            line_out = json.dumps({"jsonrpc": "2.0", "id": response.get("id"), "error": {
                "type": type(exc).__name__, "message": f"The engine's answer could not be sent: {exc}"}}) + "\n"
        with emit_lock:
            output_stream.write(line_out)
            output_stream.flush()

    def handle_request(request: dict[str, Any], active_session: dict[str, Any] | None) -> dict[str, Any]:
        corr_req_id = str(request.get("req_id")) if isinstance(request, dict) and request.get("req_id") else None
        corr_ix_id = str(request.get("interaction_id")) if isinstance(request, dict) and request.get("interaction_id") else None
        raw_params = request.get("params") if isinstance(request, dict) else None
        corr_task_id = extract_correlation_task_id(raw_params)
        with bind_log_context(req_id=corr_req_id, task_id=corr_task_id, interaction_id=corr_ix_id):
            try:
                if active_session is None:
                    if bootstrap_token is not None:
                        raise PermissionError("stdio hello is required before dispatch")
                    result = service.dispatch(request["method"], request.get("params", {}))
                else:
                    if str(request.get("client_id") or "") != str(active_session["client_id"]):
                        raise PermissionError("stdio client identity does not match hello")
                    result = pre_dispatch(service, request, active_session)
                return {"jsonrpc": "2.0", "id": request.get("id"), "result": result}
            except Exception as exc:
                import traceback
                trace = traceback.format_exc()
                method_name = request.get("method") if isinstance(request, dict) else "unknown"
                print(f"[ENGINE ERROR] RPC '{method_name}' failed: {type(exc).__name__}: {exc}\n{trace}", file=sys.stderr, flush=True)
                telemetry_bus.record(
                    level="ERROR",
                    subsystem="engine:rpc",
                    message=f"RPC '{method_name}' failed: {type(exc).__name__}: {exc}",
                    context={"method": method_name},
                    error={"type": type(exc).__name__, "message": _redact_diagnostic(str(exc)), "traceback": trace},
                    tier="engine",
                )
                return {"jsonrpc": "2.0", "id": request.get("id") if isinstance(request, dict) else None, "error": {
                    "type": type(exc).__name__, "message": _redact_diagnostic(str(exc)), "traceback": trace}}

    concurrent_stdio = input_stream is sys.stdin
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="engine-rpc") if concurrent_stdio else None

    try:
        for line in link.requests() if link else input_stream:
            if not line.strip():
                continue
            try:
                request = json.loads(line)
            except json.JSONDecodeError as exc:
                emit({"jsonrpc": "2.0", "id": None, "error": {"type": "JSONDecodeError", "message": str(exc)}})
                continue
            if not isinstance(request, dict):
                emit({"jsonrpc": "2.0", "id": None, "error": {"type": "ValueError", "message": "request must be JSON object"}})
                continue
            if session is None and request.get("method") == "hello":
                try:
                    params = request.get("params") or {}
                    if not isinstance(params, dict) or params.get("protocol_version", API_VERSION) != API_VERSION:
                        raise ValueError("unsupported stdio protocol version")
                    requested_client = str(params.get("client_id") or request.get("client_id") or "")
                    if not requested_client:
                        raise ValueError("stdio hello requires client_id")
                    auth_context = authenticate_headless_token(service, token_from({**request, **params}), bootstrap_token)
                    if auth_context is None or requested_client != str(auth_context["client_id"]):
                        raise PermissionError("invalid stdio credentials")
                    session = auth_context
                    emit({"jsonrpc": "2.0", "id": request.get("id"), "result": {
                        "type": "hello_ack", "protocol_version": API_VERSION,
                        "client_id": auth_context["client_id"],
                        "scopes": sorted(auth_context["scopes"]),
                    }})
                except Exception as exc:
                    emit({"jsonrpc": "2.0", "id": request.get("id"), "error": {
                        "type": type(exc).__name__, "message": _redact_diagnostic(str(exc))}})
                continue
            if pool is not None:
                active_sess = session
                pool.submit(lambda req=request, sess=active_sess: emit(handle_request(req, sess)))
            else:
                emit(handle_request(request, session))
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=False)
        if bridge_server is not None:
            bridge_server.close()
        if owned_service:
            service.close()


if __name__ == "__main__":
    _cli_args = [a for a in sys.argv[1:] if a != "--managed-by-rust-control-plane"]
    if "--managed-by-rust-control-plane" in sys.argv[1:]:
        os.environ["TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE"] = "1"
    serve(_cli_args[0] if _cli_args else str(Path.cwd() / ".transfer-manager"))
