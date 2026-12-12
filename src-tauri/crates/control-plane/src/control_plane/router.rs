//! Native Rust Control Plane front-door RPC router & lazy Python escalation.

use crate::cnl::server::{CnlBatch, CnlServer, DEFAULT_CNL_HOST, DEFAULT_CNL_PORT};
use crate::control_plane::dev_log::DevLogSink;
use crate::control_plane::events::{ControlPlaneEventHub, EventEmitter};
use crate::control_plane::lock::EngineInstanceLock;
use crate::control_plane::snapshot;
use crate::control_plane::store::{RustTaskStore, SchemaStatus};
use crate::control_plane::tutorial_demo::{self, TutorialDemoServer};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::Arc;

#[derive(Debug, Clone, PartialEq)]
pub enum RouteDecision {
    Handled(Value),
    ForwardToPython { reason: &'static str },
}

pub struct RustControlPlane {
    data_dir: PathBuf,
    _instance_lock: Option<EngineInstanceLock>,
    store: Option<RustTaskStore>,
    cnl: CnlServer,
    tutorial_demo: TutorialDemoServer,
    events: Arc<ControlPlaneEventHub>,
    dev_log: Arc<DevLogSink>,
}

impl RustControlPlane {
    pub fn new(data_dir: PathBuf, emitter: EventEmitter, on_cnl_batch: Arc<dyn Fn(CnlBatch) + Send + Sync>) -> Self {
        Self::new_with_cnl_port(data_dir, DEFAULT_CNL_PORT, emitter, on_cnl_batch)
    }

    pub fn new_with_cnl_port(
        data_dir: PathBuf, cnl_port: u16, emitter: EventEmitter, on_cnl_batch: Arc<dyn Fn(CnlBatch) + Send + Sync>,
    ) -> Self {
        let dev_log = Arc::new(DevLogSink::new(&data_dir));
        let db_path = data_dir.join("downloads.sqlite3");
        let (instance_lock, store) = match RustTaskStore::check_schema_status(&db_path) {
            Ok(SchemaStatus::Ready { version }) => match EngineInstanceLock::acquire_in_dir(&data_dir) {
                Ok(lock) => match RustTaskStore::open(&db_path) {
                    Ok(st) => {
                        match st.recover_on_startup() {
                            Ok(rep) => {
                                if rep.any_db_mutations() || rep.removed_partial_files > 0 || rep.cleaned_stray_temps > 0 {
                                    let msg = format!(
                                        "Startup recovery: cleared={}, paused={}, reset_missing={}, leases={}, removed_parts={}, stray_temps={}",
                                        rep.cleared_tasks, rep.paused_interrupted, rep.reset_missing_partials,
                                        rep.released_leases, rep.removed_partial_files, rep.cleaned_stray_temps
                                    );
                                    eprintln!("[ControlPlane] {msg}");
                                    dev_log.record("INFO", "control_plane", "cp:recovery", &msg, None, None, None, Some(json!({
                                        "cleared_tasks": rep.cleared_tasks,
                                        "paused_interrupted": rep.paused_interrupted,
                                        "reset_missing_partials": rep.reset_missing_partials,
                                        "released_leases": rep.released_leases,
                                        "removed_partial_files": rep.removed_partial_files,
                                        "cleaned_stray_temps": rep.cleaned_stray_temps,
                                    })), None);
                                }
                            }
                            Err(err) => {
                                eprintln!("[ControlPlane] Startup recovery warning: {err}");
                                dev_log.record("WARN", "control_plane", "cp:recovery", &format!("Startup recovery warning: {err}"), None, None, None, None, None);
                            }
                        }
                        let ready_msg = format!("Ready (schema v{version}, db={})", db_path.display());
                        eprintln!("[ControlPlane] {ready_msg}");
                        dev_log.record("INFO", "control_plane", "cp:startup", &ready_msg, None, None, None, Some(json!({ "schema_version": version })), None);
                        (Some(lock), Some(st))
                    }
                    Err(err) => {
                        eprintln!("[ControlPlane] SQLite open failed: {err}");
                        dev_log.record("ERROR", "control_plane", "cp:startup", &format!("SQLite open failed: {err}"), None, None, None, None, None);
                        (None, None)
                    }
                },
                Err(err) => {
                    eprintln!("[ControlPlane] Instance lock unavailable: {err}");
                    dev_log.record("WARN", "control_plane", "cp:startup", &format!("Instance lock unavailable: {err}"), None, None, None, None, None);
                    (None, None)
                }
            },
            Ok(SchemaStatus::Missing) => {
                eprintln!("[ControlPlane] DB missing — deferring bootstrap to Python");
                dev_log.record("INFO", "control_plane", "cp:startup", "DB missing — deferring bootstrap to Python", None, None, None, None, None);
                (None, None)
            }
            Ok(SchemaStatus::NeedsMigration { version }) => {
                let msg = format!("Schema v{version} needs migration — deferring to Python");
                eprintln!("[ControlPlane] {msg}");
                dev_log.record("INFO", "control_plane", "cp:startup", &msg, None, None, None, Some(json!({ "schema_version": version })), None);
                (None, None)
            }
            Err(err) => {
                eprintln!("[ControlPlane] Schema probe failed: {err} — deferring to Python");
                dev_log.record("WARN", "control_plane", "cp:startup", &format!("Schema probe failed: {err} — deferring to Python"), None, None, None, None, None);
                (None, None)
            }
        };

        let cnl = CnlServer::new(DEFAULT_CNL_HOST, cnl_port, on_cnl_batch);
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
        Self { data_dir, _instance_lock: instance_lock, store, cnl, tutorial_demo, events: Arc::new(ControlPlaneEventHub::new(emitter)), dev_log }
    }

    pub fn data_dir(&self) -> &Path { &self.data_dir }
    pub fn store(&self) -> Option<&RustTaskStore> { self.store.as_ref() }
    pub fn cnl(&self) -> &CnlServer { &self.cnl }
    pub fn events(&self) -> Arc<ControlPlaneEventHub> { Arc::clone(&self.events) }
    pub fn dev_log(&self) -> Arc<DevLogSink> { Arc::clone(&self.dev_log) }
    pub fn is_store_ready(&self) -> bool { self.store.is_some() }
    pub fn owns_instance_lock(&self) -> bool { self._instance_lock.is_some() }
    pub fn needs_eager_python(&self) -> bool { self.store.is_none() }

    pub fn try_handle_native(&self, method: &str, params: &Value, python_running: bool) -> Result<RouteDecision, String> {
        if let Some(demo_res) = self.try_handle_tutorial_demo(method)? {
            return Ok(RouteDecision::Handled(demo_res));
        }
        if let Some(cnl_res) = self.try_handle_cnl(method, params, python_running) {
            return Ok(RouteDecision::Handled(cnl_res));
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
        let Some(store) = self.store.as_ref() else {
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
            "get_settings" | "ui_settings_get" => Ok(RouteDecision::Handled(store.get_settings()?)),
            "update_settings" | "ui_settings_update" => {
                let patch = params.get("settings").unwrap_or(params);
                let updated = store.update_settings(patch)?;
                self.sync_cnl_from_patch(patch);
                Ok(RouteDecision::Handled(updated))
            }
            "get_download_directory" => Ok(RouteDecision::Handled(json!({
                "valid": true, "path": store.get_download_directory()?, "free_bytes": Value::Null,
            }))),
            "list_queues" => Ok(RouteDecision::Handled(Value::Array(store.list_queues()?))),
            "list_archive_jobs" => Ok(RouteDecision::Handled(Value::Array(
                store.list_archive_jobs(params.get("task_id").and_then(Value::as_str))?,
            ))),
            "task_status" => {
                let id = params.get("id").and_then(Value::as_str).ok_or("task id is required")?;
                Ok(RouteDecision::Handled(store.get_task(id)?.ok_or("task not found")?))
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
            "pause_task" => {
                let id = params.get("id").and_then(Value::as_str).ok_or("task id is required")?;
                escalate_if_active(method, store.set_idle_task_status(id, "paused"))
            }
            "resume_task" => {
                let id = params.get("id").and_then(Value::as_str).ok_or("task id is required")?;
                escalate_if_active(method, store.set_idle_task_status(id, "queued"))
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
                let purged = self.store.as_ref().and_then(|st| st.purge_tutorial_demo_records().ok()).unwrap_or(0);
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
                let duration_ms = params.get("duration_ms").and_then(Value::as_f64);
                let context = params.get("context").filter(|v| !v.is_null()).cloned();
                let error = params.get("error").filter(|v| !v.is_null()).cloned();
                #[cfg(debug_assertions)]
                eprintln!("[{level}] [{subsystem}] {message}");
                let seq_id = self.dev_log.record(level, tier, subsystem, message, req_id, task_id, duration_ms, context, error);
                Some(json!({ "recorded": true, "seq_id": seq_id }))
            }
            "logs_query" => {
                let since_id = params.get("since_id").and_then(Value::as_u64);
                let min_level = params.get("min_level").and_then(Value::as_str);
                let subsystem = params.get("subsystem").and_then(Value::as_str);
                let limit = params.get("limit").and_then(Value::as_u64).unwrap_or(200) as usize;
                let events = self.dev_log.query(since_id, min_level, subsystem, limit);
                let count = events.len();
                Some(json!({ "events": events, "count": count }))
            }
            "logs_clear" => {
                self.dev_log.clear();
                Some(json!({ "cleared": true }))
            }
            _ => None,
        }
    }

    fn try_handle_cnl(&self, method: &str, params: &Value, python_running: bool) -> Option<Value> {
        match method {
            "cnl_status" | "cnl_get_status" => Some(self.cnl.status()),
            "cnl_start" => Some(self.cnl.start()),
            "cnl_stop" => { self.cnl.stop(); Some(self.cnl.status()) }
            "cnl_retry_bind" => {
                self.cnl.stop();
                let enabled = self.store.as_ref().map(cnl_enabled_in_store).unwrap_or(true);
                Some(if enabled { self.cnl.start() } else { self.cnl.status() })
            }
            "cnl_set_enabled" => {
                let enabled = params.get("enabled").and_then(Value::as_bool).unwrap_or(false);
                if !python_running {
                    if let Some(ref st) = self.store {
                        let _ = st.update_settings(&json!({ "general": { "clickNLoad": enabled } }));
                    }
                }
                Some(if enabled { self.cnl.start() } else { self.cnl.stop(); self.cnl.status() })
            }
            _ => None,
        }
    }

    fn handle_delete_task(&self, store: &RustTaskStore, params: &Value) -> Result<RouteDecision, String> {
        if params.get("delete_files").and_then(Value::as_bool).unwrap_or(false)
            || params.get("delete_from_disk").and_then(Value::as_bool).unwrap_or(false)
        {
            eprintln!("[ControlPlane] method='delete_task' -> ForwardToPython (reason=delete_files_requires_python)");
            return Ok(RouteDecision::ForwardToPython { reason: "delete_files_requires_python" });
        }
        let ids: Vec<String> = if let Some(arr) = params.get("ids").and_then(Value::as_array) {
            arr.iter().filter_map(|v| v.as_str().map(String::from)).collect()
        } else if let Some(id) = params.get("id").and_then(Value::as_str) {
            vec![id.to_string()]
        } else {
            return Ok(RouteDecision::Handled(json!({ "affected_ids": [], "skipped": [{ "id": "", "reason": "no task id specified" }] })));
        };
        match store.delete_idle_tasks(&ids) {
            Ok(count) => Ok(RouteDecision::Handled(json!({
                "deleted": if count > 0 { ids.first().cloned() } else { None },
                "affected_ids": if count > 0 { ids } else { Vec::<String>::new() },
                "skipped": [], "revision": Value::Null,
            }))),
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

fn native_api_info() -> Value {
    json!({
        "name": "transfer-manager", "version": "v1",
        "resource_types": ["tasks", "accounts", "links", "collections", "media", "events", "workflows", "providers"],
        "features": { "idempotency": true, "optimistic_concurrency": true, "loopback_default": true, "secret_refs_only": true }
    })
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
        let conn = Connection::open(dir.join("downloads.sqlite3")).unwrap();
        conn.execute_batch(
            "PRAGMA user_version = 8;\
             CREATE TABLE settings(key TEXT PRIMARY KEY, value_json TEXT, updated_at REAL);\
             CREATE TABLE queues(id TEXT PRIMARY KEY, name TEXT, enabled INTEGER, paused INTEGER, max_active INTEGER, start_hour INTEGER, end_hour INTEGER, created_at REAL, updated_at REAL);\
             CREATE TABLE tasks(id TEXT PRIMARY KEY, source_url TEXT, display_name TEXT, destination TEXT, state TEXT, queue_id TEXT, priority INTEGER, queue_order INTEGER, revision INTEGER, created_at REAL, updated_at REAL, request_headers_json TEXT, alternates_json TEXT, user_challenge_json TEXT, selection_json TEXT, integrity_json TEXT, stage_detail_json TEXT, stage_history_json TEXT, resolved_json TEXT, browser_context_json TEXT);\
             CREATE TABLE link_grabber(id TEXT PRIMARY KEY, url TEXT, normalized_url TEXT, source TEXT, source_context TEXT, state TEXT, provider_id TEXT, title TEXT, error TEXT, selected INTEGER, created_at REAL, updated_at REAL);\
             CREATE TABLE provider_accounts(id TEXT PRIMARY KEY, provider_id TEXT, enabled INTEGER, config_json TEXT, health_json TEXT, scope_json TEXT);\
             CREATE TABLE route_profiles(id TEXT PRIMARY KEY, config_json TEXT);\
             CREATE TABLE bandwidth_profiles(id TEXT PRIMARY KEY, scope TEXT, name TEXT, enabled INTEGER, windows_json TEXT);\
             CREATE TABLE notification_sinks(id TEXT PRIMARY KEY, enabled INTEGER, event_types_json TEXT, endpoint TEXT);\
             CREATE TABLE plugin_health(plugin_id TEXT PRIMARY KEY, enabled INTEGER, quarantined INTEGER);\
             CREATE TABLE provider_health_snapshots(provider_id TEXT PRIMARY KEY, failure_categories_json TEXT, quarantined INTEGER);\
             CREATE TABLE archive_jobs(id TEXT PRIMARY KEY, task_id TEXT, state TEXT);\
             CREATE TABLE capture_batches(batch_id TEXT PRIMARY KEY, request_id TEXT, protocol_version TEXT, extension_origin TEXT, page_origin TEXT, page_url TEXT, session_ref TEXT, candidates_json TEXT, state TEXT, acknowledged INTEGER, imported_task_ids_json TEXT, created_at REAL, updated_at REAL);\
             CREATE TABLE event_outbox(id INTEGER PRIMARY KEY, task_id TEXT);\
             CREATE TABLE captcha_challenges(id TEXT PRIMARY KEY, task_id TEXT);\
             CREATE TABLE resolution_cache(source_url TEXT PRIMARY KEY);\
             INSERT INTO tasks(id,source_url,display_name,destination,state,queue_id,priority,queue_order,revision,created_at,updated_at) VALUES ('idle-1','https://example.com/a.zip','a.zip','/tmp/a.zip','paused','default',0,0,1,1.0,1.0),('active-1','https://example.com/b.zip','b.zip','/tmp/b.zip','downloading','default',0,1,1,1.0,1.0);",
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
        assert!(matches!(cp.try_handle_native("resume_task", &json!({"id":"idle-1"}), false).unwrap(), RouteDecision::Handled(v) if v["state"] == "queued"));
        assert!(matches!(cp.try_handle_native("pause_task", &json!({"id":"idle-1"}), false).unwrap(), RouteDecision::Handled(v) if v["state"] == "paused"));
        assert!(matches!(cp.try_handle_native("delete_task", &json!({"id":"idle-1"}), false).unwrap(), RouteDecision::Handled(v) if v["deleted"] == "idle-1"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn escalates_scraper_and_active_task_mutations_to_python() {
        let dir = temp_dir("escalate");
        seed_v8_db(&dir);
        let cp = make_cp(dir.clone());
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
}
