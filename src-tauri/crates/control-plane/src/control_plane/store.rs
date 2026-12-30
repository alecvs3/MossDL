//! Native Rust SQLite TaskStore matching `engine/db.py` schema version 8.

#[path = "direct_store.rs"]
mod direct_store;
#[path = "direct_link_store.rs"]
mod direct_link_store;
#[path = "engine_exit.rs"]
mod engine_exit;

use super::dev_log::DevLogSink;
use rusqlite::{params, Connection, OpenFlags, OptionalExtension, Row};
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Instant, SystemTime, UNIX_EPOCH};
use url::Url;

const SLOW_SQLITE_MS: f64 = 10.0;

pub const CURRENT_SCHEMA_VERSION: i64 = 8;

/// States owned by an active transfer worker; Rust refuses to mutate these directly.
pub const ACTIVE_TASK_STATES: &[&str] = &[
    "pending_probe",
    "running",
    "resolving",
    "preflight",
    "downloading",
    "verifying",
    "postprocessing",
    "retrying",
];

const TERMINAL_TASK_STATES: &[&str] = &["completed", "canceled"];

const SETTINGS_SCHEMA_JSON: &str = include_str!("../../../../../engine/settings_schema.json");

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
    "package_kind",
    "package_name",
    "collection_subtype",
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

/// Indicates whether the SQLite DB is ready for direct Rust control-plane reads.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SchemaStatus {
    Missing,
    NeedsMigration { version: i64 },
    Ready { version: i64 },
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct LiveProgress {
    pub attempt: i64,
    pub bytes: Option<u64>,
    pub total: Option<u64>,
    pub speed_bps: f64,
}

#[derive(Default)]
struct ExternalRevTracker {
    db_ver: Option<i64>,
    tasks_fp: (i64, i64, i64),
    links_fp: (i64, i64),
    synced_tasks_rev: u64,
    synced_links_rev: u64,
}

pub struct RustTaskStore {
    path: PathBuf,
    data_dir: PathBuf,
    conn: Mutex<Connection>,
    /// Held from reading all settings to writing them back, so that two changes at once both stay.
    settings_write: Mutex<()>,
    tasks_rev: AtomicU64,
    links_rev: AtomicU64,
    dev_log: OnceLock<Arc<DevLogSink>>,
    live_progress_rev: AtomicU64,
    pub(crate) live_progress: Mutex<HashMap<String, LiveProgress>>,
    ext_rev: Mutex<ExternalRevTracker>,
    /// What the running engine was told about who schedules.
    pub(crate) engine_mode: Mutex<Option<crate::orchestrator::OrchestratorMode>>,
    /// The app lets Rust start every download (`scheduler_mode.rs`).
    pub(crate) rust_starts_all: std::sync::atomic::AtomicBool,
}

/// A page can send links without being asked, so the list has a limit.
const MAX_WAITING_CNL_LINKS: usize = 5000;

/// A Click'N'Load row keeps its batch details as JSON; people see "Package (site)", never passwords.
/// Older rows also used the package as every file's title, which is dropped. Same as `linkgrabber.py`.
fn link_label(context: Option<String>, title: Option<String>) -> (Option<String>, Option<String>) {
    let batch = context.as_deref().filter(|c| c.starts_with('{')).and_then(|c| serde_json::from_str::<Value>(c).ok());
    let Some(batch) = batch.filter(|b| b.get("package").is_some()) else { return (context, title) };
    let site = batch["origin"].as_str().or(batch["source_url"].as_str()).unwrap_or("Click'N'Load");
    match batch["package"].as_str() {
        Some(package) => (Some(format!("{package} ({site})")), title.filter(|t| t != package)),
        None => (Some(site.to_owned()), title),
    }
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
            return Ok(SchemaStatus::NeedsMigration { version });
        } else if version > CURRENT_SCHEMA_VERSION {
            return Err(format!(
                "unsupported future schema version {version} (expected {CURRENT_SCHEMA_VERSION})"
            ));
        }
        Ok(SchemaStatus::Ready { version })
    }

    /// Create a one-time downgrade-safe snapshot (`<db>.schema-v<version>.bak`)
    /// before Python runs a forward schema migration. Never overwrites an existing
    /// snapshot and never runs during steady-state writes (anti-ransomware safe).
    pub fn snapshot_before_migration(db_path: impl AsRef<Path>, from_version: i64) -> Result<Option<PathBuf>, String> {
        let src = db_path.as_ref();
        if !src.is_file() {
            return Ok(None);
        }
        let stem = src.file_name().and_then(|n| n.to_str()).unwrap_or("downloads.sqlite3");
        let bak = src.with_file_name(format!("{stem}.schema-v{from_version}.bak"));
        if bak.exists() {
            return Ok(Some(bak));
        }
        // Not a file copy: recent changes may still be in the -wal file next to it.
        let partial = src.with_file_name(format!("{stem}.schema-v{from_version}.bak.tmp"));
        let _ = std::fs::remove_file(&partial);
        Connection::open_with_flags(src, OpenFlags::SQLITE_OPEN_READ_ONLY)
            .and_then(|conn| conn.execute("VACUUM INTO ?1", [partial.to_string_lossy()]))
            .map_err(|e| e.to_string())
            .and_then(|_| std::fs::rename(&partial, &bak).map_err(|e| e.to_string()))
            .map_err(|e| format!("failed to snapshot {} -> {}: {e}", src.display(), bak.display()))?;
        Ok(Some(bak))
    }

    /// Called under the instance lock. Recheck the schema before initializing an empty database.
    pub(crate) fn open_or_bootstrap(path: &Path) -> Result<Self, String> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)
                .map_err(|e| format!("failed to create db dir {}: {e}", parent.display()))?;
        }
        let store = Self::open(path)?;
        {
            let mut conn = store.conn.lock().map_err(|_| "store poisoned")?;
            let tx = conn.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
                .map_err(|e| e.to_string())?;
            let version: i64 = tx.query_row("PRAGMA user_version", [], |r| r.get(0))
                .map_err(|e| e.to_string())?;
            if version == 0 {
                let empty: bool = tx.query_row("SELECT NOT EXISTS(SELECT 1 FROM sqlite_schema)", [], |r| r.get(0))
                    .map_err(|e| e.to_string())?;
                if !empty {
                    return Err("unversioned store requires migration".into());
                }
                tx.execute_batch(include_str!("../../../../../engine/schema.sql"))
                    .map_err(|e| format!("create schema: {e}"))?;
                tx.execute("INSERT INTO queues(id,name,created_at,updated_at) VALUES ('default','Default',?1,?1)",
                    [now_secs()]).map_err(|e| e.to_string())?;
                tx.pragma_update(None, "user_version", CURRENT_SCHEMA_VERSION).map_err(|e| e.to_string())?;
            } else if version != CURRENT_SCHEMA_VERSION {
                return Err(format!("store changed during startup: v{version}"));
            }
            tx.commit().map_err(|e| e.to_string())?;
        }
        Ok(store)
    }

    /// Open a SQLite store with WAL, busy_timeout=5000, foreign_keys=ON,
    /// in-memory temp_store, 64 MiB journal_size_limit, and mmap disabled for
    /// safer I/O error handling on Windows and removable drives.
    pub fn open(db_path: impl AsRef<Path>) -> Result<Self, String> {
        let path = db_path.as_ref().to_path_buf();
        let data_dir = path.parent().unwrap_or_else(|| Path::new(".")).to_path_buf();
        let conn = Connection::open(&path)
            .map_err(|e| format!("failed to open sqlite db {}: {e}", path.display()))?;
        conn.execute_batch(
            "PRAGMA journal_mode=WAL;
             PRAGMA busy_timeout=5000;
             PRAGMA foreign_keys=ON;
             PRAGMA synchronous=NORMAL;
             PRAGMA temp_store=MEMORY;
             PRAGMA journal_size_limit=67108864;
             PRAGMA mmap_size=0;",
        )
        .map_err(|e| format!("failed to configure sqlite pragmas: {e}"))?;
        // Upgrade legacy 3-column idx_tasks_queue to include created_at (eliminates temp B-tree sort).
        let queue_idx_cols: usize = conn
            .prepare("PRAGMA index_info(idx_tasks_queue)")
            .and_then(|mut st| st.query_map([], |_| Ok(())).map(|it| it.count()))
            .unwrap_or(0);
        if queue_idx_cols > 0 && queue_idx_cols < 4 {
            let _ = conn.execute_batch(
                "DROP INDEX IF EXISTS idx_tasks_queue;
                 CREATE INDEX IF NOT EXISTS idx_tasks_queue ON tasks(queue_id, priority DESC, queue_order, created_at);",
            );
        }
        Ok(Self {
            path,
            data_dir,
            conn: Mutex::new(conn),
            settings_write: Mutex::new(()),
            tasks_rev: AtomicU64::new(1),
            links_rev: AtomicU64::new(1),
            dev_log: OnceLock::new(),
            live_progress_rev: AtomicU64::new(0),
            live_progress: Mutex::new(HashMap::new()),
            ext_rev: Mutex::new(ExternalRevTracker::default()),
            engine_mode: Mutex::new(None),
            rust_starts_all: Default::default(),
        })
    }

    pub fn attach_dev_log(&self, sink: Arc<DevLogSink>) {
        let _ = self.dev_log.set(sink);
    }

    pub(crate) fn db_path(&self) -> &Path {
        &self.path
    }

    pub(crate) fn bump_tasks_rev(&self) {
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
    }

    /// Run a fast O(pages) B-tree structural check (`PRAGMA quick_check(1)`).
    /// Returns a damage-classified error string when corruption is detected so
    /// startup can route directly into `db_rescue::rescue`.
    pub fn quick_check(&self) -> Result<(), String> {
        let conn = self.conn.lock().map_err(|_| "sqlite mutex poisoned".to_string())?;
        let status: String = conn
            .query_row("PRAGMA quick_check(1)", [], |row| row.get(0))
            .map_err(|e| format!("sqlite quick_check failed: {e}"))?;
        if status.eq_ignore_ascii_case("ok") {
            Ok(())
        } else {
            Err(format!("database disk image is malformed (quick_check): {status}"))
        }
    }

    fn record_db_timing(&self, op: &str, started: Instant, err: Option<&str>) {
        let ms = started.elapsed().as_secs_f64() * 1000.0;
        let is_busy = err.is_some_and(|e| e.to_ascii_lowercase().contains("busy") || e.to_ascii_lowercase().contains("locked"));
        if ms < SLOW_SQLITE_MS && !is_busy {
            return;
        }
        if let Some(sink) = self.dev_log.get() {
            let level = if is_busy || ms >= 50.0 { "WARN" } else { "INFO" };
            let msg = if let Some(e) = err {
                format!("SQLite '{op}' took {ms:.1}ms (err={e})")
            } else {
                format!("Slow SQLite '{op}' ({ms:.1}ms)")
            };
            sink.record(
                level,
                "control_plane",
                "cp:sqlite",
                &msg,
                None,
                None,
                Some(ms),
                Some(json!({ "op": op, "busy": is_busy })),
                err.map(|e| json!({ "type": "SqliteError", "message": e })),
            );
        }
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

    pub(crate) fn bump_links_rev(&self) {
        self.links_rev.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn with_conn<T, F: FnOnce(&Connection) -> Result<T, String>>(&self, f: F) -> Result<T, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        f(&conn)
    }

    /// Rows of a query with one id, as objects named by their columns.
    pub(crate) fn rows(&self, sql: &str, id: &str) -> Result<Vec<Value>, String> {
        self.with_conn(|c| {
            let mut st = c.prepare(sql).map_err(|e| e.to_string())?;
            let cols: Vec<String> = st.column_names().into_iter().map(String::from).collect();
            let rows = st.query_map([id], |r| row_to_generic_object(r, &cols)).map_err(|e| e.to_string())?;
            rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
        })
    }

    pub fn live_progress_revision(&self) -> u64 {
        self.live_progress_rev.load(Ordering::Relaxed)
    }

    pub(crate) fn record_live_progress(
        &self,
        id: &str,
        attempt: i64,
        bytes: Option<u64>,
        total: Option<u64>,
        speed_bps: f64,
    ) {
        let mut map = self.live_progress.lock().unwrap_or_else(|p| p.into_inner());
        if map.get(id).is_some_and(|existing| existing.attempt > attempt) {
            return;
        }
        map.insert(
            id.to_owned(),
            LiveProgress {
                attempt,
                bytes,
                total,
                speed_bps,
            },
        );
        self.live_progress_rev.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn clear_live_progress(&self, id: &str, attempt: i64) {
        let mut map = self.live_progress.lock().unwrap_or_else(|p| p.into_inner());
        if map.get(id).is_some_and(|existing| existing.attempt <= attempt) {
            map.remove(id);
            self.live_progress_rev.fetch_add(1, Ordering::Relaxed);
        }
    }

    fn apply_live_overlay(&self, task: &mut Value) {
        let Some(id) = task.get("id").and_then(Value::as_str) else {
            return;
        };
        if task.get("state").and_then(Value::as_str) != Some("downloading") {
            return;
        }
        let task_attempt = task.get("attempt_count").and_then(Value::as_i64).unwrap_or(0);
        let live = {
            let map = self.live_progress.lock().unwrap_or_else(|p| p.into_inner());
            map.get(id).copied()
        };
        let Some(live) = live else {
            return;
        };
        if live.attempt != task_attempt {
            return;
        }
        if let Some(obj) = task.as_object_mut() {
            if let Some(b) = live.bytes {
                obj.insert("completed_bytes".into(), json!(b));
            }
            if let Some(t) = live.total {
                obj.insert("size".into(), json!(t));
            }
            obj.insert("speed_bytes_per_second".into(), json!(live.speed_bps));
        }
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
            return Ok(SchemaStatus::NeedsMigration { version });
        } else if version > CURRENT_SCHEMA_VERSION {
            return Err(format!(
                "unsupported future schema version {version} (expected {CURRENT_SCHEMA_VERSION})"
            ));
        }
        Ok(SchemaStatus::Ready { version })
    }

    pub fn db_data_version(&self) -> Result<i64, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        conn.query_row("PRAGMA data_version", [], |r| r.get(0))
            .map_err(|e| format!("PRAGMA data_version failed: {e}"))
    }

    /// Advance `tasks_rev` / `links_rev` only when an external SQLite connection
    /// actually modified `tasks` or `link_grabber` (so unrelated writes like
    /// settings or diagnostic logs never force a full task-list reload).
    pub fn sync_external_revisions(&self) -> Result<i64, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let db_ver: i64 = conn
            .query_row("PRAGMA data_version", [], |r| r.get(0))
            .map_err(|e| format!("PRAGMA data_version failed: {e}"))?;
        let mut tracker = self.ext_rev.lock().unwrap_or_else(|p| p.into_inner());
        let cur_tasks_rev = self.tasks_rev.load(Ordering::Relaxed);
        let cur_links_rev = self.links_rev.load(Ordering::Relaxed);
        let external_changed = tracker.db_ver.is_some_and(|v| v != db_ver);
        let need_tasks = tracker.db_ver.is_none() || external_changed || tracker.synced_tasks_rev != cur_tasks_rev;
        let need_links = tracker.db_ver.is_none() || external_changed || tracker.synced_links_rev != cur_links_rev;
        if !need_tasks && !need_links {
            return Ok(db_ver);
        }
        if need_tasks {
            let tasks_fp: (i64, i64, i64) = conn
                .query_row(
                    "SELECT COUNT(*), COALESCE(SUM(revision), 0), CAST(COALESCE(MAX(updated_at), 0.0) * 1000000 AS INTEGER) FROM tasks",
                    [],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
                )
                .unwrap_or((0, 0, 0));
            if external_changed && tasks_fp != tracker.tasks_fp {
                self.tasks_rev.fetch_add(1, Ordering::Relaxed);
            }
            tracker.tasks_fp = tasks_fp;
            tracker.synced_tasks_rev = self.tasks_rev.load(Ordering::Relaxed);
        }
        if need_links {
            let links_fp: (i64, i64) = conn
                .query_row(
                    "SELECT COUNT(*), CAST(COALESCE(MAX(updated_at), 0.0) * 1000000 AS INTEGER) FROM link_grabber",
                    [],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .unwrap_or((0, 0));
            if external_changed && links_fp != tracker.links_fp {
                self.links_rev.fetch_add(1, Ordering::Relaxed);
            }
            tracker.links_fp = links_fp;
            tracker.synced_links_rev = self.links_rev.load(Ordering::Relaxed);
        }
        tracker.db_ver = Some(db_ver);
        Ok(db_ver)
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

    pub fn validate_download_directory(&self) -> Result<Value, String> {
        let raw = self.get_download_directory()?;
        let trimmed = raw.trim();
        if trimmed.is_empty() {
            return Ok(json!({ "valid": false, "path": "", "error": "directory is empty", "free_bytes": Value::Null }));
        }
        let path = PathBuf::from(trimmed);
        let candidate = if path.is_absolute() {
            path
        } else {
            self.data_dir.join(path)
        };
        let resolved = super::wave4_rpc::strip_unc_prefix(candidate.canonicalize().unwrap_or(candidate));
        if resolved.exists() && !resolved.is_dir() {
            return Ok(json!({
                "valid": false,
                "path": resolved.to_string_lossy(),
                "error": "path is not a directory",
                "free_bytes": Value::Null,
            }));
        }
        let check_dir = if resolved.exists() {
            resolved.clone()
        } else if let Some(parent) = resolved.parent() {
            if !parent.exists() {
                return Ok(json!({
                    "valid": false,
                    "path": resolved.to_string_lossy(),
                    "error": "directory and parent do not exist",
                    "free_bytes": Value::Null,
                }));
            }
            parent.to_path_buf()
        } else {
            resolved.clone()
        };
        let writable = std::fs::metadata(&check_dir)
            .map(|m| !m.permissions().readonly())
            .unwrap_or(false);
        if !writable {
            return Ok(json!({
                "valid": false,
                "path": resolved.to_string_lossy(),
                "error": "directory is not writable",
                "free_bytes": Value::Null,
            }));
        }
        Ok(json!({
            "valid": true,
            "path": resolved.to_string_lossy(),
            "free_bytes": Value::Null,
        }))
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
                            if dst.contains_key(k) {
                                dst.insert(k.clone(), v.clone());
                            }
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
        let started = Instant::now();
        let writing = self.settings_write.lock().map_err(|_| "settings lock poisoned")?;
        let res = self.update_settings_inner(patch);
        drop(writing);
        self.record_db_timing("update_settings", started, res.as_ref().err().map(String::as_str));
        res
    }

    fn update_settings_inner(&self, patch: &Value) -> Result<Value, String> {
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
        let started = Instant::now();
        let res = (|| {
            let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
            let mut stmt = conn
                .prepare("SELECT * FROM tasks ORDER BY queue_id, priority DESC, queue_order, created_at")
                .map_err(|e| format!("list_tasks prepare failed: {e}"))?;
            let rows = stmt
                .query_map([], row_to_task_public)
                .map_err(|e| format!("list_tasks query failed: {e}"))?;
            let mut items = rows
                .collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("list_tasks row error: {e}"))?;
            drop(stmt);
            drop(conn);
            for item in &mut items {
                self.apply_live_overlay(item);
            }
            Ok(items)
        })();
        self.record_db_timing("list_tasks", started, res.as_ref().err().map(String::as_str));
        res
    }

    pub fn get_task(&self, task_id: &str) -> Result<Option<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let mut task = conn
            .query_row("SELECT * FROM tasks WHERE id = ?1", [task_id], row_to_task_public)
            .optional()
            .map_err(|e| format!("get_task({task_id}) failed: {e}"))?;
        drop(conn);
        if let Some(ref mut t) = task {
            self.apply_live_overlay(t);
        }
        Ok(task)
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
                let url: String = r.get(1)?;
                let (context, title) = link_label(r.get(4)?, r.get(7)?);
                let file_kind = classify_file_kind(&url, title.as_deref());
                Ok(json!({
                    "id": r.get::<_, String>(0)?,
                    "url": url,
                    "normalized_url": r.get::<_, String>(2)?,
                    "source": r.get::<_, String>(3)?,
                    "source_context": context,
                    "state": r.get::<_, String>(5)?,
                    "provider_id": r.get::<_, Option<String>>(6)?,
                    "title": title,
                    "error": r.get::<_, Option<String>>(8)?,
                    "selected": r.get::<_, i64>(9)? != 0,
                    "created_at": r.get::<_, f64>(10)?,
                    "updated_at": r.get::<_, f64>(11)?,
                    "file_kind": file_kind,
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

    pub fn get_route_profile(&self, id: &str) -> Result<Option<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let row = conn
            .query_row(
                "SELECT id, kind, endpoint, credential_ref, region, healthcheck_url, enabled, config_json FROM route_profiles WHERE id = ?1",
                [id],
                |r| {
                    let pid: String = r.get(0)?;
                    let kind: Option<String> = r.get(1)?;
                    let endpoint: Option<String> = r.get(2)?;
                    let credential_ref: Option<String> = r.get(3)?;
                    let region: Option<String> = r.get(4)?;
                    let healthcheck_url: Option<String> = r.get(5)?;
                    let enabled: Option<i64> = r.get(6)?;
                    let raw: Option<String> = r.get(7)?;
                    let mut val = raw
                        .as_deref()
                        .map(|s| parse_json_or(s, json!({})))
                        .unwrap_or_else(|| json!({}));
                    if let Some(obj) = val.as_object_mut() {
                        obj.insert("id".into(), Value::String(pid));
                        if let Some(v) = kind { obj.insert("kind".into(), Value::String(v)); }
                        if let Some(v) = endpoint { obj.insert("endpoint".into(), Value::String(v)); }
                        if let Some(v) = credential_ref { obj.insert("credential_ref".into(), Value::String(v)); }
                        if let Some(v) = region { obj.insert("region".into(), Value::String(v)); }
                        if let Some(v) = healthcheck_url { obj.insert("healthcheck_url".into(), Value::String(v)); }
                        if let Some(v) = enabled { obj.insert("enabled".into(), Value::Bool(v != 0)); }
                    }
                    Ok(val)
                },
            )
            .optional()
            .map_err(|e| format!("get_route_profile failed: {e}"))?;
        if row.is_some() {
            return Ok(row);
        }
        if id == "direct" {
            return Ok(Some(json!({
                "id": "direct",
                "kind": "direct",
                "label": "Direct",
                "enabled": true,
            })));
        }
        Ok(None)
    }

    /// An engine setting that is stored as plain true or false.
    pub fn flag(&self, key: &str) -> Result<bool, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned")?;
        let raw: Option<String> = conn
            .query_row("SELECT value_json FROM settings WHERE key=?1", [key], |r| r.get(0))
            .optional()
            .map_err(|e| e.to_string())?;
        Ok(raw.as_deref() == Some("true"))
    }

    pub fn count_active_non_direct_tasks(&self) -> Result<usize, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let count: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM tasks WHERE (backend IS NULL OR backend != 'rust-direct') AND (lease_id IS NULL OR lease_id NOT LIKE 'rust:%') AND state IN ('resolving','preflight','downloading','verifying','retrying')",
                [],
                |r| r.get(0),
            )
            .map_err(|e| format!("count_active_non_direct_tasks failed: {e}"))?;
        Ok(count.max(0) as usize)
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
        let mut list = rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())?;
        if !list.iter().any(|r| r.get("id").and_then(Value::as_str) == Some("direct")) {
            list.insert(
                0,
                json!({
                    "id": "direct",
                    "kind": "direct",
                    "label": "Direct",
                    "enabled": true,
                    "healthy": true,
                }),
            );
        }
        Ok(list)
    }

    pub fn list_events_since(&self, after_id: i64, limit: usize) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let clamped = limit.clamp(1, 2000) as i64;
        let mut stmt = conn
            .prepare(
                "SELECT id, event_type, task_id, payload_json, dedupe_key, created_at, published_at
                 FROM event_outbox WHERE id > ?1 ORDER BY id ASC LIMIT ?2",
            )
            .map_err(|e| format!("list_events_since failed: {e}"))?;
        let rows = stmt
            .query_map(params![after_id, clamped], |r| {
                let payload_json: String = r.get(3)?;
                let id = r.get::<_, i64>(0)?;
                let task_id = r.get::<_, Option<String>>(2)?;
                Ok(json!({
                    "id": id,
                    "event_id": id.to_string(),
                    "event_type": r.get::<_, String>(1)?,
                    "task_id": task_id,
                    "resource_id": task_id,
                    "payload": public_event_payload(&parse_json_or(&payload_json, json!({}))),
                    "dedupe_key": r.get::<_, Option<String>>(4)?,
                    "created_at": r.get::<_, f64>(5)?,
                    "published_at": r.get::<_, Option<f64>>(6)?,
                }))
            })
            .map_err(|e| format!("list_events_since query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    /// List completed/terminal download history records ordered newest-first,
    /// matching `TaskStore.list_history()` in `engine/db.py`.
    pub fn list_history(&self, limit: usize) -> Result<Vec<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let clamped = limit.min(50_000) as i64;
        let mut stmt = conn
            .prepare("SELECT record_json FROM download_history ORDER BY finished_at DESC LIMIT ?1")
            .map_err(|e| format!("list_history failed: {e}"))?;
        let rows = stmt
            .query_map([clamped], |r| {
                let raw: String = r.get(0)?;
                Ok(parse_json_or(&raw, json!({})))
            })
            .map_err(|e| format!("list_history query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
    }

    /// Clear all download history rows, or only the specified `task_ids`.
    pub fn clear_history(&self, task_ids: Option<&[String]>) -> Result<usize, String> {
        let mut conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let removed = match task_ids {
            Some(ids) if !ids.is_empty() => {
                let tx = conn.transaction().map_err(|e| format!("begin tx failed: {e}"))?;
                let mut total = 0usize;
                for id in ids {
                    total += tx
                        .execute("DELETE FROM download_history WHERE task_id = ?1", [id])
                        .map_err(|e| format!("clear_history({id}) failed: {e}"))?;
                }
                tx.commit().map_err(|e| format!("clear_history commit failed: {e}"))?;
                total
            }
            Some(_) => 0,
            None => conn
                .execute("DELETE FROM download_history", [])
                .map_err(|e| format!("clear_history failed: {e}"))?,
        };
        Ok(removed)
    }

    /// Delete all `completed` tasks from `tasks`, returning their IDs.
    pub fn clear_completed_tasks(&self) -> Result<Vec<String>, String> {
        let mut conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("begin tx failed: {e}"))?;
        let ids: Vec<String> = {
            let mut stmt = tx
                .prepare("SELECT id FROM tasks WHERE state = 'completed'")
                .map_err(|e| format!("clear_completed_tasks select failed: {e}"))?;
            let rows = stmt
                .query_map([], |r| r.get::<_, String>(0))
                .map_err(|e| format!("clear_completed_tasks query failed: {e}"))?;
            rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())?
        };
        if !ids.is_empty() {
            tx.execute("DELETE FROM tasks WHERE state = 'completed'", [])
                .map_err(|e| format!("clear_completed_tasks delete failed: {e}"))?;
        }
        tx.commit().map_err(|e| format!("clear_completed_tasks commit failed: {e}"))?;
        if !ids.is_empty() {
            self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        }
        Ok(ids)
    }

    /// List saved shared browser login session metadata from `settings['browser_shared_sessions']`,
    /// ordered by `updated_at` descending, matching `EngineService.list_browser_login_sessions()`.
    pub fn list_browser_sessions(&self) -> Result<Vec<Value>, String> {
        let Some(Value::Object(meta)) = self.get_setting("browser_shared_sessions")? else {
            return Ok(Vec::new());
        };
        let mut sessions: Vec<Value> = meta
            .into_values()
            .filter(|v| {
                v.as_object()
                    .and_then(|o| o.get("domain"))
                    .is_some_and(|d| match d {
                        Value::String(s) => !s.is_empty(),
                        Value::Null | Value::Bool(false) => false,
                        _ => true,
                    })
            })
            .collect();
        sessions.sort_by(|a, b| {
            let ta = a.get("updated_at").and_then(Value::as_f64).unwrap_or(0.0);
            let tb = b.get("updated_at").and_then(Value::as_f64).unwrap_or(0.0);
            tb.total_cmp(&ta)
        });
        Ok(sessions)
    }

    /// Persist a Click'N'Load batch directly into `link_grabber` and emit `CnlBatchReceived`
    /// into `event_outbox` so batches are never lost whether or not Python is running.
    pub fn ingest_cnl_batch(
        &self,
        batch: &crate::cnl::server::CnlBatch,
    ) -> Result<usize, String> {
        if batch.urls.is_empty() {
            return Ok(0);
        }
        let mut conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let tx = conn.transaction().map_err(|e| e.to_string())?;
        let now = now_secs();
        let mut inserted = 0usize;
        let mut added_ids = Vec::new();
        let (urls, package) = (&batch.urls, batch.package.as_deref());
        // Kept as one JSON value; `link_label` turns it into text wherever links are listed.
        let context_json = json!({
            "package": package,
            "origin": batch.origin,
            "source_url": batch.source_url,
            "referrer": batch.referrer,
            "passwords": batch.passwords,
        })
        .to_string();
        let waiting: i64 = tx
            .query_row("SELECT COUNT(*) FROM link_grabber WHERE source='clicknload' AND state='pending'", [], |r| r.get(0))
            .map_err(|e| e.to_string())?;
        if waiting as usize + urls.len() > MAX_WAITING_CNL_LINKS {
            return Err(format!("[CNL_LIST_FULL] {waiting} Click'N'Load links are already waiting"));
        }
        for (idx, raw_url) in urls.iter().enumerate() {
            let trimmed = raw_url.trim();
            if trimmed.is_empty() {
                continue;
            }
            let normalized = trimmed.to_string();
            let id = format!("cnl-{}-{idx}", (now * 1000.0) as u64);
            let changed = tx
                .execute(
                    "INSERT OR IGNORE INTO link_grabber
                     (id, url, normalized_url, source, source_context, state, title, selected, created_at, updated_at)
                     VALUES (?1, ?2, ?3, 'clicknload', ?4, 'pending', NULL, 1, ?5, ?5)",
                    params![&id, trimmed, &normalized, &context_json, now],
                )
                .map_err(|e| format!("ingest_cnl_batch insert failed: {e}"))?;
            if changed > 0 {
                inserted += 1;
                added_ids.push(id);
            }
        }
        let payload = json!({
            "source": "clicknload",
            "package": package,
            "source_url": batch.source_url,
            "origin": batch.origin,
            "count": urls.len(),
            "added": inserted,
            "entry_ids": added_ids,
        });
        let _ = tx.execute(
            "INSERT INTO event_outbox (event_type, task_id, payload_json, created_at)
             VALUES ('CnlBatchReceived', NULL, ?1, ?2)",
            params![payload.to_string(), now],
        );
        tx.commit().map_err(|e| format!("ingest_cnl_batch commit failed: {e}"))?;
        if inserted > 0 {
            self.links_rev.fetch_add(1, Ordering::Relaxed);
        }
        Ok(inserted)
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

    /// Delete one or more idle tasks and return `(deleted_ids, skipped)`.
    /// Cancels active `archive_jobs` instead of hard-deleting them (preserving archive history).
    pub fn delete_idle_tasks_detailed(&self, task_ids: &[String]) -> Result<(Vec<String>, Vec<Value>), String> {
        if task_ids.is_empty() {
            return Ok((Vec::new(), Vec::new()));
        }
        let mut conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("begin tx failed: {e}"))?;
        let mut targets: Vec<(String, Option<String>)> = Vec::new();
        let mut skipped: Vec<Value> = Vec::new();
        for id in task_ids {
            let row: Option<(String, String)> = tx
                .query_row("SELECT state, source_url FROM tasks WHERE id=?1", [id], |r| {
                    Ok((r.get(0)?, r.get(1)?))
                })
                .optional()
                .map_err(|e| format!("task lookup failed: {e}"))?;
            match row {
                Some((state, source_url)) => {
                    ensure_idle_state(id, &state)?;
                    targets.push((id.clone(), Some(source_url)));
                }
                None => {
                    skipped.push(json!({ "id": id, "reason": "task not found" }));
                }
            }
        }
        let now = now_secs();
        let mut deleted_ids: Vec<String> = Vec::new();
        for (id, source_url) in targets {
            tx.execute(
                "UPDATE archive_jobs SET state='canceled', updated_at=?1
                 WHERE task_id=?2 AND state IN ('queued','running','needs_user','verifying','extracting','cleanup_pending')",
                params![now, &id],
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
            if tx.execute("DELETE FROM tasks WHERE id=?1", [&id]).map_err(|e| e.to_string())? > 0 {
                deleted_ids.push(id);
            }
        }
        tx.commit().map_err(|e| format!("commit failed: {e}"))?;
        if !deleted_ids.is_empty() {
            self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        }
        Ok((deleted_ids, skipped))
    }

    /// Finished files recorded for a task, and whether the task created each one.
    /// Databases Python has not opened since the table was added have no records.
    /// A finished file has a new name; its record, if there is one, goes with it.
    pub(super) fn move_task_file(&self, task_id: &str, old: &Path, new: &Path) -> Result<(), String> {
        if self.task_files(task_id)?.is_empty() {
            return Ok(());
        }
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let paths = [old, new].map(|path| path.to_string_lossy().into_owned());
        conn.execute("UPDATE task_files SET path=?3 WHERE task_id=?1 AND path=?2", [task_id, &paths[0], &paths[1]])
            .map(|_| ())
            .map_err(|e| format!("task_files update failed: {e}"))
    }

    pub(super) fn conn_for_moves(&self) -> Result<std::sync::MutexGuard<'_, Connection>, String> {
        self.conn.lock().map_err(|_| "store mutex poisoned".to_string())
    }

    pub fn task_files(&self, task_id: &str) -> Result<Vec<(PathBuf, bool)>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let known: bool = conn
            .query_row("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_files')", [], |r| r.get(0))
            .map_err(|e| format!("task_files lookup failed: {e}"))?;
        if !known {
            return Ok(Vec::new());
        }
        let mut stmt = conn
            .prepare("SELECT path, created FROM task_files WHERE task_id=?1")
            .map_err(|e| format!("task_files prepare failed: {e}"))?;
        let rows = stmt
            .query_map([task_id], |r| Ok((PathBuf::from(r.get::<_, String>(0)?), r.get::<_, bool>(1)?)))
            .map_err(|e| format!("task_files query failed: {e}"))?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|e| format!("task_files row error: {e}"))
    }

    /// Delete one or more idle tasks; refuses the entire batch if any task is active.
    pub fn delete_idle_tasks(&self, task_ids: &[String]) -> Result<usize, String> {
        let (deleted_ids, _) = self.delete_idle_tasks_detailed(task_ids)?;
        Ok(deleted_ids.len())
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

    /// Update validated metadata/queue options on an idle task.
    pub fn update_idle_task_options(
        &self,
        task_id: &str,
        opts: &Map<String, Value>,
    ) -> Result<Value, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let (state, rev): (String, i64) = conn
            .query_row("SELECT state, revision FROM tasks WHERE id=?1", [task_id], |r| {
                Ok((r.get(0)?, r.get(1)?))
            })
            .optional()
            .map_err(|e| e.to_string())?
            .ok_or_else(|| format!("task not found: {task_id}"))?;
        ensure_idle_state(task_id, &state)?;
        if let Some(expected) = opts.get("expected_revision").and_then(Value::as_i64) {
            if rev != expected {
                return Err(format!("task revision conflict: expected {expected}, got {rev}"));
            }
        }
        if let Some(qid) = opts.get("queue_id").and_then(Value::as_str) {
            let exists: bool = conn
                .query_row("SELECT 1 FROM queues WHERE id=?1", [qid], |_| Ok(true))
                .optional()
                .map_err(|e| e.to_string())?
                .unwrap_or(false);
            if !exists {
                return Err("unknown queue".into());
            }
        }
        if let Some(dup) = opts.get("duplicate_strategy").and_then(Value::as_str) {
            if !matches!(dup, "skip" | "overwrite" | "rename" | "prompt") {
                return Err("invalid duplicate strategy".into());
            }
        }
        let mut sets: Vec<String> = Vec::new();
        let mut values: Vec<rusqlite::types::Value> = Vec::new();
        let mut push_param = |col: &str, v: rusqlite::types::Value| {
            values.push(v);
            sets.push(format!("{col}=?{}", values.len()));
        };
        if let Some(v) = opts.get("priority") {
            if let Some(n) = v.as_i64() {
                push_param("priority", rusqlite::types::Value::Integer(n));
            } else if !v.is_null() {
                return Err("priority must be an integer".into());
            }
        }
        if let Some(v) = opts.get("queue_order") {
            if let Some(n) = v.as_i64() {
                push_param("queue_order", rusqlite::types::Value::Integer(n));
            } else if !v.is_null() {
                return Err("queue_order must be an integer".into());
            }
        }
        if let Some(v) = opts.get("scheduled_at") {
            if v.is_null() {
                push_param("scheduled_at", rusqlite::types::Value::Null);
            } else if let Some(f) = v.as_f64() {
                push_param("scheduled_at", rusqlite::types::Value::Real(f));
            } else {
                return Err("scheduled_at must be a timestamp number".into());
            }
        }
        if let Some(v) = opts.get("queue_id") {
            if let Some(s) = v.as_str() {
                push_param("queue_id", rusqlite::types::Value::Text(s.to_owned()));
            }
        }
        if let Some(v) = opts.get("category") {
            if v.is_null() {
                push_param("category", rusqlite::types::Value::Null);
            } else if let Some(s) = v.as_str() {
                push_param("category", rusqlite::types::Value::Text(s.to_owned()));
            }
        }
        if let Some(v) = opts.get("duplicate_strategy") {
            if let Some(s) = v.as_str() {
                push_param("duplicate_strategy", rusqlite::types::Value::Text(s.to_owned()));
            }
        }
        if let Some(v) = opts.get("display_name") {
            if let Some(s) = v.as_str() {
                push_param("display_name", rusqlite::types::Value::Text(s.to_owned()));
            }
        }
        if !sets.is_empty() {
            values.push(rusqlite::types::Value::Real(now_secs()));
            let ts_idx = values.len();
            values.push(rusqlite::types::Value::Text(task_id.to_owned()));
            let id_idx = values.len();
            let sql = format!(
                "UPDATE tasks SET {}, revision=revision+1, updated_at=?{ts_idx} WHERE id=?{id_idx}",
                sets.join(", ")
            );
            conn.execute(&sql, rusqlite::params_from_iter(values.iter()))
                .map_err(|e| format!("update_idle_task_options failed: {e}"))?;
            self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        }
        conn.query_row("SELECT * FROM tasks WHERE id=?1", [task_id], row_to_task_public)
            .map_err(|e| e.to_string())
    }

    /// Change an idle task's `state` to another idle state; refuses active or terminal tasks
    /// and enforces optional `expected_revision` optimistic concurrency.
    pub fn set_idle_task_status_checked(
        &self,
        task_id: &str,
        new_state: &str,
        expected_revision: Option<i64>,
    ) -> Result<Value, String> {
        if !IDLE_TARGET_STATES.contains(&new_state) {
            return Err(format!("state '{new_state}' is not a valid idle target state"));
        }
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned".to_string())?;
        let (state, revision): (String, i64) = conn
            .query_row("SELECT state, revision FROM tasks WHERE id=?1", [task_id], |r| {
                Ok((r.get(0)?, r.get(1)?))
            })
            .optional()
            .map_err(|e| e.to_string())?
            .ok_or_else(|| format!("task not found: {task_id}"))?;
        if let Some(exp) = expected_revision {
            if revision != exp {
                return Err(format!("revision conflict for task {task_id}: expected {exp}, got {revision}"));
            }
        }
        ensure_idle_state(task_id, &state)?;
        if TERMINAL_TASK_STATES.contains(&state.as_str()) {
            return Err(format!("cannot transition terminal task '{task_id}' from '{state}' to '{new_state}'"));
        }
        let now = now_secs();
        conn.execute(
            "UPDATE tasks SET state=?1, revision=revision+1, updated_at=?2 WHERE id=?3",
            params![new_state, now, task_id],
        )
        .map_err(|e| format!("set_idle_task_status failed: {e}"))?;
        let event_type = if new_state == "paused" { "TaskPaused" } else { "TaskUpdated" };
        let _ = conn.execute(
            "INSERT INTO event_outbox (event_type, task_id, payload_json, created_at)
             VALUES (?1, ?2, ?3, ?4)",
            params![
                event_type,
                task_id,
                json!({ "task_id": task_id, "state": new_state, "from_state": state }).to_string(),
                now
            ],
        );
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        conn.query_row("SELECT * FROM tasks WHERE id=?1", [task_id], row_to_task_public)
            .map_err(|e| e.to_string())
    }

    pub fn set_idle_task_status(&self, task_id: &str, new_state: &str) -> Result<Value, String> {
        self.set_idle_task_status_checked(task_id, new_state, None)
    }

    /// Run startup crash-recovery, disk reconciliation, and optional clear-on-startup.
    /// Must only be invoked by the primary instance holding `engine.lock`.
    pub fn recover_on_startup(&self) -> Result<super::recovery::StartupRecoveryReport, String> {
        let clear_on_startup = self
            .get_settings()
            .ok()
            .and_then(|s| s.get("general").and_then(|g| g.get("clearOnStartup")).and_then(Value::as_bool))
            .unwrap_or(false);
        self.finish_moves()?;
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
        removed += tx
            .execute(
                "DELETE FROM link_grabber WHERE url LIKE ?1 OR url LIKE ?2 OR url LIKE ?3",
                rusqlite::params![&p_multi, &p_video, &p_explore],
            )
            .unwrap_or(0);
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

pub(super) fn row_to_generic_object(row: &Row<'_>, cols: &[String]) -> rusqlite::Result<Value> {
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
pub(crate) fn row_to_task_public(r: &Row<'_>) -> rusqlite::Result<Value> {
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
    let accept_ranges = resolved
        .as_array()
        .and_then(|items| {
            let mut saw_true = false;
            for item in items {
                if let Some(ar) = item
                    .get("metadata")
                    .and_then(|m| m.get("accept_ranges"))
                    .and_then(Value::as_bool)
                {
                    if !ar {
                        return Some(false);
                    }
                    saw_true = true;
                }
            }
            if saw_true { Some(true) } else { None }
        })
        .or_else(|| {
            obj.get("stage_detail")
                .and_then(|sd| sd.get("accept_ranges"))
                .and_then(Value::as_bool)
        });
    if let Some(ar) = accept_ranges {
        obj.insert("accept_ranges".into(), json!(ar));
    }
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

fn parsed_settings_schema() -> &'static Value {
    static SCHEMA: OnceLock<Value> = OnceLock::new();
    SCHEMA.get_or_init(|| {
        serde_json::from_str(SETTINGS_SCHEMA_JSON)
            .expect("embedded engine/settings_schema.json must be valid JSON")
    })
}

fn validate_setting_value(section: &str, key: &str, _existing: &Value, value: &Value) -> Result<(), String> {
    let spec = parsed_settings_schema()
        .get("sections")
        .and_then(|s| s.get(section))
        .and_then(|s| s.get(key))
        .ok_or_else(|| format!("unknown UI setting: {section}.{key}"))?;
    match spec.get("type").and_then(Value::as_str).unwrap_or("string") {
        "boolean" => {
            if !value.is_boolean() {
                return Err(format!("{section}.{key} must be boolean"));
            }
        }
        "number" => {
            let num = value
                .as_f64()
                .ok_or_else(|| format!("{section}.{key} must be numeric"))?;
            if let (Some(min), Some(max)) = (
                spec.get("min").and_then(Value::as_f64),
                spec.get("max").and_then(Value::as_f64),
            ) {
                if num < min || num > max {
                    return Err(format!("{section}.{key} must be between {min} and {max}"));
                }
            }
        }
        "string" => {
            let text = value
                .as_str()
                .ok_or_else(|| format!("{section}.{key} must be string"))?;
            if let Some(allowed) = spec.get("enum").and_then(Value::as_array) {
                let ok = allowed.iter().any(|item| item.as_str() == Some(text));
                if !ok {
                    let labels: Vec<&str> = allowed.iter().filter_map(Value::as_str).collect();
                    return Err(format!("{section}.{key} must be one of {}", labels.join(", ")));
                }
            }
        }
        _ => {}
    }
    Ok(())
}

impl Drop for RustTaskStore {
    fn drop(&mut self) {
        if let Ok(conn) = self.conn.lock() {
            if let Err(err) = conn.execute_batch("PRAGMA wal_checkpoint(TRUNCATE);") {
                if let Some(sink) = self.dev_log.get() {
                    sink.record(
                        "WARN",
                        "control_plane",
                        "cp:store",
                        &format!("Shutdown WAL checkpoint warning: {err}"),
                        None,
                        None,
                        None,
                        None,
                        None,
                    );
                } else {
                    eprintln!("[ControlPlane] Shutdown WAL checkpoint warning: {err}");
                }
            }
        }
    }
}

/// Exact defaults loaded from the canonical `engine/settings_schema.json`.
pub fn ui_setting_defaults() -> Value {
    let mut out = Map::new();
    if let Some(sections) = parsed_settings_schema().get("sections").and_then(Value::as_object) {
        for (sec_name, fields) in sections {
            let mut sec_obj = Map::new();
            if let Some(field_map) = fields.as_object() {
                for (key, spec) in field_map {
                    if let Some(default_val) = spec.get("default") {
                        sec_obj.insert(key.clone(), default_val.clone());
                    }
                }
            }
            out.insert(sec_name.clone(), Value::Object(sec_obj));
        }
    }
    Value::Object(out)
}

fn classify_file_kind(url: &str, title: Option<&str>) -> &'static str {
    mossdl_file_types::classify(None, title, Some(url), true)
}

/// What a client may see of an event: the same rules as `_redact_diagnostic` in `engine/service.py`.
fn public_event_payload(value: &Value) -> Value {
    const SECRET: [&str; 7] = ["authorization", "cookie", "password", "token", "secret", "signature", "credential"];
    match value {
        Value::Object(map) => Value::Object(map.iter().map(|(key, item)| {
            let lower = key.to_lowercase();
            let how_many = lower.ends_with("_count") && item.is_number();
            let secret = !how_many && (lower.contains("signed_url") || SECRET.iter().any(|part| lower.contains(part)));
            (key.clone(), if secret { json!("[redacted]") } else { public_event_payload(item) })
        }).collect()),
        Value::Array(items) => Value::Array(items.iter().map(public_event_payload).collect()),
        Value::String(text) if text.starts_with("http://") || text.starts_with("https://") => {
            json!(text.split(['?', '#']).next().unwrap_or_default())
        }
        Value::String(text) => json!(text.chars().take(1000).collect::<String>()),
        other => other.clone(),
    }
}
