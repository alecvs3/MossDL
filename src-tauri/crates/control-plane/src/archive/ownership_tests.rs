//! Which side goes on with an extraction that a crash interrupted.
use super::*;
use crate::control_plane::router::RustControlPlane;
use rusqlite::Connection;
use std::sync::atomic::AtomicU64;

const ACTIVE: [&str; 4] = ["running", "verifying", "extracting", "cleanup_pending"];

/// A data folder as a crash leaves it: one job per state for each side.
fn crashed(name: &str) -> PathBuf {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    let n = NEXT.fetch_add(1, Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!("mossdl-archive-owner-{name}-{}-{n}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    let db = dir.join("downloads.sqlite3");
    let conn = Connection::open(&db).unwrap();
    conn.execute_batch(include_str!("../../../../../engine/schema.sql")).unwrap();
    conn.pragma_update(None, "user_version", 8_i64).unwrap();
    for state in ACTIVE {
        for id in [format!("py-{state}"), format!("{RUST_JOB_PREFIX}{state}")] {
            conn.execute(
                "INSERT INTO archive_jobs (id, input_path, output_directory, policy_json, state, staging_path, created_at, updated_at)
                 VALUES (?1, 'a.zip', ?2, '{}', ?3, 'old-staging', 1.0, 1.0)",
                params![id, dir.to_string_lossy(), state],
            )
            .unwrap();
        }
    }
    dir
}

fn start(dir: &Path) -> RustControlPlane {
    RustControlPlane::new_with_cnl_port(dir.to_path_buf(), 0, Arc::new(|_, _| {}), Arc::new(|_| {}))
}

fn row(dir: &Path, id: &str) -> (String, Option<String>, Option<String>) {
    Connection::open(dir.join("downloads.sqlite3"))
        .unwrap()
        .query_row("SELECT state, error, staging_path FROM archive_jobs WHERE id=?1", [id], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
        .unwrap()
}

#[test]
fn the_engine_goes_on_with_its_interrupted_extractions_and_rust_settles_its_own() {
    let dir = crashed("legacy");
    fs::write(completion_sentinel_path(&dir, "arc-running"), b"done").unwrap();
    let cp = start(&dir);
    cp.set_archive_worker(dir.join("archive-worker"));
    let (tx, rx) = mpsc::channel();
    cp.set_engine_caller(Arc::new(move |method, _| {
        let _ = tx.send(method.to_owned());
        Ok(json!({}))
    }));

    for state in ACTIVE {
        assert_eq!(row(&dir, &format!("py-{state}")), ("queued".into(), None, None), "{state}");
        let own = row(&dir, &format!("arc-{state}")).0;
        assert_eq!(own, if state == "running" { "completed" } else { "failed" }, "{state}");
    }
    assert_eq!(rx.recv_timeout(Duration::from_secs(5)).unwrap(), "engine_background_work", "nothing woke the engine");
    drop(cp);
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn the_engine_sleeps_on_when_no_extraction_was_interrupted() {
    let dir = crashed("idle");
    Connection::open(dir.join("downloads.sqlite3")).unwrap()
        .execute("UPDATE archive_jobs SET state='completed'", []).unwrap();
    let cp = start(&dir);
    let (tx, rx) = mpsc::channel();
    cp.set_engine_caller(Arc::new(move |method, _| {
        let _ = tx.send(method.to_owned());
        Ok(json!({}))
    }));
    assert!(rx.recv_timeout(Duration::from_millis(300)).is_err());
    drop(cp);
    let _ = fs::remove_dir_all(&dir);
}
