//! Native Rust `ArchiveSupervisor` (Step 6A of `rust_scheduler_orchestrator_plan.md`).
//!
//! Unpacks one whole archive without waking Python, by driving `archive-worker` directly over
//! JSON-RPC 2.0 stdio. Sets and archives with a password are the engine's (`orchestrator/unpack.rs`):
//! only it can read stored passwords, repair sets and ask the user.
//! - Windows Job Object child containment (`ChildContainment`, `ORCH-G5c`)
//! - Windows rename-to-self handle-release polling before opening downloaded archives
//! - Real-time JSON-RPC progress reporting + staging byte-delta stall watchdog
//! - Graceful JSON-RPC `cancel`, then process-tree termination, and removal of the staging folder
//!   on every end but success (`staging.rs`)
//! - Boot reconciliation of what a crash interrupted (`recovery.rs`)

mod ahead;
mod ask;
mod contents;
mod inner;
pub(crate) mod jobs;
pub(crate) mod plan;
pub(crate) mod preview;
pub(crate) mod ranges;
mod recovery;
pub(crate) mod remote_zip;
mod rpc;
mod sets;
pub(crate) mod slim_zip;
mod stage;
pub(crate) mod staging;

use crate::control_plane::dev_log::DevLogSink;
use crate::control_plane::events::{ControlPlaneEventHub, ProgressDeltaEvent};
use crate::control_plane::store::RustTaskStore;
use crate::orchestrator::job_object::ChildContainment;
use rusqlite::{params, OptionalExtension};
use serde_json::{json, Value};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub const STAGING_PREFIX: &str = ".transfer-archive-staging-";
pub const COMPLETE_PREFIX: &str = ".transfer-archive-complete-";
/// Ids of the `archive_jobs` rows Rust runs. Every other row belongs to the Python engine, which
/// queues its interrupted jobs again when it starts.
pub const RUST_JOB_PREFIX: &str = "arc-";
pub(crate) const RUST_JOB_SQL: &str = "id LIKE 'arc-%'";
/// How long a worker may take to stop by itself before it is ended.
const CANCEL_GRACE: Duration = Duration::from_secs(3);
const DEFAULT_STALL_TIMEOUT: Duration = Duration::from_secs(90);

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

fn clean_windows_path(p: &Path) -> PathBuf {
    let resolved = p.canonicalize().unwrap_or_else(|_| p.to_path_buf());
    #[cfg(windows)]
    {
        if let Some(s) = resolved.to_str() {
            if let Some(stripped) = s.strip_prefix(r"\\?\") {
                return PathBuf::from(stripped);
            }
        }
    }
    resolved
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

/// As `archive-worker` and the Python engine name them.
pub fn completion_sentinel_path(output_dir: &Path, job_id: &str) -> PathBuf {
    output_dir.join(format!("{COMPLETE_PREFIX}{}", staging::safe_job_id(job_id)))
}

/// The engine's names for the limits, as the worker calls them.
fn worker_limits(policy: &Value) -> Value {
    let names = [
        ("max_output_bytes", "archive_max_output_bytes"), ("max_file_count", "archive_max_file_count"), ("max_nesting_depth", "archive_max_nesting_depth"),
        ("max_compression_ratio", "archive_max_compression_ratio"), ("minimum_free_space", "min_free_space"),
    ];
    Value::Object(names.iter().filter_map(|(name, stored)| {
        let limit = policy[*stored].as_u64().or(policy[*name].as_u64())?;
        Some(((*name).to_owned(), json!(limit)))
    }).collect())
}

/// What the engine calls the format of a file with this ending.
fn format_of(ending: &str) -> String {
    match ending.to_ascii_lowercase().as_str() {
        ".tgz" => "tar.gz".into(),
        ".txz" => "tar.xz".into(),
        ".tbz2" | ".tbz" => "tar.bz2".into(),
        ".tzst" => "tar.zst".into(),
        ".gz" => "gzip".into(),
        other => other.trim_start_matches('.').into(),
    }
}

/// Windows rename-to-self handle-release poll: ensures AV scanners or recently closed
/// `transfer-core` writers have released exclusive file handles before `archive-worker` opens it.
pub fn wait_for_handle_release(path: &Path, timeout: Duration) -> Result<(), String> {
    if !path.is_file() {
        return Err(format!("archive file missing: {}", path.display()));
    }
    let deadline = Instant::now() + timeout;
    let mut backoff_ms = 25u64;
    loop {
        match fs::rename(path, path) {
            Ok(()) => return Ok(()),
            Err(e) if Instant::now() < deadline => {
                let _ = e;
                std::thread::sleep(Duration::from_millis(backoff_ms));
                backoff_ms = (backoff_ms * 2).min(400);
            }
            Err(e) => {
                return Err(format!(
                    "archive file handle remained locked after {:?}: {e}",
                    timeout
                ));
            }
        }
    }
}

/// Never printed.
#[derive(Clone, Default)]
pub struct Password(pub Option<String>);

impl std::fmt::Debug for Password {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(if self.0.is_some() { "(given)" } else { "(none)" })
    }
}

#[derive(Debug, Clone, Default)]
pub struct ArchiveJobRequest {
    pub job_id: String,
    pub task_id: Option<String>,
    pub input_path: PathBuf,
    pub output_directory: PathBuf,
    pub delete_after_extract: bool,
    pub stall_timeout: Duration,
    /// Set to stop the worker.
    pub cancel: Arc<AtomicBool>,
    pub password: Password,
    /// All files of the archive, to delete afterwards. Empty for an archive in one file.
    pub volumes: Vec<PathBuf>,
    /// Limits of the output, as the worker calls them. Null for its own.
    pub policy: Value,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ArchiveOutcome {
    Completed {
        output_directory: PathBuf,
        files: u64,
        bytes: u64,
        sentinel_path: Option<String>,
    },
    NeedsPassword {
        wrong_password: bool,
        message: String,
    },
    NoSpace(String),
    Stalled(String),
    Canceled,
    Failed(String),
}

pub struct ArchiveSupervisor {
    worker_path: PathBuf,
    store: Arc<RustTaskStore>,
    events: Arc<ControlPlaneEventHub>,
    dev_log: Option<Arc<DevLogSink>>,
}

impl ArchiveSupervisor {
    pub fn new(
        worker_path: PathBuf,
        store: Arc<RustTaskStore>,
        events: Arc<ControlPlaneEventHub>,
        dev_log: Option<Arc<DevLogSink>>,
    ) -> Self {
        Self {
            worker_path,
            store,
            events,
            dev_log,
        }
    }

    fn upsert_job_row(
        &self,
        req: &ArchiveJobRequest,
        state: &str,
        progress_bytes: u64,
        error: Option<&str>,
    ) {
        let now = now_secs();
        let _ = self.store.with_conn(|conn| {
            let existing: Option<i64> = conn
                .query_row("SELECT revision FROM archive_jobs WHERE id=?1", params![req.job_id], |r| r.get(0))
                .optional()
                .map_err(|e| e.to_string())?;
            if existing.is_some() {
                conn.execute(
                    "UPDATE archive_jobs SET state=?1, progress_bytes=?2, error=?3, revision=revision+1, updated_at=?4 WHERE id=?5",
                    params![state, progress_bytes as i64, error, now, req.job_id],
                )
                .map(drop)
                .map_err(|e| e.to_string())
            } else {
                conn.execute(
                    "INSERT INTO archive_jobs (id, task_id, input_path, output_directory, format, password_ref, policy_json, state, progress_bytes, error, created_at, updated_at, operation)
                     VALUES (?1, ?2, ?3, ?4, NULL, NULL, '{}', ?5, ?6, ?7, ?8, ?8, 'extract')",
                    params![
                        req.job_id,
                        req.task_id,
                        req.input_path.to_string_lossy(),
                        req.output_directory.to_string_lossy(),
                        state,
                        progress_bytes as i64,
                        error,
                        now
                    ],
                )
                .map(drop)
                .map_err(|e| e.to_string())
            }
        });
    }

    fn log(&self, level: &str, message: &str, req: &ArchiveJobRequest, error: &str) {
        if let Some(sink) = &self.dev_log {
            let context = json!({ "job_id": req.job_id, "error": error });
            sink.record(level, "archive", "archive:supervisor", message, None, req.task_id.clone(), None, Some(context), None);
        }
    }

    /// Unpack one whole archive. Whatever happens, no staging folder and no worker is left.
    /// The caller saves the result with `settle`, unless the engine takes the archive over.
    pub fn extract_archive(&self, req: &ArchiveJobRequest) -> ArchiveOutcome {
        if let Err(reason) = wait_for_handle_release(&req.input_path, Duration::from_secs(5)) {
            return ArchiveOutcome::Failed(reason);
        }
        let made_folder = !req.output_directory.exists();
        if let Err(error) = fs::create_dir_all(&req.output_directory) {
            let reason = format!("the folder to unpack into could not be created: {error}");
            return ArchiveOutcome::Failed(reason);
        }
        self.upsert_job_row(req, "extracting", 0, None);
        let outcome = self.run_worker_once(req);
        if !matches!(outcome, ArchiveOutcome::Completed { .. }) {
            if let Err(error) = staging::remove(&clean_windows_path(&req.output_directory), &req.job_id) {
                self.log("ERROR", "[ARCHIVE_STAGING_LEFT] The unfinished files could not be removed", req, &error);
            }
            if made_folder {
                // Only ever removes an empty folder.
                let _ = fs::remove_dir(&req.output_directory);
            }
        }
        if matches!(outcome, ArchiveOutcome::Completed { .. }) {
            // A stop that came too late still means: leave the archive alone.
            if req.delete_after_extract && !req.cancel.load(Ordering::Acquire) {
                for file in std::iter::once(&req.input_path).chain(req.volumes.iter().filter(|file| **file != req.input_path)) {
                    if let Err(error) = staging::remove_source(file) {
                        self.log("WARN", "[ARCHIVE_DELETE_FAILED] The unpacked archive could not be deleted", req, &error);
                    }
                }
            }
            let sentinel = completion_sentinel_path(&req.output_directory, &req.job_id);
            if let Err(error) = fs::remove_file(sentinel) {
                self.log("WARN", "[ARCHIVE_SENTINEL_KEPT] The completion marker could not be removed", req, &error.to_string());
            }
        }
        outcome
    }

    /// Show the result in the list of archive jobs.
    pub fn settle(&self, req: &ArchiveJobRequest, outcome: &ArchiveOutcome) {
        let (event, reason) = match outcome {
            ArchiveOutcome::Completed { bytes, .. } => {
                self.upsert_job_row(req, "completed", *bytes, None);
                ("ArchiveCompleted", None)
            }
            ArchiveOutcome::NeedsPassword { wrong_password, .. } => {
                // The windows ask for a password when they read exactly this.
                let (message, reason) = if *wrong_password { ("archive password is incorrect", "wrong_password") } else { ("archive password is required", "password_required") };
                self.upsert_job_row(req, "needs_user", 0, Some(message));
                ("ArchiveNeedsUser", Some(reason))
            }
            ArchiveOutcome::NoSpace(reason) | ArchiveOutcome::Stalled(reason) | ArchiveOutcome::Failed(reason) => {
                self.upsert_job_row(req, "failed", 0, Some(reason));
                ("ArchiveFailed", None)
            }
            ArchiveOutcome::Canceled => {
                self.upsert_job_row(req, "canceled", 0, None);
                ("ArchiveCanceled", None)
            }
        };
        if let Err(error) = self.show(req, event, reason) {
            self.log("WARN", "[ARCHIVE_STAGE_NOT_SHOWN] The download's row could not be changed", req, &error);
        }
    }

    /// Tell the download's row how it ended, with the folder and the archives inside for the window's buttons.
    fn show(&self, req: &ArchiveJobRequest, event: &str, reason: Option<&str>) -> Result<(), String> {
        let sql = "UPDATE archive_jobs SET recovery_reason=coalesce(?2,recovery_reason), observed_size=progress_bytes WHERE id=?1";
        self.store.with_conn(|conn| conn.execute(sql, params![req.job_id, reason]).map(drop).map_err(|e| e.to_string()))?;
        let Some(job) = self.store.rows("SELECT * FROM archive_jobs WHERE id=?1", &req.job_id)?.into_iter().next() else { return Ok(()) };
        let more = if event == "ArchiveCompleted" { json!({ "inner_archives": inner::inside(&job)?.len() }) } else { json!({}) };
        stage::show(&self.store, event, &job, more)
    }

    fn run_worker_once(&self, req: &ArchiveJobRequest) -> ArchiveOutcome {
        let cancel = &req.cancel;
        if cancel.load(Ordering::Acquire) {
            return ArchiveOutcome::Canceled;
        }
        let mut cmd = Command::new(&self.worker_path);
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        let mut child = match cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
        {
            Ok(c) => c,
            Err(e) => return ArchiveOutcome::Failed(format!("failed to spawn archive-worker: {e}")),
        };
        let _containment = ChildContainment::attach(&child);

        let mut stdin = match child.stdin.take() {
            Some(s) => s,
            None => return ArchiveOutcome::Failed("archive-worker stdin unavailable".into()),
        };
        let stdout = match child.stdout.take() {
            Some(s) => s,
            None => return ArchiveOutcome::Failed("archive-worker stdout unavailable".into()),
        };

        let clean_in = clean_windows_path(&req.input_path);
        let clean_out = clean_windows_path(&req.output_directory);
        let mut params = json!({
            "path": clean_in.to_string_lossy(),
            "output_directory": clean_out.to_string_lossy(),
            "job_id": req.job_id,
        });
        if let Some(password) = &req.password.0 {
            params["password"] = json!(password);
        }
        if req.policy.as_object().is_some_and(|limits| !limits.is_empty()) {
            params["policy"] = worker_limits(&req.policy);
        }
        let rpc_req = json!({
            "jsonrpc": "2.0",
            "id": req.job_id,
            "method": "extract",
            "params": params,
        });
        if let Err(e) = writeln!(stdin, "{rpc_req}").and_then(|()| stdin.flush()) {
            let _ = child.kill();
            let _ = child.wait();
            return ArchiveOutcome::Failed(format!("failed writing extract request: {e}"));
        }

        let (tx, rx) = mpsc::channel::<Value>();
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if let Ok(val) = serde_json::from_str::<Value>(&line) {
                    if tx.send(val).is_err() {
                        break;
                    }
                }
            }
        });

        let stall_timeout = if req.stall_timeout.is_zero() {
            DEFAULT_STALL_TIMEOUT
        } else {
            req.stall_timeout
        };
        let mut last_progress_at = Instant::now();
        let mut last_bytes = 0u64;
        let mut last_staging_bytes = 0u64;
        let mut cancel_sent: Option<Instant> = None;

        loop {
            if cancel_sent.is_some_and(|at| at.elapsed() >= CANCEL_GRACE) {
                let _ = child.kill();
                let _ = child.wait();
                return ArchiveOutcome::Canceled;
            }
            if cancel.load(Ordering::Acquire) && cancel_sent.is_none() {
                cancel_sent = Some(Instant::now());
                let cancel_req = json!({
                    "jsonrpc": "2.0",
                    "id": format!("cancel-{}", req.job_id),
                    "method": "cancel",
                    "params": { "job_id": req.job_id },
                });
                let _ = writeln!(stdin, "{cancel_req}").and_then(|()| stdin.flush());
            }

            match rx.recv_timeout(Duration::from_millis(100)) {
                Ok(msg) if msg["method"] == "progress" => {
                    let bytes = msg["params"]["extracted_bytes"].as_u64().unwrap_or(last_bytes);
                    let total = msg["params"]["total_bytes"].as_u64();
                    let speed = msg["params"]["speed_bps"].as_f64().unwrap_or(0.0);
                    if bytes > last_bytes {
                        last_bytes = bytes;
                        last_progress_at = Instant::now();
                    }
                    if let Some(ref tid) = req.task_id {
                        self.events.ingest_progress(ProgressDeltaEvent {
                            task_id: tid.clone(),
                            bytes,
                            total,
                            speed_bps: speed,
                            state: Some("postprocessing".into()),
                            ts_ms: now_ms(),
                        });
                    }
                }
                Ok(msg) if msg.get("id").and_then(Value::as_str) == Some(req.job_id.as_str()) => {
                    drop(stdin);
                    let _ = child.wait();
                    // Everything in place counts, even when a stop came just too late.
                    if cancel.load(Ordering::Acquire) && msg["result"].is_null() {
                        return ArchiveOutcome::Canceled;
                    }
                    if let Some(err) = msg.get("error").filter(|v| !v.is_null()) {
                        let code = err["code"].as_str().unwrap_or("ARCHIVE_FAILED");
                        let message = err["message"].as_str().unwrap_or("archive extraction failed").to_string();
                        return match code {
                            "ARCHIVE_PASSWORD_REQUIRED" => ArchiveOutcome::NeedsPassword {
                                wrong_password: false,
                                message,
                            },
                            "ARCHIVE_WRONG_PASSWORD" => ArchiveOutcome::NeedsPassword {
                                wrong_password: true,
                                message,
                            },
                            "ARCHIVE_NO_SPACE" => ArchiveOutcome::NoSpace(message),
                            _ => ArchiveOutcome::Failed(message),
                        };
                    }
                    if let Some(res) = msg.get("result").filter(|v| !v.is_null()) {
                        let files = res["files"].as_u64().unwrap_or(0);
                        let bytes = res["bytes"].as_u64().unwrap_or(last_bytes);
                        let sentinel_path = res["sentinel_path"].as_str().map(String::from);
                        return ArchiveOutcome::Completed {
                            output_directory: req.output_directory.clone(),
                            files,
                            bytes,
                            sentinel_path,
                        };
                    }
                    return ArchiveOutcome::Failed("archive-worker returned empty response".into());
                }
                Ok(_) => {}
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    // Staging byte-delta stall watchdog: also check staging directory growth.
                    let staging_now = staging::bytes(&clean_out, &req.job_id);
                    if staging_now > last_staging_bytes {
                        last_staging_bytes = staging_now;
                        last_progress_at = Instant::now();
                    }
                    if last_progress_at.elapsed() >= stall_timeout {
                        let cancel_req = json!({
                            "jsonrpc": "2.0",
                            "id": format!("stall-{}", req.job_id),
                            "method": "cancel",
                            "params": { "job_id": req.job_id },
                        });
                        let _ = writeln!(stdin, "{cancel_req}").and_then(|()| stdin.flush());
                        std::thread::sleep(Duration::from_millis(500));
                        let _ = child.kill();
                        let _ = child.wait();
                        return ArchiveOutcome::Stalled(format!(
                            "archive extraction stalled for >{:?} with zero byte progress",
                            stall_timeout
                        ));
                    }
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    let _ = child.wait();
                    if cancel.load(Ordering::Acquire) {
                        return ArchiveOutcome::Canceled;
                    }
                    return ArchiveOutcome::Failed("archive-worker exited without response".into());
                }
            }
        }
    }
}

#[cfg(test)]
pub(crate) mod jobs_tests;
#[cfg(test)]
mod ownership_tests;
#[cfg(test)]
mod stop_tests;

#[cfg(test)]
mod tests {
    use super::*;
    use crate::control_plane::events::ControlPlaneEventHub;
    use rusqlite::Connection;
    use std::sync::atomic::AtomicU64;

    const SCHEMA_SQL: &str = include_str!("../../../../../engine/schema.sql");
    static SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_dir(name: &str) -> PathBuf {
        let base = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../target/tmp-archive-tests");
        let dir = base.join(format!(
            "mossdl-archive-{name}-{}-{}",
            std::process::id(),
            SEQ.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn open_store(dir: &Path) -> Arc<RustTaskStore> {
        let db = dir.join("downloads.sqlite3");
        let conn = Connection::open(&db).unwrap();
        conn.execute_batch(SCHEMA_SQL).unwrap();
        conn.pragma_update(None, "user_version", 8_i64).unwrap();
        drop(conn);
        Arc::new(RustTaskStore::open(&db).unwrap())
    }

    fn archive_worker_bin() -> PathBuf {
        let exe = format!("archive-worker{}", std::env::consts::EXE_SUFFIX);
        let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        for rel in [
            format!("../../target/debug/{exe}"),
            format!("../../target/release/{exe}"),
        ] {
            let p = manifest_dir.join(rel);
            if p.is_file() {
                return p;
            }
        }
        panic!("archive-worker binary not found; run `cargo build -p archive-worker` first");
    }

    /// Build a minimal valid uncompressed (stored) ZIP file containing one entry `hello.txt`.
    fn write_stored_zip(path: &Path, entry_name: &str, data: &[u8]) {
        let mut out = Vec::new();
        let name = entry_name.as_bytes();
        // CRC-32 (IEEE)
        let mut crc = 0xFFFF_FFFF_u32;
        for &b in data {
            crc ^= u32::from(b);
            for _ in 0..8 {
                crc = if crc & 1 != 0 {
                    (crc >> 1) ^ 0xEDB8_8320
                } else {
                    crc >> 1
                };
            }
        }
        crc = !crc;

        // Local file header
        out.extend_from_slice(&0x0403_4b50_u32.to_le_bytes());
        out.extend_from_slice(&20u16.to_le_bytes()); // version needed
        out.extend_from_slice(&0u16.to_le_bytes()); // flags
        out.extend_from_slice(&0u16.to_le_bytes()); // method = store
        out.extend_from_slice(&0u16.to_le_bytes()); // mod time
        out.extend_from_slice(&0u16.to_le_bytes()); // mod date
        out.extend_from_slice(&crc.to_le_bytes());
        out.extend_from_slice(&(data.len() as u32).to_le_bytes());
        out.extend_from_slice(&(data.len() as u32).to_le_bytes());
        out.extend_from_slice(&(name.len() as u16).to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes()); // extra len
        out.extend_from_slice(name);
        out.extend_from_slice(data);

        let cd_offset = out.len() as u32;
        // Central directory header
        out.extend_from_slice(&0x0201_4b50_u32.to_le_bytes());
        out.extend_from_slice(&20u16.to_le_bytes());
        out.extend_from_slice(&20u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&crc.to_le_bytes());
        out.extend_from_slice(&(data.len() as u32).to_le_bytes());
        out.extend_from_slice(&(data.len() as u32).to_le_bytes());
        out.extend_from_slice(&(name.len() as u16).to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&0u32.to_le_bytes());
        out.extend_from_slice(&0u32.to_le_bytes()); // local header offset
        out.extend_from_slice(name);

        let cd_size = (out.len() as u32) - cd_offset;
        // End of central directory
        out.extend_from_slice(&0x0605_4b50_u32.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&1u16.to_le_bytes());
        out.extend_from_slice(&1u16.to_le_bytes());
        out.extend_from_slice(&cd_size.to_le_bytes());
        out.extend_from_slice(&cd_offset.to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes());

        fs::write(path, out).unwrap();
    }

    #[test]
    fn handle_probe_and_boot_sentinel_reconciliation() {
        let dir = temp_dir("unit");
        let store = open_store(&dir);

        // 1. Named as `archive-worker` writes it, or a finished extraction is never recognised.
        assert!(completion_sentinel_path(&dir, "arc-t-1").ends_with(".transfer-archive-complete-arc_t_1"));

        // 2. Windows handle-release probe succeeds on unlocked file.
        let p1 = dir.join("release.rar");
        fs::write(&p1, b"rar1").unwrap();
        assert!(wait_for_handle_release(&p1, Duration::from_secs(1)).is_ok());

        // 3. Boot sentinel reconciliation.
        let out_ok = dir.join("out-ok");
        let out_bad = dir.join("out-bad");
        fs::create_dir_all(&out_ok).unwrap();
        fs::create_dir_all(&out_bad).unwrap();
        fs::write(completion_sentinel_path(&out_ok, "arc-ok"), b"done").unwrap();

        store
            .with_conn(|conn| {
                conn.execute(
                    "INSERT INTO archive_jobs (id, input_path, output_directory, policy_json, state, created_at, updated_at)
                     VALUES ('arc-ok', 'a.zip', ?1, '{}', 'extracting', 1.0, 1.0)",
                    params![out_ok.to_string_lossy()],
                )
                .unwrap();
                conn.execute(
                    "INSERT INTO archive_jobs (id, input_path, output_directory, policy_json, state, created_at, updated_at)
                     VALUES ('arc-bad', 'b.zip', ?1, '{}', 'extracting', 1.0, 1.0)",
                    params![out_bad.to_string_lossy()],
                )
                .unwrap();
                Ok(())
            })
            .unwrap();

        let (completed, recovered) = ArchiveSupervisor::reconcile_boot_sentinels(&store).unwrap();
        assert_eq!((completed, recovered), (1, 1));
        assert!(!completion_sentinel_path(&out_ok, "arc-ok").exists());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    #[ignore = "requires cargo build -p archive-worker"]
    fn native_archive_supervisor_extracts_zip_without_python() {
        let dir = temp_dir("real-extract");
        let store = open_store(&dir);
        let events = Arc::new(ControlPlaneEventHub::new(Arc::new(|_, _| {})));
        let supervisor = ArchiveSupervisor::new(archive_worker_bin(), Arc::clone(&store), events, None);

        let zip_path = dir.join("sample.zip");
        let out_dir = dir.join("extracted");
        let payload = b"MossDL pure-Rust ArchiveSupervisor Step 6A payload!";
        write_stored_zip(&zip_path, "hello.txt", payload);

        let req = ArchiveJobRequest {
            job_id: "step6a-job-1".into(),
            task_id: None,
            input_path: zip_path.clone(),
            output_directory: out_dir.clone(),
            delete_after_extract: true,
            stall_timeout: Duration::from_secs(30),
            cancel: Arc::default(),
            ..Default::default()
        };
        let outcome = supervisor.extract_archive(&req);
        supervisor.settle(&req, &outcome);
        match outcome {
            ArchiveOutcome::Completed { files, bytes, .. } => {
                assert_eq!(files, 1);
                assert_eq!(bytes, payload.len() as u64);
            }
            other => panic!("expected Completed, got {other:?}"),
        }
        assert_eq!(fs::read(out_dir.join("hello.txt")).unwrap(), payload);
        assert!(!zip_path.exists(), "delete_after_extract should remove source zip");

        let state: String = store
            .with_conn(|c| {
                c.query_row("SELECT state FROM archive_jobs WHERE id='step6a-job-1'", [], |r| r.get(0))
                    .map_err(|e| e.to_string())
            })
            .unwrap();
        assert_eq!(state, "completed");

        let _ = fs::remove_dir_all(&dir);
    }
}
