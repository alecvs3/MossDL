//! Extractions of this side that a crash interrupted.

use super::{clean_windows_path, completion_sentinel_path, now_secs, staging, ArchiveSupervisor, RUST_JOB_SQL};
use crate::control_plane::store::RustTaskStore;
use rusqlite::params;
use std::fs;
use std::path::PathBuf;

struct Interrupted {
    id: String,
    output: PathBuf,
    task_id: Option<String>,
    /// The engine is asked to unpack it again (`unpack_pending`).
    goes_on: bool,
    /// The person asked for this extraction; see `jobs.rs`.
    asked_for: bool,
}

fn interrupted(store: &RustTaskStore) -> Result<Vec<Interrupted>, String> {
    store.with_conn(|conn| {
        let mut rows = conn
            .prepare(&format!(
                "SELECT j.id, j.output_directory, j.task_id,
                        coalesce(json_extract(t.browser_context_json, '$.unpack_pending'), 0) AND t.state='completed',
                        j.package_key IS NOT NULL
                 FROM (SELECT * FROM archive_jobs WHERE {RUST_JOB_SQL}
                         AND state IN ('running', 'verifying', 'extracting', 'cleanup_pending')) j
                 LEFT JOIN tasks t ON t.id = j.task_id"
            ))
            .map_err(|e| e.to_string())?;
        let found = rows
            .query_map([], |r| {
                Ok(Interrupted {
                    id: r.get(0)?,
                    output: PathBuf::from(r.get::<_, String>(1)?),
                    task_id: r.get(2)?,
                    goes_on: r.get::<_, Option<bool>>(3)?.unwrap_or(false),
                    asked_for: r.get(4)?,
                })
            })
            .map_err(|e| e.to_string())?;
        found.collect::<Result<_, _>>().map_err(|e| e.to_string())
    })
}

impl ArchiveSupervisor {
    /// Settles them at the start: complete when the worker's marker says so, else its unfinished files go
    /// and the engine unpacks again, or the job failed when nobody will. Returns (complete, others).
    pub fn reconcile_boot_sentinels(store: &RustTaskStore) -> Result<(usize, usize), String> {
        let (mut completed, mut others) = (0, 0);
        for job in interrupted(store)? {
            let sentinel = completion_sentinel_path(&job.output, &job.id);
            let sql = if sentinel.is_file() {
                let _ = fs::remove_file(&sentinel);
                if let Some(task) = &job.task_id {
                    store.clear_unpack(task)?;
                }
                completed += 1;
                "UPDATE archive_jobs SET state='completed', error=NULL, recovery_reason='sentinel_verified',
                        revision=revision+1, updated_at=?1 WHERE id=?2"
            } else {
                if let Err(error) = staging::remove(&clean_windows_path(&job.output), &job.id) {
                    eprintln!("[ARCHIVE_STAGING_LEFT] job={} {error}", job.id);
                }
                others += 1;
                if job.asked_for {
                    // `Jobs::resume` runs it again.
                    "UPDATE archive_jobs SET state='queued', staging_path=NULL, recovery_reason='application_restart',
                            revision=revision+1, updated_at=?1 WHERE id=?2"
                } else if job.goes_on {
                    // `RustDirectTransferHost::resume_unpacking` asks the engine, which makes its own job.
                    "DELETE FROM archive_jobs WHERE id=?2 AND ?1 > 0"
                } else {
                    "UPDATE archive_jobs SET state='failed', error='Extraction interrupted when MossDL closed',
                            recovery_reason='application_restart', revision=revision+1, updated_at=?1 WHERE id=?2"
                }
            };
            store.with_conn(|conn| conn.execute(sql, params![now_secs(), job.id]).map(drop).map_err(|e| e.to_string()))?;
        }
        Ok((completed, others))
    }
}
