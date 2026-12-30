//! Startup crash-recovery, disk reconciliation, and optional clear-on-startup
//! for the Native Rust Control Plane.
//!
//! Runs once on boot while the Rust Control Plane owns `engine.lock`, before
//! the first `ui_snapshot` is served, so interrupted tasks never appear stuck
//! in active states and missing `.part` files never show phantom progress.

use super::router::safe_join_rel;
use crate::archive::RUST_JOB_SQL;
use rusqlite::{params, Connection};
use serde_json::Value;
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

const INTERRUPTED_STATES: &[&str] = &[
    "queued",
    "pending_probe",
    "resolving",
    "preflight",
    "downloading",
    "verifying",
    "postprocessing",
    "retrying",
];

/// Names MossDL writes itself. Browsers own `.crdownload`; `.tmp` and `.meta` are anyone's.
pub(crate) const PARTIAL_SUFFIXES: &[&str] = &[
    ".part",
    ".part.ranges.json",
    ".part.ranges.json.tmp",
    ".ranges.json",
    ".ranges.json.tmp",
];

const STRAY_TEMP_SUFFIXES: &[&str] = &[".part.ranges.json.tmp", ".ranges.json.tmp"];

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct StartupRecoveryReport {
    pub released_leases: usize,
    pub cleared_tasks: usize,
    pub removed_partial_files: usize,
    pub paused_interrupted: usize,
    pub reset_missing_partials: usize,
    pub cleaned_needs_user: usize,
    pub cleaned_stray_temps: usize,
    pub requeued_archives: usize,
}

impl StartupRecoveryReport {
    pub fn any_db_mutations(&self) -> bool {
        self.released_leases > 0
            || self.cleared_tasks > 0
            || self.paused_interrupted > 0
            || self.reset_missing_partials > 0
            || self.cleaned_needs_user > 0
            || self.requeued_archives > 0
    }
}

struct TaskBootRow {
    id: String,
    source_url: String,
    destination: String,
    display_name: Option<String>,
    state: String,
    completed_bytes: i64,
    paused_reason: Option<String>,
    resolved_json: String,
    user_challenge_json: String,
    folder_path: Option<String>,
}

/// Run boot recovery on an already-locked SQLite connection.
pub fn recover_on_startup(
    conn: &mut Connection,
    clear_on_startup: bool,
) -> Result<StartupRecoveryReport, String> {
    let mut report = StartupRecoveryReport::default();
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);

    let tx = conn
        .transaction()
        .map_err(|e| format!("startup recovery begin tx failed: {e}"))?;

    // 1. Release any orphaned worker leases left behind by a previous process.
    report.released_leases = tx
        .execute(
            "UPDATE tasks SET lease_id=NULL, heartbeat_at=NULL WHERE lease_id IS NOT NULL",
            [],
        )
        .map_err(|e| format!("release leases failed: {e}"))?;

    // Snapshot tasks once for inspection.
    let rows = load_task_boot_rows(&tx)?;

    // 2. Opt-in: clear all downloads on startup (and delete incomplete .part files,
    //    never touching completed destination files).
    if clear_on_startup {
        for row in &rows {
            if row.state != "completed" {
                let candidates = candidate_file_paths(row);
                report.removed_partial_files += remove_partial_sidecars(&candidates);
            }
            tx.execute(
                "DELETE FROM archive_jobs WHERE task_id=?1 AND state IN ('queued','running','verifying','extracting','cleanup_pending','needs_user')",
                [&row.id],
            )
            .map_err(|e| e.to_string())?;
            tx.execute("DELETE FROM event_outbox WHERE task_id=?1", [&row.id])
                .map_err(|e| e.to_string())?;
            tx.execute("DELETE FROM captcha_challenges WHERE task_id=?1", [&row.id])
                .map_err(|e| e.to_string())?;
            tx.execute(
                "DELETE FROM resolution_cache WHERE source_url=?1",
                [&row.source_url],
            )
            .map_err(|e| e.to_string())?;
            report.cleared_tasks += tx
                .execute("DELETE FROM tasks WHERE id=?1", [&row.id])
                .map_err(|e| e.to_string())?;
        }
        tx.commit()
            .map_err(|e| format!("startup recovery commit failed: {e}"))?;
        return Ok(report);
    }

    // 3. Normal boot: normalize interrupted active tasks, clear stale challenge flags,
    //    reconcile missing `.part` files on disk, and remove stray `.ranges.json.tmp` files.
    for row in &rows {
        let candidates = candidate_file_paths(row);
        if row.state != "completed" && !candidates.is_empty() {
            report.cleaned_stray_temps += remove_stray_temps(&candidates);
        }

        if INTERRUPTED_STATES.contains(&row.state.as_str()) {
            let has_partial = has_any_partial_or_final_on_disk(&candidates);
            let mut completed_bytes = row.completed_bytes;
            let reason = if completed_bytes > 0 && !candidates.is_empty() && !has_partial {
                completed_bytes = 0;
                report.reset_missing_partials += 1;
                "Partial file missing on disk; press Resume to restart".to_string()
            } else if completed_bytes == 0 && !has_partial {
                row.paused_reason.clone().unwrap_or_else(|| {
                    "Interrupted before download started; press Resume to retry".to_string()
                })
            } else {
                row.paused_reason.clone().unwrap_or_else(|| {
                    "Paused when MossDL closed; press Resume to continue".to_string()
                })
            };

            tx.execute(
                "UPDATE tasks
                 SET state='paused', error=NULL, paused_reason=?1, recovery_reason='application_restart',
                     completed_bytes=?2, speed_bytes_per_second=0, eta_seconds=NULL,
                     revision=revision+1, updated_at=?3
                 WHERE id=?4",
                params![reason, completed_bytes, now, row.id],
            )
            .map_err(|e| format!("pause interrupted task {} failed: {e}", row.id))?;
            report.paused_interrupted += 1;
        } else if row.state == "needs_user" {
            if let Some(cleaned) = clear_ephemeral_challenge_flags(&row.user_challenge_json) {
                tx.execute(
                    "UPDATE tasks SET user_challenge_json=?1, revision=revision+1, updated_at=?2 WHERE id=?3",
                    params![cleaned, now, row.id],
                )
                .map_err(|e| format!("clean needs_user task {} failed: {e}", row.id))?;
                report.cleaned_needs_user += 1;
            }
        } else if row.state == "paused" && row.completed_bytes > 0 && !candidates.is_empty() {
            if !has_any_partial_or_final_on_disk(&candidates) {
                tx.execute(
                    "UPDATE tasks
                     SET completed_bytes=0,
                         paused_reason='Partial file missing on disk; press Resume to restart',
                         revision=revision+1, updated_at=?1
                     WHERE id=?2",
                    params![now, row.id],
                )
                .map_err(|e| format!("reconcile missing partial {} failed: {e}", row.id))?;
                report.reset_missing_partials += 1;
            }
        }
    }

    // 3b. The Python engine goes on with the extractions a crash interrupted, as after its own restart
    //     (engine/db.py `recover_archive_jobs`). Rust's own are settled in `ArchiveSupervisor`.
    report.requeued_archives = tx
        .execute(
            &format!(
                "UPDATE archive_jobs
                 SET state='queued', staging_path=NULL, recovery_reason='application_restart',
                     revision=revision+1, updated_at=?1
                 WHERE state IN ('running', 'verifying', 'extracting', 'cleanup_pending') AND NOT ({RUST_JOB_SQL})"
            ),
            params![now],
        )
        .map_err(|e| format!("requeue interrupted extractions failed: {e}"))?;

    tx.commit()
        .map_err(|e| format!("startup recovery commit failed: {e}"))?;
    Ok(report)
}

fn load_task_boot_rows(conn: &Connection) -> Result<Vec<TaskBootRow>, String> {
    let mut stmt = conn
        .prepare(
            "SELECT id, source_url, destination, display_name, state, completed_bytes,
                    paused_reason, resolved_json, user_challenge_json, folder_path
             FROM tasks",
        )
        .map_err(|e| format!("query tasks for recovery failed: {e}"))?;
    let rows = stmt
        .query_map([], |r| {
            Ok(TaskBootRow {
                id: r.get(0)?,
                source_url: r.get(1)?,
                destination: r.get(2)?,
                display_name: r.get(3)?,
                state: r.get(4)?,
                completed_bytes: r.get::<_, Option<i64>>(5)?.unwrap_or(0),
                paused_reason: r.get(6)?,
                resolved_json: r.get::<_, Option<String>>(7)?.unwrap_or_default(),
                user_challenge_json: r.get::<_, Option<String>>(8)?.unwrap_or_default(),
                folder_path: r.get(9)?,
            })
        })
        .map_err(|e| format!("iterate tasks for recovery failed: {e}"))?;
    rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())
}

fn candidate_file_paths(row: &TaskBootRow) -> Vec<PathBuf> {
    let mut bases: Vec<PathBuf> = Vec::new();
    if !row.destination.trim().is_empty() {
        bases.push(PathBuf::from(&row.destination));
    }
    if let Some(fp) = row.folder_path.as_deref().filter(|s| !s.trim().is_empty()) {
        let p = PathBuf::from(fp);
        if !bases.contains(&p) {
            bases.push(p);
        }
    }

    let mut out: HashSet<PathBuf> = HashSet::new();
    if let Ok(Value::Array(items)) = serde_json::from_str::<Value>(&row.resolved_json) {
        for item in items {
            let rel = item
                .get("relative_path")
                .and_then(Value::as_str)
                .filter(|s| !s.trim().is_empty());
            let name = item
                .get("display_name")
                .or_else(|| item.get("filename"))
                .and_then(Value::as_str)
                .filter(|s| !s.trim().is_empty());
            for base in &bases {
                // Names come from web pages: never follow one out of the download folder.
                if let Some(folder) = rel.and_then(|r| safe_join_rel(base, r)) {
                    out.extend(name.and_then(|n| safe_join_rel(&folder, n)));
                    out.insert(folder);
                }
                out.extend(name.and_then(|n| safe_join_rel(base, n)));
            }
        }
    }
    if let Some(name) = row.display_name.as_deref().filter(|s| !s.trim().is_empty()) {
        for base in &bases {
            out.extend(safe_join_rel(base, name));
        }
    }
    out.into_iter().collect()
}

fn append_suffix(path: &Path, suffix: &str) -> Option<PathBuf> {
    let name = path.file_name()?.to_string_lossy();
    Some(path.with_file_name(format!("{name}{suffix}")))
}

fn has_any_partial_or_final_on_disk(candidates: &[PathBuf]) -> bool {
    for path in candidates {
        if path.is_file() {
            return true;
        }
        for suffix in PARTIAL_SUFFIXES {
            if let Some(sidecar) = append_suffix(path, suffix) {
                if sidecar.is_file() {
                    return true;
                }
            }
        }
    }
    false
}

fn remove_partial_sidecars(candidates: &[PathBuf]) -> usize {
    let mut removed = 0usize;
    let mut seen: HashSet<PathBuf> = HashSet::new();
    for path in candidates {
        for suffix in PARTIAL_SUFFIXES {
            if let Some(sidecar) = append_suffix(path, suffix) {
                if seen.insert(sidecar.clone()) && sidecar.is_file() && fs::remove_file(&sidecar).is_ok() {
                    removed += 1;
                }
            }
        }
    }
    removed
}

fn remove_stray_temps(candidates: &[PathBuf]) -> usize {
    let mut removed = 0usize;
    let mut seen: HashSet<PathBuf> = HashSet::new();
    for path in candidates {
        for suffix in STRAY_TEMP_SUFFIXES {
            if let Some(sidecar) = append_suffix(path, suffix) {
                if seen.insert(sidecar.clone()) && sidecar.is_file() && fs::remove_file(&sidecar).is_ok() {
                    removed += 1;
                }
            }
        }
    }
    removed
}

fn clear_ephemeral_challenge_flags(raw: &str) -> Option<String> {
    let mut val: Value = serde_json::from_str(raw).ok()?;
    let obj = val.as_object_mut()?;
    let mut changed = false;
    for flag in ["solver_active", "provider_resume", "verifying"] {
        if obj.get(flag).and_then(Value::as_bool) == Some(true) {
            obj.insert(flag.to_string(), Value::Bool(false));
            changed = true;
        }
    }
    if changed {
        serde_json::to_string(&val).ok()
    } else {
        None
    }
}
