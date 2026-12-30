"""RPC handlers for the settings_routes domain (extracted from EngineService._dispatch_internal)."""
from __future__ import annotations

from typing import Any
from .. import route_http
from ..autostart import get_user_autostart
from ..autostart import set_user_autostart
from ..limits import normalize_bandwidth_rate
from ..notifications import deliver
from ..paths import effective_directory
from ..paths import validate_directory
from ..paths import validate_save_directory
from ..routes import RouteManager
from ..telemetry import telemetry_bus
from pathlib import Path
import asyncio
import time

METHODS: tuple[str, ...] = (
    "ui_snapshot",
    "ui_settings_get",
    "ui_settings_update",
    "settings_export",
    "settings_import_preview",
    "settings_import_apply",
    "aria2_status",
    "aria2_start",
    "aria2_stop",
    "backup_create",
    "backup_restore",
    "secret_put",
    "secret_rotate",
    "secret_delete",
    "secret_validate",
    "cnl_get_status",
    "cnl_set_enabled",
    "cnl_retry_bind",
    "clipboard_get_status",
    "clipboard_set_enabled",
    "clipboard_set_autostart",
    "clipboard_get_autostart",
    "app_set_autostart",
    "app_get_autostart",
    "list_bandwidth_profiles",
    "save_bandwidth_profile",
    "delete_bandwidth_profile",
    "set_bandwidth_rate",
    "get_effective_bandwidth",
    "bandwidth_admission",
    "list_notification_sinks",
    "delete_notification_sink",
    "save_notification_sink",
    "flush_notifications",
    "get_download_directory",
    "set_download_directory",
    "validate_download_directory",
    "get_archive_directory",
    "set_archive_directory",
    "list_route_profiles",
    "routes_list",
    "route_list",
    "save_route_profile",
    "route_save",
    "delete_route_profile",
    "route_delete",
    "route_save_wireguard",
    "adblock_status",
    "adblock_update",
    "tunnel_status",
    "vpn_connect",
    "vpn_disconnect",
    "vpn_status",
    "tailscale_status",
    "tailscale_set_exit_node",
    "expressvpn_status",
    "expressvpn_login",
    "expressvpn_logout",
    "expressvpn_install",
    "expressvpn_connect",
    "expressvpn_disconnect",
    "vpn_get_default",
    "vpn_set_default",
    "tor_detect",
    "tor_rotate_circuit",
    "route_health",
    "fetch_public_proxies",
    "routes_fetch_public_proxies",
    "route_next_healthy",
    "vpn_rotate",
    "test_proxy_download",
    "routes_test_proxy_download",
    "record_route_attempt",
    "list_route_attempts",
    "next_route_profile",
    "route_switch_allowed",
    "route_import_wireguard",
    "vpn_detect_adapters",
    "vpn_apps_state",
    "route_list_active_pool",
)


def handle(self: Any, method: str, params: dict[str, Any]) -> Any:
    if method == "ui_snapshot":
        return self._ui_snapshot(
            sections=params.get("sections"),
            known_revisions=params.get("known_revisions"),
        )
    if method == "ui_settings_get":
        return self._ui_settings()
    if method == "ui_settings_update":
        settings, changed, revision = self._save_ui_settings(params.get("settings", {}))
        return {"settings": settings, "changed": changed, "revision": revision}
    if method == "settings_export":
        from ..settings_export import export_settings, export_settings_text
        current = self._ui_settings()
        return {"bundle": export_settings(current), "text": export_settings_text(current)}
    if method == "settings_import_preview":
        from ..settings_export import compute_settings_diff, parse_import_bundle
        raw = params.get("bundle") if params.get("bundle") is not None else params.get("text", "")
        accepted, unknown = parse_import_bundle(raw)
        diffs = compute_settings_diff(self._ui_settings(), accepted)
        return {
            "diffs": [
                {
                    "section": d.section,
                    "key": d.key,
                    "current_value": d.current_value,
                    "incoming_value": d.incoming_value,
                    "default_checked": d.default_checked,
                    "warning": d.warning,
                }
                for d in diffs
            ],
            "unknown_sections": sorted(unknown.keys()),
        }
    if method == "settings_import_apply":
        from ..settings_export import apply_selected_diff, compute_settings_diff, parse_import_bundle
        raw = params.get("bundle") if params.get("bundle") is not None else params.get("text", "")
        accepted, _unknown = parse_import_bundle(raw)
        diffs = compute_settings_diff(self._ui_settings(), accepted)
        raw_selected = params.get("selected")
        if isinstance(raw_selected, list):
            selected = {
                (str(item["section"]), str(item["key"]))
                for item in raw_selected
                if isinstance(item, dict) and "section" in item and "key" in item
            }
        else:
            selected = {(d.section, d.key) for d in diffs if d.default_checked}
        updated = apply_selected_diff(self._ui_settings(), diffs, selected)
        merged_patch: dict[str, dict[str, Any]] = {}
        for d in diffs:
            if (d.section, d.key) in selected:
                merged_patch.setdefault(d.section, {})[d.key] = updated[d.section][d.key]
        settings, changed, revision = self._save_ui_settings(merged_patch)
        return {"settings": settings, "changed": changed, "revision": revision, "applied_count": len(selected)}
    if method in {"aria2_status", "aria2_start", "aria2_stop"}:
        return {"running": False, "host": "127.0.0.1", "port": 0, "allow_origin_all": False, "error": "handled by native Rust control plane"}
    if method == "backup_create":
        target = Path(params.get("path") or (self.data_dir / "backups" / f"transfer-{int(time.time())}.sqlite3"))
        return {"path": self.store.backup_database(target), "migration": self.store.migration_status()}
    if method == "backup_restore":
        target = Path(params["destination"]).resolve()
        return {"path": self.store.restore_database(params["source"], target), "migration": self.store.migration_status()}
    if method == "secret_put":
        value = str(params["value"])
        name = params.get("name")
        reference = self.secrets.put(value, kind=params.get("kind", "opaque"), name=name)
        if name == "captcha-2captcha":
            self.captcha.twocaptcha.api_key = value
        return {"credential_ref": reference}
    if method == "secret_rotate":
        return {"credential_ref": self.secrets.rotate(params["credential_ref"], params["value"])}
    if method == "secret_delete":
        return {"deleted": self.secrets.delete(params["credential_ref"])}
    if method == "secret_validate":
        return {"credential_ref": self.secrets.validate(params["credential_ref"])}
    if method == "cnl_get_status":
        return self._cnl_status()
    if method == "cnl_set_enabled":
        enabled = bool(params.get("enabled", False))
        self._save_ui_settings({"general": {"clickNLoad": enabled}})
        return self._cnl_status()
    if method == "cnl_retry_bind":
        if self._cnl_server_instance is not None:
            self._cnl_server_instance.stop()
        if not self._managed_by_rust and bool(self._ui_settings()["general"].get("clickNLoad", False)):
            return self._ensure_cnl_server().start()
        return self._cnl_status()
    if method == "clipboard_get_status":
        return {"enabled": bool(self._clipboard_watcher.enabled), "supported": hasattr(__import__("ctypes"), "windll")}
    if method == "clipboard_set_enabled":
        enabled = bool(params.get("enabled", False))
        self.store.set_setting("clipboard_watcher_enabled", enabled)
        if enabled:
            self._clipboard_watcher.start()
        else:
            self._clipboard_watcher.stop()
        return {"enabled": enabled}
    if method == "clipboard_set_autostart":
        consent = bool(params.get("consent", False))
        enabled = bool(params.get("enabled", False)) and consent
        registration = set_user_autostart(enabled, command=params.get("command"), data_dir=self.data_dir) if consent else set_user_autostart(False, data_dir=self.data_dir)
        self.store.set_setting("clipboard_autostart_consent", consent)
        self.store.set_setting("clipboard_autostart_enabled", bool(registration.get("enabled")))
        return {**registration, "consent": consent}
    if method == "clipboard_get_autostart":
        return {**get_user_autostart(), "consent": bool(self.store.get_setting("clipboard_autostart_consent", False))}
    if method == "app_set_autostart":
        enabled = bool(params.get("enabled", False))
        result = set_user_autostart(enabled, command=params.get("command"), data_dir=self.data_dir,
                                    value_name="TransferManager")
        self.store.set_setting("app_autostart_enabled", bool(result.get("enabled")))
        return result
    if method == "app_get_autostart":
        return get_user_autostart("TransferManager")
    if method == "list_bandwidth_profiles":
        return self.store.list_bandwidth_profiles(params.get("scope"), params.get("scope_key"))
    if method == "save_bandwidth_profile":
        profile = dict(params)
        if not profile.get("id"):
            raise ValueError("bandwidth profile id is required")
        result = self.store.save_bandwidth_profile(profile)
        effective, scope = self._effective_bandwidth_details()
        if self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self.resources.set_bandwidth_rate(effective), self._loop).result(timeout=5)
        self.rust_backend.bandwidth_rate = effective
        self.events.emit("BandwidthPolicyChanged", None, {"profile_id": profile["id"],
                                                           "effective_rate": effective, "scope": scope,
                                                           "unit": "bytes_per_second"})
        return result
    if method == "delete_bandwidth_profile":
        self.store.delete_bandwidth_profile(params["id"])
        return {"deleted": params["id"]}
    if method == "set_bandwidth_rate":
        rate = normalize_bandwidth_rate(params.get("rate_bytes_per_second", 0))
        future = asyncio.run_coroutine_threadsafe(self.resources.set_bandwidth_rate(rate), self._loop)
        future.result(timeout=5)
        self.rust_backend.bandwidth_rate = rate
        self.store.set_setting("bandwidth_rate_override", rate)
        return {"rate_bytes_per_second": rate}
    if method == "get_effective_bandwidth":
        rate, scope = self._effective_bandwidth_details(params.get("task_id"), params.get("queue_id"),
                                                         params.get("provider_id"), params.get("account_id"))
        return {"rate_bytes_per_second": rate, "scope": scope, "unit": "bytes_per_second"}
    if method == "bandwidth_admission":
        rate, scope = self._effective_bandwidth_details(params.get("task_id"), params.get("queue_id"),
                                                         params.get("provider_id"), params.get("account_id"))
        return {"rate_bytes_per_second": rate, "scope": scope, "unit": "bytes_per_second",
                "paused": self._engine_paused, "precedence": ["task", "queue", "provider", "account", "global", "unlimited"]}
    if method == "list_notification_sinks":
        return self.store.list_notification_sinks()
    if method == "delete_notification_sink":
        sink_id = str(params["id"])
        if not self.store.delete_notification_sink(sink_id):
            raise KeyError("notification sink not found")
        return {"deleted": sink_id}
    if method == "save_notification_sink":
        sink = dict(params)
        if not sink.get("id") or sink.get("kind") not in {"webhook", "desktop"} or not sink.get("endpoint"):
            raise ValueError("sink id, kind, and endpoint are required")
        self.store.save_notification_sink(sink)
        return next(item for item in self.store.list_notification_sinks() if item["id"] == sink["id"])
    if method == "flush_notifications":
        delivered_count, failed_count = 0, 0
        notification_settings = self._ui_settings().get("notifications", {})
        allowed_events = {
            "TaskCompleted": bool(notification_settings.get("notifComplete", True)),
            "TaskFailed": bool(notification_settings.get("notifFailed", True)),
            "TaskPaused": bool(notification_settings.get("notifPause", False)),
        }
        for event in self.store.pending_deliveries(int(params.get("limit", 100))):
            if event["event_type"] in allowed_events and not allowed_events[event["event_type"]]:
                self.store.record_delivery(event["id"], event["sink_id"], "delivered")
                if not self.store.event_has_pending_delivery(event["id"]):
                    self.store.mark_event_published(event["id"])
                continue
            if event["event_types"] and event["event_type"] not in event["event_types"]:
                self.store.record_delivery(event["id"], event["sink_id"], "delivered")
                if not self.store.event_has_pending_delivery(event["id"]):
                    self.store.mark_event_published(event["id"])
                continue
            try:
                event["notification_sound"] = bool(notification_settings.get("notifSound", True))
                event["sound_preset"] = notification_settings.get("soundPreset", "Windows Notify")
                sink = {key: event.get(key) for key in ("kind", "endpoint", "credential_ref")}
                deliver(sink, event)
                self.store.record_delivery(event["id"], event["sink_id"], "delivered")
                delivered_count += 1
            except Exception as exc:
                self.store.record_delivery(event["id"], event["sink_id"], "failed", str(exc)[:500])
                failed_count += 1
            if not self.store.event_has_pending_delivery(event["id"]):
                self.store.mark_event_published(event["id"])
        return {"delivered": delivered_count, "failed": failed_count}
    if method == "get_download_directory":
        value = self.store.get_setting("download_directory", str(self.data_dir / "downloads"))
        info = validate_directory(value, self.data_dir, create=False)
        free_bytes = info.get("free_bytes")
        if isinstance(free_bytes, int):
            reserved = self.resources.disk_ledger.reserved_for(Path(info["path"]))
            info["reserved_bytes"] = reserved
            info["usable_bytes"] = max(0, free_bytes - reserved)
        return info
    if method == "set_download_directory":
        value = effective_directory(params.get("directory"), self.data_dir, create=True)
        self.store.set_setting("download_directory", value)
        return validate_directory(value, self.data_dir, create=False)
    if method == "validate_download_directory":
        return validate_save_directory(params.get("directory", ""), self.data_dir, bool(params.get("create", False)))
    if method == "get_archive_directory":
        value = self.store.get_setting("archive_directory", str(self.data_dir / "archives"))
        return validate_directory(value, self.data_dir, create=False)
    if method == "set_archive_directory":
        value = effective_directory(params.get("directory"), self.data_dir, create=True)
        self.store.set_setting("archive_directory", value)
        return validate_directory(value, self.data_dir, create=False)
    if method in {"list_route_profiles", "routes_list", "route_list"}:
        return self.routes.profiles()
    if method in {"save_route_profile", "route_save"}:
        saved = self.routes.save(params)
        self._sync_active_route()
        return saved
    if method in {"delete_route_profile", "route_delete"}:
        doomed = next((p for p in self.routes.profiles() if p["id"] == params["profile_id"]), None)
        deleted = self.routes.delete(params["profile_id"])
        if doomed and doomed.get("kind") == "wireguard":
            self.tunnels.stop(doomed["id"])
        ref = (doomed or {}).get("credential_ref")
        # Locations of one account share its key: it goes with the last of them.
        if ref and not any(p.get("credential_ref") == ref for p in self.routes.profiles()):
            self.secrets.delete(ref)
        self._sync_active_route()
        return deleted
    if method == "route_save_wireguard":
        # The whole .conf (private key included) goes to the secret store;
        # the profile keeps only a reference to it.
        parsed = self.routes.parse_wireguard_conf(params["conf_text"])
        existing = next((p for p in self.routes.profiles() if p["id"] == params["id"]), None)
        if existing and existing.get("credential_ref"):
            credential_ref = self.secrets.rotate(existing["credential_ref"], params["conf_text"])
        else:
            credential_ref = self.secrets.put(params["conf_text"], kind="wireguard_conf")
        self.tunnels.stop(params["id"])  # new keys or server: the next use starts fresh
        saved = self.routes.save({
            "id": params["id"], "kind": "wireguard", "endpoint": parsed["endpoint"],
            "region": params.get("region"), "enabled": True, "credential_ref": credential_ref,
            "tunnel": params.get("tunnel") or "core",
        })
        self._sync_active_route()
        return saved
    if method == "adblock_status":
        return self._adblock().status()
    if method == "adblock_update":
        return self._adblock().update()
    if method == "tunnel_status":
        return self.tunnels.status()
    if method == "vpn_connect":
        profile_id = str(params.get("profile_id") or "").strip()
        if not profile_id:
            raise ValueError("profile_id is required")
        profile = next((p for p in self.routes.profiles() if p["id"] == profile_id), None)
        if profile is None:
            raise KeyError(f"route profile {profile_id!r} not found")
        prev_route_id = str(self.store.get_setting("active_route_profile", "direct") or "direct")
        already_connected = False
        evpn_status = None
        if profile["kind"] == "system_vpn" and profile_id.startswith("sys-expressvpn-"):
            from ..vpn_providers import expressvpn
            started, evpn_status = expressvpn.connect_saved_with_status(profile_id)
            if started:
                self._remember_express_region(started)
            else:
                already_connected = True
        elif profile_id == prev_route_id:
            already_connected = True
        if prev_route_id != profile_id:
            self.store.set_setting("active_route_profile", profile_id)
            self._sync_active_route()
        health = self.routes.health(profile_id, force=True, evpn_status=evpn_status)
        for _attempt in range(3):
            # DNS often fails for a moment after a VPN switches; one miss is not a dead route.
            if already_connected or "internet check failed" not in str(health.get("error") or ""):
                break
            time.sleep(1.0)
            health = self.routes.health(profile_id, force=True, evpn_status=evpn_status)
        if RouteManager.would_leak(health) and self._vpn_required():
            route_http.set_active_route(profile_id, None, error=str(health["error"]))
        tunnels = self.tunnels.status()
        if health.get("healthy"):
            self.vpn_orchestrator.record_used(route_id=profile_id, ip=health.get("public_ip"))
        telemetry_bus.record(
            level="INFO" if health.get("healthy") else "WARN",
            subsystem="engine:routes",
            message=f"[ROUTE_CONNECT] {profile_id} healthy={bool(health.get('healthy'))} already={already_connected} ip={health.get('public_ip') or 'none'}",
            context={"profile_id": profile_id, "previous_route_id": prev_route_id, "already_connected": already_connected, "healthy": bool(health.get("healthy")), "error": health.get("error")},
            tier="engine",
        )
        return {
            "active_route_id": profile_id,
            "previous_route_id": prev_route_id,
            "already_connected": already_connected,
            "connected": bool(health.get("healthy")),
            "health": health,
            "tunnel": tunnels.get(profile_id),
        }
    if method == "vpn_disconnect":
        prev_id = str(self.store.get_setting("active_route_profile", "direct") or "direct")
        owned = self._own_express_region() if prev_id.startswith("sys-expressvpn-") else None
        if owned:
            from ..vpn_providers import expressvpn
            current = expressvpn.status()
            if current.get("error"):
                raise RuntimeError(current["error"])
            if current.get("connected") and current.get("region") == owned:
                if expressvpn.disconnect().get("connected"):
                    raise RuntimeError("ExpressVPN is still connected.")
            self._remember_express_region(None)
        self.store.set_setting("active_route_profile", "direct")
        route_http.set_active_route("direct", None)
        self._retain_tunnels("direct")  # closes the tunnel unless a running download uses it
        return {"active_route_id": "direct", "connected": False, "previous_route_id": prev_id}
    if method == "vpn_status":
        active_id = str(self.store.get_setting("active_route_profile", "direct") or "direct")
        tunnels = self.tunnels.status()
        return {
            "active_route_id": active_id,
            "route_state": {
                "profile_id": route_http._active.profile_id,
                "proxy": bool(route_http._active.proxy),
                "error": route_http._active.error,
            },
            "tunnels": tunnels,
        }
    if method == "tailscale_status":
        from ..vpn_providers import tailscale
        return tailscale.status()
    if method == "tailscale_set_exit_node":
        from ..vpn_providers import tailscale
        return tailscale.set_exit_node(params.get("node"), allow_lan=bool(params.get("allow_lan", True)))
    if method == "expressvpn_status":
        from ..vpn_providers import expressvpn
        return expressvpn.status()
    if method == "expressvpn_login":
        from ..vpn_providers import expressvpn
        return expressvpn.login_with_code(str(params.get("activation_code") or ""))
    if method == "expressvpn_logout":
        from ..vpn_providers import expressvpn
        return expressvpn.logout()
    if method == "expressvpn_install":
        from ..vpn_providers import expressvpn
        return expressvpn.install_app()
    if method == "expressvpn_connect":
        from ..vpn_providers import expressvpn
        return expressvpn.connect(params.get("region"))
    if method == "expressvpn_disconnect":
        from ..vpn_providers import expressvpn
        result = expressvpn.disconnect()
        self._remember_express_region(None)
        return result
    if method == "vpn_get_default":
        return {"default_route_id": self.store.get_setting("default_vpn_route", "") or ""}
    if method == "vpn_set_default":
        rid = str(params.get("profile_id") or "").strip()
        self.store.set_setting("default_vpn_route", rid)
        return {"default_route_id": rid}
    if method == "tor_detect":
        from ..vpn_providers import tor
        return {"instances": tor.detect()}
    if method == "tor_rotate_circuit":
        from ..vpn_providers import tor
        profile_id = str(params.get("profile_id") or "").strip()
        profile = next((p for p in self.routes.profiles() if p["id"] == profile_id), None)
        if profile is None:
            raise KeyError(f"route profile {profile_id!r} not found")
        cred = tor.new_isolation_credential()
        if profile.get("credential_ref"):
            cred_ref = self.secrets.rotate(profile["credential_ref"], cred)
        else:
            cred_ref = self.secrets.put(cred, kind="proxy")
            profile = dict(profile)
            profile["credential_ref"] = cred_ref
            self.routes.save(profile)
        self._sync_active_route()
        health = self.routes.health(profile_id, force=True)
        return {"rotated": True, "profile_id": profile_id, "health": health}
    if method == "route_health":
        health = self.routes.health(params["profile_id"])
        if health.get("healthy") and route_http.blocked_route() == params["profile_id"]:
            self._sync_active_route()  # the VPN is back: let requests through again
        return health
    if method in {"fetch_public_proxies", "routes_fetch_public_proxies"}:
        from ..routes import fetch_public_proxies
        return fetch_public_proxies(limit=params.get("limit", 50), protocol=params.get("protocol"))
    if method in {"route_next_healthy", "vpn_rotate"}:
        # Definitive IP-verified rotation across ExpressVPN, Tor, Tailscale, WireGuard & Proxies.
        route_settings = self._ui_settings().get("routes", {})
        task_id = str(params.get("task_id") or "").strip() or None
        # For one download, only that download moves: not the app-wide choice, not the computer's VPN.
        moving = self.store.get(task_id) if task_id else None
        current_id = (moving.route_profile_id or "direct") if moving else params.get("current")
        result = self.vpn_orchestrator.rotate(
            self,
            current_id=current_id,
            include_proxies=bool(params.get("include_proxies", route_settings.get("switchIncludesProxies", True))),
            allow_direct=bool(params.get("allow_direct", not self._vpn_required())),
            activate=not task_id and bool(params.get("activate", True)),
            switch_system_vpn=not task_id,
        )
        picked = result.get("route")
        if task_id and picked and (result.get("ip_changed") or picked.get("id") != current_id):
            task = self.store.get(task_id)
            if task and task.state in {"needs_user", "failed", "paused"}:
                old_route = task.route_profile_id
                task.route_profile_id = picked["id"]
                task.error = None
                task.user_action = None
                task.user_challenge = None
                self.store.save(task)
                self.events.emit("TaskRouteRotated", task.id, {
                    "from_route": old_route,
                    "to_route": picked["id"],
                    "reason": "user_rotate_ip",
                })
                self._transition(task, "queued", "TaskQueued", f"Retrying on new route {picked['id']}")
                result["retried_task_id"] = task_id
                self.dispatch("download_task", {"id": task_id, "secrets": {}})
        return result
    if method in {"test_proxy_download", "routes_test_proxy_download"}:
        from ..routes import test_proxy_download, with_proxy_credentials
        endpoint = params["endpoint"]
        if params.get("credential_ref"):
            endpoint = with_proxy_credentials(endpoint, self.secrets.resolve_operation(params["credential_ref"]))
        return test_proxy_download(endpoint, params.get("kind", "http_proxy"))
    if method == "record_route_attempt":
        return self.routes.record_attempt(params["task_id"], params["profile_id"], params["outcome"], params.get("reason"))
    if method == "list_route_attempts":
        return self.store.list_route_attempts(params["task_id"])
    if method == "next_route_profile":
        return {"profile_id": self.routes.next_profile(params["task_id"], params.get("candidates", []))}
    if method == "route_switch_allowed":
        return {"allowed": self.routes.automatic_switch_allowed(params.get("error", ""), params.get("status_code"), params.get("category"))}
    if method == "route_import_wireguard":
        return self.routes.parse_wireguard_conf(params["conf_text"])
    if method == "vpn_apps_state":
        # For following VPN programs the user switches themselves.
        from ..routes import detect_system_vpn_adapters
        from ..vpn_providers import expressvpn
        adapters = sorted(str(row.get("name") or "") for row in detect_system_vpn_adapters(force_refresh=True))
        return {"adapters": adapters, "expressvpn": expressvpn.state()}
    if method == "vpn_detect_adapters":
        from ..routes import detect_system_vpn_adapters
        return {"adapters": detect_system_vpn_adapters(force_refresh=bool(params.get("force", False)))}
    if method == "route_list_active_pool":
        profiles = self.routes.profiles()
        pool_status = []
        for p in profiles:
            if p.get("enabled", True):
                try:
                    h = self.routes.health(p["id"])
                    pool_status.append({"profile": p, "healthy": h.get("healthy", False), "public_ip": h.get("public_ip")})
                except Exception as e:
                    pool_status.append({"profile": p, "healthy": False, "error": str(e)})
        return pool_status
    raise KeyError(f"unknown engine method: {method}")
