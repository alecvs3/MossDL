//! What the Rust side does for downloads the Python engine was running when it stopped.
use super::*;

const NOT_NATIVE: &str = "(backend IS NULL OR backend != 'rust-direct')";

impl RustTaskStore {
    /// Pause everything a dead engine was working on, so nothing shows as active with nobody behind it.
    /// Call only when no engine process is alive. Returns how many downloads were paused.
    pub fn pause_engine_tasks(&self) -> Result<usize, String> {
        let mut conn = self.conn.lock().map_err(|_| "store mutex poisoned")?;
        let tx = conn.transaction().map_err(|e| e.to_string())?;
        let paused = tx
            .execute(
                &format!(
                    "UPDATE tasks SET state='paused', error=NULL, recovery_reason='engine_restart',
                         paused_reason='The download engine stopped unexpectedly; press Resume to continue',
                         speed_bytes_per_second=0, eta_seconds=NULL, lease_id=NULL, heartbeat_at=NULL,
                         revision=revision+1, updated_at=?1
                     WHERE {NOT_NATIVE} AND state IN
                         ('queued','pending_probe','resolving','preflight','downloading','verifying','postprocessing','retrying')"
                ),
                [now_secs()],
            )
            .map_err(|e| format!("pause engine tasks: {e}"))?;
        tx.execute("UPDATE transfer_leases SET released_at=?1 WHERE released_at IS NULL", [now_secs()])
            .map_err(|e| format!("release leases: {e}"))?;
        tx.commit().map_err(|e| e.to_string())?;
        if paused > 0 {
            self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        }
        Ok(paused)
    }

    /// Fail extractions that died with the engine; a new engine would pick them up, but none is running.
    pub fn fail_engine_archive_jobs(&self) -> Result<usize, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned")?;
        conn.execute(
            "UPDATE archive_jobs SET state='failed', recovery_reason='engine_restart', revision=revision+1, updated_at=?1,
                 error=COALESCE(error, 'The download engine stopped unexpectedly; retry extraction to continue')
             WHERE state IN ('running','verifying','extracting','cleanup_pending')",
            [now_secs()],
        )
        .map_err(|e| format!("fail engine archive jobs: {e}"))
    }

    pub fn acknowledge_events(&self, ids: &[i64]) -> Result<(), String> {
        let mut conn = self.conn.lock().map_err(|_| "store mutex poisoned")?;
        let tx = conn.transaction().map_err(|e| e.to_string())?;
        for id in ids {
            tx.execute("UPDATE event_outbox SET published_at=?1 WHERE id=?2 AND published_at IS NULL", params![now_secs(), id])
                .map_err(|e| format!("acknowledge event: {e}"))?;
        }
        tx.commit().map_err(|e| e.to_string())
    }
}
