//! Native Rust SQLite TaskStore matching `engine/db.py` schema version 8.

use rusqlite::{params, Connection, OpenFlags, OptionalExtension, Row};
use serde_json::{json, Map, Value};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};
use url::Url;

pub const CURRENT_SCHEMA_VERSION: i64 = 8;

/// States owned by an active transfer worker; Rust refuses to mutate these directly.
pub const ACTIVE_TASK_STATES: &[&str] = &[
    "resolving",
    "preflight",
    "downloading",
    "verifying",
    "postprocessing",
    "retrying",
];

const IDLE_TARGET_STATES: &[&str] = &[
    "queued",
    "paused",
    "canceled",
    "completed",
    "failed",
    "needs_user",
];

const PUBLIC_BROWSER_CONTEXT_KEYS: &[&str] = &[
    "capture_source",
    "session_ref",
    "account_ref",
    "page_url",
    "diagnostic_resolution_only",
];

const ACCOUNT_SECRET_KEYS: &[&str] = &[
    "secret",
    "secrets",
    "password",
    "token",
    "cookies",
    "oauth",
    "access_token",
    "refresh_token",
];

const HOST_CONTROL_MODES: &[&str] = &["python", "shadow", "rust"];

/// Indicates whether the SQLite DB is ready for direct Rust control-plane reads.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SchemaStatus {
    Missing,
    NeedsMigration { version: i64 },
    Ready { version: i64 },
}

pub struct RustTaskStore {
    path: PathBuf,
    data_dir: PathBuf,
    conn: Mutex<Connection>,
    tasks_rev: AtomicU64,
    links_rev: AtomicU64,
}

impl RustTaskStore {
    /// Inspect an on-disk DB without creating or migrating it.
    pub fn check_schema_status(db_path: impl AsRef<Path>) -> Result<SchemaStatus, String> {
        let path = db_path.as_ref();
        if !path.is_file() {
            return Ok(SchemaStatus::Missing);
        }
        let conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)
            .map_err(|e| format!("failed to open {}: {e}", path.display()))?;
        let version: i64 = conn
            .query_row("PRAGMA user_version", [], |r| r.get(0))
            .map_err(|e| format!("failed to read user_version: {e}"))?;
        if version < CURRENT_SCHEMA_VERSION {
            Ok(SchemaStatus::NeedsMigration { version })
        } else {
            Ok(SchemaStatus::Ready { version })
        }
    }

    /// Open a SQLite store with WAL, busy_timeout=5000, and foreign_keys=ON.
    pub fn open(db_path: impl AsRef<Path>) -> Result<Self, String> {
        let path = db_path.as_ref().to_path_buf();
        let data_dir = path.parent().unwrap_or_else(|| Path::new(".")).to_path_buf();
        let conn = Connection::open(&path)
            .map_err(|e| format!("failed to open sqlite db {}: {e}", path.display()))?;
        conn.execute_batch(
            "PRAGMA journal_mode=WAL;
             PRAGMA busy_timeout=5000;
             PRAGMA foreign_keys=ON;
             PRAGMA synchronous=NORMAL;",
        )
        .map_err(|e| format!("failed to configure sqlite pragmas: {e}"))?;
        Ok(Self {
            path,
            data_dir,
            conn: Mutex::new(conn),
            tasks_rev: AtomicU64::new(1),
            links_rev: AtomicU64::new(1),
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn data_dir(&self) -> &Path {
        &self.data_dir
    }

    pub fn tasks_revision(&self) -> u64 {
        self.tasks_rev.load(Ordering::Relaxed)
    }

    pub fn links_revision(&self) -> u64 {
        self.links_rev.load(Ordering::Relaxed)
    }

    pub fn schema_version(&self) -> Result<i64, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        conn.query_row("PRAGMA user_version", [], |r| r.get(0))
            .map_err(|e| format!("PRAGMA user_version failed: {e}"))
    }

    pub fn schema_status(&self) -> Result<SchemaStatus, String> {
        let version = self.schema_version()?;
        if version == 0 {
            let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
            let exists: bool = conn
                .query_row(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks' LIMIT 1",
                    [],
                    |_| Ok(true),
                )
                .optional()
                .map_err(|e| format!("sqlite_master query failed: {e}"))?
                .unwrap_or(false);
            return Ok(if exists {
                SchemaStatus::NeedsMigration { version: 0 }
            } else {
                SchemaStatus::Missing
            });
        }
        if version < CURRENT_SCHEMA_VERSION {
            Ok(SchemaStatus::NeedsMigration { version })
        } else {
            Ok(SchemaStatus::Ready { version })
        }
    }

    pub fn db_data_version(&self) -> Result<i64, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        conn.query_row("PRAGMA data_version", [], |r| r.get(0))
            .map_err(|e| format!("PRAGMA data_version failed: {e}"))
    }

    pub fn get_setting(&self, key: &str) -> Result<Option<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let raw: Option<String> = conn
            .query_row("SELECT value_json FROM settings WHERE key=?1", [key], |r| r.get(0))
            .optional()
            .map_err(|e| format!("get_setting({key}) failed: {e}"))?;
        Ok(raw.and_then(|s| serde_json::from_str(&s).ok()))
    }

    pub fn set_setting(&self, key: &str, value: &Value) -> Result<(), String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let encoded = serde_json::to_string(value).map_err(|e| e.to_string())?;
        conn.execute(
            "INSERT INTO settings(key,value_json,updated_at) VALUES (?1,?2,?3)
             ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at",
            params![key, encoded, now_secs()],
        )
        .map_err(|e| format!("set_setting({key}) failed: {e}"))?;
        Ok(())
    }

    pub fn get_download_directory(&self) -> Result<String, String> {
        if let Some(Value::String(dir)) = self.get_setting("download_directory")? {
            if !dir.is_empty() {
                return Ok(dir);
            }
        }
        Ok(self.data_dir.join("downloads").to_string_lossy().to_string())
    }

    pub fn get_settings(&self) -> Result<Value, String> {
        let mut defaults = ui_setting_defaults();
        if let Some(Value::Object(stored)) = self.get_setting("ui_settings")? {
            if let Some(def_map) = defaults.as_object_mut() {
                for (section, sec_val) in def_map.iter_mut() {
                    if let (Some(dst), Some(src)) =
                        (sec_val.as_object_mut(), stored.get(section).and_then(Value::as_object))
                    {
                        for (k, v) in src {
                            dst.insert(k.clone(), v.clone());
                        }
                    }
                }
            }
        }
        if let Some(dir) = self.get_setting("download_directory")? {
            if let Some(gen) = defaults.get_mut("general").and_then(Value::as_object_mut) {
                gen.insert("savePath".to_string(), dir);
            }
        }
        if let Some(loc) = self.get_setting("active_route_profile")? {
            if let Some(routes) = defaults.get_mut("routes").and_then(Value::as_object_mut) {
                routes.insert("activeLocation".to_string(), loc);
            }
        }
        Ok(defaults)
    }

    pub fn update_settings(&self, patch: &Value) -> Result<Value, String> {
        let patch_obj = patch
            .as_object()
            .ok_or_else(|| "settings patch must be a JSON object".to_string())?;
        let mut settings = self.get_settings()?;
        let mut changed = Vec::new();
        let settings_obj = settings.as_object_mut().ok_or("invalid defaults")?;

        for (section, sec_patch) in patch_obj {
            let sec_map = settings_obj
                .get_mut(section)
                .and_then(Value::as_object_mut)
                .ok_or_else(|| format!("unknown UI settings section: {section}"))?;
            let patch_map = sec_patch
                .as_object()
                .ok_or_else(|| format!("unknown UI settings section: {section}"))?;
            for (key, value) in patch_map {
                let existing = sec_map
                    .get(key)
                    .ok_or_else(|| format!("unknown UI setting: {section}.{key}"))?;
                validate_setting_value(section, key, existing, value)?;
                sec_map.insert(key.clone(), value.clone());
                changed.push(format!("{section}.{key}"));
            }
        }

        self.set_setting("ui_settings", &settings)?;
        if let Some(save_path) = patch_obj.get("general").and_then(|g| g.get("savePath")) {
            self.set_setting("download_directory", save_path)?;
        }
        if let Some(routes_patch) = patch_obj.get("routes").and_then(Value::as_object) {
            if routes_patch.contains_key("activeLocation") || routes_patch.contains_key("routeType") {
                if let Some(active) = settings.get("routes").and_then(|r| r.get("activeLocation")) {
                    self.set_setting("active_route_profile", active)?;
                }
            }
        }
        let rev = self
            .get_setting("ui_settings_revision")?
            .and_then(|v| v.as_i64())
            .unwrap_or(0)
            + 1;
        self.set_setting("ui_settings_revision", &json!(rev))?;
        Ok(json!({ "settings": settings, "changed": changed, "revision": rev }))
    }

    pub fn list_tasks(&self) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let mut stmt = conn
            .prepare("SELECT * FROM tasks ORDER BY queue_id, priority DESC, queue_order, created_at")
            .map_err(|e| format!("list_tasks prepare failed: {e}"))?;
        let rows = stmt
            .query_map([], row_to_task_public)
            .map_err(|e| format!("list_tasks query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| format!("list_tasks row error: {e}"))
    }

    pub fn get_task(&self, task_id: &str) -> Result<Option<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        conn.query_row("SELECT * FROM tasks WHERE id = ?1", [task_id], row_to_task_public)
            .optional()
            .map_err(|e| format!("get_task({task_id}) failed: {e}"))
    }

    pub fn list_queues(&self) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let mut stmt = conn
            .prepare("SELECT id,name,enabled,paused,max_active,start_hour,end_hour,created_at,updated_at FROM queues ORDER BY id")
            .map_err(|e| format!("list_queues failed: {e}"))?;
        let rows = stmt
            .query_map([], |r| {
                Ok(json!({
                    "id": r.get::<_, String>(0)?,
                    "name": r.get::<_, String>(1)?,
                    "enabled": r.get::<_, i64>(2)? != 0,
                    "paused": r.get::<_, i64>(3)? != 0,
                    "max_active": r.get::<_, Option<i64>>(4)?,
                    "start_hour": r.get::<_, Option<i64>>(5)?,
                    "end_hour": r.get::<_, Option<i64>>(6)?,
                    "created_at": r.get::<_, f64>(7)?,
                    "updated_at": r.get::<_, f64>(8)?,
                }))
            })
            .map_err(|e| format!("list_queues query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    pub fn list_archive_jobs(&self, task_id: Option<&str>) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let sql = if task_id.is_some() {
            "SELECT * FROM archive_jobs WHERE task_id = ?1"
        } else {
            "SELECT * FROM archive_jobs"
        };
        let mut stmt = conn.prepare(sql).map_err(|e| format!("list_archive_jobs failed: {e}"))?;
        let cols: Vec<String> = stmt.column_names().into_iter().map(str::to_string).collect();
        let map_row = |r: &Row<'_>| row_to_generic_object(r, &cols);
        let rows = if let Some(tid) = task_id {
            stmt.query_map([tid], map_row)
        } else {
            stmt.query_map([], map_row)
        }
        .map_err(|e| format!("list_archive_jobs query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    pub fn list_capture_batches(&self, limit: usize) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let clamped = limit.clamp(1, 500) as i64;
        let mut stmt = conn
            .prepare("SELECT batch_id,request_id,protocol_version,extension_origin,page_origin,page_url,session_ref,candidates_json,state,acknowledged,imported_task_ids_json,created_at,updated_at FROM capture_batches ORDER BY updated_at DESC LIMIT ?1")
            .map_err(|e| format!("list_capture_batches failed: {e}"))?;
        let rows = stmt
            .query_map([clamped], |r| {
                Ok(json!({
                    "batch_id": r.get::<_, String>(0)?,
                    "request_id": r.get::<_, String>(1)?,
                    "protocol_version": r.get::<_, String>(2)?,
                    "extension_origin": r.get::<_, String>(3)?,
                    "page_origin": r.get::<_, String>(4)?,
                    "page_url": r.get::<_, Option<String>>(5)?,
                    "session_ref": r.get::<_, Option<String>>(6)?,
                    "candidates": parse_json_or(&r.get::<_, String>(7)?, json!([])),
                    "state": r.get::<_, String>(8)?,
                    "acknowledged": r.get::<_, i64>(9)? != 0,
                    "imported_task_ids": parse_json_or(&r.get::<_, String>(10)?, json!([])),
                    "created_at": r.get::<_, f64>(11)?,
                    "updated_at": r.get::<_, f64>(12)?,
                }))
            })
            .map_err(|e| format!("list_capture_batches query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    pub fn list_links(&self) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let mut stmt = conn
            .prepare("SELECT id,url,normalized_url,source,source_context,state,provider_id,title,error,selected,created_at,updated_at FROM link_grabber ORDER BY created_at DESC")
            .map_err(|e| format!("list_links failed: {e}"))?;
        let rows = stmt
            .query_map([], |r| {
                Ok(json!({
                    "id": r.get::<_, String>(0)?,
                    "url": r.get::<_, String>(1)?,
                    "normalized_url": r.get::<_, String>(2)?,
                    "source": r.get::<_, String>(3)?,
                    "source_context": r.get::<_, Option<String>>(4)?,
                    "state": r.get::<_, String>(5)?,
                    "provider_id": r.get::<_, Option<String>>(6)?,
                    "title": r.get::<_, Option<String>>(7)?,
                    "error": r.get::<_, Option<String>>(8)?,
                    "selected": r.get::<_, i64>(9)? != 0,
                    "created_at": r.get::<_, f64>(10)?,
                    "updated_at": r.get::<_, f64>(11)?,
                }))
            })
            .map_err(|e| format!("list_links query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    pub fn list_accounts(&self) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let mut stmt = conn
            .prepare("SELECT * FROM provider_accounts ORDER BY provider_id, id")
            .map_err(|e| format!("list_accounts failed: {e}"))?;
        let cols: Vec<String> = stmt.column_names().into_iter().map(str::to_string).collect();
        let rows = stmt
            .query_map([], |r| {
                let mut val = row_to_generic_object(r, &cols)?;
                if let Some(obj) = val.as_object_mut() {
                    if let Some(v) = obj.get("enabled").and_then(Value::as_i64) {
                        obj.insert("enabled".into(), Value::Bool(v != 0));
                    }
                    reparse_json_field(obj, "config_json", "config", json!({}));
                    reparse_json_field(obj, "health_json", "health", json!({}));
                    reparse_json_field(obj, "scope_json", "scope", json!([]));
                    for secret in ACCOUNT_SECRET_KEYS {
                        obj.remove(*secret);
                    }
                }
                Ok(val)
            })
            .map_err(|e| format!("list_accounts query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    pub fn list_route_profiles(&self) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let mut stmt = conn
            .prepare("SELECT id, config_json FROM route_profiles ORDER BY id")
            .map_err(|e| format!("list_route_profiles failed: {e}"))?;
        let rows = stmt
            .query_map([], |r| {
                let id: String = r.get(0)?;
                let raw: Option<String> = r.get(1)?;
                let mut val = raw
                    .as_deref()
                    .map(|s| parse_json_or(s, json!({})))
                    .unwrap_or_else(|| json!({}));
                if let Some(obj) = val.as_object_mut() {
                    if obj.get("id").and_then(Value::as_str).unwrap_or("").is_empty() {
                        obj.insert("id".into(), Value::String(id));
                    }
                }
                Ok(val)
            })
            .map_err(|e| format!("list_route_profiles query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    pub fn list_bandwidth_profiles(&self) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let mut stmt = conn
            .prepare("SELECT * FROM bandwidth_profiles ORDER BY scope, name")
            .map_err(|e| format!("list_bandwidth_profiles failed: {e}"))?;
        let cols: Vec<String> = stmt.column_names().into_iter().map(str::to_string).collect();
        let rows = stmt
            .query_map([], |r| {
                let mut val = row_to_generic_object(r, &cols)?;
                if let Some(obj) = val.as_object_mut() {
                    if let Some(v) = obj.get("enabled").and_then(Value::as_i64) {
                        obj.insert("enabled".into(), Value::Bool(v != 0));
                    }
                    let windows = obj
                        .get("windows_json")
                        .and_then(Value::as_str)
                        .map(|s| parse_json_or(s, json!([])))
                        .unwrap_or_else(|| json!([]));
                    obj.insert("windows".into(), windows);
                }
                Ok(val)
            })
            .map_err(|e| format!("list_bandwidth_profiles query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    pub fn list_notification_sinks(&self) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let mut stmt = conn
            .prepare("SELECT * FROM notification_sinks ORDER BY id")
            .map_err(|e| format!("list_notification_sinks failed: {e}"))?;
        let cols: Vec<String> = stmt.column_names().into_iter().map(str::to_string).collect();
        let rows = stmt
            .query_map([], |r| {
                let mut val = row_to_generic_object(r, &cols)?;
                if let Some(obj) = val.as_object_mut() {
                    if let Some(v) = obj.get("enabled").and_then(Value::as_i64) {
                        obj.insert("enabled".into(), Value::Bool(v != 0));
                    }
                    let ev = obj
                        .get("event_types_json")
                        .and_then(Value::as_str)
                        .map(|s| parse_json_or(s, json!([])))
                        .unwrap_or_else(|| json!([]));
                    obj.insert("event_types".into(), ev);
                    if let Some(ep) = obj.get("endpoint").and_then(Value::as_str).map(redact_endpoint) {
                        obj.insert("endpoint".into(), Value::String(ep));
                    }
                }
                Ok(val)
            })
            .map_err(|e| format!("list_notification_sinks query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    pub fn list_plugin_health(&self) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let mut stmt = conn
            .prepare("SELECT * FROM plugin_health ORDER BY plugin_id")
            .map_err(|e| format!("list_plugin_health failed: {e}"))?;
        let cols: Vec<String> = stmt.column_names().into_iter().map(str::to_string).collect();
        let rows = stmt
            .query_map([], |r| {
                let mut val = row_to_generic_object(r, &cols)?;
                if let Some(obj) = val.as_object_mut() {
                    for flag in ["enabled", "quarantined"] {
                        if let Some(v) = obj.get(flag).and_then(Value::as_i64) {
                            obj.insert(flag.into(), Value::Bool(v != 0));
                        }
                    }
                }
                Ok(val)
            })
            .map_err(|e| format!("list_plugin_health query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    pub fn list_provider_health_snapshots(&self) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let mut stmt = conn
            .prepare("SELECT * FROM provider_health_snapshots ORDER BY provider_id")
            .map_err(|e| format!("list_provider_health_snapshots failed: {e}"))?;
        let cols: Vec<String> = stmt.column_names().into_iter().map(str::to_string).collect();
        let rows = stmt
            .query_map([], |r| {
                let mut val = row_to_generic_object(r, &cols)?;
                if let Some(obj) = val.as_object_mut() {
                    reparse_json_field(obj, "failure_categories_json", "failure_categories", json!({}));
                    if let Some(v) = obj.get("quarantined").and_then(Value::as_i64) {
                        obj.insert("quarantined".into(), Value::Bool(v != 0));
                    }
                }
                Ok(val)
            })
            .map_err(|e| format!("list_provider_health_snapshots query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    /// Delete one or more idle tasks; refuses the entire batch if any task is active.
    pub fn delete_idle_tasks(&self, task_ids: &[String]) -> Result<usize, String> {
        if task_ids.is_empty() {
            return Ok(0);
        }
        let mut conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("begin tx failed: {e}"))?;
        let mut targets: Vec<(String, Option<String>)> = Vec::new();
        for id in task_ids {
            let row: Option<(String, String)> = tx
                .query_row("SELECT state, source_url FROM tasks WHERE id=?1", [id], |r| {
                    Ok((r.get(0)?, r.get(1)?))
                })
                .optional()
                .map_err(|e| format!("task lookup failed: {e}"))?;
            if let Some((state, source_url)) = row {
                ensure_idle_state(id, &state)?;
                targets.push((id.clone(), Some(source_url)));
            }
        }
        let mut deleted = 0usize;
        for (id, source_url) in targets {
            tx.execute(
                "DELETE FROM archive_jobs WHERE task_id=?1 AND state IN ('queued','running','needs_user')",
                [&id],
            )
            .map_err(|e| e.to_string())?;
            tx.execute("DELETE FROM event_outbox WHERE task_id=?1", [&id])
                .map_err(|e| e.to_string())?;
            tx.execute("DELETE FROM captcha_challenges WHERE task_id=?1", [&id])
                .map_err(|e| e.to_string())?;
            if let Some(url) = source_url {
                tx.execute("DELETE FROM resolution_cache WHERE source_url=?1", [&url])
                    .map_err(|e| e.to_string())?;
            }
            deleted += tx.execute("DELETE FROM tasks WHERE id=?1", [&id]).map_err(|e| e.to_string())?;
        }
        tx.commit().map_err(|e| format!("commit failed: {e}"))?;
        if deleted > 0 {
            self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        }
        Ok(deleted)
    }

    /// Rename an idle task's `display_name`; refuses active tasks.
    pub fn rename_idle_task(&self, task_id: &str, display_name: &str) -> Result<Value, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let state: String = conn
            .query_row("SELECT state FROM tasks WHERE id=?1", [task_id], |r| r.get(0))
            .optional()
            .map_err(|e| e.to_string())?
            .ok_or_else(|| format!("task not found: {task_id}"))?;
        ensure_idle_state(task_id, &state)?;
        conn.execute(
            "UPDATE tasks SET display_name=?1, revision=revision+1, updated_at=?2 WHERE id=?3",
            params![display_name, now_secs(), task_id],
        )
        .map_err(|e| format!("rename_idle_task failed: {e}"))?;
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        conn.query_row("SELECT * FROM tasks WHERE id=?1", [task_id], row_to_task_public)
            .map_err(|e| e.to_string())
    }

    /// Change an idle task's `state` to another idle state; refuses active tasks.
    pub fn set_idle_task_status(&self, task_id: &str, new_state: &str) -> Result<Value, String> {
        if !IDLE_TARGET_STATES.contains(&new_state) {
            return Err(format!("state '{new_state}' is not a valid idle target state"));
        }
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let state: String = conn
            .query_row("SELECT state FROM tasks WHERE id=?1", [task_id], |r| r.get(0))
            .optional()
            .map_err(|e| e.to_string())?
            .ok_or_else(|| format!("task not found: {task_id}"))?;
        ensure_idle_state(task_id, &state)?;
        conn.execute(
            "UPDATE tasks SET state=?1, revision=revision+1, updated_at=?2 WHERE id=?3",
            params![new_state, now_secs(), task_id],
        )
        .map_err(|e| format!("set_idle_task_status failed: {e}"))?;
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        conn.query_row("SELECT * FROM tasks WHERE id=?1", [task_id], row_to_task_public)
            .map_err(|e| e.to_string())
    }

    /// Run startup crash-recovery, disk reconciliation, and optional clear-on-startup.
    /// Must only be invoked by the primary instance holding `engine.lock`.
    pub fn recover_on_startup(&self) -> Result<super::recovery::StartupRecoveryReport, String> {
        let clear_on_startup = self
            .get_settings()
            .ok()
            .and_then(|s| s.get("general").and_then(|g| g.get("clearOnStartup")).and_then(Value::as_bool))
            .unwrap_or(false);
        let mut conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let report = super::recovery::recover_on_startup(&mut conn, clear_on_startup)?;
        if report.any_db_mutations() {
            self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        }
        Ok(report)
    }

    /// Remove any leftover tutorial demo rows from `tasks`, `download_history`,
    /// and `linkgrabber_entries` so the interactive tutorial always leaves a spotless DB.
    pub fn purge_tutorial_demo_records(&self) -> Result<usize, String> {
        let mut conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let tx = conn.transaction().map_err(|e| e.to_string())?;
        let p_multi = format!("%{}%", super::tutorial_demo::DEMO_URL_MARKER_MULTIPART);
        let p_video = format!("%{}%", super::tutorial_demo::DEMO_URL_MARKER_VIDEO);
        let p_explore = format!("http://127.0.0.1:%{}", super::tutorial_demo::DEMO_EXPLORE_PATH);

        let mut removed = 0usize;
        removed += tx
            .execute(
                "DELETE FROM tasks WHERE source_url LIKE ?1 OR source_url LIKE ?2",
                rusqlite::params![&p_multi, &p_video],
            )
            .unwrap_or(0);
        removed += tx
            .execute(
                "DELETE FROM download_history WHERE record_json LIKE ?1 OR record_json LIKE ?2",
                rusqlite::params![&p_multi, &p_video],
            )
            .unwrap_or(0);
        let _ = tx.execute(
            "DELETE FROM linkgrabber_entries WHERE url LIKE ?1 OR url LIKE ?2 OR url LIKE ?3",
            rusqlite::params![&p_multi, &p_video, &p_explore],
        );
        let _ = tx.execute(
            "DELETE FROM resolution_cache WHERE source_url LIKE ?1 OR source_url LIKE ?2",
            rusqlite::params![&p_multi, &p_video],
        );
        tx.commit().map_err(|e| e.to_string())?;
        if removed > 0 {
            self.tasks_rev.fetch_add(1, Ordering::Relaxed);
            self.links_rev.fetch_add(1, Ordering::Relaxed);
        }
        Ok(removed)
    }
}

fn ensure_idle_state(task_id: &str, state: &str) -> Result<(), String> {
    if ACTIVE_TASK_STATES.contains(&state) {
        return Err(format!(
            "cannot mutate active task '{task_id}' in state '{state}'; escalate to Python engine"
        ));
    }
    Ok(())
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn parse_json_or(raw: &str, fallback: Value) -> Value {
    if raw.trim().is_empty() {
        return fallback;
    }
    serde_json::from_str(raw).unwrap_or(fallback)
}

fn reparse_json_field(obj: &mut Map<String, Value>, src: &str, dst: &str, fallback: Value) {
    let parsed = obj
        .remove(src)
        .and_then(|v| v.as_str().map(|s| parse_json_or(s, fallback.clone())))
        .unwrap_or(fallback);
    obj.insert(dst.to_string(), parsed);
}

fn redact_endpoint(endpoint: &str) -> String {
    if endpoint.starts_with("http://") || endpoint.starts_with("https://") {
        if let Ok(parsed) = Url::parse(endpoint) {
            let host = parsed.host_str().unwrap_or("");
            let port = parsed.port().map(|p| format!(":{p}")).unwrap_or_default();
            return format!("{}://{}{}{}", parsed.scheme(), host, port, parsed.path());
        }
    }
    endpoint.chars().take(1000).collect()
}

fn row_to_generic_object(row: &Row<'_>, cols: &[String]) -> rusqlite::Result<Value> {
    let mut map = Map::with_capacity(cols.len());
    for (idx, name) in cols.iter().enumerate() {
        let val = match row.get_ref(idx)? {
            rusqlite::types::ValueRef::Null => Value::Null,
            rusqlite::types::ValueRef::Integer(i) => json!(i),
            rusqlite::types::ValueRef::Real(f) => json!(f),
            rusqlite::types::ValueRef::Text(t) => Value::String(String::from_utf8_lossy(t).into_owned()),
            rusqlite::types::ValueRef::Blob(b) => json!(b),
        };
        map.insert(name.clone(), val);
    }
    Ok(Value::Object(map))
}

/// Maps a `tasks` row to the exact public shape of `DownloadTask.to_dict()`.
fn row_to_task_public(r: &Row<'_>) -> rusqlite::Result<Value> {
    let cols: Vec<String> = r.as_ref().column_names().into_iter().map(str::to_string).collect();
    let mut val = row_to_generic_object(r, &cols)?;
    let Some(obj) = val.as_object_mut() else {
        return Ok(val);
    };
    obj.remove("created_at");
    obj.remove("updated_at");
    obj.insert("password_ref".into(), Value::Null);
    obj.remove("request_headers_json");
    obj.insert("request_headers".into(), json!({}));

    reparse_json_field(obj, "alternates_json", "alternate_urls", json!([]));
    reparse_json_field(obj, "user_challenge_json", "user_challenge", json!({}));
    reparse_json_field(obj, "selection_json", "selected_item_ids", Value::Null);
    reparse_json_field(obj, "integrity_json", "integrity", json!({}));
    reparse_json_field(obj, "stage_detail_json", "stage_detail", json!({}));
    reparse_json_field(obj, "stage_history_json", "stage_history", json!([]));

    let resolved = match obj
        .remove("resolved_json")
        .and_then(|v| v.as_str().map(|s| parse_json_or(s, json!([]))))
        .unwrap_or_else(|| json!([]))
    {
        Value::Array(items) => Value::Array(items.into_iter().map(sanitize_resolved_item).collect()),
        _ => json!([]),
    };
    obj.insert("resolved".into(), resolved);

    let browser_context = match obj
        .remove("browser_context_json")
        .and_then(|v| v.as_str().map(|s| parse_json_or(s, json!({}))))
        .unwrap_or_else(|| json!({}))
    {
        Value::Object(map) => Value::Object(
            map.into_iter()
                .filter(|(k, _)| PUBLIC_BROWSER_CONTEXT_KEYS.contains(&k.to_lowercase().as_str()))
                .collect(),
        ),
        _ => json!({}),
    };
    obj.insert("browser_context".into(), browser_context);
    Ok(val)
}

fn sanitize_resolved_item(mut item: Value) -> Value {
    if let Some(obj) = item.as_object_mut() {
        obj.insert("direct_url".into(), Value::Null);
        obj.insert("headers".into(), json!({}));
        obj.insert("cookies".into(), json!({}));
    }
    item
}

fn validate_setting_value(section: &str, key: &str, existing: &Value, value: &Value) -> Result<(), String> {
    if existing.is_boolean() && !value.is_boolean() {
        return Err(format!("{section}.{key} must be boolean"));
    }
    if existing.is_number() && !value.is_number() {
        return Err(format!("{section}.{key} must be numeric"));
    }
    if let Some(num) = value.as_f64() {
        let bounds = match key {
            "maxConcurrent" => Some((1.0, 64.0)),
            "retryCount" => Some((0.0, 20.0)),
            "speedLimitVal" => Some((0.0, 102400.0)),
            "connectionsPerFile" => Some((1.0, 32.0)),
            "timeoutSeconds" => Some((1.0, 3600.0)),
            "captchaAutoSkipSecs" => Some((0.0, 3600.0)),
            _ => None,
        };
        if let Some((min, max)) = bounds {
            if num < min || num > max {
                return Err(format!("{section}.{key} must be between {min} and {max}"));
            }
        }
    }
    if key == "hostControl" {
        let mode = value.as_str().unwrap_or("");
        if !HOST_CONTROL_MODES.contains(&mode) {
            return Err(format!("{section}.{key} must be one of python, shadow, rust"));
        }
    }
    Ok(())
}

/// Exact defaults matching `EngineService._ui_setting_defaults()`.
pub fn ui_setting_defaults() -> Value {
    json!({
        "general": {
            "autoStart": true, "systemTray": true, "startWithWindows": false,
            "clearOnExit": false, "clearOnStartup": false, "confirmClear": true, "hotkeys": "", "savePath": "",
            "maxConcurrent": 6, "clipboardWatcher": false, "clickNLoad": false,
            "retryFailed": true, "retryCount": 3, "onboardingCompleted": false,
            "tutorialCompleted": false, "lastSeenTourVersion": "",
            "autoExtractArchives": true, "packageSubfolder": true, "deleteArchivesAfterExtract": true,
            "hostControl": "shadow"
        },
        "network": {
            "speedLimit": false, "speedLimitVal": 10, "proxy": false, "proxyAddr": "",
            "connectionsPerFile": 8, "timeoutSeconds": 30,
            "adblock": true, "adblockFullLists": true
        },
        "appearance": {
            "acrylic": true, "rowSize": "medium", "showSpeeds": true,
            "colorAccent": "#0078D4", "themeName": "midnight",
            "colorMode": "Dark", "language": "English (US)", "uiScale": "Auto",
            "autoFullscreenScale": true
        },
        "notifications": {
            "notifComplete": true, "notifFailed": true, "notifPause": false,
            "notifSound": true, "soundPreset": "Windows Notify"
        },
        "captcha": {
            "captchaAcknowledged": false, "captchaMaster": false, "captchaAutoSkip": true,
            "captchaAutoSkipSecs": 30, "captchaSound": false, "captchaAudio": true,
            "captchaHcaptcha": true, "captchaRecaptcha": true, "captchaPositional": false,
            "captcha2captcha": false, "captchaFlare": false,
            "captchaFlareEndpoint": "http://127.0.0.1:8191",
            "captchaAutoOpenManual": false, "captchaShowAutoBanner": true,
            "captchaAutoSolve": false, "captchaAutoSolveExplore": true
        },
        "routes": {
            "routeType": "Direct", "activeLocation": "auto",
            "autoSwitchOnQuota": true, "switchIncludesProxies": true,
            "allowDirectFallback": true
        }
    })
}
