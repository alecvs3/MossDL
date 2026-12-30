use super::lock::{EngineInstanceLock, ENGINE_LOCK_FILENAME};
use super::snapshot::build_ui_snapshot;
use super::store::{RustTaskStore, SchemaStatus, CURRENT_SCHEMA_VERSION};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};

static TEST_SEQ: AtomicU64 = AtomicU64::new(1);

#[path = "direct_link_tests.rs"]
mod direct_link_tests;
#[path = "direct_tests.rs"]
mod direct_tests;
#[cfg(not(target_os = "macos"))] // macOS asks the engine about VPNs
#[path = "vpn_off_tests.rs"]
mod vpn_off_tests;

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
    drop(RustTaskStore::open_or_bootstrap(db_path).expect("bootstrap v8 schema"));
    Connection::open(db_path).expect("open sqlite db")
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
    for section in ["tasks", "linkgrabber", "settings"] {
        assert!(revs1[section].as_str().unwrap().starts_with("rs:"), "{section} could match a number from Python");
    }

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
    let browser_partial = dl_dir.join("half.iso.crdownload");
    let outside_partial = dir.join("escape.iso.part");
    fs::write(&browser_partial, b"mine").unwrap();
    fs::write(&outside_partial, b"mine").unwrap();

    let dl_str = dl_dir.to_string_lossy().to_string();
    let conn = create_v8_db(&db_path);
    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, state, completed_bytes)
         VALUES ('t_escape', 'https://example.com/escape', ?1, '../escape.iso', 'paused', 0)",
        [&dl_str],
    ).unwrap();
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
    assert_eq!(rep.cleared_tasks, 3);
    assert_eq!(rep.removed_partial_files, 2);
    assert!(store.list_tasks().unwrap().is_empty());
    assert!(done_file.exists(), "completed file on disk must NEVER be deleted");
    assert!(!part_file.exists(), "incomplete .part file should be cleaned up");
    assert!(!ranges_file.exists(), "incomplete .part.ranges.json should be cleaned up");
    assert!(browser_partial.exists(), "a browser's partial must never be deleted");
    assert!(outside_partial.exists(), "cleanup must stay inside the download folder");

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
    // Seed a legacy v5 DB so store remains None (NeedsMigration) — log_event must STILL not wake Python.
    let db_path = dir.join("downloads.sqlite3");
    {
        let conn = Connection::open(&db_path).expect("open v5 db");
        conn.execute_batch("PRAGMA user_version = 5;").expect("set v5");
    }
    let emitter = Arc::new(|_: &str, _: serde_json::Value| {});
    let on_cnl = Arc::new(|_| {});
    let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, emitter, on_cnl);
    assert!(!cp.is_store_ready(), "legacy v5 DB must defer migration to Python");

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

#[test]
fn fresh_empty_profile_bootstraps_v8_schema_without_waking_python() {
    use super::router::{RouteDecision, RustControlPlane};
    use std::sync::Arc;

    let dir = temp_test_dir("fresh_bootstrap");
    let emitter = Arc::new(|_: &str, _: serde_json::Value| {});
    let on_cnl = Arc::new(|_| {});
    let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, emitter, on_cnl);

    assert!(cp.is_store_ready(), "empty profile must bootstrap natively in Rust");
    assert!(!cp.needs_eager_python(), "empty profile must not require eager Python");
    assert_eq!(
        RustTaskStore::check_schema_status(dir.join("downloads.sqlite3")).unwrap(),
        SchemaStatus::Ready { version: CURRENT_SCHEMA_VERSION }
    );

    let snap = cp.try_handle_native("ui_snapshot", &json!({}), false).unwrap();
    match snap {
        RouteDecision::Handled(v) => {
            assert_eq!(v["tasks"], json!([]));
            assert!(v["queues"].as_array().is_some_and(|q| q.iter().any(|x| x["id"] == "default")));
        }
        other => panic!("expected Handled ui_snapshot on fresh profile, got {other:?}"),
    }

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn external_setting_write_does_not_invalidate_tasks_snapshot_and_queue_index_avoids_temp_sort() {
    let dir = temp_test_dir("ext_rev_and_index");
    let db_path = dir.join("downloads.sqlite3");
    let ext = create_v8_db(&db_path);
    let store = RustTaskStore::open(&db_path).expect("open store");
    let cnl = json!({"running": false});

    // Verify EXPLAIN QUERY PLAN uses idx_tasks_queue without a temporary B-tree sort.
    let plan: String = ext
        .query_row(
            "EXPLAIN QUERY PLAN SELECT * FROM tasks ORDER BY queue_id, priority DESC, queue_order, created_at",
            [],
            |r| r.get::<_, String>(3),
        )
        .expect("explain query plan");
    assert!(
        plan.contains("idx_tasks_queue") && !plan.contains("TEMP B-TREE"),
        "expected sort-free idx_tasks_queue plan, got: {plan}"
    );

    let snap1 = build_ui_snapshot(&store, &json!({ "sections": ["tasks", "settings"] }), cnl.clone(), false).unwrap();
    let revs1 = snap1["section_revisions"].clone();

    // Another connection writes an unrelated setting: data_version bumps, but tasks must stay unchanged.
    ext.execute(
        "INSERT OR REPLACE INTO settings(key, value_json, updated_at) VALUES ('probe_key', 'true', 1700000001.0)",
        [],
    )
    .unwrap();
    let snap2 = build_ui_snapshot(
        &store,
        &json!({ "sections": ["tasks", "settings"], "known_revisions": revs1 }),
        cnl.clone(),
        false,
    )
    .unwrap();
    assert!(
        snap2["unchanged_sections"].as_array().unwrap().contains(&json!("tasks")),
        "unrelated external setting write must not invalidate tasks"
    );
    assert!(snap2.get("tasks").is_none());
    assert!(snap2.get("settings").is_some());

    // Another connection mutates tasks: tasks MUST invalidate immediately.
    ext.execute(
        "INSERT INTO tasks(id, source_url, destination, state, updated_at) VALUES ('ext-1', 'https://example.com/x.bin', '/tmp', 'queued', 1700000002.0)",
        [],
    )
    .unwrap();
    let snap3 = build_ui_snapshot(
        &store,
        &json!({ "sections": ["tasks"], "known_revisions": snap2["section_revisions"] }),
        cnl,
        false,
    )
    .unwrap();
    assert_eq!(snap3["tasks"].as_array().unwrap().len(), 1);
    assert_eq!(snap3["tasks"][0]["id"], "ext-1");

    drop(ext);
    drop(store);
    let _ = fs::remove_dir_all(&dir);
}
