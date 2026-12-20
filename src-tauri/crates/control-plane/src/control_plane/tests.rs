use super::lock::{EngineInstanceLock, ENGINE_LOCK_FILENAME};
use super::snapshot::build_ui_snapshot;
use super::store::{RustTaskStore, SchemaStatus, CURRENT_SCHEMA_VERSION};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};

static TEST_SEQ: AtomicU64 = AtomicU64::new(1);

#[path = "direct_tests.rs"]
mod direct_tests;

fn temp_test_dir(label: &str) -> PathBuf {
    let seq = TEST_SEQ.fetch_add(1, Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!(
        "mossdl_cp_test_{label}_{}_{}",
        std::process::id(),
        seq
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).expect("create temp test dir");
    dir
}

/// Exact schema v8 DDL matching `engine/db.py:TaskStore.__init__`.
fn create_v8_db(db_path: &PathBuf) -> Connection {
    let conn = Connection::open(db_path).expect("open sqlite db");
    conn.execute_batch(
        r#"
        PRAGMA journal_mode=WAL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, source_url TEXT NOT NULL, destination TEXT NOT NULL,
          display_name TEXT, password_ref TEXT, provider TEXT, state TEXT NOT NULL,
          size INTEGER, completed_bytes INTEGER NOT NULL DEFAULT 0, error TEXT,
          retry_count INTEGER NOT NULL DEFAULT 0, resolved_json TEXT NOT NULL DEFAULT '[]',
          route_profile_id TEXT, alternates_json TEXT NOT NULL DEFAULT '[]',
          priority INTEGER NOT NULL DEFAULT 0, queue_id TEXT NOT NULL DEFAULT 'default',
          queue_order INTEGER NOT NULL DEFAULT 0, scheduled_at REAL, paused_reason TEXT,
          category TEXT, duplicate_strategy TEXT NOT NULL DEFAULT 'skip',
          source_fingerprint TEXT, finished_at REAL, user_action TEXT,
          user_challenge_json TEXT NOT NULL DEFAULT '{}',
          request_headers_json TEXT NOT NULL DEFAULT '{}', referrer TEXT,
          browser_context_json TEXT NOT NULL DEFAULT '{}',
          selection_json TEXT NOT NULL DEFAULT 'null', account_ref TEXT,
          revision INTEGER NOT NULL DEFAULT 0, lease_id TEXT, heartbeat_at REAL,
          recovery_reason TEXT, integrity_json TEXT NOT NULL DEFAULT '{}',
          folder_path TEXT, speed_bytes_per_second REAL NOT NULL DEFAULT 0,
          average_speed_bytes_per_second REAL NOT NULL DEFAULT 0, eta_seconds REAL,
          backend TEXT, attempt_count INTEGER NOT NULL DEFAULT 0, started_at REAL,
          telemetry_updated_at REAL, integrity_state TEXT NOT NULL DEFAULT 'unverified',
          package_key TEXT, package_part_number INTEGER, package_part_count INTEGER,
          package_leader_id TEXT, stage TEXT, stage_detail_json TEXT NOT NULL DEFAULT '{}',
          stage_entered_at REAL, stage_history_json TEXT NOT NULL DEFAULT '[]',
          created_at REAL NOT NULL DEFAULT 1700000000.0,
          updated_at REAL NOT NULL DEFAULT 1700000000.0
        );
        CREATE TABLE download_history(task_id TEXT PRIMARY KEY, finished_at REAL NOT NULL, record_json TEXT NOT NULL);
        CREATE TABLE queues (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
          paused INTEGER NOT NULL DEFAULT 0, max_active INTEGER, start_hour INTEGER,
          end_hour INTEGER, created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE TABLE archive_jobs (
          id TEXT PRIMARY KEY, task_id TEXT, input_path TEXT NOT NULL,
          output_directory TEXT NOT NULL, format TEXT, password_ref TEXT,
          policy_json TEXT NOT NULL, state TEXT NOT NULL,
          progress_bytes INTEGER NOT NULL DEFAULT 0, error TEXT,
          created_at REAL NOT NULL, updated_at REAL NOT NULL, package_key TEXT,
          operation TEXT NOT NULL DEFAULT 'join_verify',
          part_manifest_json TEXT NOT NULL DEFAULT '[]', expected_size INTEGER,
          observed_size INTEGER, expected_digest TEXT, observed_digest TEXT,
          attempt INTEGER NOT NULL DEFAULT 0, recovery_reason TEXT,
          revision INTEGER NOT NULL DEFAULT 0, staging_path TEXT
        );
        CREATE TABLE settings (
          key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at REAL NOT NULL
        );
        CREATE TABLE link_grabber (
          id TEXT PRIMARY KEY, url TEXT NOT NULL, normalized_url TEXT NOT NULL UNIQUE,
          source TEXT NOT NULL DEFAULT 'clipboard', source_context TEXT,
          state TEXT NOT NULL DEFAULT 'pending', provider_id TEXT, title TEXT,
          error TEXT, selected INTEGER NOT NULL DEFAULT 0,
          created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE TABLE capture_batches (
          batch_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
          protocol_version TEXT NOT NULL, extension_origin TEXT NOT NULL,
          page_origin TEXT NOT NULL, page_url TEXT, session_ref TEXT,
          candidates_json TEXT NOT NULL DEFAULT '[]', state TEXT NOT NULL DEFAULT 'pending',
          acknowledged INTEGER NOT NULL DEFAULT 0,
          imported_task_ids_json TEXT NOT NULL DEFAULT '[]',
          created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE TABLE provider_accounts (
          id TEXT PRIMARY KEY, provider_id TEXT NOT NULL, label TEXT NOT NULL,
          credential_ref TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
          state TEXT NOT NULL DEFAULT 'unknown', expires_at REAL, quota_bytes INTEGER,
          used_bytes INTEGER NOT NULL DEFAULT 0, last_error TEXT, updated_at REAL NOT NULL,
          config_json TEXT NOT NULL DEFAULT '{}', account_type TEXT NOT NULL DEFAULT 'credential',
          last_checked_at REAL, quota_reset_at REAL, health_json TEXT NOT NULL DEFAULT '{}',
          refresh_state TEXT NOT NULL DEFAULT 'unknown', scope_json TEXT NOT NULL DEFAULT '[]',
          quarantine_until REAL, priority INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE route_profiles (
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, endpoint TEXT, credential_ref TEXT,
          region TEXT, healthcheck_url TEXT, enabled INTEGER NOT NULL DEFAULT 1,
          config_json TEXT NOT NULL
        );
        CREATE TABLE bandwidth_profiles (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'global',
          scope_key TEXT, rate_bytes_per_second INTEGER NOT NULL DEFAULT 0,
          windows_json TEXT NOT NULL DEFAULT '[]', enabled INTEGER NOT NULL DEFAULT 1,
          updated_at REAL NOT NULL
        );
        CREATE TABLE notification_sinks (
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, endpoint TEXT NOT NULL,
          credential_ref TEXT, enabled INTEGER NOT NULL DEFAULT 1,
          event_types_json TEXT NOT NULL DEFAULT '[]', updated_at REAL NOT NULL
        );
        CREATE TABLE plugin_health (
          plugin_id TEXT PRIMARY KEY, version TEXT, enabled INTEGER NOT NULL DEFAULT 1,
          quarantined INTEGER NOT NULL DEFAULT 0, failure_count INTEGER NOT NULL DEFAULT 0,
          last_error TEXT, updated_at REAL NOT NULL
        );
        CREATE TABLE provider_health_snapshots (
          provider_id TEXT PRIMARY KEY, success_rate REAL NOT NULL DEFAULT 0,
          total_attempts INTEGER NOT NULL DEFAULT 0, successes INTEGER NOT NULL DEFAULT 0,
          failure_categories_json TEXT NOT NULL DEFAULT '{}', last_known_version TEXT,
          quarantined INTEGER NOT NULL DEFAULT 0, last_error TEXT, checked_at REAL
        );
        CREATE TABLE event_outbox (
          id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL, task_id TEXT,
          payload_json TEXT NOT NULL, dedupe_key TEXT UNIQUE,
          created_at REAL NOT NULL, published_at REAL
        );
        CREATE TABLE captcha_challenges (
          id TEXT PRIMARY KEY, task_id TEXT, provider_id TEXT NOT NULL,
          captcha_type TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
          params_json TEXT NOT NULL DEFAULT '{}', solution_json TEXT, solver_id TEXT,
          error TEXT, timeout_seconds REAL NOT NULL DEFAULT 90.0,
          created_at REAL NOT NULL, expires_at REAL NOT NULL, resolved_at REAL,
          retry_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE resolution_cache (
          cache_key TEXT PRIMARY KEY, source_url TEXT NOT NULL, provider_id TEXT,
          item_id TEXT, metadata_json TEXT NOT NULL DEFAULT '{}', expires_at REAL,
          refresh_policy TEXT NOT NULL, updated_at REAL NOT NULL
        );
        INSERT INTO queues(id,name,enabled,paused,created_at,updated_at)
        VALUES ('default','Default',1,0,1700000000.0,1700000000.0);
        PRAGMA user_version = 8;
        "#,
    )
    .expect("create v8 schema");
    conn
}

#[test]
fn engine_instance_lock_exclusivity_and_release_on_drop() {
    let dir = temp_test_dir("lock");
    let lock_path = dir.join(ENGINE_LOCK_FILENAME);
    {
        let lock = EngineInstanceLock::acquire_in_dir(&dir).expect("first lock should succeed");
        assert!(lock.is_primary());
        assert_eq!(lock.path(), lock_path);

        let err = EngineInstanceLock::acquire_in_dir(&dir)
            .expect_err("second lock while held must fail");
        assert!(err.contains("Another MossDL engine instance already owns"), "err={err}");
    }

    // Lock was dropped; file retains holder metadata and re-acquisition must succeed.
    let raw = fs::read_to_string(&lock_path).expect("read lock metadata after release");
    let meta: Value = serde_json::from_str(&raw).expect("valid lock JSON");
    assert_eq!(meta["pid"].as_u64(), Some(std::process::id() as u64));
    assert!(meta["started_at"].as_f64().unwrap_or(0.0) > 0.0);

    let reacquired = EngineInstanceLock::acquire_in_dir(&dir).expect("reacquire after drop");
    assert!(reacquired.is_primary());
    drop(reacquired);
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn schema_status_missing_needs_migration_and_ready() {
    let dir = temp_test_dir("schema");
    let db_path = dir.join("engine.db");

    assert_eq!(
        RustTaskStore::check_schema_status(&db_path).unwrap(),
        SchemaStatus::Missing
    );

    let conn = Connection::open(&db_path).unwrap();
    conn.execute_batch("PRAGMA user_version = 5;").unwrap();
    drop(conn);
    assert_eq!(
        RustTaskStore::check_schema_status(&db_path).unwrap(),
        SchemaStatus::NeedsMigration { version: 5 }
    );

    let conn = Connection::open(&db_path).unwrap();
    conn.execute_batch("PRAGMA user_version = 8;").unwrap();
    drop(conn);
    assert_eq!(
        RustTaskStore::check_schema_status(&db_path).unwrap(),
        SchemaStatus::Ready {
            version: CURRENT_SCHEMA_VERSION
        }
    );

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn store_reads_v8_fixture_and_sanitizes_public_fields() {
    let dir = temp_test_dir("v8_read");
    let db_path = dir.join("engine.db");
    let conn = create_v8_db(&db_path);

    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, password_ref, provider, state, size, completed_bytes,
                            resolved_json, request_headers_json, browser_context_json, revision)
         VALUES ('t1', 'https://example.com/file.zip', '/dl/file.zip', 'file.zip', 'secret-pw-ref', 'direct', 'queued', 1024, 0,
                 '[{\"provider\":\"direct\",\"source_url\":\"https://example.com/file.zip\",\"display_name\":\"file.zip\",\"direct_url\":\"https://signed.cdn/tok\",\"headers\":{\"Authorization\":\"Bearer x\"},\"cookies\":{\"sid\":\"secret\"}}]',
                 '{\"Cookie\":\"secret=1\"}',
                 '{\"capture_source\":\"ext\",\"page_url\":\"https://example.com\",\"cookie\":\"drop-me\"}',
                 3)",
        [],
    ).unwrap();
    conn.execute(
        "INSERT INTO archive_jobs (id, task_id, input_path, output_directory, format, policy_json, state, created_at, updated_at)
         VALUES ('aj1', 't1', '/dl/file.zip', '/dl/out', 'zip', '{}', 'queued', 1700000000.0, 1700000000.0)",
        [],
    ).unwrap();
    conn.execute(
        "INSERT INTO capture_batches (batch_id, request_id, protocol_version, extension_origin, page_origin, candidates_json, state, acknowledged, imported_task_ids_json, created_at, updated_at)
         VALUES ('cb1', 'req1', '1', 'chrome-extension://abc', 'https://example.com', '[{\"url\":\"https://example.com/a.zip\"}]', 'pending', 0, '[]', 1700000000.0, 1700000000.0)",
        [],
    ).unwrap();
    conn.execute(
        "INSERT INTO notification_sinks (id, kind, endpoint, enabled, event_types_json, updated_at)
         VALUES ('ns1', 'webhook', 'https://hooks.example.com/notify?token=supersecret', 1, '[\"completed\"]', 1700000000.0)",
        [],
    ).unwrap();
    conn.execute(
        "INSERT INTO settings (key, value_json, updated_at) VALUES ('download_directory', '\"/custom/downloads\"', 1700000000.0)",
        [],
    ).unwrap();
    drop(conn);

    let store = RustTaskStore::open(&db_path).unwrap();
    assert_eq!(store.schema_version().unwrap(), 8);
    assert_eq!(store.get_download_directory().unwrap(), "/custom/downloads");

    let tasks = store.list_tasks().unwrap();
    assert_eq!(tasks.len(), 1);
    let t = &tasks[0];
    assert_eq!(t["id"], "t1");
    assert!(t["password_ref"].is_null());
    assert_eq!(t["request_headers"], json!({}));
    assert_eq!(t["browser_context"]["capture_source"], "ext");
    assert!(t["browser_context"].get("cookie").is_none());
    assert!(t["resolved"][0]["direct_url"].is_null());
    assert_eq!(t["resolved"][0]["headers"], json!({}));
    assert_eq!(t["resolved"][0]["cookies"], json!({}));

    assert_eq!(store.list_queues().unwrap().len(), 1);
    assert_eq!(store.list_queues().unwrap()[0]["enabled"], json!(true));
    assert_eq!(store.list_archive_jobs(None).unwrap().len(), 1);
    assert_eq!(store.list_capture_batches(50).unwrap().len(), 1);
    assert_eq!(
        store.list_notification_sinks().unwrap()[0]["endpoint"],
        "https://hooks.example.com/notify"
    );

    let settings = store.get_settings().unwrap();
    assert_eq!(settings["general"]["savePath"], "/custom/downloads");
    assert_eq!(settings["general"]["maxConcurrent"], 6);

    let updated = store
        .update_settings(&json!({ "general": { "maxConcurrent": 10, "hostControl": "rust" } }))
        .unwrap();
    assert_eq!(updated["revision"], 1);
    assert_eq!(updated["settings"]["general"]["maxConcurrent"], 10);
    assert_eq!(updated["settings"]["general"]["hostControl"], "rust");

    // Validation rejects out-of-range numeric and invalid hostControl.
    assert!(store
        .update_settings(&json!({ "general": { "maxConcurrent": 999 } }))
        .is_err());
    assert!(store
        .update_settings(&json!({ "general": { "hostControl": "invalid" } }))
        .is_err());

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn ui_snapshot_revision_delta_contract() {
    let dir = temp_test_dir("snapshot");
    let db_path = dir.join("engine.db");
    let conn = create_v8_db(&db_path);
    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, state)
         VALUES ('t1', 'https://example.com/a.bin', '/dl/a.bin', 'a.bin', 'queued')",
        [],
    ).unwrap();
    drop(conn);

    let store = RustTaskStore::open(&db_path).unwrap();
    let cnl = json!({ "running": true, "port": 9666 });

    // Initial full snapshot.
    let snap1 = build_ui_snapshot(&store, &json!({}), cnl.clone(), false).unwrap();
    assert_eq!(snap1["revision"], 0);
    assert_eq!(snap1["tasks"].as_array().unwrap().len(), 1);
    assert_eq!(snap1["queues"].as_array().unwrap().len(), 1);
    assert_eq!(snap1["health"]["cnl"]["port"], 9666);
    assert_eq!(snap1["health"]["engine_ready"], false);
    assert!(snap1.get("unchanged_sections").is_none());

    let revs1 = snap1["section_revisions"].clone();

    // Second snapshot with known_revisions -> tracked sections omitted as unchanged.
    let snap2 = build_ui_snapshot(
        &store,
        &json!({ "known_revisions": revs1 }),
        cnl.clone(),
        false,
    )
    .unwrap();
    let unchanged: Vec<&str> = snap2["unchanged_sections"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .collect();
    assert!(unchanged.contains(&"tasks"));
    assert!(unchanged.contains(&"settings"));
    assert!(unchanged.contains(&"linkgrabber"));
    assert!(unchanged.contains(&"captcha_pending"));
    assert!(snap2.get("tasks").is_none());
    assert!(snap2.get("settings").is_none());

    // Mutate an idle task & settings -> only those sections re-emit.
    store.rename_idle_task("t1", "renamed.bin").unwrap();
    store
        .update_settings(&json!({ "appearance": { "themeName": "obsidian" } }))
        .unwrap();

    let snap3 = build_ui_snapshot(&store, &json!({ "known_revisions": revs1 }), cnl, true).unwrap();
    assert_eq!(snap3["revision"], 1);
    assert_eq!(snap3["tasks"][0]["display_name"], "renamed.bin");
    assert_eq!(snap3["settings"]["appearance"]["themeName"], "obsidian");
    assert_eq!(snap3["health"]["engine_ready"], true);
    let unchanged3: Vec<&str> = snap3["unchanged_sections"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .collect();
    assert!(unchanged3.contains(&"linkgrabber"));
    assert!(!unchanged3.contains(&"tasks"));
    assert!(!unchanged3.contains(&"settings"));

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn idle_task_mutations_allow_idle_and_refuse_active() {
    let dir = temp_test_dir("idle_mut");
    let db_path = dir.join("engine.db");
    let conn = create_v8_db(&db_path);
    conn.execute_batch(
        r#"
        INSERT INTO tasks (id, source_url, destination, display_name, state) VALUES
          ('q1', 'https://example.com/1', '/dl/1', 'one', 'queued'),
          ('p1', 'https://example.com/2', '/dl/2', 'two', 'paused'),
          ('c1', 'https://example.com/3', '/dl/3', 'three', 'completed'),
          ('d1', 'https://example.com/4', '/dl/4', 'four', 'downloading');
        "#,
    )
    .unwrap();
    drop(conn);

    let store = RustTaskStore::open(&db_path).unwrap();

    // Idle mutations succeed.
    let renamed = store.rename_idle_task("q1", "one-renamed").unwrap();
    assert_eq!(renamed["display_name"], "one-renamed");
    assert_eq!(renamed["revision"], 1);

    let resumed = store.set_idle_task_status("p1", "queued").unwrap();
    assert_eq!(resumed["state"], "queued");

    assert_eq!(store.delete_idle_tasks(&["c1".into()]).unwrap(), 1);
    assert!(store.get_task("c1").unwrap().is_none());

    // Active task mutations are safely declined.
    let err_rename = store.rename_idle_task("d1", "nope").unwrap_err();
    assert!(err_rename.contains("active task"), "err={err_rename}");

    let err_status = store.set_idle_task_status("d1", "paused").unwrap_err();
    assert!(err_status.contains("active task"), "err={err_status}");

    // Batch delete containing an active task aborts the entire batch cleanly.
    let err_del = store
        .delete_idle_tasks(&["q1".into(), "d1".into()])
        .unwrap_err();
    assert!(err_del.contains("active task"), "err={err_del}");
    assert!(store.get_task("q1").unwrap().is_some());
    assert!(store.get_task("d1").unwrap().is_some());

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn startup_recovery_pauses_interrupted_reconciles_missing_parts_and_cleans_flags() {
    let dir = temp_test_dir("startup_recovery");
    let dl_dir = dir.join("downloads");
    fs::create_dir_all(&dl_dir).unwrap();
    let db_path = dir.join("downloads.sqlite3");

    // Existing partial file + stray .tmp journal for t_part
    let part_file = dl_dir.join("movie.mkv.part");
    let stray_tmp = dl_dir.join("movie.mkv.part.ranges.json.tmp");
    fs::write(&part_file, b"partial-bytes").unwrap();
    fs::write(&stray_tmp, b"tmp").unwrap();

    let dl_str = dl_dir.to_string_lossy().to_string();
    let conn = create_v8_db(&db_path);
    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, state, completed_bytes, lease_id, speed_bytes_per_second)
         VALUES ('t_part', 'https://example.com/movie', ?1, 'movie.mkv', 'downloading', 4096, 'lease-1', 12345.0)",
        [&dl_str],
    ).unwrap();
    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, state, completed_bytes)
         VALUES ('t_missing', 'https://example.com/gone', ?1, 'gone.zip', 'paused', 8192)",
        [&dl_str],
    ).unwrap();
    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, state, completed_bytes)
         VALUES ('t_zero', 'https://example.com/zero', ?1, 'zero.bin', 'resolving', 0)",
        [&dl_str],
    ).unwrap();
    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, state, user_challenge_json)
         VALUES ('t_challenge', 'https://example.com/cap', ?1, 'cap.bin', 'needs_user',
                 '{\"solver_active\":true,\"provider_resume\":true,\"verifying\":true,\"kind\":\"turnstile\"}')",
        [&dl_str],
    ).unwrap();
    drop(conn);

    let store = RustTaskStore::open(&db_path).unwrap();
    let rep = store.recover_on_startup().unwrap();
    assert_eq!(rep.released_leases, 1);
    assert_eq!(rep.paused_interrupted, 2);
    assert_eq!(rep.reset_missing_partials, 1);
    assert_eq!(rep.cleaned_needs_user, 1);
    assert_eq!(rep.cleaned_stray_temps, 1);
    assert!(!stray_tmp.exists(), "stray .tmp journal should be deleted");
    assert!(part_file.exists(), "real .part file must be preserved");

    let t_part = store.get_task("t_part").unwrap().unwrap();
    assert_eq!(t_part["state"], "paused");
    assert_eq!(t_part["completed_bytes"], 4096);
    assert_eq!(t_part["speed_bytes_per_second"], 0.0);
    assert!(t_part["lease_id"].is_null());

    let t_missing = store.get_task("t_missing").unwrap().unwrap();
    assert_eq!(t_missing["state"], "paused");
    assert_eq!(t_missing["completed_bytes"], 0);
    assert!(t_missing["paused_reason"].as_str().unwrap().contains("missing on disk"));

    let t_zero = store.get_task("t_zero").unwrap().unwrap();
    assert_eq!(t_zero["state"], "paused");
    assert!(t_zero["paused_reason"].as_str().unwrap().contains("Interrupted before download started"));

    let t_ch = store.get_task("t_challenge").unwrap().unwrap();
    assert_eq!(t_ch["state"], "needs_user");
    assert_eq!(t_ch["user_challenge"]["solver_active"], false);
    assert_eq!(t_ch["user_challenge"]["provider_resume"], false);
    assert_eq!(t_ch["user_challenge"]["verifying"], false);
    assert_eq!(t_ch["user_challenge"]["kind"], "turnstile");

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn startup_recovery_clear_on_startup_removes_tasks_and_parts_but_keeps_completed_files() {
    let dir = temp_test_dir("clear_on_startup");
    let dl_dir = dir.join("downloads");
    fs::create_dir_all(&dl_dir).unwrap();
    let db_path = dir.join("downloads.sqlite3");

    let done_file = dl_dir.join("done.iso");
    let part_file = dl_dir.join("half.iso.part");
    let ranges_file = dl_dir.join("half.iso.part.ranges.json");
    fs::write(&done_file, b"completed-data").unwrap();
    fs::write(&part_file, b"partial-data").unwrap();
    fs::write(&ranges_file, b"{}").unwrap();

    let dl_str = dl_dir.to_string_lossy().to_string();
    let conn = create_v8_db(&db_path);
    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, state, completed_bytes)
         VALUES ('t_done', 'https://example.com/done', ?1, 'done.iso', 'completed', 14)",
        [&dl_str],
    ).unwrap();
    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, state, completed_bytes)
         VALUES ('t_half', 'https://example.com/half', ?1, 'half.iso', 'paused', 12)",
        [&dl_str],
    ).unwrap();
    drop(conn);

    let store = RustTaskStore::open(&db_path).unwrap();
    store.update_settings(&json!({ "general": { "clearOnStartup": true } })).unwrap();
    let rep = store.recover_on_startup().unwrap();
    assert_eq!(rep.cleared_tasks, 2);
    assert_eq!(rep.removed_partial_files, 2);
    assert!(store.list_tasks().unwrap().is_empty());
    assert!(done_file.exists(), "completed file on disk must NEVER be deleted");
    assert!(!part_file.exists(), "incomplete .part file should be cleaned up");
    assert!(!ranges_file.exists(), "incomplete .part.ranges.json should be cleaned up");

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn dev_log_sink_redacts_rotates_and_writes_session_meta() {
    use super::dev_log::DevLogSink;

    let dir = temp_test_dir("dev_log_sink");
    let sink = DevLogSink::with_limits(&dir, 1024, 2, 50);

    let session_path = dir.join("logs").join("session.json");
    assert!(session_path.is_file(), "session.json should be written on init");
    let meta: serde_json::Value = serde_json::from_str(&fs::read_to_string(&session_path).unwrap()).unwrap();
    assert_eq!(meta["session_id"].as_str().unwrap(), sink.session_id());

    let id1 = sink.record(
        "warning",
        "shell",
        "shell:ipc",
        "Fetched https://example.com/file?token=supersecret&ok=1",
        Some("ui-7".into()),
        Some("tsk_123".into()),
        Some(12.345),
        Some(json!({ "authorization": "Bearer abc", "safe": "ok" })),
        None,
    );
    assert_eq!(id1, 1);

    let queried = sink.query(None, Some("WARN"), Some("shell:"), 10);
    assert_eq!(queried.len(), 1);
    assert_eq!(queried[0].level, "WARN");
    assert_eq!(queried[0].req_id.as_deref(), Some("ui-7"));
    assert_eq!(queried[0].task_id.as_deref(), Some("tsk_123"));
    assert_eq!(queried[0].duration_ms, Some(12.35));
    assert!(!queried[0].message.contains("supersecret"));
    assert_eq!(queried[0].context.as_ref().unwrap()["authorization"], "[REDACTED]");
    assert_eq!(queried[0].context.as_ref().unwrap()["safe"], "ok");

    // Trigger rotation by writing >1024 bytes.
    for i in 0..20 {
        sink.record("INFO", "shell", "shell:rot", &format!("padding-line-{i}-{}", "x".repeat(80)), None, None, None, None, None);
    }
    let backup1 = dir.join("logs").join("shell.jsonl.1");
    assert!(backup1.is_file(), "rotation should create shell.jsonl.1");

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn router_handles_log_event_and_logs_query_natively_without_waking_python() {
    use super::router::{RouteDecision, RustControlPlane};
    use std::sync::Arc;

    let dir = temp_test_dir("router_logs");
    let emitter = Arc::new(|_: &str, _: serde_json::Value| {});
    let on_cnl = Arc::new(|_| {});
    // DB intentionally missing so store is None — log_event must STILL not wake Python.
    let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, emitter, on_cnl);

    let res = cp.try_handle_native(
        "log_event",
        &json!({
            "level": "ERROR",
            "tier": "ui",
            "subsystem": "ui:uncaught",
            "message": "boom",
            "req_id": "ui-99",
            "task_id": "tsk_9"
        }),
        false,
    ).unwrap();
    match res {
        RouteDecision::Handled(v) => assert_eq!(v["recorded"], json!(true)),
        other => panic!("expected Handled, got {other:?}"),
    }

    let q = cp.try_handle_native(
        "logs_query",
        &json!({ "min_level": "ERROR", "subsystem": "ui:" }),
        false,
    ).unwrap();
    match q {
        RouteDecision::Handled(v) => {
            assert_eq!(v["count"], json!(1));
            assert_eq!(v["events"][0]["message"], "boom");
            assert_eq!(v["events"][0]["req_id"], "ui-99");
        }
        other => panic!("expected Handled, got {other:?}"),
    }

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn dev_log_redacts_embedded_urls_userinfo_bearer_and_headers() {
    use super::dev_log::redact_string;

    let sample = concat!(
        "failed url=\"https://user:s3cr3t@cdn.example.com/file.bin?X-Amz-Signature=abc123&sig=xyz&expires=999\" ",
        "(https://api.example.com/v1?token=tok123&ok=1) ",
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig; ",
        "Cookie: session=abcd1234"
    );
    let out = redact_string(sample);
    for secret in ["s3cr3t", "abc123", "xyz", "tok123", "eyJhbGciOiJIUzI1NiJ9", "abcd1234"] {
        assert!(!out.contains(secret), "secret '{secret}' leaked in: {out}");
    }
    assert!(out.contains("cdn.example.com/file.bin"));
    assert!(out.contains("ok=1"));
}

#[test]
fn dev_log_error_ring_survives_info_flood_and_logs_query_merges_engine_jsonl() {
    use super::dev_log::{now_utc_iso_and_ms, DevLogSink};
    use super::router::{RouteDecision, RustControlPlane};
    use std::sync::Arc;

    let dir = temp_test_dir("error_ring_merge");
    let sink = DevLogSink::with_limits(&dir, 1024 * 1024, 1, 5);
    let (_, start_ms) = now_utc_iso_and_ms();
    sink.record("ERROR", "shell", "shell:test", "critical boom", None, None, None, None, None);
    for i in 0..10 {
        sink.record("INFO", "ui", "ui:spam", &format!("msg-{i}"), None, None, None, None, None);
    }
    let snap = sink.snapshot_since_ms(start_ms.saturating_sub(1000));
    assert!(snap.iter().any(|r| r.message == "critical boom"), "error evicted from bundle snapshot");

    let logs_dir = dir.join("logs");
    let _ = fs::create_dir_all(&logs_dir);
    let engine_line = json!({
        "id": 1,
        "timestamp": "2026-12-19T22:00:00Z",
        "epoch_ms": start_ms + 5000,
        "level": "ERROR",
        "tier": "engine",
        "subsystem": "engine:provider",
        "message": "provider 503",
        "session_id": "s-test",
        "context": null,
        "error": null,
        "duration_ms": null
    });
    fs::write(logs_dir.join("engine.jsonl"), format!("{engine_line}\n")).unwrap();

    let emitter = Arc::new(|_: &str, _: serde_json::Value| {});
    let on_cnl = Arc::new(|_| {});
    let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, emitter, on_cnl);
    let _ = cp.try_handle_native(
        "log_event",
        &json!({ "level": "ERROR", "tier": "ui", "subsystem": "ui:x", "message": "ui boom" }),
        true,
    ).unwrap();
    match cp.try_handle_native("logs_query", &json!({ "min_level": "ERROR", "shell_since_id": 0, "engine_since_id": 0 }), true).unwrap() {
        RouteDecision::Handled(v) => {
            let events = v["events"].as_array().unwrap();
            assert!(events.iter().any(|e| e["message"] == "ui boom" && e["source"] == "shell"));
            assert!(events.iter().any(|e| e["message"] == "provider 503" && e["source"] == "engine"));
            assert_eq!(v["engine_max_id"], json!(1));
        }
        other => panic!("expected Handled, got {other:?}"),
    }

    let _ = fs::remove_dir_all(&dir);
}
