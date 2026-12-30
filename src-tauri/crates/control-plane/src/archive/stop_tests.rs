//! A worker that does not listen, and what a crash leaves.
use super::*;
use crate::control_plane::events::ControlPlaneEventHub;
use rusqlite::Connection;

fn store(name: &str) -> (Arc<RustTaskStore>, PathBuf) {
    let dir = std::env::temp_dir().join(format!("mossdl-archive-stop-{name}-{}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    let db = dir.join("downloads.sqlite3");
    let conn = Connection::open(&db).unwrap();
    conn.execute_batch(include_str!("../../../../../engine/schema.sql")).unwrap();
    conn.pragma_update(None, "user_version", 8_i64).unwrap();
    (Arc::new(RustTaskStore::open(&db).unwrap()), dir)
}

/// Writes to the staging folder and then only sleeps.
fn deaf_worker(dir: &Path, staging: &Path) -> PathBuf {
    let staging = staging.display();
    let (name, text) = if cfg!(windows) {
        ("deaf.cmd", format!("@mkdir \"{staging}\"\r\n@echo x> \"{staging}\\half.bin\"\r\n@ping -n 60 127.0.0.1 >nul\r\n"))
    } else {
        ("deaf.sh", format!("#!/bin/sh\nmkdir -p '{staging}'\necho x > '{staging}/half.bin'\nexec sleep 60\n"))
    };
    let path = dir.join(name);
    fs::write(&path, text).unwrap();
    #[cfg(unix)]
    fs::set_permissions(&path, std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
    path
}

#[test]
fn a_worker_that_ignores_cancel_is_ended_and_its_files_go() {
    let (store, dir) = store("deaf");
    let staging = dir.join(".transfer-archive-staging-arc_t_1");
    let worker = deaf_worker(&dir, &staging);
    let input = dir.join("a.zip");
    fs::write(&input, b"zip").unwrap();
    let cancel: Arc<AtomicBool> = Arc::default();
    let request = ArchiveJobRequest {
        job_id: "arc-t-1".into(),
        task_id: None,
        input_path: input.clone(),
        output_directory: dir.join("out"),
        delete_after_extract: true,
        stall_timeout: Duration::from_secs(60),
        cancel: Arc::clone(&cancel),
            ..Default::default()
        };
    let events = Arc::new(ControlPlaneEventHub::new(Arc::new(|_, _| {})));
    let supervisor = ArchiveSupervisor::new(worker, Arc::clone(&store), events, None);
    let run = std::thread::spawn(move || supervisor.extract_archive(&request));
    let started = Instant::now();
    while !staging.join("half.bin").exists() {
        assert!(started.elapsed() < Duration::from_secs(10), "the worker did not start");
        std::thread::sleep(Duration::from_millis(10));
    }
    cancel.store(true, Ordering::Release);
    let asked = Instant::now();
    assert_eq!(run.join().unwrap(), ArchiveOutcome::Canceled);
    assert!(asked.elapsed() < Duration::from_secs(6), "took {:?}", asked.elapsed());
    assert!(!staging.exists() && !dir.join("out").exists(), "unfinished files stayed");
    assert!(input.is_file(), "the archive is gone");
    drop(store);
    let _ = fs::remove_dir_all(dir);
}

#[test]
fn after_a_crash_the_engine_goes_on_and_no_unfinished_files_stay() {
    let (store, dir) = store("crash");
    let staging = |id: &str| dir.join(format!(".transfer-archive-staging-arc_{id}_1"));
    store
        .with_conn(|conn| {
            for (id, context) in [("again", r#"{"unpack_pending":true}"#), ("lost", "{}"), ("ready", r#"{"unpack_pending":true}"#)] {
                fs::create_dir_all(staging(id)).unwrap();
                let out = dir.join(id);
                fs::create_dir_all(&out).unwrap();
                fs::write(out.join("mine.txt"), b"x").unwrap();
                conn.execute(
                    "INSERT INTO tasks (id, source_url, destination, state, browser_context_json, created_at, updated_at)
                     VALUES (?1, 'http://a/' || ?1, ?2, 'completed', ?3, 1.0, 1.0)",
                    params![id, dir.to_string_lossy(), context],
                )
                .unwrap();
                conn.execute(
                    "INSERT INTO archive_jobs (id, task_id, input_path, output_directory, policy_json, state, created_at, updated_at)
                     VALUES ('arc-' || ?1 || '-1', ?1, 'a.zip', ?2, '{}', 'extracting', 1.0, 1.0)",
                    params![id, out.to_string_lossy()],
                )
                .unwrap();
            }
            Ok(())
        })
        .unwrap();
    fs::write(dir.join("ready/.transfer-archive-complete-arc_ready_1"), b"done").unwrap();

    assert_eq!(ArchiveSupervisor::reconcile_boot_sentinels(&store).unwrap(), (1, 2));
    let jobs: Vec<(String, String)> = store
        .with_conn(|conn| {
            let mut rows = conn.prepare("SELECT id, state FROM archive_jobs ORDER BY id").unwrap();
            let all = rows.query_map([], |r| Ok((r.get(0)?, r.get(1)?))).unwrap().map(Result::unwrap).collect();
            Ok(all)
        })
        .unwrap();
    assert_eq!(jobs, [("arc-lost-1".into(), "failed".into()), ("arc-ready-1".into(), "completed".into())]);
    assert_eq!(store.pending_unpacks().unwrap(), ["again"]);
    assert!(!staging("again").exists() && !staging("lost").exists());
    assert!(["again", "lost", "ready"].iter().all(|id| dir.join(id).join("mine.txt").is_file()));
    drop(store);
    let _ = fs::remove_dir_all(dir);
}
