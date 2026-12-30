//! What the Rust side does for downloads the Python engine was running when it stopped.
use super::*;

/// How long a waiting download counts as about to start: between two steps, or in a short retry delay.
const STARTING_SECS: f64 = 90.0;
/// The longest a browser check on a download that needs the user can still be under way.
const CHECK_SECS: f64 = 300.0;

const NOT_NATIVE: &str =
    "(backend IS NULL OR backend != 'rust-direct') AND (lease_id IS NULL OR lease_id NOT LIKE 'rust:%')";

impl RustTaskStore {
    /// What a running engine is doing that a restart would interrupt, or None. A download that is only
    /// parked (paused, held in a queue, waiting for the user) does not count, nor does one Rust runs itself.
    /// A state this list does not know counts as work.
    pub fn engine_work(&self) -> Result<Option<String>, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned")?;
        conn.query_row(
            "SELECT 'download ' || id || ' is ' || state FROM tasks
               WHERE state NOT IN ('completed','canceled','failed','paused','needs_user','queued','pending_probe')
                 AND NOT (state IN ('downloading','resolving') AND backend IS 'rust-direct')
                 AND (lease_id IS NULL OR lease_id NOT LIKE 'rust:%')
             UNION ALL
             SELECT 'download ' || id || ' is about to start' FROM tasks
               WHERE state IN ('queued','pending_probe') AND updated_at > ?1 - ?2
                 AND (lease_id IS NULL OR lease_id NOT LIKE 'rust:%')
             UNION ALL
             SELECT 'download ' || id || ' is being verified' FROM tasks
               WHERE state = 'needs_user' AND updated_at > ?1 - ?3
                 AND CASE WHEN json_valid(user_challenge_json) THEN
                       COALESCE(json_extract(user_challenge_json, '$.solver_active'), 0)
                       OR COALESCE(json_extract(user_challenge_json, '$.verifying'), 0) ELSE 0 END
             UNION ALL
             SELECT 'CAPTCHA ' || id || ' is ' || status FROM captcha_challenges
               WHERE status IN ('pending','solving','verifying') AND expires_at > ?1
             UNION ALL
             SELECT 'extraction ' || id || ' is ' || state FROM archive_jobs
               WHERE state NOT IN ('completed','canceled','failed','needs_user','queued')
             LIMIT 1",
            params![now_secs(), STARTING_SECS, CHECK_SECS],
            |r| r.get(0),
        )
        .optional()
        .map_err(|e| format!("engine work: {e}"))
    }

    /// Pause everything a dead engine was working on, so nothing shows as active with nobody behind it.
    /// Call only when no engine process is alive. Returns how many downloads were paused.
    /// `rust_queue`: Rust starts the queued downloads, except these, which the engine had.
    pub fn pause_engine_tasks(&self, rust_queue: Option<&Vec<String>>) -> Result<usize, String> {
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
                         ('queued','pending_probe','resolving','preflight','downloading','verifying','postprocessing','retrying')
                       AND (?2 IS NULL OR state != 'queued' OR id IN (SELECT value FROM json_each(?2)))"
                ),
                params![now_secs(), rust_queue.map(|ids| json!(ids).to_string())],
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
            &format!(
                "UPDATE archive_jobs SET state='failed', recovery_reason='engine_restart', revision=revision+1, updated_at=?1,
                     error=COALESCE(error, 'The download engine stopped unexpectedly; retry extraction to continue')
                 WHERE state IN ('running','verifying','extracting','cleanup_pending') AND NOT ({})",
                crate::archive::RUST_JOB_SQL
            ),
            [now_secs()],
        )
        .map_err(|e| format!("fail engine archive jobs: {e}"))
    }

    /// Extractions `recover_on_startup` left for the Python engine, which goes on with them when it starts.
    pub fn engine_archives_waiting(&self) -> Result<usize, String> {
        let conn = self.conn.lock().map_err(|_| "store mutex poisoned")?;
        conn.query_row(
            &format!(
                "SELECT COUNT(*) FROM archive_jobs
                 WHERE state='queued' AND recovery_reason='application_restart' AND NOT ({})",
                crate::archive::RUST_JOB_SQL
            ),
            [],
            |r| r.get::<_, i64>(0),
        )
        .map(|n| n as usize)
        .map_err(|e| format!("waiting extractions: {e}"))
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

#[cfg(test)]
mod tests {
    use super::*;

    /// The work found when the database holds just this one row.
    fn work(insert: &str) -> Option<String> {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let n = NEXT.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!("mossdl-engine-work-{}-{n}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let store = RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).unwrap();
        store.conn.lock().unwrap().execute_batch(insert).unwrap();
        let found = store.engine_work().unwrap();
        drop(store);
        let _ = std::fs::remove_dir_all(&dir);
        found
    }

    fn task(state: &str, backend: &str, age_secs: f64, challenge: &str) -> Option<String> {
        let at = now_secs() - age_secs;
        work(&format!(
            "INSERT INTO tasks(id,source_url,destination,state,backend,updated_at,user_challenge_json)
             VALUES ('t','u','tmp','{state}',{backend},{at},'{challenge}')"
        ))
    }

    fn captcha(status: &str, expires_in: f64) -> Option<String> {
        let now = now_secs();
        work(&format!(
            "INSERT INTO captcha_challenges(id,provider_id,captcha_type,status,created_at,expires_at)
             VALUES ('c','p','turnstile','{status}',{now},{})", now + expires_in
        ))
    }

    fn extraction(state: &str) -> Option<String> {
        work(&format!(
            "INSERT INTO archive_jobs(id,input_path,output_directory,policy_json,state,created_at,updated_at)
             VALUES ('a','i','o','{{}}','{state}',0,0)"
        ))
    }

    #[test]
    fn running_downloads_and_extractions_are_work() {
        for state in ["running", "resolving", "preflight", "downloading", "verifying", "postprocessing", "retrying", "brand_new"] {
            assert_eq!(task(state, "NULL", 9999.0, "{}"), Some(format!("download t is {state}")));
        }
        for state in ["running", "extracting", "verifying", "cleanup_pending"] {
            assert!(extraction(state).is_some(), "{state}");
        }
    }

    #[test]
    fn parked_downloads_and_extractions_are_not() {
        for state in ["completed", "canceled", "failed", "paused", "needs_user"] {
            assert_eq!(task(state, "'rust'", 0.0, "{}"), None, "{state}");
        }
        for state in ["queued", "pending_probe"] {
            assert_eq!(task(state, "NULL", 600.0, "{}"), None, "{state}");
            assert!(task(state, "NULL", 5.0, "{}").is_some(), "{state}");
        }
        for state in ["completed", "canceled", "failed", "needs_user", "queued"] {
            assert_eq!(extraction(state), None, "{state}");
        }
        assert_eq!(task("downloading", "'rust-direct'", 0.0, "{}"), None);
    }

    #[test]
    fn a_captcha_counts_only_while_it_is_being_solved() {
        assert_eq!(task("needs_user", "NULL", 5.0, r#"{"url":"https://h.example/f","reason":"free_tier"}"#), None);
        assert_eq!(task("needs_user", "NULL", 5.0, r#"{"solver_active":false,"verifying":false}"#), None);
        assert_eq!(task("needs_user", "NULL", 5.0, "not json"), None);
        assert_eq!(task("needs_user", "NULL", 5.0, r#"{"solver_active":true}"#), Some("download t is being verified".into()));
        assert!(task("needs_user", "NULL", 5.0, r#"{"verifying":true}"#).is_some());
        assert_eq!(task("needs_user", "NULL", 900.0, r#"{"solver_active":true}"#), None);
        for status in ["pending", "solving", "verifying"] {
            assert!(captcha(status, 60.0).is_some(), "{status}");
            assert_eq!(captcha(status, -1.0), None, "{status}");
        }
        for status in ["solved", "expired", "skipped", "failed"] {
            assert_eq!(captcha(status, 60.0), None, "{status}");
        }
    }
}
