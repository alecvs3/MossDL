from __future__ import annotations

import fnmatch
import json
import os
import logging
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from .errors import EngineError, NeedsCaptcha, NeedsUser, ProviderMappedError, ProviderQuarantined, ProviderUnavailable, QuotaExceeded
from .file_types import is_file_link
from .models import ResolvedItem
from .platform import subprocess_creationflags
from .plugin_catalog import ManifestError, PLUGIN_INDEX_FILENAME, load_manifest, load_plugin_index
from .plugin_worker import FROZEN_WORKER_FLAG
from .provider_sdk import (
    ProviderContractError,
    ProviderOperationRequest,
    ProviderOperationResult,
    declared_operations,
    validate_operation_envelope,
)
from .shortlinks import fetch_and_extract, looks_like_html_item

logger = logging.getLogger("engine.plugins")

# A quarantined provider is retried automatically once this has elapsed.
QUARANTINE_PROBATION_SECONDS = 300.0


def _mentions_login(detail: str) -> bool:
    low = detail.lower()
    return any(k in low for k in ("logged-in", "log in", "login", "cookies", "sign in", "authentication"))


def _login_cookies_error(detail: str) -> EngineError:
    return EngineError(
        f"This site requires login cookies to download ({detail[:180]}). "
        "Select your browser in Settings -> Media -> Browser cookies."
    )


def _gallery_login(secrets: Any, media_options: dict[str, Any] | None) -> dict[str, Any]:
    """The same login yt-dlp gets: cookies captured for the task, then the browser chosen in Settings."""
    from .media_tools import normalize_media_options
    cookies = secrets.get("cookies") if isinstance(secrets, dict) else None
    return {
        "cookies": cookies if isinstance(cookies, dict) else None,
        "browser": normalize_media_options(media_options).get("mediaCookiesBrowser") or None,
    }


def _filter_by_selected_item_ids(
    items: list[ResolvedItem],
    secrets: dict[str, Any] | None,
    *,
    provider_id: str = "",
    url: str = "",
) -> list[ResolvedItem]:
    """Filter multi-item provider results by ``secrets['selected_item_ids']``."""
    raw_sel = (secrets or {}).get("selected_item_ids")
    if raw_sel is None or not items:
        return items
    if isinstance(raw_sel, str):
        selected = {part.strip() for part in raw_sel.split(",") if part.strip()}
    elif isinstance(raw_sel, (list, tuple, set)):
        selected = {str(part).strip() for part in raw_sel if str(part).strip()}
    else:
        return items
    if not selected:
        return items
    matched = [
        it for it in items
        if (it.item_id is not None and str(it.item_id) in selected)
        or (it.relative_path and str(it.relative_path) in selected)
    ]
    if matched:
        return matched
    if len(items) > 1:
        logger.warning(
            "[SELECTED_ITEM_ID_UNMATCHED] provider=%s url=%s selected=%s returned=%d",
            provider_id, url, sorted(selected)[:8], len(items),
        )
    return items


def plugin_worker_command(plugin_dir: Path | str) -> list[str]:
    """Command line that starts one isolated provider worker.

    Source runs use the interpreter's module mode. A frozen (PyInstaller)
    engine has no ``-m``: ``sys.executable`` is the engine itself, so it gets
    the dedicated worker flag that ``engine_entrypoint`` dispatches on before
    normal engine startup. Without it the executable boots a second engine and
    every provider call fails with ``unknown engine method``.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, FROZEN_WORKER_FLAG, "--plugin-dir", str(plugin_dir)]
    return [sys.executable, "-m", "engine.plugin_worker", "--plugin-dir", str(plugin_dir)]


class PluginProcess:
    """Persistent isolated JSON-RPC worker for one validated plugin."""

    def __init__(self, plugin_dir: Path | str, timeout: float = 120.0) -> None:
        plugin_dir = Path(plugin_dir)
        if not plugin_dir.is_dir():
            plugin_dir = Path(__file__).resolve().parents[1] / "plugins" / str(plugin_dir)
        self.plugin_dir = plugin_dir.resolve()
        self.provider_id = self.plugin_dir.name
        self.timeout = timeout
        self.process: subprocess.Popen[str] | None = None
        self._stdout_queue: queue.Queue[str] = queue.Queue()
        self._stdout_reader: threading.Thread | None = None
        self._last_used = time.monotonic()
        self._spawn()
        self._lock = threading.RLock()

    def _spawn(self) -> None:
        """Start the worker; shared by the initial launch and every restart."""
        self.process = subprocess.Popen(
            plugin_worker_command(self.plugin_dir),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", cwd=str(Path(__file__).resolve().parent.parent),
            creationflags=subprocess_creationflags(),
        )
        self._stdout_queue = queue.Queue()
        self._start_stdout_reader()
        self._start_stderr_drain()
        self._id = 0

    def _start_stdout_reader(self) -> None:
        if self.process and self.process.stdout:
            proc_stdout = self.process.stdout
            out_queue = self._stdout_queue
            pid = self.provider_id

            def _read_stdout() -> None:
                try:
                    while True:
                        line = proc_stdout.readline()
                        out_queue.put(line)
                        if not line:
                            break
                except (OSError, ValueError):
                    out_queue.put("")

            self._stdout_reader = threading.Thread(
                target=_read_stdout,
                name=f"plugin-stdout-{pid}",
                daemon=True,
            )
            self._stdout_reader.start()

    def _start_stderr_drain(self) -> None:
        if self.process and self.process.stderr:
            proc_stderr = self.process.stderr
            pid = self.provider_id

            def _drain() -> None:
                try:
                    for line in iter(proc_stderr.readline, ""):
                        if not line:
                            break
                        stripped = line.rstrip()
                        if stripped.startswith("@@PLUGIN_TELEMETRY@@"):
                            try:
                                payload = json.loads(stripped[len("@@PLUGIN_TELEMETRY@@"):])
                                from .telemetry import telemetry_bus
                                telemetry_bus.record(
                                    level=str(payload.get("level") or "INFO"),
                                    subsystem=f"plugin:{pid}:{payload.get('subsystem') or 'provider'}",
                                    message=str(payload.get("message") or ""),
                                    context=payload.get("context") if isinstance(payload.get("context"), dict) else None,
                                )
                            except Exception:
                                pass
                            continue
                        if stripped.startswith("@@PLUGIN_CRITICAL@@"):
                            try:
                                from . import critical_trace
                                payload = json.loads(stripped[len("@@PLUGIN_CRITICAL@@"):])
                                if isinstance(payload, dict):
                                    critical_trace.ingest_external(payload)
                            except Exception:
                                pass
                            continue
                        if stripped.startswith("@@PLUGIN_WAIT@@"):
                            try:
                                payload = json.loads(stripped[len("@@PLUGIN_WAIT@@"):])
                                wait_cb = getattr(self, "_active_wait_notify", None)
                                if callable(wait_cb) and isinstance(payload, dict):
                                    wait_cb(str(payload.get("state") or "waiting"), dict(payload.get("context") or {}))
                            except Exception:
                                pass
                            continue
                        if any(err_kw in stripped for err_kw in ("Traceback", "Error", "Exception")):
                            logger.warning("[PLUGIN_WORKER %s] %s", pid, stripped)
                        else:
                            logger.debug("[PLUGIN_WORKER %s] %s", pid, stripped)
                except Exception:
                    pass

            threading.Thread(target=_drain, daemon=True).start()

    def _ensure_process(self) -> None:
        if self.process is None or self.process.poll() is not None or not self.process.stdin or not self.process.stdout:
            if self.process:
                exit_code = self.process.poll()
                logger.warning("[PLUGIN_WORKER %s] restarting worker (exit code %s)", self.provider_id, exit_code)
                try:
                    self.process.kill()
                except OSError as exc:
                    logger.debug("[PLUGIN_WORKER %s] stale worker kill failed: %s", self.provider_id, exc)
                for stream in (self.process.stdin, self.process.stdout):
                    if stream:
                        try:
                            stream.close()
                        except OSError as exc:
                            logger.debug("[PLUGIN_WORKER %s] stale pipe close failed: %s", self.provider_id, exc)
            self._spawn()

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        eff_timeout = timeout if timeout is not None else self.timeout
        with self._lock:
            self._ensure_process()
            if self.process.poll() is not None or not self.process.stdin or not self.process.stdout:
                raise EngineError(f"plugin {self.provider_id} worker is unavailable")
            self._id += 1
            self._last_used = time.monotonic()
            call_params = dict(params or {})
            # The worker is another process and never sees the engine's route
            # state; every call carries the route it must use.
            from . import route_http
            call_params["_route"] = {"proxy": route_http.active_proxy()}
            from . import critical_trace
            if critical_trace.active():
                call_params["_critical_trace"] = critical_trace.identity_payload()
            from . import provider_wait
            active_wait_op = provider_wait.operation.get()
            if active_wait_op is not None:
                def _forward_wait(state: str, ctx: dict[str, Any]) -> None:
                    active_wait_op.notify({
                        **ctx,
                        "task_id": active_wait_op.task_id,
                        "generation": active_wait_op.generation,
                        "wait_state": state,
                        "countdown_captured_at": time.time(),
                    })
                self._active_wait_notify = _forward_wait
            else:
                self._active_wait_notify = None
            try:
                self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": call_params}) + "\n")
                self.process.stdin.flush()
                deadline = time.monotonic() + eff_timeout
                line = None
                while True:
                    if active_wait_op is not None:
                        try:
                            active_wait_op.check()
                        except Exception:
                            self.close()
                            raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.close()
                        raise EngineError(f"plugin {self.provider_id} timed out")
                    try:
                        line = self._stdout_queue.get(timeout=min(0.25, remaining))
                        break
                    except queue.Empty:
                        continue
            finally:
                self._active_wait_notify = None
            if not line:
                raise EngineError(f"plugin {self.provider_id} exited unexpectedly")
            if len(line) > 4 * 1024 * 1024:
                self.close()
                raise EngineError(f"plugin {self.provider_id} response exceeded the output limit")
            try:
                response = json.loads(line)
            except json.JSONDecodeError as exc:
                failure = EngineError(f"plugin {self.provider_id} returned malformed JSON")
                failure.plugin_fault = True
                raise failure from exc
            if not isinstance(response, dict):
                failure = EngineError(f"plugin {self.provider_id} returned an invalid response")
                failure.plugin_fault = True
                raise failure
            if "error" in response:
                error = response["error"]
                if error.get("type") == "NeedsCaptcha" or (error.get("type") == "NeedsUser" and error.get("action") == "captcha"):
                    c = error.get("challenge") or {}
                    raise NeedsCaptcha(
                        error.get("message", "captcha required"),
                        captcha_type=c.get("captcha_type", "image_text"),
                        params=c.get("params", {}),
                        timeout=float(c.get("timeout_seconds", 90.0)),
                        challenge_id=c.get("challenge_id"),
                    )
                if error.get("type") == "NeedsUser":
                    raise NeedsUser(error.get("message", "user action required"), error.get("action", "user_action"), error.get("challenge"))
                if error.get("type") == "QuotaExceeded":
                    raise QuotaExceeded(error.get("message", "quota exceeded"), error.get("provider_id"),
                                        error.get("retry_after"), error.get("status_code"))
                if error.get("type") == "ProviderMappedError":
                    raise ProviderMappedError(error.get("message", "provider failed"), error.get("category", "unknown"),
                                              error.get("status_code"), error.get("retry_after"))
                failure = EngineError(error.get("message", "plugin failed"))
                # Provider-side availability/auth/quota responses are normal
                # outcomes and must not quarantine a healthy plugin process.
                failure.plugin_fault = error.get("type") not in {
                    "ProviderUnavailable", "HTTPError", "URLError", "TimeoutError", "ConnectionError"
                }
                raise failure
            return response.get("result")

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass


class PluginProcessPool:
    """Pool of up to max_workers persistent isolated JSON-RPC workers for one provider."""

    DEFAULT_IDLE_REAP_SECONDS = 120.0

    def __init__(
        self,
        plugin_dir: Path | str,
        max_workers: int = 3,
        timeout: float = 120.0,
        idle_reap_seconds: float | None = None,
    ) -> None:
        self.plugin_dir = Path(plugin_dir)
        self.max_workers = max(1, int(max_workers))
        self.timeout = timeout
        self.idle_reap_seconds = (
            float(self.DEFAULT_IDLE_REAP_SECONDS) if idle_reap_seconds is None else float(idle_reap_seconds)
        )
        self._available: queue.Queue[PluginProcess] = queue.Queue()
        self._all_processes: list[PluginProcess] = []
        self._lock = threading.Lock()
        self._closed = False
        self._reaper_timer: threading.Timer | None = None

    def _schedule_reaper_locked(self) -> None:
        if self._closed or self.idle_reap_seconds <= 0 or not self._all_processes:
            return
        if self._reaper_timer is not None and self._reaper_timer.is_alive():
            return
        delay = max(0.05, self.idle_reap_seconds)
        timer = threading.Timer(delay, self._reap_idle)
        timer.daemon = True
        self._reaper_timer = timer
        timer.start()

    def _reap_idle(self) -> None:
        to_close: list[PluginProcess] = []
        with self._lock:
            self._reaper_timer = None
            if self._closed:
                return
            now = time.monotonic()
            keep: list[PluginProcess] = []
            while not self._available.empty():
                try:
                    proc = self._available.get_nowait()
                except queue.Empty:
                    break
                if proc.process.poll() is not None or (now - proc._last_used) >= self.idle_reap_seconds:
                    to_close.append(proc)
                    if proc in self._all_processes:
                        self._all_processes.remove(proc)
                else:
                    keep.append(proc)
            for proc in keep:
                self._available.put(proc)
            if keep:
                self._schedule_reaper_locked()
        for proc in to_close:
            try:
                proc.close()
            except Exception as exc:
                logger.debug("[PLUGIN_WORKER %s] idle reap close failed: %s", proc.provider_id, exc)

    def acquire(self, timeout: float | None = None) -> PluginProcess:
        eff_timeout = timeout if timeout is not None else self.timeout
        with self._lock:
            if self._closed:
                raise EngineError(f"Plugin pool for {self.plugin_dir.name} is closed")
            while not self._available.empty():
                try:
                    proc = self._available.get_nowait()
                    if proc.process.poll() is None:
                        return proc
                    proc.close()
                    if proc in self._all_processes:
                        self._all_processes.remove(proc)
                except queue.Empty:
                    break

            if len(self._all_processes) < self.max_workers:
                proc = PluginProcess(self.plugin_dir, timeout=self.timeout)
                self._all_processes.append(proc)
                return proc

        try:
            proc = self._available.get(timeout=eff_timeout)
            if proc.process.poll() is not None:
                with self._lock:
                    proc.close()
                    if proc in self._all_processes:
                        self._all_processes.remove(proc)
                    proc = PluginProcess(self.plugin_dir, timeout=self.timeout)
                    self._all_processes.append(proc)
            return proc
        except queue.Empty as exc:
            raise EngineError(f"Timed out waiting for an available plugin worker for {self.plugin_dir.name}") from exc

    def release(self, proc: PluginProcess) -> None:
        with self._lock:
            if self._closed:
                proc.close()
                return
            if proc.process.poll() is None:
                proc._last_used = time.monotonic()
                self._available.put(proc)
                self._schedule_reaper_locked()
            else:
                proc.close()
                if proc in self._all_processes:
                    self._all_processes.remove(proc)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._reaper_timer is not None:
                self._reaper_timer.cancel()
                self._reaper_timer = None
            for proc in list(self._all_processes):
                try:
                    proc.close()
                except Exception:
                    pass
            self._all_processes.clear()
            while not self._available.empty():
                try:
                    self._available.get_nowait()
                except queue.Empty:
                    break


def _matches_manifest(manifest: dict[str, Any], url: str, parsed: Any | None = None) -> bool:
    import fnmatch
    import urllib.parse
    if parsed is None:
        parsed = urllib.parse.urlsplit(url)
    match = manifest.get("match", {})
    hostname = (parsed.hostname or "").lower()
    host_patterns = manifest.get("hosts", [])
    if match.get("schemes") and parsed.scheme not in match["schemes"]:
        return False
    if host_patterns:
        matched_host = False
        for pat in host_patterns:
            pat_lower = pat.lower()
            if pat_lower == "*" or hostname == pat_lower or hostname.endswith("." + pat_lower) or fnmatch.fnmatch(hostname, pat_lower):
                matched_host = True
                break
        if not matched_host:
            return False
    if match.get("path_regex") and re.search(match["path_regex"], parsed.path) is None:
        return False
    return True


class PluginRegistry:
    def __init__(self, external_dirs: list[str | Path] | None = None, health_store: Any | None = None) -> None:
        root = Path(__file__).resolve().parents[1] / "plugins"
        roots = [root]
        configured = external_dirs or [item for item in os.environ.get("TRANSFER_PLUGIN_DIRS", "").split(os.pathsep) if item]
        roots.extend(Path(item).resolve() for item in configured)
        self.plugin_dirs: dict[str, Path] = {}
        self.manifests: dict[str, dict[str, Any]] = {}
        self.order: list[str] = []
        self._processes: dict[str, PluginProcess] = {}
        self._pools: dict[str, PluginProcessPool] = {}
        self.health_store = health_store
        self._resource_manager: Any | None = None
        self.health: dict[str, dict[str, Any]] = {}
        for base in roots:
            if not base.is_dir():
                logger.info("[PLUGIN_DISCOVERY] provider root skipped: not a directory: %s", base)
                continue
            indexed, fallback_reason = load_plugin_index(base)
            if indexed is not None:
                logger.debug(
                    "[PLUGIN_DISCOVERY] loaded %d providers from %s",
                    len(indexed),
                    base / PLUGIN_INDEX_FILENAME,
                )
                for plugin_id, directory, manifest in indexed:
                    if plugin_id in self.plugin_dirs:
                        logger.debug("[PLUGIN_DISCOVERY] %s shadowed by %s", directory, self.plugin_dirs[plugin_id])
                        continue
                    self.manifests[plugin_id] = manifest
                    self.plugin_dirs[plugin_id] = directory
                    self.order.append(plugin_id)
                continue
            logger.debug(
                "[PLUGIN_DISCOVERY] falling back to manifest.jsonc scan for %s (reason=%s)",
                base,
                fallback_reason,
            )
            for directory in sorted(base.iterdir()):
                if not directory.is_dir():
                    continue
                if not (directory / "manifest.jsonc").is_file():
                    logger.debug("[PLUGIN_DISCOVERY] %s skipped: no manifest.jsonc", directory)
                    continue
                if directory.name in self.plugin_dirs:
                    logger.debug("[PLUGIN_DISCOVERY] %s shadowed by %s", directory, self.plugin_dirs[directory.name])
                    continue
                try:
                    self.manifests[directory.name] = load_manifest(directory)
                    self.plugin_dirs[directory.name] = directory
                    self.order.append(directory.name)
                except (ManifestError, OSError) as exc:
                    logger.warning("[PLUGIN_DISCOVERY] provider rejected: %s: %s", directory, exc)
                    continue
        if not self.order:
            logger.error("[PLUGIN_DISCOVERY] no providers installed; searched roots: %s",
                         [str(base) for base in roots])
        existing_health: dict[str, dict[str, Any]] = {}
        if health_store:
            try:
                existing_health = {
                    row["plugin_id"]: row
                    for row in health_store.list_plugin_health()
                    if isinstance(row, dict) and "plugin_id" in row
                }
            except Exception:
                existing_health = {}
        to_persist: list[dict[str, Any]] = []
        now_ts = time.time()
        for provider_id in self.order:
            persisted = existing_health.get(provider_id)
            self.health[provider_id] = persisted or {
                "plugin_id": provider_id, "version": self.manifests[provider_id].get("version", ""),
                "enabled": True, "quarantined": False, "failure_count": 0, "last_error": None,
            }
            if self.health[provider_id].get("quarantined"):
                updated_at = float(self.health[provider_id].get("updated_at") or 0)
                if updated_at and (now_ts - updated_at > QUARANTINE_PROBATION_SECONDS):
                    # Startup auto-healing: unquarantine on engine boot if 5m probation has elapsed
                    self.health[provider_id]["quarantined"] = False
                    self.health[provider_id]["failure_count"] = 0
                    to_persist.append(self.health[provider_id])
            elif health_store and not persisted:
                to_persist.append(self.health[provider_id])
        if health_store and to_persist:
            batch_fn = getattr(health_store, "save_plugin_health_batch", None)
            if callable(batch_fn):
                batch_fn(to_persist)
            else:
                for rec in to_persist:
                    self._persist_health(rec["plugin_id"])
        # Pre-index resolver providers by host for O(1) lookup on common URLs.
        self._specific_resolvers: list[str] = []
        self._catchall_resolvers: list[str] = []
        self._exact_host_index: dict[str, list[str]] = {}
        self._wildcard_host_resolvers: list[str] = []
        for provider_id in sorted(self.order):
            manifest = self.manifests[provider_id]
            if "resolver" not in manifest.get("roles", ["resolver"]):
                continue
            hosts = manifest.get("hosts") or []
            if hosts == ["*"]:
                self._catchall_resolvers.append(provider_id)
                continue
            self._specific_resolvers.append(provider_id)
            has_wildcard = False
            for pat in hosts:
                pat_l = str(pat).lower()
                if "*" in pat_l or "?" in pat_l or "[" in pat_l:
                    has_wildcard = True
                else:
                    self._exact_host_index.setdefault(pat_l, []).append(provider_id)
            if has_wildcard or not hosts:
                self._wildcard_host_resolvers.append(provider_id)

    def is_quarantined(self, provider_id: str) -> bool:
        health = self.health.get(provider_id, {})
        if not health.get("quarantined", False):
            return False
        # Probation TTL: auto-lift quarantine after 5 minutes so temporary faults recover
        updated_at = float(health.get("updated_at") or 0)
        if updated_at and (time.time() - updated_at > QUARANTINE_PROBATION_SECONDS):
            health["quarantined"] = False
            health["failure_count"] = 0
            self._persist_health(provider_id)
            return False
        return True

    def _persist_health(self, provider_id: str) -> None:
        value = self.health[provider_id]
        # The probation clock runs on this in-memory stamp; a missing one never
        # lifts a quarantine and one left over from startup lifts it at once.
        value["updated_at"] = time.time()
        if self.health_store:
            persisted = {key: item for key, item in value.items() if key not in {"plugin_id", "version"}}
            self.health_store.save_plugin_health(provider_id, value.get("version", ""), **persisted)

    def set_resource_manager(self, manager: Any) -> None:
        """Attach the engine-wide adaptive admission controller."""
        self._resource_manager = manager

    @staticmethod
    def _clearance_for(params: dict[str, Any] | None) -> dict[str, Any] | None:
        """Snapshot cached anti-bot clearance for the URL this call targets.

        Providers run in a separate process with their own (empty)
        ``clearance_cache``, so clearance won a solve ago in the engine never
        reached them: every sibling of a multipart package re-challenged even
        though valid cookies were sitting in the engine's cache. The snapshot
        travels with the request and is replanted in the worker.
        """
        from .http_client import clearance_cache

        url = str((params or {}).get("url") or (params or {}).get("input_url") or "")
        if not url:
            item = (params or {}).get("item")
            if isinstance(item, dict):
                url = str(item.get("source_url") or item.get("direct_url") or "")
        if not url:
            return None
        entry = clearance_cache.find_subdomain_clearance(url)
        if not entry:
            host = clearance_cache._normalize_domain(url)
            if host and host in getattr(clearance_cache, "_quarantined", {}):
                return {"domain": host, "quarantine": True}
            return None
        remaining = entry.ttl_seconds - (time.time() - entry.created_at)
        if remaining <= 0:
            return None
        return {
            "domain": entry.hostname,
            "cookies": dict(entry.cookies),
            "user_agent": entry.user_agent,
            "ttl_remaining": remaining,
        }

    def _call(self, provider_id: str, method: str, params: dict[str, Any] | None = None,
              timeout: float | None = None) -> Any:
        state = self.health.get(provider_id, {})
        if not state.get("enabled", True) or self.is_quarantined(provider_id):
            raise EngineError(f"provider {provider_id} is unavailable")
        clearance = self._clearance_for(params)
        if clearance is not None:
            params = {**(params or {}), "clearance": clearance}
        permit = None
        if self._resource_manager is not None:
            manifest_limits = self.manifests.get(provider_id, {}).get("limits", {}) or {}
            url = str((params or {}).get("url") or (params or {}).get("input_url") or "")
            host = (urllib.parse.urlsplit(url).hostname or provider_id).lower()
            account_raw = (params or {}).get("account")
            account = str((params or {}).get("account_ref") or (account_raw.get("id", "-") if isinstance(account_raw, dict) else "-"))
            permit = self._resource_manager.adaptive.acquire(
                f"{provider_id}:{account}:{host}",
                ceiling=int(manifest_limits.get("max_concurrent_items", self._resource_manager.policy.per_provider_transfers)),
                requests_per_second=float(manifest_limits.get("requests_per_second", 0) or 0),
            )
        pool = self._pool(provider_id)
        proc = pool.acquire(timeout=timeout)
        try:
            result = proc.call(method, params, timeout=timeout)
            if permit:
                permit.finish(True)
        except NeedsUser:
            if permit:
                permit.abandon()
            raise
        except (ProviderMappedError, QuotaExceeded) as exc:
            # A classified provider response (expired URL, quota, not-found,
            # etc.) is an expected runtime outcome, not an implementation
            # fault. Let the engine decide whether to refresh, retry, or fail
            # the task without quarantining the provider.
            if permit:
                permit.settle(exc)
            raise
        except EngineError as exc:
            if permit:
                permit.finish(False, status_code=getattr(exc, "status_code", None),
                              retry_after=getattr(exc, "retry_after", None))
            if not getattr(exc, "plugin_fault", True):
                raise
            value = self.health[provider_id]
            value["failure_count"] = int(value.get("failure_count", 0)) + 1
            value["last_error"] = str(exc)[:500]
            if value["failure_count"] >= 3:
                value["quarantined"] = True
            self._persist_health(provider_id)
            raise
        except Exception as exc:
            if permit:
                permit.finish(False, status_code=getattr(exc, "status_code", None),
                              retry_after=getattr(exc, "retry_after", None))
            raise
        finally:
            pool.release(proc)
        value = self.health[provider_id]
        if value.get("failure_count") or value.get("last_error") or value.get("quarantined"):
            value["failure_count"], value["last_error"], value["quarantined"] = 0, None, False
            self._persist_health(provider_id)
        return result

    def list_health(self) -> list[dict[str, Any]]:
        return [{"plugin_id": plugin_id, **value} for plugin_id, value in sorted(self.health.items())]

    def set_state(self, provider_id: str, enabled: bool | None = None,
                  quarantined: bool | None = None) -> dict[str, Any]:
        if provider_id not in self.health:
            raise KeyError("plugin not found")
        value = self.health[provider_id]
        if enabled is not None:
            value["enabled"] = bool(enabled)
        if quarantined is not None:
            value["quarantined"] = bool(quarantined)
            if not quarantined:
                value["failure_count"], value["last_error"] = 0, None
        self._persist_health(provider_id)
        return {"plugin_id": provider_id, **value}

    def manifests_with_health(self) -> list[dict[str, Any]]:
        return [{**self.manifests[plugin_id], "health": self.health.get(plugin_id, {})}
                for plugin_id in self.order]

    def provider_catalog(self) -> list[dict[str, Any]]:
        """Return safe provider presentation metadata for UI consumers."""
        return [{
            "id": provider_id,
            "display_name": self.manifests[provider_id].get("display_name") or provider_id,
            "icon": self.manifests[provider_id].get("icon"),
            "hosts": list(self.manifests[provider_id].get("hosts", [])),
            "enabled": bool(self.health.get(provider_id, {}).get("enabled", True)),
            # Appended for the Plugins page; earlier consumers ignore them.
            "capabilities": sorted(key for key, on in (self.manifests[provider_id].get("capabilities") or {}).items() if on),
            "roles": list(self.manifests[provider_id].get("roles") or []),
            "category": self.manifests[provider_id].get("category"),
        } for provider_id in self.order]

    def has_operation(self, provider_id: str, operation: str) -> bool:
        manifest = self.manifests.get(provider_id, {})
        if operation in declared_operations(manifest):
            return True
        if manifest.get("implementation") != "recipe":
            return False
        try:
            from .recipe_runtime import load_recipe
            recipe = load_recipe(self.plugin_dirs[provider_id], manifest)
            return operation in recipe.get("operations", {})
        except Exception:
            return False

    def call_capability(self, provider_id: str, operation: str,
                        params: dict[str, Any] | None = None) -> ProviderOperationResult:
        """Invoke a manifest-declared provider capability through the worker.

        The returned envelope is engine-owned; provider output never selects a
        task state, writes persistence, or acquires admission on its own.
        Legacy resolve/enumerate callers continue to use their list payloads.
        """
        if provider_id not in self.manifests:
            raise KeyError("plugin not found")
        if not self.health[provider_id].get("enabled", True) or self.is_quarantined(provider_id):
            raise EngineError(f"provider {provider_id} is unavailable")
        manifest = self.manifests[provider_id]
        if operation not in declared_operations(manifest):
            raise ProviderContractError(f"provider operation is not declared: {operation}")
        request = ProviderOperationRequest(provider_id, operation, params or {})
        value = self._call(provider_id, operation, request.params)
        validate_operation_envelope(provider_id, operation, value, declared=declared_operations(manifest))
        return ProviderOperationResult(provider_id, operation, value)

    def _pool(self, provider_id: str) -> PluginProcessPool:
        pool = self._pools.get(provider_id)
        if pool is None:
            # A host whose own wait is longer than a normal call says so in its manifest.
            seconds = float((self.manifests.get(provider_id, {}).get("limits") or {}).get("call_seconds") or 120.0)
            pool = PluginProcessPool(self.plugin_dirs[provider_id], max_workers=3, timeout=seconds)
            self._pools[provider_id] = pool
        return pool

    def _process(self, provider_id: str) -> PluginProcess:
        process = self._processes.get(provider_id)
        if process is None or process.process.poll() is not None:
            if process:
                process.close()
            process = PluginProcess(self.plugin_dirs[provider_id])
            self._processes[provider_id] = process
        return process

    def known_hosts(self) -> list[str]:
        """Every host a plugin names in its manifest."""
        return list(self._exact_host_index)

    def provider_for(self, url: str) -> str:
        parsed = urllib.parse.urlsplit(url)
        hostname = (parsed.hostname or "").lower()
        # Collect specific candidate providers via O(1) suffix lookup + wildcard manifests.
        candidates: list[str] = []
        seen: set[str] = set()
        if hostname:
            parts = hostname.split(".")
            for i in range(len(parts)):
                suffix = ".".join(parts[i:])
                for pid in self._exact_host_index.get(suffix, ()):
                    if pid not in seen:
                        seen.add(pid)
                        candidates.append(pid)
        for pid in self._wildcard_host_resolvers:
            if pid not in seen:
                seen.add(pid)
                candidates.append(pid)
        if len(candidates) > 1:
            candidates.sort()

        from .extractor_index import DEMOTED_TO_MEDIA_PLUGINS

        quarantined: list[str] = []
        for provider_id in candidates:
            if provider_id in DEMOTED_TO_MEDIA_PLUGINS:
                logger.info(
                    "[PLUGIN_DEMOTED] skipping legacy plugin %s for %s in favor of yt-dlp/gallery-dl",
                    provider_id, hostname,
                )
                continue
            reason = self._disqualified(provider_id, url, parsed)
            if reason is None:
                return provider_id
            hosts = self.manifests[provider_id].get("hosts") or []
            if reason == "quarantined" and hosts and "*" not in hosts:
                quarantined.append(provider_id)
        # A quarantined host must not become a generic download of its HTML
        # page. User-disabled providers do keep the catch-all: that is a choice.
        if quarantined:
            raise self._quarantine_error(quarantined[0])

        # Finally check catch-all resolvers (generic, media, etc.)
        for provider_id in self._catchall_resolvers:
            if self._disqualified(provider_id, url, parsed) is None:
                return provider_id
        raise EngineError("no installed provider recognizes this URL")

    def _disqualified(self, provider_id: str, url: str, parsed: Any) -> str | None:
        """Why this provider cannot take the URL, or None when it can."""
        reason: str | None = None
        error: str | None = None
        manifest = self.manifests[provider_id]
        if not _matches_manifest(manifest, url, parsed=parsed):
            # Routine for the wildcard providers offered to every URL.
            logger.debug("[PROVIDER_SKIPPED] %s: manifest_mismatch", provider_id)
            return "manifest_mismatch"
        if not self.health[provider_id].get("enabled", True):
            reason = "disabled"
        elif self.is_quarantined(provider_id):
            reason, error = "quarantined", self.health[provider_id].get("last_error")
        elif manifest.get("hooks", {}).get("match"):
            try:
                if not self._call(provider_id, "match", {"url": url}):
                    reason = "match_declined"
            except EngineError as exc:
                reason, error = "match_failed", str(exc)[:500]
        if reason is not None:
            from .telemetry import telemetry_bus
            telemetry_bus.record(
                level="WARN" if reason in {"quarantined", "match_failed"} else "INFO",
                subsystem="engine:plugins",
                message="[PROVIDER_SKIPPED] Provider disqualified for URL",
                context={"provider_id": provider_id, "host": parsed.hostname or "",
                         "reason": reason, "last_error": error},
            )
        return reason

    def _quarantine_error(self, provider_id: str) -> ProviderQuarantined:
        since = float(self.health[provider_id].get("updated_at") or time.time())
        remaining = max(1.0, since + QUARANTINE_PROBATION_SECONDS - time.time())
        return ProviderQuarantined(
            provider_id, self.manifests[provider_id].get("display_name") or provider_id, remaining)

    def detect_provider(self, url: str) -> str | None:
        try:
            return self.provider_for(url)
        except ProviderQuarantined as exc:
            return exc.provider_id
        except Exception:
            return None

    def inspect_url(self, url: str) -> dict[str, Any]:
        provider_id = self.provider_for(url)
        manifest = self.manifests[provider_id]
        capabilities = manifest.get("capabilities", {})
        if isinstance(capabilities, list):
            capabilities = {str(value): True for value in capabilities}
        capabilities = {str(key): value for key, value in capabilities.items()}
        has_enumerate = self.has_operation(provider_id, "enumerate")
        has_resolve = self.has_operation(provider_id, "resolve")
        tree_picker = bool(capabilities.get("folders") and has_enumerate)
        return {
            "provider_id": provider_id,
            "display_name": manifest.get("display_name") or provider_id,
            "capabilities": {**capabilities, "enumerate": has_enumerate, "resolve": has_resolve},
            "hooks": {operation: self.has_operation(provider_id, operation)
                      for operation in ("metadata", "enumerate", "resolve", "refresh", "authenticate")},
            "ui_mode": "tree_picker" if tree_picker else "download",
        }

    def resolve(self, url: str, secrets: dict[str, str] | None = None,
                timeout: float | None = None) -> list[ResolvedItem]:
        provider_id = self.provider_for(url)
        if provider_id == "generic":
            from .providers.generic import GenericProvider
            return GenericProvider.resolve(url, secrets or {})
        result = self._call(provider_id, "resolve", {"url": url, "secrets": secrets or {}}, timeout=timeout)
        items = [ResolvedItem(**item) for item in result]
        return _filter_by_selected_item_ids(items, secrets, provider_id=provider_id, url=url)

    def refresh(self, item: ResolvedItem, reason: str, secrets: dict[str, str] | None = None,
                status_code: int | None = None) -> list[ResolvedItem]:
        provider_id = item.provider
        if provider_id == "media" and item.source_url:
            from .media_extractor import MediaExtractor
            extractor = getattr(self, "_media_extractor", None)
            if extractor is None:
                extractor = self._media_extractor = MediaExtractor()
            if extractor.available and extractor.can_handle(item.source_url):
                fmt_id = str((item.metadata or {}).get("format_id") or "best")
                cookies = secrets.get("cookies") if isinstance(secrets, dict) else None
                user_agent = secrets.get("user_agent") if isinstance(secrets, dict) else None
                refreshed = extractor.extract(
                    item.source_url,
                    select_format=fmt_id,
                    cookies=cookies if isinstance(cookies, dict) else None,
                    user_agent=str(user_agent) if user_agent else None,
                )
                if refreshed and refreshed.get("resolved_item"):
                    return [refreshed["resolved_item"]]
            return []
        if provider_id not in self.plugin_dirs or not self.has_operation(provider_id, "refresh"):
            return []
        result = self._call(provider_id, "refresh", {"item": item.to_dict(), "reason": reason,
                                                       "status_code": status_code, "secrets": secrets or {}})
        return [ResolvedItem(**value) for value in result]

    def _enumerate_generic_collection(self, url: str, found_on: str = "") -> list[ResolvedItem]:
        """Try gallery-dl, S3 bucket XML, RSS/Atom/Podcast/Sitemap XML, and Open-Dir HTML."""
        from .gallery_extractor import GalleryExtractor
        gdl = GalleryExtractor()
        if gdl.can_handle(url):
            res = gdl.enumerate(url)
            if res and res.get("resolved_items"):
                return list(res["resolved_items"])
        try:
            import urllib.request
            from . import route_http
            from .feed_extractor import is_xml_feed_response, parse_feed_bytes
            from .opendir_extractor import (
                is_open_directory_html,
                is_s3_bucket_xml,
                parse_open_directory_html,
                parse_s3_bucket_xml,
            )
            referer = route_http.source_referer(found_on, url)
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MossDL/1.0", **({"Referer": referer} if referer else {})},
            )
            with route_http.urlopen(req, timeout=12) as resp:
                ct = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                disp = (resp.headers.get("Content-Disposition") or "").lower()
                if "attachment" in disp or (ct and ct not in {
                    "text/html", "application/xhtml+xml", "application/xml", "text/xml",
                    "application/rss+xml", "application/atom+xml", "application/rdf+xml",
                }):
                    return []
                body = resp.read(2 * 1024 * 1024)
            parsed_col = None
            if is_s3_bucket_xml(body):
                parsed_col = parse_s3_bucket_xml(body, url)
            elif is_xml_feed_response(ct, body):
                parsed_col = parse_feed_bytes(body, url)
            elif is_open_directory_html(body):
                parsed_col = parse_open_directory_html(body, url)
            if parsed_col and parsed_col.get("resolved_items"):
                return list(parsed_col["resolved_items"])
        except Exception as exc:
            logger.info("[ENUMERATE_GENERIC] non-collection or fetch skipped for %s: %s", url, exc)
        return []

    def enumerate(self, url: str, secrets: dict[str, str] | None = None) -> list[ResolvedItem]:
        provider_id = self.provider_for(url)
        if provider_id == "generic":
            items = self._enumerate_generic_collection(url)
            if items:
                return items
        if not self.has_operation(provider_id, "enumerate"):
            return self.resolve(url, secrets)
        try:
            result = self._call(provider_id, "enumerate", {"url": url, "secrets": secrets or {}})
            if result:
                return [ResolvedItem(**value) for value in result]
        except Exception as err:
            if self.has_operation(provider_id, "resolve"):
                try:
                    resolved = self.resolve(url, secrets)
                    if resolved:
                        return resolved
                except Exception:
                    pass
            raise err
        if self.has_operation(provider_id, "resolve"):
            try:
                resolved = self.resolve(url, secrets)
                if resolved:
                    return resolved
            except Exception:
                pass
        return []

    def describe(self, url: str, timeout: float = 25.0) -> list[ResolvedItem]:
        """What a link holds, from a plugin that can tell by reading a page or an API. Never falls back to resolve().

        A lookup is a convenience, so it neither counts against the plugin's health nor touches the
        host limits that downloads learn from. engine/file_details.py limits and caches these calls.
        """
        provider_id = self.provider_for(url)
        if not self.can_describe(provider_id):
            raise ProviderUnavailable(f"{provider_id} cannot name a file without downloading it")
        params: dict[str, Any] = {"url": url, "secrets": {}}
        clearance = self._clearance_for(params)
        if clearance is not None:
            params["clearance"] = clearance
        pool = self._pool(provider_id)
        proc = pool.acquire(timeout=timeout)
        try:
            return [ResolvedItem(**item) for item in proc.call("describe", params, timeout=timeout)]
        finally:
            pool.release(proc)

    def can_describe(self, provider_id: str) -> bool:
        usable = self.health.get(provider_id, {}).get("enabled", True) and not self.is_quarantined(provider_id)
        return usable and self.has_operation(provider_id, "describe")

    def extract_links(self, url: str, secrets: dict[str, str] | None = None) -> list[ResolvedItem]:
        for provider_id in sorted(self.order, key=lambda value: (value != "shortlink", value)):
            manifest = self.manifests[provider_id]
            if "decrypter" not in manifest.get("roles", []) or not self.has_operation(provider_id, "extract_links"):
                continue
            if not self.health[provider_id].get("enabled", True) or self.is_quarantined(provider_id):
                continue
            if self._call(provider_id, "match", {"url": url}):
                result = self._call(provider_id, "extract_links", {"url": url, "secrets": secrets or {}})
                if result:
                    return [ResolvedItem(**value) for value in result]
        return []

    def shortlink_extract(self, url: str, secrets: dict[str, str] | None = None) -> list[ResolvedItem]:
        if "shortlink" not in self.plugin_dirs or not self.health["shortlink"].get("enabled", True):
            return []
        if is_file_link(url):
            return []
        from .shortlinks import is_catalogued, load_catalog
        catalog = getattr(self, "_shortlink_catalog", None)
        if catalog is None:
            catalog = load_catalog()
            self._shortlink_catalog = catalog
        if not is_catalogued(url, catalog):
            return []
        result = self._call("shortlink", "extract_links", {"url": url, "secrets": secrets or {}})
        return [ResolvedItem(**value) for value in result]

    def resolve_chain(self, url: str, secrets: dict[str, str] | None = None, max_hops: int = 8,
                      on_hop: Any | None = None, *, media_options: dict[str, Any] | None = None,
                      ffmpeg_available: bool = False) -> list[ResolvedItem]:
        current = url
        visited = {current}
        traversed_shortlink = False
        for hop in range(max_hops):
            try:
                matched_provider = self.provider_for(current)
            except EngineError:
                matched_provider = "generic"
            if matched_provider == "generic":
                from .media_extractor import MediaExtractor, is_client_challenge_error
                extractor = getattr(self, "_media_extractor", None)
                if extractor is None:
                    extractor = self._media_extractor = MediaExtractor()
                if extractor.available and extractor.can_handle(current):
                    if on_hop and traversed_shortlink:
                        on_hop(hop, current, "provider")
                    cookies = secrets.get("cookies") if isinstance(secrets, dict) else None
                    user_agent = secrets.get("user_agent") if isinstance(secrets, dict) else None
                    media_res = extractor.extract(
                        current,
                        media_options=media_options,
                        ffmpeg_available=ffmpeg_available,
                        cookies=cookies if isinstance(cookies, dict) else None,
                        user_agent=str(user_agent) if user_agent else None,
                    )
                    if media_res:
                        items = media_res.get("resolved_items")
                        if items:
                            return list(items)
                        if media_res.get("resolved_item"):
                            return [media_res["resolved_item"]]
                    # Logged yt-dlp -> gallery-dl fallback for image/photo posts on overlap hosts
                    # (e.g. Instagram carousels, Reddit galleries, Twitter/X photos, TikTok slideshows).
                    from .gallery_extractor import GalleryExtractor
                    gdl = GalleryExtractor()
                    login = _gallery_login(secrets, media_options)
                    if gdl.can_handle(current):
                        logger.info("[MEDIA_FALLBACK] yt-dlp found 0 streams for %s; trying gallery-dl", current)
                        gal_res = gdl.enumerate(current, **login)
                        if gal_res and gal_res.get("resolved_items"):
                            return list(gal_res["resolved_items"])
                    err_detail = str(getattr(extractor, "last_error", "") or "").strip()
                    if err_detail:
                        if _mentions_login(err_detail):
                            raise _login_cookies_error(err_detail)
                        if is_client_challenge_error(err_detail):
                            raise NeedsCaptcha(
                                f"This site served an anti-bot challenge ({err_detail[:160]}). "
                                "Complete verification in your browser or set Browser cookies in Settings -> Media.",
                                "browser_session",
                                params={
                                    "url": current,
                                    "page_url": current,
                                    "response_reason": "client_challenge",
                                },
                            )
                        # yt-dlp may only say "unable to extract" where gallery-dl was sent to a login page.
                        gal_err = str(gdl.last_error or "").strip()
                        if _mentions_login(gal_err):
                            raise _login_cookies_error(gal_err)
                        raise EngineError(f"Media extraction failed: {err_detail[:240]}")
                    raise EngineError(
                        "No downloadable media streams were found at this link. "
                        "If this is a playlist, set, or artist profile, open it in Add Download and select individual tracks."
                    )
                # Gallery-only hosts (Pixiv, Danbooru, ArtStation, Imgur, etc.)
                from .gallery_extractor import GalleryExtractor
                gdl = GalleryExtractor()
                if gdl.can_handle(current):
                    if on_hop and traversed_shortlink:
                        on_hop(hop, current, "provider")
                    gal_res = gdl.enumerate(current, **_gallery_login(secrets, media_options))
                    if gal_res and gal_res.get("resolved_items"):
                        return _filter_by_selected_item_ids(
                            list(gal_res["resolved_items"]), secrets, provider_id="gallery-dl", url=current
                        )
                    gal_err = str(getattr(gdl, "last_error", "") or "").strip()
                    if gal_err:
                        if _mentions_login(gal_err):
                            raise _login_cookies_error(gal_err)
                        raise EngineError(f"Gallery extraction failed: {gal_err[:220]}")
                    raise EngineError(
                        "No downloadable gallery items were found at this link. "
                        "This page may not be a supported album/post URL or may require login cookies."
                    )
                extracted = self.shortlink_extract(current, secrets)
            else:
                extracted = []
            if not extracted:
                if on_hop and traversed_shortlink:
                    on_hop(hop, current, "provider")
                if matched_provider == "generic":
                    col_items = self._enumerate_generic_collection(current, str((secrets or {}).get("referer") or ""))
                    if col_items:
                        return _filter_by_selected_item_ids(
                            col_items, secrets, provider_id=matched_provider, url=current
                        )
                resolved = self.resolve(current, secrets)
                # Generic HTTP resolution follows redirects for metadata, but
                # the final URL may belong to a first-party provider or be an
                # HTML download page. Re-enter the provider chain so a t.co,
                # bit.ly, or similar redirect is not treated as the file.
                redirect_target = None
                if len(resolved) == 1 and resolved[0].provider == "generic":
                    metadata = resolved[0].metadata or {}
                    candidate = metadata.get("final_url")
                    if metadata.get("redirected") and isinstance(candidate, str) and candidate:
                        redirect_target = candidate
                if redirect_target and redirect_target not in visited:
                    try:
                        target_provider = self.provider_for(redirect_target)
                    except ProviderQuarantined:
                        raise
                    except EngineError:
                        target_provider = "generic"
                    if target_provider != "generic":
                        visited.add(redirect_target)
                        current = redirect_target
                        traversed_shortlink = True
                        continue
                    if resolved and all(looks_like_html_item(item) for item in resolved):
                        try:
                            candidates = fetch_and_extract(redirect_target)
                        except Exception:
                            candidates = []
                        candidates = [candidate for candidate in candidates if candidate not in visited]
                        if len(candidates) == 1:
                            visited.add(candidates[0])
                            current = candidates[0]
                            traversed_shortlink = True
                            continue
                        raise NeedsUser(
                            "Redirect ended on an HTML download page that needs a selectable link or browser interaction",
                            "browser_handoff",
                            {"url": redirect_target, "reason": "redirected_html", "candidate_count": len(candidates)},
                        )
                # An intermediate HTML page must never be silently admitted as
                # the downloaded file after a shortlink hop. Give the bounded
                # static extractor one last chance, then require the browser
                # for timers, scripts, login, or CAPTCHA.
                if traversed_shortlink and resolved and all(looks_like_html_item(item) for item in resolved):
                    try:
                        candidates = fetch_and_extract(current)
                    except Exception:
                        candidates = []
                    candidates = [candidate for candidate in candidates if candidate not in visited]
                    if len(candidates) == 1:
                        current = candidates[0]
                        visited.add(current)
                        traversed_shortlink = True
                        continue
                    raise NeedsUser(
                        "Shortlink chain ended on an HTML/interstitial page that needs browser interaction",
                        "browser_handoff",
                        {"url": current, "reason": "html_interstitial", "candidate_count": len(candidates)},
                    )
                return resolved
            if on_hop:
                on_hop(hop, current, "shortlink")
            traversed_shortlink = True
            target = extracted[0].direct_url
            if not target or target in visited:
                raise EngineError("shortlink resolution loop detected")
            visited.add(target)
            current = target
        raise EngineError("shortlink chain exceeded the maximum hop count")

    def authenticate(self, provider_id: str, params: dict[str, Any]) -> Any:
        if provider_id not in self.manifests:
            raise KeyError("plugin not found")
        if not self.has_operation(provider_id, "authenticate"):
            raise EngineError("plugin does not provide account authentication")
        return self._call(provider_id, "authenticate", params)

    def media_metadata(self, url: str) -> Any:
        for provider_id in self.order:
            manifest = self.manifests[provider_id]
            if "media" not in manifest.get("roles", []) or not self.health[provider_id].get("enabled", True):
                continue
            if self._call(provider_id, "match", {"url": url}):
                if not self.has_operation(provider_id, "metadata"):
                    continue
                return self._call(provider_id, "metadata", {"url": url})
        raise EngineError("no media manifest plugin recognizes this URL")

    def close(self) -> None:
        lookups = getattr(self, "_file_details", None)
        if lookups is not None:
            lookups.close()
        for pool in list(self._pools.values()):
            pool.close()
        self._pools.clear()
        for process in list(self._processes.values()):
            process.close()
        self._processes.clear()
