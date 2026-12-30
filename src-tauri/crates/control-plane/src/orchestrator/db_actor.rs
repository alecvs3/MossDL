//! Serialized SQLite Writer Actor (`BEGIN IMMEDIATE`, WAL, 5s busy_timeout) +
//! Dedicated Read-Only Connection for lock-free snapshot & WorldState reads (`ORCH-G4`, `ORCH-G8`).
//!
//! Enforces:
//! - `ORCH-G2`: Never persists `cookie`, `authorization`, `sig=`, `token=`, or ephemeral `direct_url`.
//! - `ORCH-G4`: Strict fenced `(lease_id, revision)` state transitions on `tasks.state`;
//!   permissive log-and-allow on `tasks.stage` (supporting `downloading -> resolving_metadata`).
//! - `ORCH-G7`: Reads/writes existing schema-v8 `host_concurrency_profiles` & `retry_attempts`.

use crate::orchestrator::redact::storable;
use crate::control_plane::dev_log::DevLogSink;
use crate::control_plane::failure_reason;
use crate::control_plane::store::{row_to_task_public, RustTaskStore};
use crate::orchestrator::{is_rust_lease, rust_lease_id};
use crate::wave2::lifecycle::is_legal_transition as is_legal_stage_transition;
use mossdl_scheduler_core::admission::{ActiveTaskInput, QueueRule, QueuedTaskInput, WorldState};
use mossdl_scheduler_core::bandwidth::BandwidthProfileRule;
use mossdl_scheduler_core::fsm::TaskFsmState;
use mossdl_scheduler_core::is_legal_state_transition;
use rusqlite::{params, Connection, OpenFlags, OptionalExtension, TransactionBehavior};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use url::Url;

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

fn configure_wal(conn: &Connection) -> Result<(), String> {
    conn.busy_timeout(Duration::from_millis(5_000))
        .map_err(|e| format!("sqlite busy_timeout failed: {e}"))?;
    conn.execute_batch(
        "PRAGMA journal_mode=WAL;
         PRAGMA synchronous=NORMAL;
         PRAGMA temp_store=MEMORY;
         PRAGMA foreign_keys=ON;",
    )
    .map_err(|e| format!("sqlite pragmas failed: {e}"))
}

/// Convert a DB `tasks.state` string to `TaskFsmState` for strict transition validation (`ORCH-G4`).
pub fn db_state_to_fsm(state: &str) -> Option<TaskFsmState> {
    match state {
        "queued" | "pending_probe" => Some(TaskFsmState::Queued),
        "resolving" | "preflight" => Some(TaskFsmState::Resolving),
        "downloading" | "verifying" | "postprocessing" => Some(TaskFsmState::Downloading),
        "retrying" => Some(TaskFsmState::BackoffWait),
        "needs_user" => Some(TaskFsmState::NeedsUser),
        "completed" => Some(TaskFsmState::Completed),
        "failed" | "canceled" => Some(TaskFsmState::FailedPermanent),
        _ => None,
    }
}

/// Guard against accidentally persisting ephemeral secrets/signed links into SQLite (`ORCH-G2`).
pub fn contains_ephemeral_secret(raw: &str) -> bool {
    let low = raw.to_ascii_lowercase();
    low.contains("\"cookie\"")
        || low.contains("\"cookies\"")
        || low.contains("\"authorization\"")
        || low.contains("\"direct_url\"")
        || low.contains("sig=")
        || low.contains("token=")
}

#[derive(Debug, Clone)]
pub struct AcquiredLease {
    pub lease_id: String,
    pub attempt_count: i64,
    pub revision: i64,
    pub source_url: String,
    pub destination: String,
    pub filename: String,
    /// What the file is called on disk, once that is settled.
    pub known_name: Option<String>,
    /// What the list calls it: perhaps a name the user chose.
    pub display_name: Option<String>,
    /// What to do when the name is taken: "skip" fails, the rest is the engine's.
    pub duplicate_strategy: String,
    pub size: Option<u64>,
    pub completed_bytes: u64,
    pub accept_ranges: bool,
    pub retry_count: i64,
    pub route_profile_id: Option<String>,
    pub provider: String,
}

enum DbCmd {
    Enqueue {
        task_id: String,
        expected_revision: Option<i64>,
        allow_any_backend: bool,
        reply: mpsc::Sender<Result<bool, String>>,
    },
    AcquireLease {
        task_id: String,
        epoch: u64,
        target_state: String,
        allow_any_backend: bool,
        reply: mpsc::Sender<Result<Option<AcquiredLease>, String>>,
    },
    FlushProgress {
        task_id: String,
        lease_id: String,
        completed_bytes: u64,
        total_bytes: Option<u64>,
        speed_bps: f64,
        stage: Option<String>,
        reply: mpsc::Sender<Result<bool, String>>,
    },
    CompleteOrFail {
        task_id: String,
        lease_id: String,
        new_state: String,
        completed_bytes: Option<u64>,
        total_bytes: Option<u64>,
        error: Option<String>,
        paused_reason: Option<String>,
        increment_retry: bool,
        scheduled_at_secs: Option<f64>,
        reply: mpsc::Sender<Result<bool, String>>,
    },
    RecordRetryAttempt {
        task_id: String,
        category: String,
        error: String,
        status_code: Option<i64>,
        delay_seconds: f64,
        reply: mpsc::Sender<Result<(), String>>,
    },
    PauseOrCancel {
        task_id: String,
        target_state: String,
        reason: Option<String>,
        reply: mpsc::Sender<Result<bool, String>>,
    },
    SetEnginePaused {
        paused: bool,
        reply: mpsc::Sender<Result<(), String>>,
    },
    ReleaseAllRustLeases {
        reply: mpsc::Sender<Result<usize, String>>,
    },
    Shutdown,
}

pub struct DbActor {
    tx: mpsc::Sender<DbCmd>,
    read_conn: Mutex<Connection>,
    store: Arc<RustTaskStore>,
    dev_log: Option<Arc<DevLogSink>>,
    _db_path: PathBuf,
}

impl DbActor {
    pub fn spawn(
        db_path: &Path,
        store: Arc<RustTaskStore>,
        dev_log: Option<Arc<DevLogSink>>,
    ) -> Result<Arc<Self>, String> {
        let read_conn = Connection::open_with_flags(
            db_path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )
        .map_err(|e| format!("failed to open read-only sqlite connection: {e}"))?;
        let _ = read_conn.busy_timeout(Duration::from_millis(5_000));

        let writer_path = db_path.to_path_buf();
        let writer_store = Arc::clone(&store);
        let writer_log = dev_log.clone();
        let (tx, rx) = mpsc::channel::<DbCmd>();
        let (ready_tx, ready_rx) = mpsc::channel::<Result<(), String>>();

        std::thread::Builder::new()
            .name("mossdl-orch-db-writer".into())
            .spawn(move || {
                let conn = match Connection::open_with_flags(
                    &writer_path,
                    OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX,
                )
                .map_err(|e| format!("failed to open writer sqlite connection: {e}"))
                .and_then(|c| {
                    configure_wal(&c)?;
                    Ok(c)
                }) {
                    Ok(c) => {
                        let _ = ready_tx.send(Ok(()));
                        c
                    }
                    Err(e) => {
                        let _ = ready_tx.send(Err(e));
                        return;
                    }
                };
                run_writer_loop(conn, rx, &writer_store, writer_log.as_deref());
            })
            .map_err(|e| format!("failed to spawn db writer actor: {e}"))?;

        ready_rx
            .recv()
            .map_err(|_| "db writer actor exited during startup".to_string())??;

        Ok(Arc::new(Self {
            tx,
            read_conn: Mutex::new(read_conn),
            store,
            dev_log,
            _db_path: db_path.to_path_buf(),
        }))
    }

    pub fn store(&self) -> &Arc<RustTaskStore> {
        &self.store
    }

    pub fn enqueue_task(&self, task_id: &str, expected_revision: Option<i64>) -> Result<bool, String> {
        self.enqueue_task_mode(task_id, expected_revision, false)
    }

    pub fn enqueue_task_mode(
        &self,
        task_id: &str,
        expected_revision: Option<i64>,
        allow_any_backend: bool,
    ) -> Result<bool, String> {
        let (reply, rx) = mpsc::channel();
        self.tx
            .send(DbCmd::Enqueue {
                task_id: task_id.to_string(),
                expected_revision,
                allow_any_backend,
                reply,
            })
            .map_err(|_| "db writer actor stopped".to_string())?;
        rx.recv().map_err(|_| "db writer dropped reply".to_string())?
    }

    pub fn acquire_rust_lease(
        &self,
        task_id: &str,
        epoch: u64,
        target_state: &str,
    ) -> Result<Option<AcquiredLease>, String> {
        self.acquire_rust_lease_mode(task_id, epoch, target_state, false)
    }

    pub fn acquire_rust_lease_mode(
        &self,
        task_id: &str,
        epoch: u64,
        target_state: &str,
        allow_any_backend: bool,
    ) -> Result<Option<AcquiredLease>, String> {
        let (reply, rx) = mpsc::channel();
        self.tx
            .send(DbCmd::AcquireLease {
                task_id: task_id.to_string(),
                epoch,
                target_state: target_state.to_string(),
                allow_any_backend,
                reply,
            })
            .map_err(|_| "db writer actor stopped".to_string())?;
        rx.recv().map_err(|_| "db writer dropped reply".to_string())?
    }

    pub fn flush_progress(
        &self,
        task_id: &str,
        lease_id: &str,
        completed_bytes: u64,
        total_bytes: Option<u64>,
        speed_bps: f64,
        stage: Option<&str>,
    ) -> Result<bool, String> {
        let (reply, rx) = mpsc::channel();
        self.tx
            .send(DbCmd::FlushProgress {
                task_id: task_id.to_string(),
                lease_id: lease_id.to_string(),
                completed_bytes,
                total_bytes,
                speed_bps,
                stage: stage.map(String::from),
                reply,
            })
            .map_err(|_| "db writer actor stopped".to_string())?;
        rx.recv().map_err(|_| "db writer dropped reply".to_string())?
    }

    #[allow(clippy::too_many_arguments)]
    pub fn complete_or_fail(
        &self,
        task_id: &str,
        lease_id: &str,
        new_state: &str,
        completed_bytes: Option<u64>,
        total_bytes: Option<u64>,
        error: Option<&str>,
        paused_reason: Option<&str>,
        increment_retry: bool,
        scheduled_at_secs: Option<f64>,
    ) -> Result<bool, String> {
        let (reply, rx) = mpsc::channel();
        self.tx
            .send(DbCmd::CompleteOrFail {
                task_id: task_id.to_string(),
                lease_id: lease_id.to_string(),
                new_state: new_state.to_string(),
                completed_bytes,
                total_bytes,
                error: error.map(storable),
                paused_reason: paused_reason.map(storable),
                increment_retry,
                scheduled_at_secs,
                reply,
            })
            .map_err(|_| "db writer actor stopped".to_string())?;
        rx.recv().map_err(|_| "db writer dropped reply".to_string())?
    }

    pub fn record_retry_attempt(
        &self,
        task_id: &str,
        category: &str,
        error: &str,
        status_code: Option<i64>,
        delay_seconds: f64,
    ) -> Result<(), String> {
        let (reply, rx) = mpsc::channel();
        self.tx
            .send(DbCmd::RecordRetryAttempt {
                task_id: task_id.to_string(),
                category: category.to_string(),
                error: storable(error).chars().take(500).collect(),
                status_code,
                delay_seconds,
                reply,
            })
            .map_err(|_| "db writer actor stopped".to_string())?;
        rx.recv().map_err(|_| "db writer dropped reply".to_string())?
    }

    pub fn pause_or_cancel(
        &self,
        task_id: &str,
        target_state: &str,
        reason: Option<&str>,
    ) -> Result<bool, String> {
        let (reply, rx) = mpsc::channel();
        self.tx
            .send(DbCmd::PauseOrCancel {
                task_id: task_id.to_string(),
                target_state: target_state.to_string(),
                reason: reason.map(storable),
                reply,
            })
            .map_err(|_| "db writer actor stopped".to_string())?;
        rx.recv().map_err(|_| "db writer dropped reply".to_string())?
    }

    pub fn set_engine_paused(&self, paused: bool) -> Result<(), String> {
        let (reply, rx) = mpsc::channel();
        self.tx
            .send(DbCmd::SetEnginePaused { paused, reply })
            .map_err(|_| "db writer actor stopped".to_string())?;
        rx.recv().map_err(|_| "db writer dropped reply".to_string())?
    }

    pub fn release_all_rust_leases(&self) -> Result<usize, String> {
        let (reply, rx) = mpsc::channel();
        self.tx
            .send(DbCmd::ReleaseAllRustLeases { reply })
            .map_err(|_| "db writer actor stopped".to_string())?;
        rx.recv().map_err(|_| "db writer dropped reply".to_string())?
    }

    pub fn shutdown(&self) {
        let _ = self.tx.send(DbCmd::Shutdown);
    }

    /// The hour on the user's clock (0-23).
    #[cfg(any(not(windows), test))]
    pub(super) fn local_hour(&self) -> u8 {
        let conn = self.read_conn.lock().unwrap_or_else(|p| p.into_inner());
        conn.query_row("SELECT CAST(strftime('%H','now','localtime') AS INTEGER)", [], |r| r.get(0))
            .unwrap_or_else(|e| {
                if let Some(sink) = &self.dev_log {
                    sink.record("ERROR", "orchestrator", "orch:pump", &format!("[ORCH_LOCAL_HOUR] {e}"), None, None, None, None, None);
                }
                0
            })
    }

    /// Build a `WorldState` snapshot for `SchedulerEngine::reconcile` using the dedicated
    /// read-only SQLite connection (zero lock contention with the writer actor).
    pub fn load_world_state(
        &self,
        local_hour: u8,
        explicit_starts: &std::collections::HashSet<String>,
        retry_not_before_ms: &HashMap<String, u64>,
        failure_streaks: &HashMap<String, u32>,
        engine_runs: &std::collections::HashSet<String>,
        allow_any_backend: bool,
    ) -> Result<WorldState, String> {
        let settings = self.store.get_settings()?;
        let auto_start = settings["general"]["autoStart"].as_bool().unwrap_or(true);
        let max_concurrent = settings["general"]["maxConcurrent"].as_u64().unwrap_or(6) as usize;
        let speed_limit_enabled = settings["network"]["speedLimit"].as_bool().unwrap_or(false);
        let speed_limit_val_mb_s = settings["network"]["speedLimitVal"].as_f64().unwrap_or(0.0);
        let engine_paused = self
            .store
            .get_setting("engine_paused")?
            .and_then(|v| v.as_bool())
            .unwrap_or(false);

        let conn = self
            .read_conn
            .lock()
            .map_err(|_| "read sqlite mutex poisoned".to_string())?;

        // 1. Queues
        let mut queues = HashMap::new();
        {
            let mut stmt = conn
                .prepare("SELECT id, name, enabled, paused, start_hour, end_hour, max_active FROM queues")
                .map_err(|e| e.to_string())?;
            let rows = stmt
                .query_map([], |r| {
                    Ok(QueueRule {
                        id: r.get(0)?,
                        name: r.get(1)?,
                        enabled: r.get::<_, i64>(2)? != 0,
                        paused: r.get::<_, i64>(3)? != 0,
                        start_hour: r.get::<_, Option<i64>>(4)?.map(|h| h.clamp(0, 23) as u8),
                        end_hour: r.get::<_, Option<i64>>(5)?.map(|h| h.clamp(0, 23) as u8),
                        max_active: r.get::<_, Option<i64>>(6)?.and_then(|m| (m > 0).then_some(m as usize)),
                    })
                })
                .map_err(|e| e.to_string())?;
            for q in rows {
                let q = q.map_err(|e| e.to_string())?;
                queues.insert(q.id.clone(), q);
            }
        }

        // 2. Bandwidth profiles (schema v8: id, scope, scope_key, rate_bytes_per_second, windows_json, enabled)
        let mut bandwidth_profiles = Vec::new();
        {
            let mut stmt = conn
                .prepare("SELECT id, scope, scope_key, rate_bytes_per_second, windows_json, enabled FROM bandwidth_profiles")
                .map_err(|e| e.to_string())?;
            let rows = stmt
                .query_map([], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, Option<String>>(2)?,
                        r.get::<_, i64>(3)?.max(0) as u64,
                        r.get::<_, String>(4)?,
                        r.get::<_, i64>(5)? != 0,
                    ))
                })
                .map_err(|e| e.to_string())?;
            for row in rows {
                let (id, scope, scope_key, limit_bps, windows_json, enabled) =
                    row.map_err(|e| e.to_string())?;
                let windows: Vec<Value> = serde_json::from_str(&windows_json).unwrap_or_default();
                if windows.is_empty() {
                    bandwidth_profiles.push(BandwidthProfileRule {
                        id,
                        scope,
                        target_id: scope_key,
                        limit_bps,
                        enabled,
                        start_hour: None,
                        end_hour: None,
                    });
                } else {
                    for w in windows {
                        let start_hour = w.get("start_hour").and_then(Value::as_u64).map(|h| (h % 24) as u8);
                        let end_hour = w.get("end_hour").and_then(Value::as_u64).map(|h| (h % 24) as u8);
                        bandwidth_profiles.push(BandwidthProfileRule {
                            id: id.clone(),
                            scope: scope.clone(),
                            target_id: scope_key.clone(),
                            limit_bps,
                            enabled,
                            start_hour,
                            end_hour,
                        });
                    }
                }
            }
        }

        // 3. Persisted cross-process host cooldowns & ceilings (ORCH-G7)
        let mut persisted_host_cooldowns_ms = HashMap::new();
        let mut persisted_host_ceilings = HashMap::new();
        {
            let mut stmt = conn
                .prepare("SELECT host, verified_ceiling, cooldown_until FROM host_concurrency_profiles")
                .map_err(|e| e.to_string())?;
            let rows = stmt
                .query_map([], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, i64>(1)?,
                        r.get::<_, f64>(2)?,
                    ))
                })
                .map_err(|e| e.to_string())?;
            for row in rows {
                let (host, ceiling, cd_secs) = row.map_err(|e| e.to_string())?;
                let h = host.trim().to_ascii_lowercase();
                if cd_secs > 0.0 {
                    persisted_host_cooldowns_ms.insert(h.clone(), (cd_secs * 1000.0).round() as u64);
                }
                if ceiling >= 1 {
                    persisted_host_ceilings.insert(h, ceiling as usize);
                }
            }
        }

        // 4. Active and queued tasks
        let mut active_tasks = Vec::new();
        let mut queued_tasks = Vec::new();
        {
            let mut stmt = conn
                .prepare(
                    "SELECT id, source_url, COALESCE(provider, ''), state, backend, route_profile_id, queue_id,
                            priority, queue_order, scheduled_at, account_ref, retry_count, paused_reason
                     FROM tasks
                     WHERE state IN ('queued', 'resolving', 'preflight', 'downloading', 'verifying', 'postprocessing', 'retrying')
                       AND (state != 'queued' OR CASE WHEN json_valid(browser_context_json) THEN json_extract(browser_context_json, '$.moving') END IS NULL)
                     ORDER BY priority DESC, queue_order ASC, created_at ASC",
                )
                .map_err(|e| e.to_string())?;
            let rows = stmt
                .query_map([], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, String>(2)?,
                        r.get::<_, String>(3)?,
                        r.get::<_, Option<String>>(4)?.unwrap_or_default(),
                        r.get::<_, Option<String>>(5)?.unwrap_or_else(|| "direct".into()),
                        r.get::<_, Option<String>>(6)?.unwrap_or_else(|| "default".into()),
                        r.get::<_, i64>(7)? as i32,
                        r.get::<_, i64>(8)?,
                        r.get::<_, Option<f64>>(9)?,
                        r.get::<_, Option<String>>(10)?,
                        r.get::<_, i64>(11)?.max(0) as u32,
                        r.get::<_, Option<String>>(12)?.unwrap_or_default(),
                    ))
                })
                .map_err(|e| e.to_string())?;

            for (seq, row) in rows.enumerate() {
                let (
                    id,
                    source_url,
                    provider,
                    state,
                    backend,
                    route_id,
                    queue_id,
                    priority,
                    queue_order,
                    scheduled_at,
                    account_ref,
                    retry_count,
                    paused_reason,
                ) = row.map_err(|e| e.to_string())?;
                let host = Url::parse(&source_url)
                    .ok()
                    .and_then(|u| u.host_str().map(|h| h.to_ascii_lowercase()))
                    .unwrap_or_default();

                if state == "queued" && engine_runs.contains(&id) {
                    // The engine starts it itself. It has a slot, unless it waits for a time.
                    if scheduled_at.is_none_or(|at| at <= now_secs()) {
                        active_tasks.push(ActiveTaskInput { task_id: id, host, route_id, queue_id, provider, account_ref });
                    }
                } else if state == "queued" {
                    // In rust_direct mode only rust-direct tasks are dispatched natively;
                    // in rust_authoritative mode (Step 6B) all queued tasks are owned by Rust.
                    if !allow_any_backend && backend != "rust-direct" {
                        continue;
                    }
                    let scheduled_at_ms = scheduled_at.map(|s| (s * 1000.0).round() as u64);
                    let not_before_at_ms = retry_not_before_ms.get(&id).copied();
                    let failure_streak = failure_streaks
                        .get(&id)
                        .copied()
                        .unwrap_or(retry_count);
                    let waits_for_free_limit = paused_reason.to_ascii_lowercase().contains("free limit");
                    queued_tasks.push(QueuedTaskInput {
                        explicitly_started: explicit_starts.contains(&id),
                        task_id: id,
                        host,
                        route_id,
                        queue_id,
                        provider,
                        account_ref,
                        priority,
                        queue_order,
                        insertion_seq: seq as u64,
                        failure_streak,
                        scheduled_at_ms,
                        waits_for_free_limit,
                        not_before_at_ms,
                        provider_max_concurrent: None,
                        account_max_concurrent: None,
                    });
                } else {
                    active_tasks.push(ActiveTaskInput {
                        task_id: id,
                        host,
                        route_id,
                        queue_id,
                        provider,
                        account_ref,
                    });
                }
            }
        }

        if let Some(ref sink) = self.dev_log {
            let _ = sink; // keeps field used cleanly
        }

        Ok(WorldState {
            engine_paused,
            auto_start,
            max_concurrent,
            local_hour,
            speed_limit_enabled,
            speed_limit_val_mb_s,
            queues,
            bandwidth_profiles,
            persisted_host_cooldowns_ms,
            persisted_host_ceilings,
            active_tasks,
            queued_tasks,
        })
    }
}

fn run_writer_loop(
    mut conn: Connection,
    rx: mpsc::Receiver<DbCmd>,
    store: &RustTaskStore,
    dev_log: Option<&DevLogSink>,
) {
    while let Ok(cmd) = rx.recv() {
        match cmd {
            DbCmd::Shutdown => break,
            DbCmd::Enqueue {
                task_id,
                expected_revision,
                allow_any_backend,
                reply,
            } => {
                let res = (|| -> Result<bool, String> {
                    let tx = conn
                        .transaction_with_behavior(TransactionBehavior::Immediate)
                        .map_err(|e| e.to_string())?;
                    let cur: Option<(String, i64, Option<String>, String)> = tx
                        .query_row(
                            "SELECT state, revision, lease_id, COALESCE(backend, '') FROM tasks WHERE id=?1",
                            params![task_id],
                            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
                        )
                        .optional()
                        .map_err(|e| e.to_string())?;
                    let Some((state, rev, lease, backend)) = cur else {
                        return Ok(false);
                    };
                    if !allow_any_backend && backend != "rust-direct" {
                        return Ok(false);
                    }
                    if let Some(exp) = expected_revision {
                        if exp != rev {
                            return Err("task revision conflict".into());
                        }
                    }
                    if is_rust_lease(lease.as_deref()) && matches!(state.as_str(), "downloading" | "resolving") {
                        return Ok(true);
                    }
                    let now = now_secs();
                    let n = tx
                        .execute(
                            "UPDATE tasks SET state='queued', error=NULL, paused_reason=NULL, retry_count=0,
                                    user_action=NULL, user_challenge_json='{}',
                                    completed_bytes=CASE state WHEN 'completed' THEN 0 ELSE completed_bytes END,
                                    finished_at=NULL, updated_at=?1, revision=revision+1
                             WHERE id=?2 AND revision=?3
                               AND state IN ('paused','failed','canceled','completed','queued','needs_user','pending_probe')",
                            params![now, task_id, rev],
                        )
                        .map_err(|e| e.to_string())?;
                    tx.commit().map_err(|e| e.to_string())?;
                    if n == 1 {
                        store.bump_tasks_rev();
                    }
                    Ok(n == 1)
                })();
                let _ = reply.send(res);
            }
            DbCmd::AcquireLease {
                task_id,
                epoch,
                target_state,
                allow_any_backend,
                reply,
            } => {
                let res = (|| -> Result<Option<AcquiredLease>, String> {
                    let tx = conn
                        .transaction_with_behavior(TransactionBehavior::Immediate)
                        .map_err(|e| e.to_string())?;
                    // The pump may have planned this just before everything was paused.
                    let paused: Option<String> = tx
                        .query_row("SELECT value_json FROM settings WHERE key='engine_paused'", [], |r| r.get(0))
                        .optional()
                        .map_err(|e| e.to_string())?;
                    if paused.as_deref() == Some("true") {
                        return Ok(None);
                    }
                    type Row = (String, i64, i64, String, String, String, Option<i64>, i64, i64, Option<String>, String, String, Option<String>, String);
                    let row: Option<Row> = tx
                        .query_row(
                            "SELECT state, revision, attempt_count, source_url, destination,
                                    resolved_json, size, completed_bytes, retry_count, route_profile_id,
                                    COALESCE(provider, 'generic'), COALESCE(backend, ''), display_name,
                                    COALESCE(duplicate_strategy, 'skip')
                             FROM tasks WHERE id=?1",
                            params![task_id],
                            |r| {
                                Ok((
                                    r.get(0)?,
                                    r.get(1)?,
                                    r.get(2)?,
                                    r.get(3)?,
                                    r.get(4)?,
                                    r.get(5)?,
                                    r.get(6)?,
                                    r.get(7)?,
                                    r.get(8)?,
                                    r.get(9)?,
                                    r.get(10)?,
                                    r.get(11)?,
                                    r.get(12)?,
                                    r.get(13)?,
                                ))
                            },
                        )
                        .optional()
                        .map_err(|e| e.to_string())?;
                    let Some((
                        cur_state,
                        rev,
                        prev_attempt,
                        source_url,
                        destination,
                        resolved_json,
                        size,
                        completed_bytes,
                        retry_count,
                        route_profile_id,
                        provider,
                        backend,
                        display_name,
                        duplicate_strategy,
                    )) = row
                    else {
                        return Ok(None);
                    };
                    if !allow_any_backend && backend != "rust-direct" {
                        return Ok(None);
                    }
                    // Paused or canceled since the pump looked.
                    if cur_state != "queued" {
                        return Ok(None);
                    }
                    let next_attempt = prev_attempt + 1;
                    let lease_id = rust_lease_id(epoch, next_attempt);
                    let now = now_secs();
                    let n = tx
                        .execute(
                            "UPDATE tasks SET state=?1, lease_id=?2, heartbeat_at=?3,
                                    started_at=COALESCE(started_at, ?3), updated_at=?3,
                                    error=NULL, paused_reason=NULL, finished_at=NULL,
                                    attempt_count=?4, revision=revision+1
                             WHERE id=?5 AND revision=?6",
                            params![target_state, lease_id, now, next_attempt, task_id, rev],
                        )
                        .map_err(|e| e.to_string())?;
                    if n != 1 {
                        return Ok(None);
                    }
                    tx.commit().map_err(|e| e.to_string())?;
                    store.bump_tasks_rev();

                    let resolved: Value = serde_json::from_str(&resolved_json).unwrap_or_else(|_| json!([]));
                    let item = &resolved[0];
                    let filename = item["relative_path"]
                        .as_str()
                        .or_else(|| item["display_name"].as_str())
                        .unwrap_or_default()
                        .to_string();
                    let accept_ranges = item["metadata"]["accept_ranges"] == true;
                    Ok(Some(AcquiredLease {
                        lease_id,
                        attempt_count: next_attempt,
                        revision: rev + 1,
                        source_url,
                        destination,
                        filename,
                        known_name: item["relative_path"].as_str().filter(|name| !name.is_empty()).map(String::from),
                        display_name,
                        duplicate_strategy,
                        size: size.and_then(|v| (v >= 0).then_some(v as u64)),
                        completed_bytes: completed_bytes.max(0) as u64,
                        accept_ranges,
                        retry_count,
                        route_profile_id,
                        provider,
                    }))
                })();
                let _ = reply.send(res);
            }
            DbCmd::FlushProgress {
                task_id,
                lease_id,
                completed_bytes,
                total_bytes,
                speed_bps,
                stage,
                reply,
            } => {
                let res = (|| -> Result<bool, String> {
                    let tx = conn
                        .transaction_with_behavior(TransactionBehavior::Immediate)
                        .map_err(|e| e.to_string())?;
                    if let Some(ref next_stage) = stage {
                        let cur_stage: Option<String> = tx
                            .query_row("SELECT stage FROM tasks WHERE id=?1", params![task_id], |r| r.get(0))
                            .optional()
                            .map_err(|e| e.to_string())?
                            .flatten();
                        // ORCH-G4: log-and-allow unexpected stage transitions (matching Python).
                        if let Some(ref prev_stage) = cur_stage {
                            if !is_legal_stage_transition(Some(prev_stage), next_stage) {
                                if let Some(sink) = dev_log {
                                    sink.record(
                                        "WARN",
                                        "orchestrator",
                                        "orch:stage",
                                        &format!(
                                            "[STAGE_TRANSITION_UNEXPECTED] Allowing stage {prev_stage} -> {next_stage}"
                                        ),
                                        None,
                                        Some(task_id.clone()),
                                        None,
                                        Some(json!({ "from": prev_stage, "to": next_stage })),
                                        None,
                                    );
                                }
                            }
                        }
                    }
                    let now = now_secs();
                    let n = tx
                        .execute(
                            "UPDATE tasks SET completed_bytes=?1, size=coalesce(?2, size),
                                    speed_bytes_per_second=?3, stage=coalesce(?4, stage),
                                    heartbeat_at=?5, telemetry_updated_at=?5, updated_at=?5
                             WHERE id=?6 AND lease_id=?7 AND state IN ('downloading','resolving')",
                            params![
                                completed_bytes as i64,
                                total_bytes.map(|v| v as i64),
                                speed_bps,
                                stage,
                                now,
                                task_id,
                                lease_id
                            ],
                        )
                        .map_err(|e| e.to_string())?;
                    tx.commit().map_err(|e| e.to_string())?;
                    Ok(n == 1)
                })();
                let _ = reply.send(res);
            }
            DbCmd::CompleteOrFail {
                task_id,
                lease_id,
                new_state,
                completed_bytes,
                total_bytes,
                error,
                paused_reason,
                increment_retry,
                scheduled_at_secs,
                reply,
            } => {
                let res = (|| -> Result<bool, String> {
                    let tx = conn
                        .transaction_with_behavior(TransactionBehavior::Immediate)
                        .map_err(|e| e.to_string())?;
                    let cur: Option<(String, Option<String>)> = tx
                        .query_row(
                            "SELECT state, lease_id FROM tasks WHERE id=?1",
                            params![task_id],
                            |r| Ok((r.get(0)?, r.get(1)?)),
                        )
                        .optional()
                        .map_err(|e| e.to_string())?;
                    let Some((cur_state, cur_lease)) = cur else {
                        return Ok(false);
                    };
                    if cur_lease.as_deref() != Some(lease_id.as_str()) {
                        return Ok(false);
                    }
                    // ORCH-G4: Enforce strict legal transitions on durable tasks.state.
                    if let (Some(from_fsm), Some(to_fsm)) =
                        (db_state_to_fsm(&cur_state), db_state_to_fsm(&new_state))
                    {
                        if !is_legal_state_transition(from_fsm, to_fsm) && new_state != "paused" {
                            return Ok(false);
                        }
                    }
                    let now = now_secs();
                    let finished_at = if new_state == "completed" { Some(now) } else { None };
                    // Why it failed, for the list; nothing is left of how far the lookup got.
                    let detail = if new_state == "failed" {
                        json!({ "failure_code": failure_reason::classify(error.as_deref().unwrap_or("")) })
                    } else {
                        json!({})
                    };
                    let n = tx
                        .execute(
                            "UPDATE tasks SET state=?1, lease_id=NULL, heartbeat_at=NULL,
                                    completed_bytes=coalesce(?2, completed_bytes),
                                    size=coalesce(?3, size),
                                    speed_bytes_per_second=0.0,
                                    error=?4, paused_reason=?5, stage=NULL, stage_detail_json=?12,
                                    retry_count=retry_count + ?6,
                                    scheduled_at=coalesce(?7, scheduled_at),
                                    finished_at=coalesce(?8, finished_at),
                                    updated_at=?9, telemetry_updated_at=?9, revision=revision+1
                             WHERE id=?10 AND lease_id=?11",
                            params![
                                new_state,
                                completed_bytes.map(|v| v as i64),
                                total_bytes.map(|v| v as i64),
                                error,
                                paused_reason,
                                if increment_retry { 1_i64 } else { 0_i64 },
                                scheduled_at_secs,
                                finished_at,
                                now,
                                task_id,
                                lease_id,
                                detail.to_string()
                            ],
                        )
                        .map_err(|e| e.to_string())?;
                    if n == 1 && new_state == "completed" {
                        // The whole row: History still shows it after it left the list.
                        let record = tx
                            .query_row("SELECT * FROM tasks WHERE id=?1", params![task_id], row_to_task_public)
                            .map_err(|e| e.to_string())?;
                        tx.execute(
                            "INSERT OR REPLACE INTO download_history(task_id, finished_at, record_json) VALUES (?1, ?2, ?3)",
                            params![task_id, now, record.to_string()],
                        )
                        .map_err(|e| e.to_string())?;
                    }
                    tx.commit().map_err(|e| e.to_string())?;
                    if n == 1 {
                        store.bump_tasks_rev();
                        if matches!(new_state.as_str(), "failed" | "needs_user") {
                            crate::control_plane::other_hosts::note(&store, &task_id);
                        }
                    }
                    Ok(n == 1)
                })();
                let _ = reply.send(res);
            }
            DbCmd::RecordRetryAttempt {
                task_id,
                category,
                error,
                status_code,
                delay_seconds,
                reply,
            } => {
                let res = (|| -> Result<(), String> {
                    let tx = conn
                        .transaction_with_behavior(TransactionBehavior::Immediate)
                        .map_err(|e| e.to_string())?;
                    tx.execute(
                        "INSERT INTO retry_attempts (task_id, item_index, category, status_code, delay_seconds, error, created_at)
                         VALUES (?1, NULL, ?2, ?3, ?4, ?5, ?6)",
                        params![task_id, category, status_code, delay_seconds, error, now_secs()],
                    )
                    .map_err(|e| e.to_string())?;
                    tx.commit().map_err(|e| e.to_string())?;
                    Ok(())
                })();
                let _ = reply.send(res);
            }
            DbCmd::PauseOrCancel {
                task_id,
                target_state,
                reason,
                reply,
            } => {
                let res = (|| -> Result<bool, String> {
                    let tx = conn
                        .transaction_with_behavior(TransactionBehavior::Immediate)
                        .map_err(|e| e.to_string())?;
                    let now = now_secs();
                    let n = tx
                        .execute(
                            "UPDATE tasks SET state=?1, lease_id=NULL, heartbeat_at=NULL,
                                    speed_bytes_per_second=0.0, paused_reason=?2, stage=NULL, stage_detail_json='{}',
                                    updated_at=?3, revision=revision+1
                             WHERE id=?4 AND state NOT IN ('completed','canceled')",
                            params![target_state, reason, now, task_id],
                        )
                        .map_err(|e| e.to_string())?;
                    tx.commit().map_err(|e| e.to_string())?;
                    if n == 1 {
                        store.bump_tasks_rev();
                    }
                    Ok(n == 1)
                })();
                let _ = reply.send(res);
            }
            DbCmd::SetEnginePaused { paused, reply } => {
                let res = (|| -> Result<(), String> {
                    let tx = conn
                        .transaction_with_behavior(TransactionBehavior::Immediate)
                        .map_err(|e| e.to_string())?;
                    tx.execute(
                        "INSERT INTO settings(key, value_json, updated_at) VALUES ('engine_paused', ?1, ?2)
                         ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                        params![json!(paused).to_string(), now_secs()],
                    )
                    .map_err(|e| e.to_string())?;
                    tx.commit().map_err(|e| e.to_string())?;
                    Ok(())
                })();
                let _ = reply.send(res);
            }
            DbCmd::ReleaseAllRustLeases { reply } => {
                let res = (|| -> Result<usize, String> {
                    let tx = conn
                        .transaction_with_behavior(TransactionBehavior::Immediate)
                        .map_err(|e| e.to_string())?;
                    let n = tx
                        .execute(
                            "UPDATE tasks SET state='paused', lease_id=NULL, heartbeat_at=NULL,
                                    speed_bytes_per_second=0.0, stage=NULL, stage_detail_json='{}',
                                    paused_reason=coalesce(paused_reason, 'Paused when MossDL closed'),
                                    updated_at=?1, revision=revision+1
                             WHERE lease_id LIKE 'rust:%' AND state IN ('downloading','resolving','preflight','retrying')",
                            params![now_secs()],
                        )
                        .map_err(|e| e.to_string())?;
                    tx.commit().map_err(|e| e.to_string())?;
                    if n > 0 {
                        store.bump_tasks_rev();
                    }
                    Ok(n)
                })();
                let _ = reply.send(res);
            }
        }
    }
}
