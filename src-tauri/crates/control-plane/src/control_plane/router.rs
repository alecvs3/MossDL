//! Native Rust Control Plane front-door RPC router & lazy Python escalation.

use crate::cnl::server::{CnlBatch, CnlServer, DEFAULT_CNL_HOST, DEFAULT_CNL_PORT};
use crate::control_plane::aria2_server::{Aria2Config, Aria2Server, DEFAULT_ARIA2_HOST, DEFAULT_ARIA2_PORT};
use crate::control_plane::dev_log::DevLogSink;
use crate::control_plane::disk_ledger::DiskLedger;
use crate::control_plane::events::{ControlPlaneEventHub, EventEmitter};
use crate::control_plane::livewire::{is_livewire_enabled, LiveWireHub};
use crate::control_plane::lock::EngineInstanceLock;
use crate::control_plane::missing;
use crate::control_plane::snapshot;
use crate::control_plane::store::{RustTaskStore, SchemaStatus};
use crate::control_plane::tutorial_demo::{self, TutorialDemoServer};
use crate::control_plane::win_fs;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::{Arc, RwLock};

#[derive(Debug, Clone, PartialEq)]
pub enum RouteDecision {
    Handled(Value),
    ForwardToPython { reason: &'static str },
}

pub struct RustControlPlane {
    data_dir: PathBuf,
    _instance_lock: Option<EngineInstanceLock>,
    store: RwLock<Option<Arc<RustTaskStore>>>,
    pub(super) direct: super::direct_transfer::RustDirectTransferHost,
    cnl: CnlServer,
    aria2: Aria2Server,
    tutorial_demo: TutorialDemoServer,
    events: Arc<ControlPlaneEventHub>,
    dev_log: Arc<DevLogSink>,
    livewire: Option<Arc<LiveWireHub>>,
    disk_ledger: Arc<DiskLedger>,
    /// Why the data cannot be used at all, in words for the person using MossDL.
    startup_problem: Option<String>,
}

impl RustControlPlane {
    pub fn new(data_dir: PathBuf, emitter: EventEmitter, on_cnl_batch: Arc<dyn Fn(CnlBatch) + Send + Sync>) -> Self {
        Self::new_inner(data_dir, DEFAULT_CNL_PORT, emitter, on_cnl_batch, None)
    }

    pub fn new_with_runtime(
        data_dir: PathBuf,
        emitter: EventEmitter,
        on_cnl_batch: Arc<dyn Fn(CnlBatch) + Send + Sync>,
        runtime_handle: Option<tokio::runtime::Handle>,
    ) -> Self {
        Self::new_inner(data_dir, DEFAULT_CNL_PORT, emitter, on_cnl_batch, runtime_handle)
    }

    pub fn new_with_cnl_port(
        data_dir: PathBuf, cnl_port: u16, emitter: EventEmitter, on_cnl_batch: Arc<dyn Fn(CnlBatch) + Send + Sync>,
    ) -> Self {
        Self::new_inner(data_dir, cnl_port, emitter, on_cnl_batch, None)
    }

    fn new_inner(
        data_dir: PathBuf,
        cnl_port: u16,
        emitter: EventEmitter,
        on_cnl_batch: Arc<dyn Fn(CnlBatch) + Send + Sync>,
        runtime_handle: Option<tokio::runtime::Handle>,
    ) -> Self {
        let dev_log = Arc::new(DevLogSink::new(&data_dir));
        let db_path = data_dir.join("downloads.sqlite3");
        let (instance_lock, store, startup_problem) = super::startup::open_store(&data_dir, &db_path, &dev_log);

        let cnl = CnlServer::new_with_runtime(DEFAULT_CNL_HOST, cnl_port, on_cnl_batch, runtime_handle);
        let aria2 = Aria2Server::new(db_path.clone());
        let tutorial_demo = TutorialDemoServer::new(data_dir.clone());
        let _ = tutorial_demo::cleanup_demo_dir(&data_dir);
        if let Some(st) = store.as_ref() {
            let _ = st.purge_tutorial_demo_records();
        }
        if store.as_ref().is_some_and(cnl_enabled_in_store) {
            let status = cnl.start();
            eprintln!("[ControlPlane] Auto-started native CNL listener: {status}");
            dev_log.record("INFO", "control_plane", "cp:cnl", "Auto-started native CNL listener", None, None, None, Some(status), None);
        }
        let livewire = if is_livewire_enabled() {
            match LiveWireHub::start(Arc::clone(&dev_log)) {
                Ok(hub) => {
                    eprintln!("[LiveWire] Hub listening on http://127.0.0.1:{}", hub.port());
                    dev_log.record(
                        "INFO",
                        "livewire",
                        "livewire:hub",
                        &format!("LiveWire hub listening on 127.0.0.1:{}", hub.port()),
                        None,
                        None,
                        None,
                        Some(json!({ "port": hub.port(), "bundles_dir": hub.bundles_dir().to_string_lossy() })),
                        None,
                    );
                    Some(hub)
                }
                Err(err) => {
                    dev_log.record("WARN", "livewire", "livewire:hub", &err, None, None, None, None, None);
                    None
                }
            }
        } else {
            None
        };
        let direct = super::direct_transfer::RustDirectTransferHost::default();
        let _ = direct.dev_log.set(Arc::clone(&dev_log));
        if let Some(ref st) = store {
            st.attach_dev_log(Arc::clone(&dev_log));
        }
        dev_log.record(
            "INFO",
            "control_plane",
            "env:startup",
            &format!("RustControlPlane initialized ({}/{}, {})", std::env::consts::OS, std::env::consts::ARCH, if cfg!(debug_assertions) { "debug" } else { "release" }),
            None,
            None,
            None,
            Some(json!({
                "app_version": env!("CARGO_PKG_VERSION"),
                "os": std::env::consts::OS,
                "arch": std::env::consts::ARCH,
                "build_mode": if cfg!(debug_assertions) { "debug" } else { "release" },
                "cpus": std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1),
                "store_ready": store.is_some(),
                "livewire_enabled": livewire.is_some(),
                "data_dir": data_dir.to_string_lossy(),
            })),
            None,
        );
        Self {
            data_dir,
            _instance_lock: instance_lock,
            startup_problem,
            store: RwLock::new(store.map(Arc::new)),
            direct,
            cnl,
            aria2,
            tutorial_demo,
            events: Arc::new(ControlPlaneEventHub::new(emitter)),
            dev_log,
            livewire,
            disk_ledger: Arc::new(DiskLedger::with_default_margin()),
        }
    }

    pub fn set_transfer_core(&self, path: PathBuf) {
        self.direct.path.set(path).expect("transfer-core configured twice");
    }

    pub fn data_dir(&self) -> &Path { &self.data_dir }
    pub fn cnl(&self) -> &CnlServer { &self.cnl }
    pub fn events(&self) -> Arc<ControlPlaneEventHub> { Arc::clone(&self.events) }
    pub fn dev_log(&self) -> Arc<DevLogSink> { Arc::clone(&self.dev_log) }
    pub fn livewire(&self) -> Option<Arc<LiveWireHub>> { self.livewire.as_ref().map(Arc::clone) }
    pub fn disk_ledger(&self) -> &DiskLedger { &self.disk_ledger }
    pub fn is_store_ready(&self) -> bool { self.store.read().map(|g| g.is_some()).unwrap_or(false) }
    pub fn owns_instance_lock(&self) -> bool { self._instance_lock.is_some() }
    pub fn needs_eager_python(&self) -> bool { !self.is_store_ready() && self.startup_problem.is_none() }
    /// The clipboard watcher runs in the engine, so the engine has to stay awake for it.
    pub fn watches_clipboard(&self) -> bool {
        cfg!(windows)
            && matches!(self.store(), Ok(Some(store)) if store.flag("clipboard_watcher_enabled").unwrap_or(false))
    }
    pub(super) fn store(&self) -> Result<Option<Arc<RustTaskStore>>, String> {
        Ok(self.store.read().map_err(|_| "store poisoned")?.clone())
    }

    /// The engine process is gone. Pause what it was running; with `no_successor`, also fail its extractions.
    pub fn engine_stopped(&self, no_successor: bool) {
        let result = self.store().and_then(|store| match store {
            Some(store) => Ok((
                store.pause_engine_tasks()?,
                if no_successor { store.fail_engine_archive_jobs()? } else { 0 },
            )),
            None => Ok((0, 0)),
        });
        let (level, message) = match result {
            Ok((0, 0)) => return,
            Ok((tasks, jobs)) => ("WARN", format!("Engine stopped: paused {tasks} download(s), failed {jobs} extraction(s)")),
            Err(err) => ("ERROR", format!("Could not recover after the engine stopped: {err}")),
        };
        self.dev_log.record(level, "control_plane", "cp:recovery", &message, None, None, None, None, None);
    }

    /// "Clear completed when closing" for the native side, which is all there is while the engine sleeps.
    pub fn clear_on_exit(&self) {
        let cleared = self.store().and_then(|store| match store {
            Some(store) if store.get_settings()?["general"]["clearOnExit"] == true => store.clear_completed_tasks(),
            _ => Ok(Vec::new()),
        });
        if let Err(err) = cleared {
            self.dev_log.record("ERROR", "control_plane", "cp:exit", &format!("Clear on exit failed: {err}"), None, None, None, None, None);
        }
    }

    /// Attach `RustTaskStore` after Python finishes creating/migrating schema v8.
    pub fn try_attach_store(&self) -> bool {
        if self.is_store_ready() {
            return true;
        }
        let db_path = self.data_dir.join("downloads.sqlite3");
        if matches!(RustTaskStore::check_schema_status(&db_path), Ok(SchemaStatus::Ready { .. })) {
            if let Ok(st) = RustTaskStore::open(&db_path) {
                st.attach_dev_log(Arc::clone(&self.dev_log));
                let enable_cnl = cnl_enabled_in_store(&st);
                if let Ok(mut guard) = self.store.write() {
                    *guard = Some(Arc::new(st));
                }
                if enable_cnl {
                    let _ = self.cnl.start();
                }
                self.dev_log.record(
                    "INFO", "control_plane", "cp:startup",
                    "Attached RustTaskStore after Python DB bootstrap/migration",
                    None, None, None, None, None,
                );
                return true;
            }
        }
        false
    }

    /// Persist a Click'N'Load batch directly into SQLite (`link_grabber` + `event_outbox`)
    /// so incoming batches are never lost regardless of whether Python is running.
    pub fn ingest_cnl_batch(&self, batch: &CnlBatch) -> Result<usize, String> {
        let _ = self.try_attach_store();
        let guard = self.store.read().map_err(|_| "store rwlock poisoned".to_string())?;
        if let Some(ref st) = *guard {
            st.ingest_cnl_batch(batch)
        } else {
            Err("control-plane store not ready for CNL batch ingestion".to_string())
        }
    }

    pub fn try_handle_native(&self, method: &str, params: &Value, python_running: bool) -> Result<RouteDecision, String> {
        if let Some(demo_res) = self.try_handle_tutorial_demo(method)? {
            return Ok(RouteDecision::Handled(demo_res));
        }
        if let Some(cnl_res) = self.try_handle_cnl(method, params, python_running) {
            return Ok(RouteDecision::Handled(cnl_res));
        }
        if let Some(problem) = &self.startup_problem {
            // Every engine start would fail the same way, so say why instead of trying each time.
            if !matches!(method, "log_event" | "logs_query" | "logs_clear" | "livewire_status" | "livewire_save_bundle") {
                return Err(problem.clone());
            }
        }
        match method {
            "aria2_status" => return Ok(RouteDecision::Handled(self.aria2.status())),
            "aria2_start" => {
                let host = params.get("host").and_then(Value::as_str).unwrap_or(DEFAULT_ARIA2_HOST).to_string();
                let port = params.get("port").and_then(Value::as_u64).unwrap_or(DEFAULT_ARIA2_PORT as u64) as u16;
                let secret = params.get("secret").and_then(Value::as_str).unwrap_or("").to_string();
                let allow_origin_all = params.get("allow_origin_all").and_then(Value::as_bool).unwrap_or(false);
                let status = self.aria2.start(Aria2Config { host, port, secret, allow_origin_all })?;
                return Ok(RouteDecision::Handled(status));
            }
            "aria2_stop" => return Ok(RouteDecision::Handled(self.aria2.stop())),
            "livewire_status" | "livewire_save_bundle" | "log_event" | "logs_query" | "logs_clear" => {
                if let Some(log_res) = self.try_handle_logs(method, params) {
                    return Ok(RouteDecision::Handled(log_res));
                }
            }
            "check_destination_collision" => {
                return Ok(RouteDecision::Handled(check_destination_collision_native(params)));
            }
            "history_list" | "history_clear" => {
                let guard = self.store.read().map_err(|_| "store poisoned")?;
                if let Some(store) = guard.as_ref() {
                    if method == "history_list" {
                        let limit = params.get("limit").and_then(Value::as_u64).unwrap_or(2000) as usize;
                        return Ok(RouteDecision::Handled(Value::Array(store.list_history(limit)?)));
                    }
                    let task_ids: Option<Vec<String>> = params
                        .get("task_ids")
                        .and_then(Value::as_array)
                        .map(|arr| arr.iter().filter_map(Value::as_str).map(String::from).collect());
                    let removed = store.clear_history(task_ids.as_deref())?;
                    return Ok(RouteDecision::Handled(json!({ "removed": removed })));
                }
            }
            _ => {}
        }
        if self.direct.path.get().is_some() && matches!(method,
            "download_task" | "resume_task" | "pause_task" | "retry_task" | "cancel_task" | "delete_task") {
            let guard = self.store.read().map_err(|_| "store poisoned")?;
            if let Some(store) = guard.as_ref() {
                if let Some(decision) = self.direct.control(store, &self.events, &self.disk_ledger, method, params)? {
                    return Ok(decision);
                }
            }
        }
        if self.direct.path.get().is_some()
            && matches!(method, "intake_analyze" | "inspect_url" | "add_task")
        {
            if method == "add_task" && add_task_requires_python(params) {
                return Ok(RouteDecision::ForwardToPython { reason: "requires_password_or_origin_context" });
            }
            let guard = self.store.read().map_err(|_| "store poisoned")?;
            if let Some(store) = guard.as_ref() {
                let decision = self.direct.intake(store, method, params)?;
                if python_running {
                    if let RouteDecision::ForwardToPython { reason } = &decision {
                        self.dev_log.record(
                            "INFO", "control_plane", "cp:route",
                            &format!("method='{method}' -> ForwardToPython (reason={reason})"),
                            None, None, None, Some(json!({ "method": method, "reason": reason })), None,
                        );
                    }
                }
                return Ok(decision);
            }
        }
        if python_running {
            if matches!(method, "update_settings" | "ui_settings_update") {
                self.sync_cnl_from_patch(params.get("settings").unwrap_or(params));
            }
            return Ok(RouteDecision::ForwardToPython { reason: "python_running" });
        }
        if let Some(log_res) = self.try_handle_logs(method, params) {
            return Ok(RouteDecision::Handled(log_res));
        }
        if method == "stealth_sandbox_status" {
            return Ok(RouteDecision::Handled(json!({
                "active": false,
                "sandbox_dir": Value::Null,
            })));
        }
        if method == "adblock_status" {
            return Ok(RouteDecision::Handled(adblock_status_from_dir(&self.data_dir)));
        }
        if method == "clearcote_status" {
            if params.get("sandbox_dir").and_then(Value::as_str).is_some_and(|s| !s.trim().is_empty()) {
                return Ok(RouteDecision::ForwardToPython { reason: "sandbox_attach_requires_python" });
            }
            return Ok(RouteDecision::Handled(clearcote_status_native()));
        }
        if method == "camoufox_status" {
            if params.get("sandbox_dir").and_then(Value::as_str).is_some_and(|s| !s.trim().is_empty()) {
                return Ok(RouteDecision::ForwardToPython { reason: "sandbox_attach_requires_python" });
            }
            return Ok(RouteDecision::Handled(camoufox_status_native()));
        }
        let guard = self.store.read().map_err(|_| "store rwlock poisoned".to_string())?;
        let Some(store) = guard.as_ref() else {
            eprintln!("[ControlPlane] method='{method}' -> ForwardToPython (reason=store_not_ready)");
            self.dev_log.record(
                "INFO", "control_plane", "cp:route",
                &format!("method='{method}' -> ForwardToPython (reason=store_not_ready)"),
                None, None, None, Some(json!({ "method": method, "reason": "store_not_ready" })), None,
            );
            return Ok(RouteDecision::ForwardToPython { reason: "store_not_ready" });
        };

        match method {
            "ui_snapshot" => Ok(RouteDecision::Handled(snapshot::build_ui_snapshot(store, params, self.cnl.status(), true)?)),
            "api_info" => Ok(RouteDecision::Handled(native_api_info())),
            "list_events" => {
                let after_id = params.get("after_id").and_then(Value::as_i64).unwrap_or(0);
                let limit = params.get("limit").and_then(Value::as_u64).unwrap_or(100) as usize;
                Ok(RouteDecision::Handled(Value::Array(store.list_events_since(after_id, limit)?)))
            }
            "ack_event" | "event_acknowledge" => {
                if let Some(eid) = params.get("id").or_else(|| params.get("event_id")).and_then(Value::as_i64) {
                    store.acknowledge_events(&[eid])?;
                    return Ok(RouteDecision::Handled(json!({ "acknowledged": eid })));
                }
                if let Some(arr) = params.get("event_ids").and_then(Value::as_array) {
                    let ids: Vec<i64> = arr.iter().filter_map(Value::as_i64).collect();
                    store.acknowledge_events(&ids)?;
                    return Ok(RouteDecision::Handled(json!({ "acknowledged": ids })));
                }
                Err("event id is required".into())
            }
            "get_settings" | "ui_settings_get" => Ok(RouteDecision::Handled(store.get_settings()?)),
            "update_settings" | "ui_settings_update" => {
                let patch = params.get("settings").unwrap_or(params);
                if patch_changes_route(patch) {
                    // Only the engine can validate and activate a route. Storing the setting
                    // here would show a proxy as on while downloads still went out directly.
                    return Ok(RouteDecision::ForwardToPython { reason: "route_change_requires_python" });
                }
                let updated = store.update_settings(patch)?;
                self.sync_cnl_from_patch(patch);
                Ok(RouteDecision::Handled(updated))
            }
            "get_download_directory" => {
                let mut val = store.validate_download_directory()?;
                if let Some(obj) = val.as_object_mut() {
                    if obj.get("valid").and_then(Value::as_bool) == Some(true) {
                        if let Some(p) = obj.get("path").and_then(Value::as_str).map(PathBuf::from) {
                            if let Some(snap) = self.disk_ledger.snapshot(&p, None) {
                                obj.insert("free_bytes".into(), json!(snap.free_bytes));
                                obj.insert("reserved_bytes".into(), json!(snap.reserved_bytes));
                                obj.insert("usable_bytes".into(), json!(snap.usable_bytes));
                            }
                            if let Some(fs_name) = win_fs::volume_fs_name(&p) {
                                obj.insert("filesystem".into(), json!(fs_name));
                            }
                        }
                    }
                }
                Ok(RouteDecision::Handled(val))
            }
            "list_tasks" => Ok(RouteDecision::Handled(Value::Array(store.list_tasks()?))),
            "clear_completed_tasks" => {
                let ids = store.clear_completed_tasks()?;
                Ok(RouteDecision::Handled(json!({
                    "deleted": ids.len(),
                    "affected_ids": ids,
                })))
            }
            "list_queues" => Ok(RouteDecision::Handled(Value::Array(store.list_queues()?))),
            "list_archive_jobs" => Ok(RouteDecision::Handled(Value::Array(
                store.list_archive_jobs(params.get("task_id").and_then(Value::as_str))?,
            ))),
            "history_list" => {
                let limit = params.get("limit").and_then(Value::as_u64).unwrap_or(2000) as usize;
                Ok(RouteDecision::Handled(Value::Array(store.list_history(limit)?)))
            }
            "browser_sessions_list" => Ok(RouteDecision::Handled(json!({
                "sessions": store.list_browser_sessions()?,
            }))),
            "task_status" => {
                let id = params.get("id").and_then(Value::as_str).ok_or("task id is required")?;
                Ok(RouteDecision::Handled(store.get_task(id)?.ok_or("task not found")?))
            }
            "find_missing_tasks" => {
                let items = collect_completed_task_paths(store)?;
                let checked = items.len();
                let missing_ids = missing::find_missing_task_ids(&items);
                Ok(RouteDecision::Handled(json!({ "missing_ids": missing_ids, "checked": checked })))
            }
            "delete_missing_tasks" => {
                let items = collect_completed_task_paths(store)?;
                let confirmed_missing = missing::find_missing_task_ids(&items);
                let requested: Option<std::collections::HashSet<&str>> = params
                    .get("ids")
                    .and_then(Value::as_array)
                    .map(|arr| arr.iter().filter_map(Value::as_str).collect());
                let targets: Vec<String> = confirmed_missing
                    .into_iter()
                    .filter(|id| requested.as_ref().is_none_or(|set| set.contains(id.as_str())))
                    .collect();
                let (deleted_ids, skipped) = store.delete_idle_tasks_detailed(&targets)?;
                Ok(RouteDecision::Handled(json!({
                    "affected_ids": deleted_ids,
                    "skipped": skipped,
                    "deleted_count": deleted_ids.len(),
                })))
            }
            "capture_review_list" | "capture_inbox_list" => {
                let limit = params.get("limit").and_then(Value::as_u64).unwrap_or(100) as usize;
                let include_dismissed = params.get("include_dismissed").and_then(Value::as_bool).unwrap_or(false);
                let batches: Vec<Value> = store.list_capture_batches(limit)?.into_iter()
                    .filter(|b| include_dismissed || b.get("state").and_then(Value::as_str) != Some("dismissed"))
                    .collect();
                Ok(RouteDecision::Handled(json!({ "batches": batches })))
            }
            "delete_task" => self.handle_delete_task(store, params),
            "rename_task" => {
                let id = params.get("id").and_then(Value::as_str).ok_or("task id is required")?;
                let name = params.get("display_name").or_else(|| params.get("name")).and_then(Value::as_str).ok_or("display_name is required")?;
                escalate_if_active(method, store.rename_idle_task(id, name))
            }
            "set_task_options" => {
                let obj = params.as_object();
                let supported = obj.is_some_and(|m| {
                    m.contains_key("id")
                        && m.keys().all(|k| {
                            matches!(
                                k.as_str(),
                                "id"
                                    | "display_name"
                                    | "priority"
                                    | "queue_id"
                                    | "queue_order"
                                    | "scheduled_at"
                                    | "category"
                                    | "duplicate_strategy"
                                    | "expected_revision"
                            )
                        })
                });
                if let (true, Some(m)) = (supported, obj) {
                    let id = params.get("id").and_then(Value::as_str).ok_or("task id is required")?;
                    if m.contains_key("display_name") && store.get_task(id)?.is_some_and(|t| {
                        t["state"] == "completed" && t["destination"].as_str().is_some_and(|d| Path::new(d).is_file())
                    }) {
                        // The engine also renames the file.
                        return Ok(RouteDecision::ForwardToPython { reason: "renames_finished_file" });
                    }
                    escalate_if_active(method, store.update_idle_task_options(id, m))
                } else {
                    Ok(RouteDecision::ForwardToPython { reason: "requires_python_engine" })
                }
            }
            "pause_task" => {
                let id = params.get("id").and_then(Value::as_str).ok_or("task id is required")?;
                let expected_rev = params.get("expected_revision").and_then(Value::as_i64);
                escalate_if_active(method, store.set_idle_task_status_checked(id, "paused", expected_rev))
            }
            "resume_task" => {
                // Resuming a task requires waking the Python scheduler/worker so the task
                // actually downloads instead of sitting permanently in "queued".
                self.dev_log.record(
                    "INFO", "control_plane", "cp:route",
                    "method='resume_task' -> ForwardToPython (reason=resume_requires_python_scheduler)",
                    None, params.get("id").and_then(Value::as_str).map(String::from), None, None, None,
                );
                Ok(RouteDecision::ForwardToPython { reason: "resume_requires_python_scheduler" })
            }
            "telemetry_recent" => {
                let limit = params.get("limit").and_then(Value::as_u64).unwrap_or(100) as usize;
                Ok(RouteDecision::Handled(json!({ "events": self.events.recent_telemetry(limit) })))
            }
            "telemetry_clear" => {
                self.events.clear_telemetry();
                Ok(RouteDecision::Handled(json!({ "cleared": true })))
            }
            _ => {
                eprintln!("[ControlPlane] method='{method}' -> ForwardToPython (reason=requires_python_engine)");
                self.dev_log.record(
                    "INFO", "control_plane", "cp:route",
                    &format!("method='{method}' -> ForwardToPython (reason=requires_python_engine)"),
                    None, None, None, Some(json!({ "method": method, "reason": "requires_python_engine" })), None,
                );
                Ok(RouteDecision::ForwardToPython { reason: "requires_python_engine" })
            }
        }
    }

    fn try_handle_tutorial_demo(&self, method: &str) -> Result<Option<Value>, String> {
        match method {
            "tutorial_demo_start" => {
                let info = self.tutorial_demo.start()?;
                self.dev_log.record("INFO", "control_plane", "cp:tutorial", "Started tutorial demo server", None, None, None, Some(info.clone()), None);
                Ok(Some(info))
            }
            "tutorial_demo_status" => Ok(Some(self.tutorial_demo.status())),
            "tutorial_demo_stop" => {
                let mut res = self.tutorial_demo.stop();
                let purged = self
                    .store
                    .read()
                    .ok()
                    .and_then(|g| g.as_ref().and_then(|st| st.purge_tutorial_demo_records().ok()))
                    .unwrap_or(0);
                if let Some(obj) = res.as_object_mut() {
                    obj.insert("purged_records".to_string(), json!(purged));
                }
                self.dev_log.record("INFO", "control_plane", "cp:tutorial", "Stopped tutorial demo server", None, None, None, Some(res.clone()), None);
                Ok(Some(res))
            }
            _ => Ok(None),
        }
    }

    fn try_handle_logs(&self, method: &str, params: &Value) -> Option<Value> {
        match method {
            "log_event" => {
                let level = params.get("level").and_then(Value::as_str).unwrap_or("INFO");
                let tier = params.get("tier").and_then(Value::as_str).unwrap_or("ui");
                let subsystem = params.get("subsystem").and_then(Value::as_str).unwrap_or("ui:general");
                let message = params.get("message").and_then(Value::as_str).unwrap_or("");
                let req_id = params.get("req_id").and_then(Value::as_str).map(String::from);
                let task_id = params.get("task_id").and_then(Value::as_str).map(String::from);
                let interaction_id = params
                    .get("interaction_id")
                    .and_then(Value::as_str)
                    .map(String::from)
                    .or_else(|| {
                        params
                            .get("context")
                            .and_then(|c| c.get("interaction_id"))
                            .and_then(Value::as_str)
                            .map(String::from)
                    });
                let duration_ms = params.get("duration_ms").and_then(Value::as_f64);
                let context = params.get("context").filter(|v| !v.is_null()).cloned();
                let error = params.get("error").filter(|v| !v.is_null()).cloned();
                #[cfg(debug_assertions)]
                if subsystem != "ui:perf" {
                    eprintln!("[{level}] [{subsystem}] {message}");
                }
                let seq_id = self.dev_log.record_full(
                    level,
                    tier,
                    subsystem,
                    message,
                    req_id,
                    task_id,
                    interaction_id,
                    duration_ms,
                    context,
                    error,
                );
                Some(json!({ "recorded": true, "seq_id": seq_id }))
            }
            "livewire_status" => {
                if let Some(ref hub) = self.livewire {
                    Some(hub.status_json())
                } else {
                    Some(json!({ "enabled": false }))
                }
            }
            "livewire_save_bundle" => {
                if let Some(ref hub) = self.livewire {
                    match hub.save_bundle(params) {
                        Ok(res) => Some(res),
                        Err(err) => Some(json!({ "ok": false, "error": err })),
                    }
                } else {
                    Some(json!({ "ok": false, "error": "livewire_disabled" }))
                }
            }
            "logs_query" => {
                let shell_since = params
                    .get("shell_since_id")
                    .or_else(|| params.get("since_id"))
                    .and_then(Value::as_u64);
                let engine_since = params.get("engine_since_id").and_then(Value::as_u64);
                let min_level = params.get("min_level").and_then(Value::as_str);
                let subsystem = params.get("subsystem").and_then(Value::as_str);
                let limit = params.get("limit").and_then(Value::as_u64).unwrap_or(200) as usize;
                let min_w = min_level.map(crate::control_plane::dev_log::level_weight).unwrap_or(0);

                let shell_events = self.dev_log.query(shell_since, min_level, subsystem, limit);
                let shell_max_id = self.dev_log.max_id().max(shell_since.unwrap_or(0));
                let (engine_events, engine_max_id) = crate::control_plane::dev_log_redact::read_engine_jsonl_tail(
                    &self.data_dir,
                    None,
                    engine_since,
                    min_w,
                    |sub| {
                        subsystem
                            .map(|f| crate::control_plane::dev_log::subsystem_matches(sub, f))
                            .unwrap_or(true)
                    },
                    2 * 1024 * 1024,
                    limit,
                );
                let mut merged: Vec<Value> = Vec::with_capacity(shell_events.len() + engine_events.len());
                let mut sources: Vec<&str> = vec!["shell"];
                for ev in shell_events {
                    if let Ok(mut val) = serde_json::to_value(ev) {
                        if let Some(obj) = val.as_object_mut() {
                            obj.insert("source".into(), Value::String("shell".into()));
                        }
                        merged.push(val);
                    }
                }
                if !engine_events.is_empty() || self.data_dir.join("logs").join("engine.jsonl").is_file() {
                    sources.push("engine");
                    merged.extend(engine_events);
                }
                merged.sort_by_key(|v| {
                    (
                        v.get("epoch_ms").and_then(Value::as_u64).unwrap_or(0),
                        v.get("source").and_then(Value::as_str) == Some("engine"),
                        v.get("id").and_then(Value::as_u64).unwrap_or(0),
                    )
                });
                if limit > 0 && merged.len() > limit {
                    merged = merged.split_off(merged.len() - limit);
                }
                let count = merged.len();
                Some(json!({
                    "events": merged,
                    "count": count,
                    "shell_max_id": shell_max_id,
                    "engine_max_id": engine_max_id,
                    "sources": sources,
                }))
            }
            "logs_clear" => {
                self.dev_log.clear();
                Some(json!({ "cleared": true }))
            }
            _ => None,
        }
    }

    fn try_handle_cnl(&self, method: &str, params: &Value, _python_running: bool) -> Option<Value> {
        match method {
            "cnl_status" | "cnl_get_status" => Some(self.cnl.status()),
            "cnl_start" => Some(self.cnl.start()),
            "cnl_stop" => { self.cnl.stop(); Some(self.cnl.status()) }
            "cnl_retry_bind" => {
                self.cnl.stop();
                let enabled = self
                    .store
                    .read()
                    .ok()
                    .and_then(|g| g.as_deref().map(cnl_enabled_in_store))
                    .unwrap_or(true);
                Some(if enabled { self.cnl.start() } else { self.cnl.status() })
            }
            "cnl_set_enabled" => {
                let enabled = params.get("enabled").and_then(Value::as_bool).unwrap_or(false);
                let _ = self.try_attach_store();
                if let Ok(guard) = self.store.read() {
                    if let Some(ref st) = *guard {
                        let _ = st.update_settings(&json!({ "general": { "clickNLoad": enabled } }));
                    }
                }
                Some(if enabled { self.cnl.start() } else { self.cnl.stop(); self.cnl.status() })
            }
            _ => None,
        }
    }

    fn handle_delete_task(&self, store: &RustTaskStore, params: &Value) -> Result<RouteDecision, String> {
        let delete_files = params.get("delete_files").and_then(Value::as_bool).unwrap_or(false)
            || params.get("delete_from_disk").and_then(Value::as_bool).unwrap_or(false);
        let to_recycle_bin = params.get("recycle").and_then(Value::as_bool).unwrap_or(cfg!(windows));
        let ids: Vec<String> = if let Some(arr) = params.get("ids").and_then(Value::as_array) {
            arr.iter().filter_map(|v| v.as_str().map(String::from)).collect()
        } else if let Some(id) = params.get("id").and_then(Value::as_str) {
            vec![id.to_string()]
        } else {
            return Ok(RouteDecision::Handled(json!({ "affected_ids": [], "skipped": [{ "id": "", "reason": "no task id specified" }] })));
        };

        let mut snapshots: std::collections::HashMap<String, (Value, Vec<(PathBuf, bool)>)> = std::collections::HashMap::new();
        if delete_files {
            for id in &ids {
                if let Ok(Some(task)) = store.get_task(id) {
                    snapshots.insert(id.clone(), (task, store.task_files(id)?));
                }
            }
        }
        let download_root = store.get_download_directory().ok().map(PathBuf::from);

        match store.delete_idle_tasks_detailed(&ids) {
            Ok((deleted_ids, skipped)) => {
                let mut deleted_files_count = 0usize;
                let mut file_delete_error: Option<String> = None;
                if delete_files && !deleted_ids.is_empty() {
                    let mut paths_to_remove: Vec<PathBuf> = Vec::new();
                    for id in &deleted_ids {
                        if let Some((task, records)) = snapshots.get(id) {
                            collect_task_disk_paths(task, records, download_root.as_deref(), &mut paths_to_remove);
                        }
                    }
                    match win_fs::recycle_or_delete_paths(&paths_to_remove, to_recycle_bin) {
                        Ok(count) => deleted_files_count = count,
                        Err(err) => {
                            eprintln!("[ControlPlane] delete_task disk cleanup failed: {err}");
                            self.dev_log.record(
                                "WARN",
                                "control_plane",
                                "cp:delete_task",
                                &format!("Native disk cleanup failed: {err}"),
                                None,
                                deleted_ids.first().cloned(),
                                None,
                                Some(json!({ "recycle": to_recycle_bin, "paths": paths_to_remove.len() })),
                                Some(json!({ "message": err })),
                            );
                            file_delete_error = Some(err);
                        }
                    }
                }
                let mut out = json!({
                    "deleted": deleted_ids.first().cloned(),
                    "affected_ids": deleted_ids,
                    "skipped": skipped,
                    "revision": Value::Null,
                });
                if delete_files {
                    if let Some(obj) = out.as_object_mut() {
                        obj.insert("deleted_files".into(), json!(deleted_files_count));
                        obj.insert("recycled".into(), json!(to_recycle_bin));
                        if let Some(err) = file_delete_error {
                            obj.insert("file_delete_error".into(), json!(err));
                        }
                    }
                }
                Ok(RouteDecision::Handled(out))
            }
            Err(err) if err.contains("cannot mutate active task") => {
                eprintln!("[ControlPlane] method='delete_task' -> ForwardToPython (reason=active_task_mutation)");
                Ok(RouteDecision::ForwardToPython { reason: "active_task_mutation" })
            }
            Err(err) => Err(err),
        }
    }

    fn sync_cnl_from_patch(&self, patch: &Value) {
        if let Some(en) = patch.get("general").and_then(|g| g.get("clickNLoad").or_else(|| g.get("cnlEnabled"))).and_then(Value::as_bool) {
            if en { let _ = self.cnl.start(); } else { self.cnl.stop(); }
        }
    }
}

fn patch_changes_route(patch: &Value) -> bool {
    [("network", "proxy"), ("network", "proxyAddr"), ("routes", "activeLocation"), ("routes", "routeType")]
        .iter()
        .any(|(section, key)| patch.get(section).and_then(|s| s.get(key)).is_some())
}

pub(crate) fn safe_join_rel(base: &Path, rel: &str) -> Option<PathBuf> {
    let rp = Path::new(rel.trim());
    if rp.as_os_str().is_empty() {
        return None;
    }
    for comp in rp.components() {
        if matches!(
            comp,
            std::path::Component::ParentDir
                | std::path::Component::RootDir
                | std::path::Component::Prefix(_)
        ) {
            return None;
        }
    }
    Some(base.join(rp))
}

fn collect_completed_task_paths(store: &RustTaskStore) -> Result<Vec<(String, PathBuf)>, String> {
    let mut out = Vec::new();
    for task in store.list_tasks()? {
        if task.get("state").and_then(Value::as_str) != Some("completed") {
            continue;
        }
        let Some(id) = task.get("id").and_then(Value::as_str).filter(|s| !s.is_empty()) else {
            continue;
        };
        let dest_str = task.get("destination").and_then(Value::as_str).unwrap_or("").trim();
        if dest_str.is_empty() {
            continue;
        }
        let base = task
            .get("folder_path")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from(dest_str));
        let candidate = task
            .get("resolved")
            .and_then(Value::as_array)
            .and_then(|arr| arr.first())
            .and_then(|item| {
                let rel = item.get("relative_path").and_then(Value::as_str).unwrap_or("").trim();
                let name = item.get("display_name").or_else(|| item.get("filename")).and_then(Value::as_str).unwrap_or("").trim();
                if !rel.is_empty() {
                    safe_join_rel(&base, rel).map(|p| {
                        if !name.is_empty() && !p.is_file() && p.file_name().and_then(|n| n.to_str()) != Some(name) {
                            safe_join_rel(&p, name).unwrap_or(p)
                        } else {
                            p
                        }
                    })
                } else if !name.is_empty() {
                    safe_join_rel(&base, name)
                } else {
                    None
                }
            })
            .or_else(|| {
                task.get("display_name")
                    .and_then(Value::as_str)
                    .and_then(|n| safe_join_rel(&base, n))
            });
        if let Some(path) = candidate {
            out.push((id.to_string(), path));
        }
    }
    Ok(out)
}

/// Partials of the task, plus finished files it created. An unfinished task without records
/// may share its name with a file that belongs to the user or another task, so that file stays.
fn collect_task_disk_paths(task: &Value, records: &[(PathBuf, bool)], download_root: Option<&Path>, out: &mut Vec<PathBuf>) {
    let finals_by_name = records.is_empty() && task.get("state").and_then(Value::as_str) == Some("completed");
    let safe_join = safe_join_rel;
    // Provider paths may name only a folder (or "."). Other files can live there, so
    // directories are never deletion targets; this matches Python's file-only cleanup.
    let is_deletable = |path: &Path| std::fs::symlink_metadata(path).is_ok_and(|meta| !meta.is_dir());
    let push_with_sidecars = |target: PathBuf, out: &mut Vec<PathBuf>| {
        if let Some(name) = target.file_name().map(|n| n.to_string_lossy().into_owned()) {
            for suffix in super::recovery::PARTIAL_SUFFIXES {
                let sidecar = target.with_file_name(format!("{name}{suffix}"));
                if is_deletable(&sidecar) {
                    out.push(sidecar);
                }
            }
        }
        if finals_by_name && is_deletable(&target) {
            out.push(target);
        }
    };

    out.extend(records.iter().filter(|(path, created)| *created && is_deletable(path)).map(|(path, _)| path.clone()));

    let dest_str = task.get("destination").and_then(Value::as_str).unwrap_or("").trim();
    if dest_str.is_empty() {
        return;
    }
    let dest = PathBuf::from(dest_str);
    // If `destination` itself is an existing file (not a directory and not the shared root), include it directly.
    if let Ok(meta) = std::fs::symlink_metadata(&dest) {
        if !meta.is_dir() && download_root.is_none_or(|r| r != dest.as_path()) {
            push_with_sidecars(dest.clone(), out);
        }
    }

    let mut bases: Vec<PathBuf> = vec![dest];
    if let Some(fp) = task.get("folder_path").and_then(Value::as_str).map(str::trim).filter(|s| !s.is_empty()) {
        let p = PathBuf::from(fp);
        if !bases.contains(&p) {
            bases.push(p);
        }
    }

    let mut had_resolved = false;
    if let Some(items) = task.get("resolved").and_then(Value::as_array) {
        for item in items {
            let rel = item.get("relative_path").and_then(Value::as_str).map(str::trim).filter(|s| !s.is_empty());
            let name = item
                .get("display_name")
                .or_else(|| item.get("filename"))
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty());
            for base in &bases {
                if let Some(r) = rel.and_then(|r| safe_join(base, r)) {
                    had_resolved = true;
                    push_with_sidecars(r.clone(), out);
                    if let Some(n) = name.and_then(|n| safe_join(&r, n)) {
                        push_with_sidecars(n, out);
                    }
                } else if let Some(n) = name.and_then(|n| safe_join(base, n)) {
                    had_resolved = true;
                    push_with_sidecars(n, out);
                }
            }
        }
    }
    if !had_resolved {
        if let Some(name) = task.get("display_name").and_then(Value::as_str).map(str::trim).filter(|s| !s.is_empty()) {
            for base in &bases {
                if let Some(target) = safe_join(base, name) {
                    push_with_sidecars(target, out);
                }
            }
        }
    }
}

fn escalate_if_active(method: &str, res: Result<Value, String>) -> Result<RouteDecision, String> {
    match res {
        Ok(val) => Ok(RouteDecision::Handled(val)),
        Err(err) if err.contains("cannot mutate active task") => {
            eprintln!("[ControlPlane] method='{method}' -> ForwardToPython (reason=active_task_mutation)");
            Ok(RouteDecision::ForwardToPython { reason: "active_task_mutation" })
        }
        Err(err) => Err(err),
    }
}

fn cnl_enabled_in_store(store: &RustTaskStore) -> bool {
    store.get_settings().ok()
        .and_then(|s| s.get("general").and_then(|g| g.get("clickNLoad").or_else(|| g.get("cnlEnabled"))).and_then(Value::as_bool))
        .unwrap_or(false)
}

fn add_task_requires_python(params: &Value) -> bool {
    if params.get("password_ref").and_then(Value::as_str).is_some_and(|s| !s.trim().is_empty()) {
        return true;
    }
    if params.get("referrer").and_then(Value::as_str).is_some_and(|s| !s.trim().is_empty()) {
        return true;
    }
    if params.get("password_hints").and_then(Value::as_array).is_some_and(|a| !a.is_empty()) {
        return true;
    }
    if params
        .get("browser_context")
        .and_then(|v| v.get("page_url"))
        .and_then(Value::as_str)
        .is_some_and(|s| !s.trim().is_empty())
    {
        return true;
    }
    false
}

fn check_destination_collision_native(params: &Value) -> Value {
    let dest_str = params
        .get("destination")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim();
    let filename = params
        .get("filename")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim();
    if dest_str.is_empty() || filename.is_empty() {
        return json!({
            "exists": false,
            "primary_exists": false,
            "suggested_name": Value::Null,
            "existing_items": [],
        });
    }
    let dest = PathBuf::from(dest_str);
    let target = dest.join(filename);
    let primary_exists = target.exists();
    let mut existing_items: Vec<Value> = Vec::new();
    if let Some(items) = params.get("items").and_then(Value::as_array) {
        for it in items.iter().filter_map(Value::as_str) {
            if !it.is_empty() && dest.join(it).exists() {
                existing_items.push(json!(it));
            }
        }
    }
    let exists = primary_exists || !existing_items.is_empty();
    let mut suggested_name: Option<String> = None;
    if exists {
        let stem = target
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or(filename);
        let suffix = target
            .extension()
            .and_then(|s| s.to_str())
            .map(|ext| format!(".{ext}"))
            .unwrap_or_default();
        for counter in 1..1000 {
            let candidate_name = format!("{stem} ({counter}){suffix}");
            if !dest.join(&candidate_name).exists() {
                suggested_name = Some(candidate_name);
                break;
            }
        }
    }
    json!({
        "exists": exists,
        "primary_exists": primary_exists,
        "suggested_name": suggested_name,
        "existing_items": existing_items,
    })
}

fn native_api_info() -> Value {
    json!({
        "name": "transfer-manager", "version": "v1",
        "resource_types": ["tasks", "accounts", "links", "collections", "media", "events", "workflows", "providers"],
        "features": { "idempotency": true, "optimistic_concurrency": true, "loopback_default": true, "secret_refs_only": true }
    })
}

const ADBLOCK_FULL_LISTS: &[&str] = &[
    "easylist",
    "easyprivacy",
    "ublock-filters",
    "ublock-badware",
    "peter-lowe",
];

/// Read `<data_dir>/adblock` list & cache metadata matching `AdBlocker.status()` in `engine/adblock.py`.
fn adblock_status_from_dir(data_dir: &Path) -> Value {
    let dir = data_dir.join("adblock");
    let mut lists = Vec::with_capacity(ADBLOCK_FULL_LISTS.len());
    let mut any_nonempty = false;
    for name in ADBLOCK_FULL_LISTS {
        let path = dir.join(format!("{name}.txt"));
        let (bytes, updated_at) = match std::fs::metadata(&path) {
            Ok(meta) if meta.is_file() => {
                let len = meta.len();
                if len > 0 {
                    any_nonempty = true;
                }
                let mtime = meta
                    .modified()
                    .ok()
                    .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                    .map(|d| d.as_secs_f64());
                (Some(len), mtime)
            }
            _ => (None, None),
        };
        lists.push(json!({
            "name": name,
            "bytes": bytes,
            "updated_at": updated_at,
        }));
    }
    let cache_bytes = std::fs::metadata(dir.join("engine.dat"))
        .ok()
        .filter(|m| m.is_file())
        .map(|m| m.len());
    json!({
        "lists": lists,
        "builtin_only": !any_nonempty,
        "cache_bytes": cache_bytes,
    })
}

fn user_home_dir() -> Option<PathBuf> {
    #[cfg(windows)]
    {
        std::env::var_os("USERPROFILE")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(|| {
                let drive = std::env::var_os("HOMEDRIVE")?;
                let path = std::env::var_os("HOMEPATH")?;
                let mut joined = PathBuf::from(drive);
                joined.push(path);
                Some(joined)
            })
    }
    #[cfg(not(windows))]
    {
        std::env::var_os("HOME").filter(|v| !v.is_empty()).map(PathBuf::from)
    }
}

fn fresh_sandbox_root() -> Option<PathBuf> {
    std::env::var("MOSSDL_FRESH_SANDBOX_DIR")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
}

fn default_solver_root() -> Option<PathBuf> {
    #[cfg(windows)]
    {
        let base = std::env::var_os("LOCALAPPDATA")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(|| user_home_dir().map(|h| h.join("AppData").join("Local")))?;
        Some(base.join("TransferManager").join("solvers"))
    }
    #[cfg(target_os = "macos")]
    {
        Some(
            user_home_dir()?
                .join("Library")
                .join("Application Support")
                .join("ai.transfer.manager")
                .join("solvers"),
        )
    }
    #[cfg(all(not(windows), not(target_os = "macos")))]
    {
        let base = std::env::var_os("XDG_DATA_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(|| user_home_dir().map(|h| h.join(".local").join("share")))?;
        Some(base.join("ai.transfer.manager").join("solvers"))
    }
}

fn file_fingerprint(path: &Path) -> Option<(String, u64, u128)> {
    let meta = std::fs::metadata(path).ok()?;
    if !meta.is_file() {
        return None;
    }
    let mtime_ns = meta
        .modified()
        .ok()?
        .duration_since(std::time::UNIX_EPOCH)
        .ok()?
        .as_nanos();
    Some((path.to_string_lossy().into_owned(), meta.len(), mtime_ns))
}

fn dir_size_mb(dir: &Path) -> Option<f64> {
    let mut total: u64 = 0;
    let mut stack = vec![dir.to_path_buf()];
    while let Some(cur) = stack.pop() {
        let entries = std::fs::read_dir(&cur).ok()?;
        for entry in entries.flatten() {
            let Ok(meta) = entry.metadata() else { continue };
            if meta.is_file() {
                total = total.saturating_add(meta.len());
            } else if meta.is_dir() {
                stack.push(entry.path());
            }
        }
    }
    Some(total as f64 / (1024.0 * 1024.0))
}

fn round1(v: f64) -> f64 {
    (v * 10.0).round() / 10.0
}

fn find_in_path(bin_name: &str) -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path_var) {
        let candidate = dir.join(bin_name);
        if candidate.is_file() {
            return Some(candidate);
        }
        #[cfg(windows)]
        if !bin_name.to_ascii_lowercase().ends_with(".exe") {
            let exe = dir.join(format!("{bin_name}.exe"));
            if exe.is_file() {
                return Some(exe);
            }
        }
    }
    None
}

fn is_executable_file(path: &Path) -> bool {
    if !path.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::metadata(path)
            .map(|m| (m.permissions().mode() & 0o111) != 0)
            .unwrap_or(false)
    }
    #[cfg(not(unix))]
    {
        true
    }
}

fn is_dotted_quad_version(s: &str) -> bool {
    let mut count = 0;
    for part in s.split('.') {
        if part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()) {
            return false;
        }
        count += 1;
    }
    count == 4
}

fn detect_chromium_version_fast(exe: &Path) -> Option<String> {
    let parent = exe.parent()?;
    for entry in std::fs::read_dir(parent).ok()?.flatten() {
        let path = entry.path();
        if path.extension().and_then(|e| e.to_str()) == Some("manifest") {
            if let Some(stem) = path.file_stem().and_then(|s| s.to_str()) {
                if is_dotted_quad_version(stem) {
                    return Some(stem.to_string());
                }
            }
        }
    }
    None
}

fn detect_camoufox_version_fast(exe: &Path) -> Option<String> {
    let version_file = exe.parent()?.join("version.json");
    let raw = std::fs::read_to_string(version_file).ok()?;
    let data: Value = serde_json::from_str(&raw).ok()?;
    let ver = data.get("version").and_then(Value::as_str).map(str::trim).unwrap_or("");
    let rel = data.get("release").and_then(Value::as_str).map(str::trim).unwrap_or("");
    if !ver.is_empty() && !rel.is_empty() {
        Some(format!("{ver}-{rel}"))
    } else if !ver.is_empty() {
        Some(ver.to_string())
    } else {
        None
    }
}

fn sorted_child_dirs(dir: &Path, reverse: bool) -> Vec<PathBuf> {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut dirs: Vec<PathBuf> = entries
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.is_dir())
        .collect();
    dirs.sort();
    if reverse {
        dirs.reverse();
    }
    dirs
}

fn find_clearcote_executable(cdir: Option<&Path>, allow_system_fallback: bool) -> Option<PathBuf> {
    if let Some(dir) = cdir {
        #[cfg(windows)]
        let names: &[&str] = &["chrome.exe", "clearcote.exe"];
        #[cfg(target_os = "macos")]
        let names: &[&str] = &["clearcote", "chrome"];
        #[cfg(all(not(windows), not(target_os = "macos")))]
        let names: &[&str] = &["chrome", "clearcote", "chrome-wrapper"];

        for name in names {
            let exe = dir.join(name);
            if exe.is_file() {
                return Some(exe);
            }
        }
        #[cfg(target_os = "macos")]
        {
            for root in std::iter::once(dir.to_path_buf()).chain(sorted_child_dirs(dir, false)) {
                for app in sorted_child_dirs(&root, false) {
                    if app.extension().and_then(|e| e.to_str()) == Some("app") {
                        let macos_dir = app.join("Contents").join("MacOS");
                        if let Ok(entries) = std::fs::read_dir(macos_dir) {
                            let mut bins: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
                            bins.sort();
                            for bin in bins {
                                if is_executable_file(&bin) {
                                    return Some(bin);
                                }
                            }
                        }
                    }
                }
            }
        }
        let sub_names: &[&str] = if cfg!(windows) {
            &["chrome.exe", "clearcote.exe"]
        } else {
            &["chrome", "clearcote"]
        };
        for child in sorted_child_dirs(dir, false) {
            for name in sub_names {
                let p = child.join(name);
                if is_executable_file(&p) {
                    return Some(p);
                }
            }
        }
    }

    if !allow_system_fallback {
        return None;
    }

    let path_bins: &[&str] = if cfg!(windows) {
        &["clearcote", "clearcote.exe", "chrome.exe"]
    } else {
        &["clearcote"]
    };
    for bin_name in path_bins {
        if let Some(found) = find_in_path(bin_name) {
            if bin_name.starts_with("clearcote")
                || found.to_string_lossy().to_ascii_lowercase().contains("clearcote")
            {
                return Some(found);
            }
        }
    }

    #[cfg(windows)]
    let candidates: Vec<PathBuf> = {
        let mut c = Vec::new();
        if let Some(la) = std::env::var_os("LOCALAPPDATA").filter(|v| !v.is_empty()).map(PathBuf::from) {
            c.push(la.join("Clearcote").join("chrome.exe"));
            c.push(la.join("Programs").join("Clearcote").join("chrome.exe"));
        }
        if let Some(pf) = std::env::var_os("PROGRAMFILES").filter(|v| !v.is_empty()).map(PathBuf::from) {
            c.push(pf.join("Clearcote").join("chrome.exe"));
        }
        if let Some(pf86) = std::env::var_os("PROGRAMFILES(X86)").filter(|v| !v.is_empty()).map(PathBuf::from) {
            c.push(pf86.join("Clearcote").join("chrome.exe"));
        }
        if let Some(home) = user_home_dir() {
            c.push(home.join(".clearcote").join("chrome.exe"));
        }
        c
    };
    #[cfg(target_os = "macos")]
    let candidates: Vec<PathBuf> = {
        let mut c = vec![
            PathBuf::from("/Applications/Clearcote.app/Contents/MacOS/Clearcote"),
            PathBuf::from("/Applications/Clearcote.app/Contents/MacOS/Chromium"),
        ];
        if let Some(home) = user_home_dir() {
            c.push(home.join("Applications/Clearcote.app/Contents/MacOS/Clearcote"));
            c.push(home.join(".clearcote/chrome"));
        }
        c
    };
    #[cfg(all(not(windows), not(target_os = "macos")))]
    let candidates: Vec<PathBuf> = {
        let mut c = Vec::new();
        if let Some(home) = user_home_dir() {
            c.push(home.join(".clearcote/chrome"));
            c.push(home.join(".local/share/clearcote/chrome"));
        }
        c.push(PathBuf::from("/opt/clearcote/chrome"));
        c
    };
    candidates.into_iter().find(|p| p.is_file())
}

fn clearcote_status_from_dir(cdir: Option<&Path>, allow_system_fallback: bool) -> Value {
    let not_installed = || {
        json!({
            "installed": false,
            "executable": Value::Null,
            "version": Value::Null,
            "size_mb": 0.0,
            "can_run": false,
        })
    };
    let Some(exe) = find_clearcote_executable(cdir, allow_system_fallback) else {
        return not_installed();
    };
    let Some(fp) = file_fingerprint(&exe) else {
        return not_installed();
    };
    if let Some(parent) = exe.parent() {
        let manifest_path = parent.join(".mossdl-clearcote.json");
        if let Ok(raw) = std::fs::read_to_string(&manifest_path) {
            if let Ok(Value::Object(data)) = serde_json::from_str::<Value>(&raw) {
                let path_ok = data.get("exe_path").and_then(Value::as_str) == Some(fp.0.as_str());
                let size_ok = data.get("exe_size").and_then(Value::as_u64) == Some(fp.1);
                let mtime_ok = data.get("exe_mtime_ns").and_then(Value::as_u64) == Some(fp.2 as u64);
                let size_mb = data.get("size_mb").and_then(Value::as_f64);
                let verification = data
                    .get("verification")
                    .and_then(Value::as_str)
                    .unwrap_or("discovered");
                if path_ok
                    && size_ok
                    && mtime_ok
                    && size_mb.is_some()
                    && matches!(verification, "discovered" | "verified" | "failed")
                {
                    return json!({
                        "installed": verification != "failed",
                        "verification": verification,
                        "executable": fp.0,
                        "version": data.get("version").cloned().unwrap_or(Value::Null),
                        "size_mb": round1(size_mb.unwrap()),
                        "can_run": verification != "failed",
                    });
                }
            }
        }
    }
    let total_size = exe.parent().and_then(dir_size_mb).unwrap_or(446.5);
    let version = detect_chromium_version_fast(&exe).unwrap_or_else(|| "149.0.7827.114".to_string());
    json!({
        "installed": true,
        "verification": "discovered",
        "executable": fp.0,
        "version": version,
        "size_mb": round1(total_size),
        "can_run": true,
    })
}

fn clearcote_status_native() -> Value {
    let sandbox = fresh_sandbox_root();
    let allow_system = sandbox.is_none();
    let cdir = if let Some(sb) = sandbox {
        Some(sb.join("clearcote"))
    } else if let Some(env_dir) = std::env::var_os("CLEARCOTE_DIR")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .filter(|p| p.exists())
    {
        Some(env_dir)
    } else {
        default_solver_root().map(|r| r.join("clearcote"))
    };
    clearcote_status_from_dir(cdir.as_deref(), allow_system)
}

fn find_camoufox_in_dir(dir: &Path) -> Option<PathBuf> {
    #[cfg(windows)]
    let exe_name = "camoufox.exe";
    #[cfg(target_os = "macos")]
    let exe_name = "camoufox";
    #[cfg(all(not(windows), not(target_os = "macos")))]
    let exe_name = "camoufox-bin";

    #[cfg(target_os = "macos")]
    {
        let app_direct = dir.join("Camoufox.app/Contents/MacOS/camoufox");
        if app_direct.is_file() {
            return Some(app_direct);
        }
        for child in sorted_child_dirs(dir, true) {
            let app_nested = child.join("Camoufox.app/Contents/MacOS/camoufox");
            if app_nested.is_file() {
                return Some(app_nested);
            }
        }
    }

    let direct = dir.join(exe_name);
    if direct.is_file() {
        return Some(direct);
    }
    for child in sorted_child_dirs(dir, true) {
        let nested = child.join(exe_name);
        if nested.is_file() {
            return Some(nested);
        }
    }
    None
}

fn find_camoufox_executable(cdir: Option<&Path>, allow_system_fallback: bool) -> Option<PathBuf> {
    if let Some(dir) = cdir {
        if let Some(found) = find_camoufox_in_dir(dir) {
            return Some(found);
        }
    }
    if !allow_system_fallback {
        return None;
    }

    #[cfg(windows)]
    let exe_name = "camoufox.exe";
    #[cfg(target_os = "macos")]
    let exe_name = "camoufox";
    #[cfg(all(not(windows), not(target_os = "macos")))]
    let exe_name = "camoufox-bin";

    let mut cache_roots: Vec<PathBuf> = Vec::new();
    #[cfg(windows)]
    if let Some(la) = std::env::var_os("LOCALAPPDATA").filter(|v| !v.is_empty()).map(PathBuf::from) {
        cache_roots.push(la.join("camoufox").join("camoufox").join("Cache"));
    }
    #[cfg(target_os = "macos")]
    if let Some(home) = user_home_dir() {
        cache_roots.push(home.join("Library").join("Caches").join("camoufox"));
    }
    #[cfg(all(not(windows), not(target_os = "macos")))]
    if let Some(cache) = std::env::var_os("XDG_CACHE_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .or_else(|| user_home_dir().map(|h| h.join(".cache")))
    {
        cache_roots.push(cache.join("camoufox"));
    }

    for root in cache_roots {
        if !root.exists() {
            continue;
        }
        if let Some(found) = find_camoufox_in_dir(&root) {
            return Some(found);
        }
        // Also check browsers/*/*/<exe_name> (newest mtime first).
        let browsers_dir = root.join("browsers");
        if browsers_dir.is_dir() {
            let mut matches: Vec<(u128, PathBuf)> = Vec::new();
            for d1 in sorted_child_dirs(&browsers_dir, true) {
                for d2 in sorted_child_dirs(&d1, true) {
                    let candidate = d2.join(exe_name);
                    if let Some((_, _, mtime)) = file_fingerprint(&candidate) {
                        matches.push((mtime, candidate));
                    }
                }
            }
            matches.sort_by(|a, b| b.0.cmp(&a.0));
            if let Some((_, best)) = matches.into_iter().next() {
                return Some(best);
            }
        }
    }

    for bin_name in [exe_name, "camoufox"] {
        if let Some(found) = find_in_path(bin_name) {
            return Some(found);
        }
    }
    None
}

fn camoufox_status_from_dir(cdir: Option<&Path>, allow_system_fallback: bool) -> Value {
    let not_installed = || {
        json!({
            "installed": false,
            "executable": Value::Null,
            "version": Value::Null,
            "size_mb": 0.0,
            "can_run": false,
        })
    };
    let Some(exe) = find_camoufox_executable(cdir, allow_system_fallback) else {
        return not_installed();
    };
    let Some(fp) = file_fingerprint(&exe) else {
        return not_installed();
    };
    if let Some(parent) = exe.parent() {
        let manifest_path = parent.join(".mossdl-camoufox.json");
        if let Ok(raw) = std::fs::read_to_string(&manifest_path) {
            if let Ok(Value::Object(data)) = serde_json::from_str::<Value>(&raw) {
                let path_ok = data.get("exe_path").and_then(Value::as_str) == Some(fp.0.as_str());
                let size_ok = data.get("exe_size").and_then(Value::as_u64) == Some(fp.1);
                let mtime_ok = data.get("exe_mtime_ns").and_then(Value::as_u64) == Some(fp.2 as u64);
                let size_mb = data.get("size_mb").and_then(Value::as_f64);
                if path_ok && size_ok && mtime_ok && size_mb.is_some() {
                    return json!({
                        "installed": true,
                        "executable": fp.0,
                        "version": data.get("version").cloned().unwrap_or(Value::Null),
                        "size_mb": round1(size_mb.unwrap()),
                        "can_run": data.get("can_run").and_then(Value::as_bool).unwrap_or(true),
                    });
                }
            }
        }
    }
    let total_size = exe.parent().and_then(dir_size_mb).unwrap_or(380.0);
    let version = detect_camoufox_version_fast(&exe).unwrap_or_else(|| "unknown".to_string());
    json!({
        "installed": true,
        "executable": fp.0,
        "version": version,
        "size_mb": round1(total_size),
        "can_run": true,
    })
}

fn camoufox_status_native() -> Value {
    let sandbox = fresh_sandbox_root();
    let allow_system = sandbox.is_none();
    let cdir = if let Some(sb) = sandbox {
        Some(sb.join("camoufox"))
    } else if let Some(env_dir) = std::env::var_os("CAMOUFOX_DIR")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .filter(|p| p.exists())
    {
        Some(env_dir)
    } else {
        default_solver_root().map(|r| r.join("camoufox"))
    };
    camoufox_status_from_dir(cdir.as_deref(), allow_system)
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::Connection;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(0);

    fn temp_dir(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("mossdl_router_{label}_{}_{}", std::process::id(), SEQ.fetch_add(1, Ordering::Relaxed)));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn seed_v8_db(dir: &Path) {
        let db_path = dir.join("downloads.sqlite3");
        drop(RustTaskStore::open_or_bootstrap(&db_path).expect("bootstrap v8 schema"));
        let conn = Connection::open(&db_path).unwrap();
        conn.execute_batch(
            "INSERT INTO tasks(id,source_url,display_name,destination,state,queue_id,priority,queue_order,revision,created_at,updated_at) VALUES ('idle-1','https://example.com/a.zip','a.zip','/tmp/a.zip','paused','default',0,0,1,1.0,1.0),('active-1','https://example.com/b.zip','b.zip','/tmp/b.zip','downloading','default',0,1,1,1.0,1.0);",
        ).unwrap();
    }

    fn make_cp(dir: PathBuf) -> RustControlPlane {
        RustControlPlane::new_with_cnl_port(dir, 0, Arc::new(|_, _| {}), Arc::new(|_| {}))
    }

    #[test]
    fn native_routing_serves_reads_and_idle_mutations_without_python() {
        let dir = temp_dir("native");
        seed_v8_db(&dir);
        let cp = make_cp(dir.clone());
        assert!(cp.is_store_ready() && !cp.needs_eager_python());
        assert!(matches!(cp.try_handle_native("api_info", &json!({}), false).unwrap(), RouteDecision::Handled(v) if v["version"] == "v1"));
        assert!(matches!(cp.try_handle_native("ui_snapshot", &json!({}), false).unwrap(), RouteDecision::Handled(v) if v["tasks"].as_array().unwrap().len() == 2));
        assert!(matches!(cp.try_handle_native("rename_task", &json!({"id":"idle-1","display_name":"new.zip"}), false).unwrap(), RouteDecision::Handled(v) if v["display_name"] == "new.zip"));
        assert_eq!(cp.try_handle_native("resume_task", &json!({"id":"idle-1"}), false).unwrap(), RouteDecision::ForwardToPython { reason: "resume_requires_python_scheduler" });
        assert!(matches!(cp.try_handle_native("pause_task", &json!({"id":"idle-1"}), false).unwrap(), RouteDecision::Handled(v) if v["state"] == "paused"));
        assert!(matches!(cp.try_handle_native("list_events", &json!({"after_id":0,"limit":10}), false).unwrap(), RouteDecision::Handled(v) if v.as_array().unwrap().len() >= 1));
        assert!(matches!(cp.try_handle_native("delete_task", &json!({"ids":["idle-1","missing-1"]}), false).unwrap(), RouteDecision::Handled(v) if v["deleted"] == "idle-1" && v["affected_ids"].as_array().unwrap().len() == 1 && v["skipped"].as_array().unwrap().len() == 1));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn escalates_scraper_and_active_task_mutations_to_python() {
        let dir = temp_dir("escalate");
        seed_v8_db(&dir);
        let cp = make_cp(dir.clone());
        // Mark active-1 as downloading *after* startup recovery (which pauses interrupted tasks).
        Connection::open(dir.join("downloads.sqlite3"))
            .unwrap()
            .execute("UPDATE tasks SET state = 'downloading' WHERE id = 'active-1'", [])
            .unwrap();
        assert_eq!(cp.try_handle_native("add_url", &json!({"url":"https://x.com"}), false).unwrap(), RouteDecision::ForwardToPython { reason: "requires_python_engine" });
        assert_eq!(cp.try_handle_native("explore_fetch", &json!({}), false).unwrap(), RouteDecision::ForwardToPython { reason: "requires_python_engine" });
        assert_eq!(cp.try_handle_native("pause_task", &json!({"id":"active-1"}), false).unwrap(), RouteDecision::ForwardToPython { reason: "active_task_mutation" });
        assert_eq!(cp.try_handle_native("delete_task", &json!({"id":"active-1"}), false).unwrap(), RouteDecision::ForwardToPython { reason: "active_task_mutation" });
        assert_eq!(cp.try_handle_native("ui_snapshot", &json!({}), true).unwrap(), RouteDecision::ForwardToPython { reason: "python_running" });
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn handles_cnl_natively_even_when_python_running() {
        let dir = temp_dir("cnl");
        seed_v8_db(&dir);
        let cp = make_cp(dir.clone());
        assert!(matches!(cp.try_handle_native("cnl_start", &json!({}), true).unwrap(), RouteDecision::Handled(v) if v["running"] == true));
        assert!(matches!(cp.try_handle_native("cnl_status", &json!({}), true).unwrap(), RouteDecision::Handled(v) if v["state"] == "listening"));
        assert!(matches!(cp.try_handle_native("cnl_stop", &json!({}), true).unwrap(), RouteDecision::Handled(v) if v["running"] == false));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn get_download_directory_populates_free_bytes_and_delete_files_works_natively() {
        let dir = temp_dir("win_fs_native");
        seed_v8_db(&dir);
        let dl_dir = dir.join("downloads");
        std::fs::create_dir_all(&dl_dir).unwrap();
        let artifact = dl_dir.join("a.zip");
        let part = dl_dir.join("a.zip.part");
        std::fs::write(&artifact, b"payload").unwrap();
        std::fs::write(&part, b"partial").unwrap();

        let conn = Connection::open(dir.join("downloads.sqlite3")).unwrap();
        conn.execute(
            "UPDATE tasks SET state = 'completed', destination = ?1 WHERE id = 'idle-1'",
            [dl_dir.to_string_lossy().as_ref()],
        )
        .unwrap();
        drop(conn);

        let cp = make_cp(dir.clone());
        Connection::open(dir.join("downloads.sqlite3"))
            .unwrap()
            .execute("UPDATE tasks SET state = 'downloading' WHERE id = 'active-1'", [])
            .unwrap();
        let dir_res = cp.try_handle_native("get_download_directory", &json!({}), false).unwrap();
        match dir_res {
            RouteDecision::Handled(v) => {
                assert_eq!(v["valid"], true);
                assert!(v["free_bytes"].as_u64().is_some_and(|b| b > 0), "expected free_bytes > 0, got {v}");
            }
            other => panic!("expected Handled, got {other:?}"),
        }

        // Active task with delete_files still escalates without touching disk.
        assert_eq!(
            cp.try_handle_native("delete_task", &json!({"id":"active-1","delete_files":true,"recycle":false}), false).unwrap(),
            RouteDecision::ForwardToPython { reason: "active_task_mutation" }
        );

        // Idle task with delete_files removes both the artifact and .part sidecar natively.
        let del_res = cp
            .try_handle_native("delete_task", &json!({"id":"idle-1","delete_files":true,"recycle":false}), false)
            .unwrap();
        match del_res {
            RouteDecision::Handled(v) => {
                assert_eq!(v["deleted"], "idle-1");
                assert_eq!(v["deleted_files"], 2);
            }
            other => panic!("expected Handled, got {other:?}"),
        }
        assert!(!artifact.exists());
        assert!(!part.exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    fn delete_with_resolved(label: &str, resolved: Value) -> (PathBuf, PathBuf) {
        let dir = temp_dir(label);
        seed_v8_db(&dir);
        let root = dir.join("downloads");
        std::fs::create_dir_all(root.join("Album")).unwrap();
        std::fs::write(root.join("unrelated.txt"), b"keep").unwrap();
        std::fs::write(root.join("Album").join("mine.bin"), b"task").unwrap();
        std::fs::write(root.join("Album").join("other.bin"), b"keep").unwrap();
        Connection::open(dir.join("downloads.sqlite3"))
            .unwrap()
            .execute(
                "UPDATE tasks SET state = 'completed', destination = ?1, resolved_json = ?2 WHERE id = 'idle-1'",
                [root.to_string_lossy().as_ref(), resolved.to_string().as_str()],
            )
            .unwrap();
        make_cp(dir.clone())
            .try_handle_native("delete_task", &json!({"id":"idle-1","delete_files":true,"recycle":false}), false)
            .unwrap();
        (dir, root)
    }

    #[test]
    fn delete_never_removes_the_download_root() {
        for rel in [".", "./", "Album/."] {
            let (dir, root) = delete_with_resolved("delete_root", json!([{"relative_path": rel, "display_name": "mine.bin"}]));
            assert!(root.join("unrelated.txt").exists(), "relative_path {rel:?} removed the download root");
            assert!(root.join("Album").join("other.bin").exists(), "relative_path {rel:?} removed a sibling file");
            let _ = std::fs::remove_dir_all(&dir);
        }
    }

    #[test]
    fn route_changes_always_reach_the_engine() {
        let dir = temp_dir("route_patch");
        seed_v8_db(&dir);
        let cp = make_cp(dir.clone());
        for patch in [
            json!({"network": {"proxy": true}}),
            json!({"network": {"proxyAddr": "127.0.0.1:8080"}}),
            json!({"routes": {"activeLocation": "direct"}}),
            json!({"routes": {"routeType": "SOCKS5"}}),
        ] {
            assert_eq!(
                cp.try_handle_native("ui_settings_update", &json!({"settings": patch}), false).unwrap(),
                RouteDecision::ForwardToPython { reason: "route_change_requires_python" }
            );
        }
        let RouteDecision::Handled(settings) = cp.try_handle_native("get_settings", &json!({}), false).unwrap() else { panic!("settings are native") };
        assert_eq!(settings["network"]["proxy"], false, "an unapplied proxy must not look saved");
        assert!(matches!(cp.try_handle_native("ui_settings_update", &json!({"settings": {"network": {"connectionsPerFile": 4}}}), false).unwrap(), RouteDecision::Handled(_)));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn delete_only_removes_finished_files_the_task_created() {
        // (state, recorded as created) -> the file named like the task survives
        for (state, record, survives) in [
            ("paused", None, true),
            ("completed", Some(false), true),
            ("completed", Some(true), false),
            ("completed", None, false),
        ] {
            let dir = temp_dir("delete_owned");
            seed_v8_db(&dir);
            let root = dir.join("downloads");
            std::fs::create_dir_all(&root).unwrap();
            for name in ["a.zip", "a.zip.part", "a.zip.crdownload"] {
                std::fs::write(root.join(name), b"x").unwrap();
            }
            let conn = Connection::open(dir.join("downloads.sqlite3")).unwrap();
            conn.execute("UPDATE tasks SET state = ?1, destination = ?2 WHERE id = 'idle-1'", [state, root.to_string_lossy().as_ref()]).unwrap();
            if let Some(created) = record {
                conn.execute(
                    "INSERT INTO task_files(task_id, path, created) VALUES ('idle-1', ?1, ?2)",
                    rusqlite::params![root.join("a.zip").to_string_lossy().as_ref(), created],
                ).unwrap();
            }
            drop(conn);
            make_cp(dir.clone())
                .try_handle_native("delete_task", &json!({"id":"idle-1","delete_files":true,"recycle":false}), false)
                .unwrap();
            assert_eq!(root.join("a.zip").exists(), survives, "{state} {record:?}");
            assert!(!root.join("a.zip.part").exists(), "{state} {record:?}");
            assert!(root.join("a.zip.crdownload").exists(), "a browser's partial was removed");
            let _ = std::fs::remove_dir_all(&dir);
        }
    }

    #[test]
    fn delete_with_folder_only_path_keeps_other_files_in_that_folder() {
        let (dir, root) = delete_with_resolved("delete_folder", json!([{"relative_path": "Album", "display_name": "mine.bin"}]));
        assert!(!root.join("Album").join("mine.bin").exists());
        assert!(root.join("Album").join("other.bin").exists(), "a sibling file was removed");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn find_and_delete_missing_tasks_only_removes_confirmed_missing_rows() {
        let dir = temp_dir("missing_rpc");
        seed_v8_db(&dir);
        let dl_dir = dir.join("downloads");
        let _ = std::fs::create_dir_all(&dl_dir);
        let present = dl_dir.join("present.bin");
        std::fs::write(&present, b"still here").unwrap();

        let conn = Connection::open(dir.join("downloads.sqlite3")).unwrap();
        let dest = dl_dir.to_string_lossy().to_string();
        let offline = dir.join("unplugged_drive").to_string_lossy().to_string();
        conn.execute(
            "INSERT INTO tasks(id,source_url,destination,display_name,state,revision,priority,queue_id,queue_order,created_at,updated_at)
             VALUES('c-present','https://example.com/1',?1,'present.bin','completed',1,0,'default',0,1.0,1.0),
                   ('c-gone','https://example.com/2',?1,'gone.bin','completed',1,0,'default',1,1.0,1.0),
                   ('c-offline','https://example.com/3',?2,'movie.mkv','completed',1,0,'default',2,1.0,1.0)",
            rusqlite::params![dest, offline],
        ).unwrap();
        drop(conn);

        let cp = make_cp(dir.clone());
        let found = cp.try_handle_native("find_missing_tasks", &json!({}), false).unwrap();
        match found {
            RouteDecision::Handled(v) => {
                assert_eq!(v["checked"], 3);
                assert_eq!(v["missing_ids"], json!(["c-gone"]));
            }
            other => panic!("expected Handled, got {other:?}"),
        }

        // Requesting deletion of both present and gone removes ONLY c-gone.
        let deleted = cp
            .try_handle_native("delete_missing_tasks", &json!({"ids":["c-present","c-gone","c-offline"]}), false)
            .unwrap();
        match deleted {
            RouteDecision::Handled(v) => {
                assert_eq!(v["affected_ids"], json!(["c-gone"]));
                assert_eq!(v["deleted_count"], 1);
            }
            other => panic!("expected Handled, got {other:?}"),
        }
        assert!(present.exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn stealth_sandbox_status_handled_natively_without_waking_python() {
        let dir = std::env::temp_dir().join(format!("cp_stealth_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let cp = make_cp(dir.clone());
        let res = cp.try_handle_native("stealth_sandbox_status", &json!({}), false).unwrap();
        match res {
            RouteDecision::Handled(v) => {
                assert_eq!(v["active"], json!(false));
                assert_eq!(v["sandbox_dir"], Value::Null);
            }
            other => panic!("expected Handled, got {other:?}"),
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn history_list_and_browser_sessions_list_handled_natively() {
        let dir = temp_dir("history_sessions");
        seed_v8_db(&dir);
        let conn = Connection::open(dir.join("downloads.sqlite3")).unwrap();
        conn.execute(
            "INSERT INTO download_history(task_id, finished_at, record_json) VALUES
             ('h-old', 100.0, '{\"id\":\"h-old\",\"display_name\":\"old.zip\",\"state\":\"completed\"}'),
             ('h-new', 200.0, '{\"id\":\"h-new\",\"display_name\":\"new.zip\",\"state\":\"completed\"}')",
            [],
        )
        .unwrap();
        let sessions_json = json!({
            "alpha.example": { "domain": "alpha.example", "cookie_count": 3, "updated_at": 10.0 },
            "beta.example": { "domain": "beta.example", "cookie_count": 5, "updated_at": 25.0 },
            "empty": { "domain": "", "updated_at": 99.0 },
            "invalid": "not-an-object"
        })
        .to_string();
        conn.execute(
            "INSERT INTO settings(key, value_json, updated_at) VALUES ('browser_shared_sessions', ?1, 1.0)",
            [sessions_json],
        )
        .unwrap();
        drop(conn);

        let cp = make_cp(dir.clone());

        let hist = cp.try_handle_native("history_list", &json!({ "limit": 1 }), false).unwrap();
        match hist {
            RouteDecision::Handled(v) => {
                let arr = v.as_array().unwrap();
                assert_eq!(arr.len(), 1);
                assert_eq!(arr[0]["id"], "h-new");
            }
            other => panic!("expected Handled, got {other:?}"),
        }

        let hist_all = cp.try_handle_native("history_list", &json!({}), false).unwrap();
        match hist_all {
            RouteDecision::Handled(v) => {
                let arr = v.as_array().unwrap();
                assert_eq!(arr.len(), 2);
                assert_eq!(arr[0]["id"], "h-new");
                assert_eq!(arr[1]["id"], "h-old");
            }
            other => panic!("expected Handled, got {other:?}"),
        }

        let sess = cp.try_handle_native("browser_sessions_list", &json!({}), false).unwrap();
        match sess {
            RouteDecision::Handled(v) => {
                let arr = v["sessions"].as_array().unwrap();
                assert_eq!(arr.len(), 2);
                assert_eq!(arr[0]["domain"], "beta.example");
                assert_eq!(arr[1]["domain"], "alpha.example");
            }
            other => panic!("expected Handled, got {other:?}"),
        }

        // history_list stays native even when Python is running; browser_sessions_list still escalates.
        assert!(matches!(
            cp.try_handle_native("history_list", &json!({}), true).unwrap(),
            RouteDecision::Handled(Value::Array(arr)) if arr.len() == 2
        ));
        assert_eq!(
            cp.try_handle_native("browser_sessions_list", &json!({}), true).unwrap(),
            RouteDecision::ForwardToPython { reason: "python_running" }
        );

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn adblock_status_handled_natively_with_and_without_lists() {
        let dir = temp_dir("adblock_native");
        let cp = make_cp(dir.clone());

        // Works even before SQLite DB exists (first-run WelcomeWizard).
        let empty = cp.try_handle_native("adblock_status", &json!({}), false).unwrap();
        match empty {
            RouteDecision::Handled(v) => {
                assert_eq!(v["builtin_only"], json!(true));
                assert_eq!(v["cache_bytes"], Value::Null);
                let lists = v["lists"].as_array().unwrap();
                assert_eq!(lists.len(), 5);
                assert_eq!(lists[0]["name"], "easylist");
                assert_eq!(lists[0]["bytes"], Value::Null);
                assert_eq!(lists[0]["updated_at"], Value::Null);
            }
            other => panic!("expected Handled, got {other:?}"),
        }

        let ad_dir = dir.join("adblock");
        std::fs::create_dir_all(&ad_dir).unwrap();
        std::fs::write(ad_dir.join("easylist.txt"), b"||ads.example^\n").unwrap();
        std::fs::write(ad_dir.join("engine.dat"), b"compiled-cache").unwrap();

        let populated = cp.try_handle_native("adblock_status", &json!({}), false).unwrap();
        match populated {
            RouteDecision::Handled(v) => {
                assert_eq!(v["builtin_only"], json!(false));
                assert_eq!(v["cache_bytes"], json!(14));
                let lists = v["lists"].as_array().unwrap();
                assert_eq!(lists[0]["name"], "easylist");
                assert_eq!(lists[0]["bytes"], json!(15));
                assert!(lists[0]["updated_at"].as_f64().is_some_and(|t| t > 0.0));
                assert_eq!(lists[1]["bytes"], Value::Null);
            }
            other => panic!("expected Handled, got {other:?}"),
        }

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn clearcote_and_camoufox_status_handled_natively_and_respect_manifests() {
        let dir = temp_dir("browser_status_native");

        // 1. Missing binaries -> installed: false
        let cc_missing = clearcote_status_from_dir(Some(&dir.join("no-cc")), false);
        assert_eq!(cc_missing["installed"], json!(false));
        assert_eq!(cc_missing["executable"], Value::Null);
        assert_eq!(cc_missing["size_mb"], json!(0.0));
        assert_eq!(cc_missing["can_run"], json!(false));

        let cf_missing = camoufox_status_from_dir(Some(&dir.join("no-cf")), false);
        assert_eq!(cf_missing["installed"], json!(false));
        assert_eq!(cf_missing["executable"], Value::Null);
        assert_eq!(cf_missing["size_mb"], json!(0.0));
        assert_eq!(cf_missing["can_run"], json!(false));

        // 2. Installed Clearcote with *.manifest version detection + manifest override
        let cc_dir = dir.join("clearcote");
        std::fs::create_dir_all(&cc_dir).unwrap();
        let cc_bin_name = if cfg!(windows) { "chrome.exe" } else { "chrome" };
        let cc_exe = cc_dir.join(cc_bin_name);
        std::fs::write(&cc_exe, b"fake-chromium-binary").unwrap();
        std::fs::write(cc_dir.join("149.0.7827.114.manifest"), b"<assembly/>").unwrap();

        let cc_found = clearcote_status_from_dir(Some(&cc_dir), false);
        assert_eq!(cc_found["installed"], json!(true));
        assert_eq!(cc_found["verification"], json!("discovered"));
        assert_eq!(cc_found["version"], json!("149.0.7827.114"));
        assert_eq!(cc_found["can_run"], json!(true));

        let fp = file_fingerprint(&cc_exe).unwrap();
        std::fs::write(
            cc_dir.join(".mossdl-clearcote.json"),
            json!({
                "exe_path": fp.0,
                "exe_size": fp.1,
                "exe_mtime_ns": fp.2 as u64,
                "version": "150.1.2.3",
                "size_mb": 412.34,
                "verification": "verified",
                "can_run": true
            })
            .to_string(),
        )
        .unwrap();
        let cc_manifest = clearcote_status_from_dir(Some(&cc_dir), false);
        assert_eq!(cc_manifest["installed"], json!(true));
        assert_eq!(cc_manifest["verification"], json!("verified"));
        assert_eq!(cc_manifest["version"], json!("150.1.2.3"));
        assert_eq!(cc_manifest["size_mb"], json!(412.3));

        // 3. Installed Camoufox with version.json
        let cf_dir = dir.join("camoufox");
        std::fs::create_dir_all(&cf_dir).unwrap();
        let cf_bin_name = if cfg!(windows) {
            "camoufox.exe"
        } else if cfg!(target_os = "macos") {
            "camoufox"
        } else {
            "camoufox-bin"
        };
        let cf_exe = cf_dir.join(cf_bin_name);
        std::fs::write(&cf_exe, b"fake-camoufox-binary").unwrap();
        std::fs::write(cf_dir.join("version.json"), r#"{"version":"135.0","release":"beta.24"}"#).unwrap();

        let cf_found = camoufox_status_from_dir(Some(&cf_dir), false);
        assert_eq!(cf_found["installed"], json!(true));
        assert_eq!(cf_found["version"], json!("135.0-beta.24"));
        assert_eq!(cf_found["can_run"], json!(true));

        // 4. Router dispatches natively when !python_running and forwards when sandbox_dir is passed.
        let cp = make_cp(dir.clone());
        assert!(matches!(
            cp.try_handle_native("clearcote_status", &json!({}), false).unwrap(),
            RouteDecision::Handled(v) if v.get("installed").is_some() && v.get("can_run").is_some()
        ));
        assert!(matches!(
            cp.try_handle_native("camoufox_status", &json!({}), false).unwrap(),
            RouteDecision::Handled(v) if v.get("installed").is_some() && v.get("can_run").is_some()
        ));
        assert_eq!(
            cp.try_handle_native("clearcote_status", &json!({ "sandbox_dir": "/tmp/mossdl-fresh-1" }), false).unwrap(),
            RouteDecision::ForwardToPython { reason: "sandbox_attach_requires_python" }
        );
        assert_eq!(
            cp.try_handle_native("camoufox_status", &json!({ "sandbox_dir": "/tmp/mossdl-fresh-1" }), false).unwrap(),
            RouteDecision::ForwardToPython { reason: "sandbox_attach_requires_python" }
        );

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn native_queue_history_collision_and_options_work_without_waking_python() {
        let dir = temp_dir("native_wave2");
        seed_v8_db(&dir);
        let dl_dir = dir.join("downloads");
        std::fs::create_dir_all(&dl_dir).unwrap();
        std::fs::write(dl_dir.join("movie.mp4"), b"abc").unwrap();

        let conn = Connection::open(dir.join("downloads.sqlite3")).unwrap();
        conn.execute_batch(
            "INSERT INTO tasks(id,source_url,display_name,destination,state,queue_id,priority,queue_order,revision,created_at,updated_at)
             VALUES ('done-1','https://example.com/c.bin','c.bin','/tmp','completed','default',0,2,1,1.0,1.0);
             INSERT INTO download_history(task_id,finished_at,record_json)
             VALUES ('done-1',1700000000.0,'{\"id\":\"done-1\",\"state\":\"completed\"}'),
                    ('done-2',1700000001.0,'{\"id\":\"done-2\",\"state\":\"completed\"}');",
        )
        .unwrap();
        drop(conn);

        let cp = make_cp(dir.clone());

        // 1. check_destination_collision works natively even when python_running=true.
        match cp
            .try_handle_native(
                "check_destination_collision",
                &json!({ "destination": dl_dir.to_string_lossy(), "filename": "movie.mp4" }),
                true,
            )
            .unwrap()
        {
            RouteDecision::Handled(v) => {
                assert_eq!(v["exists"], json!(true));
                assert_eq!(v["primary_exists"], json!(true));
                assert_eq!(v["suggested_name"], json!("movie (1).mp4"));
            }
            other => panic!("expected Handled collision check, got {other:?}"),
        }

        // 2. history_list and history_clear work natively even when python_running=true.
        match cp.try_handle_native("history_list", &json!({ "limit": 10 }), true).unwrap() {
            RouteDecision::Handled(v) => assert_eq!(v.as_array().unwrap().len(), 2),
            other => panic!("expected Handled history_list, got {other:?}"),
        }
        match cp
            .try_handle_native("history_clear", &json!({ "task_ids": ["done-1"] }), true)
            .unwrap()
        {
            RouteDecision::Handled(v) => assert_eq!(v["removed"], json!(1)),
            other => panic!("expected Handled history_clear, got {other:?}"),
        }
        match cp.try_handle_native("history_clear", &json!({}), true).unwrap() {
            RouteDecision::Handled(v) => assert_eq!(v["removed"], json!(1)),
            other => panic!("expected Handled full history_clear, got {other:?}"),
        }

        // 3. list_tasks & clear_completed_tasks work natively without Python.
        match cp.try_handle_native("list_tasks", &json!({}), false).unwrap() {
            RouteDecision::Handled(v) => assert_eq!(v.as_array().unwrap().len(), 3),
            other => panic!("expected Handled list_tasks, got {other:?}"),
        }
        match cp.try_handle_native("clear_completed_tasks", &json!({}), false).unwrap() {
            RouteDecision::Handled(v) => {
                assert_eq!(v["deleted"], json!(1));
                assert_eq!(v["affected_ids"], json!(["done-1"]));
            }
            other => panic!("expected Handled clear_completed_tasks, got {other:?}"),
        }

        // 4. Multi-field set_task_options works natively on idle tasks and rejects invalid values.
        match cp
            .try_handle_native(
                "set_task_options",
                &json!({
                    "id": "idle-1",
                    "priority": 5,
                    "category": "video",
                    "duplicate_strategy": "rename",
                    "expected_revision": 1
                }),
                false,
            )
            .unwrap()
        {
            RouteDecision::Handled(v) => {
                assert_eq!(v["priority"], json!(5));
                assert_eq!(v["category"], json!("video"));
                assert_eq!(v["duplicate_strategy"], json!("rename"));
                assert_eq!(v["revision"], json!(2));
            }
            other => panic!("expected Handled set_task_options, got {other:?}"),
        }
        assert!(cp
            .try_handle_native(
                "set_task_options",
                &json!({ "id": "idle-1", "duplicate_strategy": "bogus" }),
                false,
            )
            .is_err());

        let _ = std::fs::remove_dir_all(&dir);
    }
}
