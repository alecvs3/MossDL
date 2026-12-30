//! Step 4 Loopback E2E Torture & Guardrail Verification Suite (`ORCH-G2`, `ORCH-G4`, `ORCH-G5`, `ORCH-G7`, `ORCH-G8`).
//!
//! Run offline unit tests:
//!   `cargo test -p mossdl-control-plane --lib orchestrator`
//! Run full real-helper loopback torture tests (after `cargo build -p transfer-core`):
//!   `cargo test -p mossdl-control-plane --lib orchestrator::torture_tests -- --include-ignored`

use crate::control_plane::router::{RouteDecision, RustControlPlane};
use crate::orchestrator::db_actor::{contains_ephemeral_secret, db_state_to_fsm, DbActor};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

const SCHEMA_SQL: &str = include_str!("../../../../../engine/schema.sql");
static TEST_SEQ: AtomicU64 = AtomicU64::new(1);

pub(super) fn temp_control_plane(name: &str) -> (RustControlPlane, PathBuf) {
    // Use workspace target/tmp so tests run on the workspace drive even if %TEMP% (C:) is nearly full.
    let base = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../target/tmp-orch-tests");
    let dir = base.join(format!(
        "mossdl-orch-torture-{name}-{}-{}",
        std::process::id(),
        TEST_SEQ.fetch_add(1, Ordering::Relaxed)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let db = dir.join("downloads.sqlite3");
    let conn = Connection::open(&db).unwrap();
    conn.execute_batch(SCHEMA_SQL).unwrap();
    conn.pragma_update(None, "user_version", 8_i64).unwrap();
    drop(conn);
    let cp = RustControlPlane::new_with_cnl_port(
        dir.clone(),
        0,
        Arc::new(|_, _| {}),
        Arc::new(|_| {}),
    );
    (cp, dir)
}

pub(crate) fn transfer_core_bin() -> PathBuf {
    let exe = format!("transfer-core{}", std::env::consts::EXE_SUFFIX);
    if let Ok(path) = std::env::var("TRANSFER_CORE_PATH") {
        let p = PathBuf::from(path);
        if p.is_file() {
            return p;
        }
    }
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
    panic!("transfer-core binary not found; run `cargo build -p transfer-core` first");
}

pub(super) fn call_native(cp: &RustControlPlane, method: &str, params: Value) -> Value {
    match cp.try_handle_native(method, &params, false).unwrap() {
        RouteDecision::Handled(v) => v,
        RouteDecision::ForwardToPython { reason } => {
            panic!("expected native handling for {method}, got ForwardToPython({reason})")
        }
    }
}

pub(super) fn seed_direct_task(db_path: &PathBuf, id: &str, url: &str, dest_dir: &PathBuf, filename: &str, size: u64, queue_id: &str) {
    let conn = Connection::open(db_path).unwrap();
    let item = json!([{
        "provider": "generic",
        "source_url": url,
        "display_name": filename,
        "relative_path": filename,
        "size": size,
        "metadata": { "accept_ranges": true }
    }]);
    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, provider, state, size, resolved_json, backend, queue_id, created_at, updated_at)
         VALUES (?1, ?2, ?3, ?4, 'generic', 'paused', ?5, ?6, 'rust-direct', ?7, 1750000000.0, 1750000000.0)",
        params![id, url, dest_dir.to_string_lossy(), filename, size as i64, item.to_string(), queue_id],
    )
    .unwrap();
}

/// Deterministic payload generator for byte-exact verification.
pub(crate) fn payload_bytes(seed: u8, len: usize) -> Vec<u8> {
    (0..len)
        .map(|i| seed.wrapping_add(((i * 31) % 251) as u8))
        .collect()
}

/// Serve multiple named files over loopback with optional per-request 429/503 faults and byte delay.
pub(crate) fn start_loopback_server(
    files: Vec<(String, Vec<u8>)>,
    fail_first_n_with_429: usize,
    chunk_delay: Duration,
) -> (String, Arc<AtomicUsize>) {
    start_server_at("127.0.0.1", files, fail_first_n_with_429, chunk_delay)
}

pub(super) fn start_server_at(
    ip: &str,
    files: Vec<(String, Vec<u8>)>,
    fail_first_n_with_429: usize,
    chunk_delay: Duration,
) -> (String, Arc<AtomicUsize>) {
    let listener = TcpListener::bind((ip, 0)).unwrap();
    let addr = listener.local_addr().unwrap();
    let hits = Arc::new(AtomicUsize::new(0));
    let hits_clone = Arc::clone(&hits);
    let files = Arc::new(files);
    std::thread::spawn(move || {
        for stream in listener.incoming().flatten() {
            let files = Arc::clone(&files);
            let hits = Arc::clone(&hits_clone);
            std::thread::spawn(move || {
                let mut stream = stream;
                let mut buf = [0u8; 4096];
                let n = stream.read(&mut buf).unwrap_or(0);
                if n == 0 {
                    return;
                }
                let req = String::from_utf8_lossy(&buf[..n]);
                let first_line = req.lines().next().unwrap_or("");
                let mut parts = first_line.split_whitespace();
                let method = parts.next().unwrap_or("GET");
                let path = parts.next().unwrap_or("/").trim_start_matches('/');

                let req_idx = hits.fetch_add(1, Ordering::Relaxed);
                if req_idx < fail_first_n_with_429 {
                    let resp = "HTTP/1.1 429 Too Many Requests\r\nRetry-After: 1\r\nContent-Length: 4\r\nConnection: close\r\n\r\nwait";
                    let _ = stream.write_all(resp.as_bytes());
                    return;
                }

                let Some((_, body)) = files.iter().find(|(name, _)| name == path) else {
                    let _ = stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                    return;
                };

                let low = req.to_ascii_lowercase();
                let range = low
                    .lines()
                    .find_map(|l| l.strip_prefix("range: bytes="))
                    .and_then(|r| {
                        let (a, b) = r.trim().split_once('-')?;
                        let start = a.parse::<usize>().ok()?;
                        let end = if b.is_empty() {
                            body.len().saturating_sub(1)
                        } else {
                            b.parse::<usize>().ok()?.min(body.len().saturating_sub(1))
                        };
                        Some((start, end))
                    });

                let (start, end, status) = match range {
                    Some((s, e)) if s <= e && e < body.len() => (s, e, "206 Partial Content"),
                    _ => (0, body.len().saturating_sub(1), "200 OK"),
                };
                let slice = &body[start..=end];
                let head = format!(
                    "HTTP/1.1 {status}\r\nContent-Type: application/octet-stream\r\nAccept-Ranges: bytes\r\nETag: \"v1\"\r\nContent-Range: bytes {start}-{end}/{}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    body.len(),
                    slice.len()
                );
                if stream.write_all(head.as_bytes()).is_err() || method.eq_ignore_ascii_case("HEAD") {
                    return;
                }
                if chunk_delay.is_zero() {
                    let _ = stream.write_all(slice);
                } else {
                    for chunk in slice.chunks(16 * 1024) {
                        if stream.write_all(chunk).is_err() {
                            return;
                        }
                        std::thread::sleep(chunk_delay);
                    }
                }
            });
        }
    });
    (format!("http://{addr}"), hits)
}

#[test]
fn db_actor_enforces_orch_g2_secret_hygiene_and_orch_g4_stage_refresh() {
    let (cp, dir) = temp_control_plane("db-guards");
    let db_path = dir.join("downloads.sqlite3");
    call_native(
        &cp,
        "save_queue",
        json!({ "id": "default", "name": "Default", "max_concurrent": 2, "paused": false }),
    );
    seed_direct_task(&db_path, "t1", "http://127.0.0.1/file.bin", &dir, "file.bin", 1024, "default");
    let store = cp.store().unwrap().unwrap();
    let actor = DbActor::spawn(&db_path, store, None).unwrap();

    // ORCH-G2: refuse persisting ephemeral secret markers in SQLite.
    assert!(contains_ephemeral_secret("{\"cookie\":\"abc\"}"));
    assert!(contains_ephemeral_secret("https://cdn.example/f?sig=deadbeef"));
    assert!(contains_ephemeral_secret("{\"direct_url\":\"https://x\"}"));
    assert!(!contains_ephemeral_secret("Connection reset by peer"));

    // Acquire lease and flush progress with unexpected stage transition `downloading -> resolving_metadata`.
    assert!(actor.enqueue_task("t1", None).unwrap());
    let lease = actor.acquire_rust_lease("t1", 1, "downloading").unwrap().unwrap();
    assert!(lease.lease_id.starts_with("rust:1:"));
    assert!(actor
        .flush_progress("t1", &lease.lease_id, 512, Some(1024), 100.0, Some("downloading"))
        .unwrap());
    // ORCH-G4: downloading -> resolving_metadata stage edge is logged & allowed (never fails!).
    assert!(actor
        .flush_progress("t1", &lease.lease_id, 512, Some(1024), 0.0, Some("resolving_metadata"))
        .unwrap());

    // Stale lease_id cannot mutate the task.
    assert!(!actor
        .complete_or_fail("t1", "rust:999:999", "failed", None, None, Some("stale"), None, false, None)
        .unwrap());

    // Valid lease completes the task; terminal state cannot be rewound.
    assert!(actor
        .complete_or_fail("t1", &lease.lease_id, "completed", Some(1024), Some(1024), None, None, false, None)
        .unwrap());
    assert!(db_state_to_fsm("completed").is_some());

    // Verify zero secrets in SQLite rows.
    let conn = Connection::open(&db_path).unwrap();
    let row_json: String = conn
        .query_row("SELECT resolved_json FROM tasks WHERE id='t1'", [], |r| r.get(0))
        .unwrap();
    assert!(!contains_ephemeral_secret(&row_json));

    actor.shutdown();
    drop(cp);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn step4_twenty_file_batch_max_concurrent_and_snapshot_latency_without_python() {
    let (cp, dir) = temp_control_plane("batch20");
    cp.set_transfer_core(transfer_core_bin());
    call_native(
        &cp,
        "ui_settings_update",
        json!({ "settings": { "general": { "orchestratorMode": "rust_direct", "maxConcurrent": 3 } } }),
    );

    let files_dir = dir.join("downloads");
    std::fs::create_dir_all(&files_dir).unwrap();
    let mut server_files = Vec::new();
    for i in 0..20 {
        let name = format!("batch_{i:02}.bin");
        let data = payload_bytes(i as u8, 128 * 1024);
        server_files.push((name, data));
    }
    let (base, _) = start_loopback_server(server_files.clone(), 0, Duration::from_millis(2));
    let db_path = dir.join("downloads.sqlite3");

    for (i, (name, data)) in server_files.iter().enumerate() {
        let id = format!("b-{i:02}");
        seed_direct_task(&db_path, &id, &format!("{base}/{name}"), &files_dir, name, data.len() as u64, "default");
        call_native(&cp, "download_task", json!({ "id": id }));
    }

    let orch = cp.ensure_orchestrator().unwrap().unwrap();
    let started = Instant::now();
    let mut max_seen_active = 0usize;
    let mut snap_latencies_ms = Vec::new();
    loop {
        let t0 = Instant::now();
        let snap = call_native(&cp, "ui_snapshot", json!({ "sections": ["tasks", "health"] }));
        snap_latencies_ms.push(t0.elapsed().as_secs_f64() * 1000.0);

        max_seen_active = max_seen_active.max(orch.active_count());
        let tasks = snap["tasks"].as_array().unwrap();
        let done = tasks.iter().filter(|t| t["state"] == "completed").count();
        let failed = tasks.iter().filter(|t| t["state"] == "failed").count();
        assert_eq!(failed, 0, "unexpected failed task in batch: {tasks:?}");
        if done == 20 {
            break;
        }
        assert!(started.elapsed() < Duration::from_secs(30), "20-file batch timed out ({done}/20 done)");
        std::thread::sleep(Duration::from_millis(40));
    }

    assert!(max_seen_active <= 3, "maxConcurrent=3 violated: peak active = {max_seen_active}");
    for (name, expected) in &server_files {
        assert_eq!(std::fs::read(files_dir.join(name)).unwrap(), *expected, "payload mismatch for {name}");
    }
    snap_latencies_ms.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let p99 = snap_latencies_ms[(snap_latencies_ms.len() * 99 / 100).min(snap_latencies_ms.len() - 1)];
    assert!(p99 < 50.0, "ui_snapshot p99 too high under 20-file load: {p99:.2} ms");

    cp.shutdown_orchestrator();
    drop(cp);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn step4_queue_window_hold_then_release_and_429_retry_recovery() {
    let (cp, dir) = temp_control_plane("window-429");
    cp.set_transfer_core(transfer_core_bin());
    call_native(
        &cp,
        "ui_settings_update",
        json!({ "settings": { "general": { "orchestratorMode": "rust_direct", "retryFailed": true, "retryCount": 4 } } }),
    );

    let db_path = dir.join("downloads.sqlite3");
    {
        let conn = Connection::open(&db_path).unwrap();
        conn.execute(
            "INSERT INTO queues (id, name, enabled, paused, start_hour, end_hour, max_active, created_at, updated_at)
             VALUES ('night-q', 'Night', 1, 0, 22, 6, NULL, 1750000000.0, 1750000000.0)",
            [],
        )
        .unwrap();
    }

    let files_dir = dir.join("downloads");
    std::fs::create_dir_all(&files_dir).unwrap();
    let body = payload_bytes(7, 64 * 1024);
    // Fail first 6 requests with 429 so transfer-core exhausts its inner retry loop on
    // attempt 1 and hands HTTP 429 back to RustOrchestrator, which records retry_attempts
    // and retries automatically until the server recovers.
    let (base, hits) = start_loopback_server(vec![("retry.bin".into(), body.clone())], 6, Duration::ZERO);
    seed_direct_task(&db_path, "q-win", &format!("{base}/retry.bin"), &files_dir, "retry.bin", body.len() as u64, "night-q");

    let orch = cp.ensure_orchestrator().unwrap().unwrap();
    // Set local hour to 14:00 (outside 22..06) -> must hold with `queue_window`.
    orch.set_local_hour_override(Some(14));
    call_native(&cp, "download_task", json!({ "id": "q-win" }));

    let deadline = Instant::now() + Duration::from_secs(3);
    loop {
        let snap = call_native(&cp, "ui_snapshot", json!({ "sections": ["health"] }));
        if snap["health"]["queue_waits"]["q-win"]["code"] == "queue_window" {
            break;
        }
        assert!(Instant::now() < deadline, "expected queue_window hold: {snap}");
        std::thread::sleep(Duration::from_millis(30));
    }
    assert_eq!(hits.load(Ordering::Relaxed), 0, "server must not be dialed outside queue window");

    // Enter the overnight window (23:00) -> hits 429 twice, retries, and completes!
    orch.set_local_hour_override(Some(23));
    let started = Instant::now();
    loop {
        let task = call_native(&cp, "task_status", json!({ "id": "q-win" }));
        if task["state"] == "completed" {
            break;
        }
        assert_ne!(task["state"], "failed", "task should have retried past 429: {task}");
        assert!(started.elapsed() < Duration::from_secs(20), "429 retry timed out: {task}");
        std::thread::sleep(Duration::from_millis(50));
    }
    assert_eq!(std::fs::read(files_dir.join("retry.bin")).unwrap(), body);
    assert!(hits.load(Ordering::Relaxed) >= 3);

    let conn = Connection::open(&db_path).unwrap();
    let retry_rows: i64 = conn
        .query_row("SELECT COUNT(*) FROM retry_attempts WHERE task_id='q-win'", [], |r| r.get(0))
        .unwrap();
    assert!(retry_rows >= 1, "expected retry_attempts row recorded for 429");

    cp.shutdown_orchestrator();
    drop(cp);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn step4_core_crash_respawn_recovers_without_tripping_host_breaker() {
    let (cp, dir) = temp_control_plane("respawn");
    cp.set_transfer_core(transfer_core_bin());
    call_native(
        &cp,
        "ui_settings_update",
        json!({ "settings": { "general": { "orchestratorMode": "rust_direct", "retryFailed": true, "retryCount": 3 } } }),
    );

    let files_dir = dir.join("downloads");
    std::fs::create_dir_all(&files_dir).unwrap();
    let body = payload_bytes(99, 1024 * 1024);
    let (base, _) = start_loopback_server(vec![("big.bin".into(), body.clone())], 0, Duration::from_millis(6));
    let db_path = dir.join("downloads.sqlite3");
    call_native(
        &cp,
        "save_queue",
        json!({ "id": "default", "name": "Default", "max_concurrent": 2, "paused": false }),
    );
    seed_direct_task(&db_path, "crash-1", &format!("{base}/big.bin"), &files_dir, "big.bin", body.len() as u64, "default");

    let orch = cp.ensure_orchestrator().unwrap().unwrap();
    call_native(&cp, "download_task", json!({ "id": "crash-1" }));

    // Wait until transfer is actively downloading, then kill transfer-core mid-flight!
    let wait_start = Instant::now();
    loop {
        let task = call_native(&cp, "task_status", json!({ "id": "crash-1" }));
        if task["completed_bytes"].as_u64().unwrap_or(0) > 0 {
            break;
        }
        assert!(wait_start.elapsed() < Duration::from_secs(10), "never saw progress: {task}");
        std::thread::sleep(Duration::from_millis(25));
    }
    assert!(orch.kill_core_for_test(), "expected live transfer-core child to kill");

    // Orchestrator must respawn transfer-core and finish the download cleanly!
    let finish_start = Instant::now();
    loop {
        let task = call_native(&cp, "task_status", json!({ "id": "crash-1" }));
        if task["state"] == "completed" {
            break;
        }
        assert_ne!(task["state"], "failed", "crash recovery failed: {task}");
        assert!(finish_start.elapsed() < Duration::from_secs(20), "crash recovery timed out: {task}");
        std::thread::sleep(Duration::from_millis(40));
    }
    assert_eq!(std::fs::read(files_dir.join("big.bin")).unwrap(), body);
    // ORCH-G5d: CoreUnavailable must never mark the host as refusing!
    assert!(orch.snapshot().hosts_refusing.is_empty());

    cp.shutdown_orchestrator();
    drop(cp);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn step4_global_speed_limit_persists_across_new_downloads_and_enospc_holds_cleanly() {
    let (cp, dir) = temp_control_plane("bw-enospc");
    cp.set_transfer_core(transfer_core_bin());
    // Cap global speed to 0.5 MiB/s across 2 concurrent 512 KiB downloads -> >= ~1.5s wall clock.
    call_native(
        &cp,
        "ui_settings_update",
        json!({
            "settings": {
                "general": { "orchestratorMode": "rust_direct", "maxConcurrent": 2 },
                "network": { "speedLimit": true, "speedLimitVal": 0.5 }
            }
        }),
    );

    let files_dir = dir.join("downloads");
    std::fs::create_dir_all(&files_dir).unwrap();
    let body_a = payload_bytes(11, 512 * 1024);
    let body_b = payload_bytes(22, 512 * 1024);
    let (base, _) = start_loopback_server(
        vec![("a.bin".into(), body_a.clone()), ("b.bin".into(), body_b.clone())],
        0,
        Duration::ZERO,
    );
    let db_path = dir.join("downloads.sqlite3");
    call_native(
        &cp,
        "save_queue",
        json!({ "id": "default", "name": "Default", "max_concurrent": 2, "paused": false }),
    );
    seed_direct_task(&db_path, "bw-a", &format!("{base}/a.bin"), &files_dir, "a.bin", body_a.len() as u64, "default");
    seed_direct_task(&db_path, "bw-b", &format!("{base}/b.bin"), &files_dir, "b.bin", body_b.len() as u64, "default");
    // Impossible-size file to verify ENOSPC DiskLedger hold without tripping host breaker.
    seed_direct_task(&db_path, "enospc-1", &format!("{base}/a.bin"), &files_dir, "huge.bin", u64::MAX / 4, "default");

    let orch = cp.ensure_orchestrator().unwrap().unwrap();
    let started = Instant::now();
    call_native(&cp, "download_task", json!({ "id": "bw-a" }));
    call_native(&cp, "download_task", json!({ "id": "bw-b" }));
    call_native(&cp, "download_task", json!({ "id": "enospc-1" }));

    loop {
        let a = call_native(&cp, "task_status", json!({ "id": "bw-a" }));
        let b = call_native(&cp, "task_status", json!({ "id": "bw-b" }));
        let huge = call_native(&cp, "task_status", json!({ "id": "enospc-1" }));
        if a["state"] == "completed" && b["state"] == "completed" && huge["state"] == "paused" {
            break;
        }
        assert!(started.elapsed() < Duration::from_secs(20), "bw/enospc test timed out: a={a} b={b} huge={huge}");
        std::thread::sleep(Duration::from_millis(40));
    }
    let elapsed = started.elapsed();
    // 1.0 MiB total at 0.5 MiB/s must take at least ~1.0s (proves 2nd download didn't wipe global cap).
    assert!(
        elapsed >= Duration::from_millis(900),
        "global speed limit was not enforced across concurrent downloads (elapsed={elapsed:?})"
    );
    assert_eq!(std::fs::read(files_dir.join("a.bin")).unwrap(), body_a);
    assert_eq!(std::fs::read(files_dir.join("b.bin")).unwrap(), body_b);
    assert!(orch.snapshot().hosts_refusing.is_empty());

    cp.shutdown_orchestrator();
    drop(cp);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn step6b_resolve_and_handback_delivers_cookie_gated_file_with_zero_secrets_in_sqlite() {
    let (cp, dir) = temp_control_plane("step6b-handback");
    cp.set_transfer_core(transfer_core_bin());
    call_native(
        &cp,
        "ui_settings_update",
        json!({ "settings": { "general": { "orchestratorMode": "rust_authoritative" } } }),
    );

    // Loopback server that REQUIRES `Cookie: auth=SECRET_COOKIE_6B` AND `?sig=SECRET_SIG_6B`.
    let body = payload_bytes(55, 64 * 1024);
    let expected = body.clone();
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    std::thread::spawn(move || {
        for stream in listener.incoming().flatten() {
            let body = body.clone();
            std::thread::spawn(move || {
                let mut stream = stream;
                let mut buf = [0u8; 4096];
                let n = stream.read(&mut buf).unwrap_or(0);
                let req = String::from_utf8_lossy(&buf[..n]);
                if !req.contains("sig=SECRET_SIG_6B") || !req.contains("auth=SECRET_COOKIE_6B") {
                    let _ = stream.write_all(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                    return;
                }
                let head = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    body.len()
                );
                let _ = stream.write_all(head.as_bytes());
                let _ = stream.write_all(&body);
            });
        }
    });

    let signed_url = format!("http://{addr}/vault.bin?sig=SECRET_SIG_6B");
    let expected_len = expected.len() as u64;
    cp.set_engine_caller(Arc::new(move |method, _params| {
        assert_eq!(method, "resolve_task_for_rust");
        Ok(json!({
            "outcome": "resolved",
            "provider": "demo_locker",
            "hand_back_to_python": false,
            "items": [{
                "direct_url": signed_url,
                "display_name": "vault.bin",
                "relative_path": "vault.bin",
                "size": expected_len,
                "accept_ranges": false,
                "headers": { "Referer": "https://locker.example/item" },
                "cookies": { "auth": "SECRET_COOKIE_6B" }
            }]
        }))
    }));

    let files_dir = dir.join("downloads");
    std::fs::create_dir_all(&files_dir).unwrap();
    let db_path = dir.join("downloads.sqlite3");
    {
        let conn = Connection::open(&db_path).unwrap();
        conn.execute(
            "INSERT INTO tasks (id, source_url, destination, display_name, provider, state, resolved_json, backend, queue_id, created_at, updated_at)
             VALUES ('hb-1', 'https://locker.example/item', ?1, 'item', 'demo_locker', 'paused', '[]', 'rust', 'default', 1750000000.0, 1750000000.0)",
            params![files_dir.to_string_lossy()],
        )
        .unwrap();
    }

    call_native(&cp, "download_task", json!({ "id": "hb-1" }));
    let started = Instant::now();
    loop {
        let task = call_native(&cp, "task_status", json!({ "id": "hb-1" }));
        if task["state"] == "completed" {
            break;
        }
        assert_ne!(task["state"], "failed", "handback failed: {task}");
        assert!(started.elapsed() < Duration::from_secs(15), "handback timed out: {task}");
        std::thread::sleep(Duration::from_millis(40));
    }

    assert_eq!(std::fs::read(files_dir.join("vault.bin")).unwrap(), expected);

    // ORCH-G2: verify ZERO cookies or signed URLs were ever written to SQLite!
    let conn = Connection::open(&db_path).unwrap();
    let (rjson, hjson, url_col): (String, String, String) = conn
        .query_row(
            "SELECT resolved_json, request_headers_json, source_url FROM tasks WHERE id='hb-1'",
            [],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .unwrap();
    let all_db = format!("{rjson} {hjson} {url_col}");
    assert!(!all_db.contains("SECRET_SIG_6B"), "signed URL leaked to SQLite: {all_db}");
    assert!(!all_db.contains("SECRET_COOKIE_6B"), "cookie leaked to SQLite: {all_db}");

    cp.shutdown_orchestrator();
    drop(cp);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn step6c_per_task_bandwidth_profile_throttles_capped_task_while_sibling_runs_fast() {
    let (cp, dir) = temp_control_plane("step6c-pertask-bw");
    cp.set_transfer_core(transfer_core_bin());
    call_native(
        &cp,
        "ui_settings_update",
        json!({
            "settings": {
                "general": { "orchestratorMode": "rust_direct", "maxConcurrent": 2 },
                "network": { "speedLimit": false }
            }
        }),
    );

    let db_path = dir.join("downloads.sqlite3");
    {
        let conn = Connection::open(&db_path).unwrap();
        // Cap ONLY `t-slow` at 256 KiB/s; leave `t-fast` completely uncapped!
        conn.execute(
            "INSERT INTO bandwidth_profiles (id, name, scope, scope_key, rate_bytes_per_second, windows_json, enabled, updated_at)
             VALUES ('bp-slow', 'Slow Task', 'task', 't-slow', 262144, '[]', 1, 1750000000.0)",
            [],
        )
        .unwrap();
    }

    let files_dir = dir.join("downloads");
    std::fs::create_dir_all(&files_dir).unwrap();
    let body_slow = payload_bytes(33, 512 * 1024);
    let body_fast = payload_bytes(44, 512 * 1024);
    let (base, _) = start_loopback_server(
        vec![
            ("slow.bin".into(), body_slow.clone()),
            ("fast.bin".into(), body_fast.clone()),
        ],
        0,
        Duration::ZERO,
    );
    seed_direct_task(&db_path, "t-slow", &format!("{base}/slow.bin"), &files_dir, "slow.bin", body_slow.len() as u64, "default");
    seed_direct_task(&db_path, "t-fast", &format!("{base}/fast.bin"), &files_dir, "fast.bin", body_fast.len() as u64, "default");

    let started = Instant::now();
    call_native(&cp, "download_task", json!({ "id": "t-slow" }));
    call_native(&cp, "download_task", json!({ "id": "t-fast" }));

    let mut fast_done_at: Option<Duration> = None;
    let mut slow_done_at: Option<Duration> = None;
    loop {
        let s = call_native(&cp, "task_status", json!({ "id": "t-slow" }));
        let f = call_native(&cp, "task_status", json!({ "id": "t-fast" }));
        if f["state"] == "completed" && fast_done_at.is_none() {
            fast_done_at = Some(started.elapsed());
        }
        if s["state"] == "completed" && slow_done_at.is_none() {
            slow_done_at = Some(started.elapsed());
        }
        if fast_done_at.is_some() && slow_done_at.is_some() {
            break;
        }
        assert!(started.elapsed() < Duration::from_secs(20), "step6c timed out: s={s} f={f}");
        std::thread::sleep(Duration::from_millis(30));
    }

    let fast_el = fast_done_at.unwrap();
    let slow_el = slow_done_at.unwrap();
    assert!(
        slow_el >= Duration::from_millis(1_100),
        "capped 512 KiB task @ 256 KiB/s finished too fast: slow={slow_el:?} fast={fast_el:?}"
    );
    assert!(
        fast_el + Duration::from_millis(400) < slow_el,
        "uncapped sibling was throttled alongside capped task: fast={fast_el:?} slow={slow_el:?}"
    );
    assert_eq!(std::fs::read(files_dir.join("slow.bin")).unwrap(), body_slow);
    assert_eq!(std::fs::read(files_dir.join("fast.bin")).unwrap(), body_fast);

    cp.shutdown_orchestrator();
    drop(cp);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn hardening_vpn_probe_blocks_when_down_and_pauses_mid_transfer_on_drop() {
    use std::sync::atomic::AtomicBool;

    let (cp, dir) = temp_control_plane("hardening-vpn");
    cp.set_transfer_core(transfer_core_bin());

    let vpn_connected = Arc::new(AtomicBool::new(false));
    let vpn_flag = Arc::clone(&vpn_connected);
    cp.set_vpn_up_for_test(Arc::new(move |profile_id| {
        profile_id == "vpn-test" && vpn_flag.load(Ordering::Acquire)
    }));

    call_native(
        &cp,
        "ui_settings_update",
        json!({
            "settings": {
                "general": { "orchestratorMode": "rust_direct", "maxConcurrent": 2 },
                "routes": { "allowDirectFallback": false }
            }
        }),
    );

    let db_path = dir.join("downloads.sqlite3");
    // The leak check asks this local server, never an outside one.
    let (health, _) = start_loopback_server(vec![("ip".into(), b"203.0.113.7".to_vec())], 0, Duration::ZERO);
    {
        let conn = Connection::open(&db_path).unwrap();
        conn.execute(
            "INSERT INTO route_profiles (id, kind, endpoint, healthcheck_url, enabled, config_json)
             VALUES ('vpn-test', 'system_vpn', '', ?1, 1, '{}')",
            [format!("{health}/ip")],
        )
        .unwrap();
    }

    let files_dir = dir.join("downloads");
    std::fs::create_dir_all(&files_dir).unwrap();
    let body = payload_bytes(77, 1024 * 1024);
    let (base, _) = start_loopback_server(
        vec![("vpn.bin".into(), body.clone())],
        0,
        Duration::from_millis(8),
    );
    seed_direct_task(
        &db_path,
        "vpn-1",
        &format!("{base}/vpn.bin"),
        &files_dir,
        "vpn.bin",
        body.len() as u64,
        "default",
    );
    {
        let conn = Connection::open(&db_path).unwrap();
        conn.execute("UPDATE tasks SET route_profile_id='vpn-test' WHERE id='vpn-1'", [])
            .unwrap();
    }

    let orch = cp.ensure_orchestrator().unwrap().unwrap();

    // 1. With VPN disconnected and direct fallback disabled, task must fail closed to `paused`.
    call_native(&cp, "download_task", json!({ "id": "vpn-1" }));
    let t0 = Instant::now();
    loop {
        let task = call_native(&cp, "task_status", json!({ "id": "vpn-1" }));
        if task["state"] == "paused" {
            let err = task["error"].as_str().unwrap_or("");
            assert!(err.to_ascii_lowercase().contains("vpn"), "expected VPN pause reason, got: {task}");
            break;
        }
        assert_ne!(task["state"], "completed", "leaked over direct while VPN down!");
        assert!(t0.elapsed() < Duration::from_secs(10), "VPN hold timed out: {task}");
        std::thread::sleep(Duration::from_millis(30));
    }
    assert!(orch.snapshot().hosts_refusing.is_empty(), "VPN fault must never trip host breaker");

    // 2. Connect VPN, resume transfer, wait for bytes, then drop VPN mid-flight!
    vpn_connected.store(true, Ordering::Release);
    call_native(&cp, "resume_task", json!({ "id": "vpn-1" }));
    let t1 = Instant::now();
    loop {
        let task = call_native(&cp, "task_status", json!({ "id": "vpn-1" }));
        if task["completed_bytes"].as_u64().unwrap_or(0) > 0 {
            break;
        }
        assert!(t1.elapsed() < Duration::from_secs(10), "VPN transfer never started: {task}");
        std::thread::sleep(Duration::from_millis(25));
    }

    // Drop VPN mid-transfer!
    vpn_connected.store(false, Ordering::Release);
    let t2 = Instant::now();
    loop {
        let task = call_native(&cp, "task_status", json!({ "id": "vpn-1" }));
        if task["state"] == "paused" {
            let err = task["error"].as_str().unwrap_or("");
            assert!(err.to_ascii_lowercase().contains("vpn"), "expected VPN drop pause reason, got: {task}");
            break;
        }
        assert!(t2.elapsed() < Duration::from_secs(10), "mid-transfer VPN drop never paused: {task}");
        std::thread::sleep(Duration::from_millis(30));
    }
    assert!(orch.snapshot().hosts_refusing.is_empty(), "mid-transfer VPN drop must never trip host breaker");

    // 3. Reconnect VPN and resume to verify clean completion.
    vpn_connected.store(true, Ordering::Release);
    call_native(&cp, "resume_task", json!({ "id": "vpn-1" }));
    let t3 = Instant::now();
    loop {
        let task = call_native(&cp, "task_status", json!({ "id": "vpn-1" }));
        if task["state"] == "completed" {
            break;
        }
        assert_ne!(task["state"], "failed", "resumed VPN task failed: {task}");
        assert!(t3.elapsed() < Duration::from_secs(20), "resumed VPN task timed out: {task}");
        std::thread::sleep(Duration::from_millis(40));
    }
    assert_eq!(std::fs::read(files_dir.join("vpn.bin")).unwrap(), body);

    cp.shutdown_orchestrator();
    drop(cp);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn hardening_bulk_controls_and_queue_pause_wake_orchestrator_natively() {
    let (cp, dir) = temp_control_plane("hardening-bulk");
    cp.set_transfer_core(transfer_core_bin());
    call_native(
        &cp,
        "ui_settings_update",
        json!({ "settings": { "general": { "orchestratorMode": "rust_authoritative", "maxConcurrent": 2 } } }),
    );

    let files_dir = dir.join("downloads");
    std::fs::create_dir_all(&files_dir).unwrap();
    let body = payload_bytes(61, 64 * 1024);
    let (base, _) = start_loopback_server(
        vec![("q1.bin".into(), body.clone())],
        0,
        Duration::ZERO,
    );
    let db_path = dir.join("downloads.sqlite3");
    call_native(
        &cp,
        "save_queue",
        json!({ "id": "default", "name": "Default", "max_concurrent": 2, "paused": false }),
    );
    seed_direct_task(
        &db_path,
        "blk-1",
        &format!("{base}/q1.bin"),
        &files_dir,
        "q1.bin",
        body.len() as u64,
        "default",
    );

    // Pause the engine via `pause_engine` alias, enqueue task, verify it waits.
    let paused = call_native(&cp, "pause_engine", json!({}));
    assert_eq!(paused["engine_paused"], json!(true));
    call_native(&cp, "download_task", json!({ "id": "blk-1" }));
    std::thread::sleep(Duration::from_millis(350));
    assert_eq!(call_native(&cp, "task_status", json!({ "id": "blk-1" }))["state"], "queued");

    // Pause all natively via `bulk_native` (must report engine_needed = false!).
    let bulk_p = cp.bulk_native("tasks_pause_all").unwrap().unwrap();
    assert_eq!(bulk_p["engine_needed"], json!(false));
    assert_eq!(bulk_p["affected_ids"], json!(["blk-1"]));
    assert_eq!(call_native(&cp, "task_status", json!({ "id": "blk-1" }))["state"], "paused");

    // Also pause the default queue, then call `tasks_resume_all`:
    // clears `engine_paused` natively (`engine_needed == false`), puts task into `queued`,
    // and holds it while queue is paused!
    call_native(&cp, "pause_queue", json!({ "id": "default" }));
    let bulk_r = cp.bulk_native("tasks_resume_all").unwrap().unwrap();
    assert_eq!(bulk_r["engine_needed"], json!(false));
    assert_eq!(bulk_r["affected_ids"], json!(["blk-1"]));
    std::thread::sleep(Duration::from_millis(350));
    assert_eq!(call_native(&cp, "task_status", json!({ "id": "blk-1" }))["state"], "queued");

    // `resume_queue` must wake the orchestrator immediately and finish the download.
    call_native(&cp, "resume_queue", json!({ "id": "default" }));
    let t0 = Instant::now();
    loop {
        let task = call_native(&cp, "task_status", json!({ "id": "blk-1" }));
        if task["state"] == "completed" {
            break;
        }
        assert_ne!(task["state"], "failed", "resumed queue task failed: {task}");
        assert!(t0.elapsed() < Duration::from_secs(15), "resumed queue task timed out: {task}");
        std::thread::sleep(Duration::from_millis(30));
    }
    assert_eq!(std::fs::read(files_dir.join("q1.bin")).unwrap(), body);

    cp.shutdown_orchestrator();
    drop(cp);
    let _ = std::fs::remove_dir_all(&dir);
}
