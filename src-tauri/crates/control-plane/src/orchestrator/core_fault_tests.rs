//! What survives a stopped transfer-core and an expired link, and what stops at a bound.

use super::handover_tests::App;
use super::runner::{core_request_with_bw, SharedCoreSession, MAX_CORE_STOPS};
use super::speed_limits::{SentLimits, SpeedLimits};
use super::torture_tests::{payload_bytes, seed_direct_task, start_loopback_server, temp_control_plane, transfer_core_bin};
use crate::control_plane::direct_url::{build_transfer_core_download_params, DirectProbeMeta};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const KIB: u64 = 1024;

/// Seconds a 768 KiB download takes.
fn seconds(session: &SharedCoreSession, limits: &SpeedLimits, dir: &Path, name: &str, between: impl FnOnce()) -> f64 {
    let body = payload_bytes(5, 768 * 1024);
    let (base, _) = start_loopback_server(vec![(name.into(), body)], 0, Duration::from_millis(2));
    let meta = DirectProbeMeta {
        final_url: format!("{base}/{name}"), filename: name.into(), size: Some(768 * KIB), accept_ranges: true, content_type: None,
    };
    let params = build_transfer_core_download_params(name, &meta, dir);
    let started = Instant::now();
    let replies = core_request_with_bw(session, &transfer_core_bin(), None, limits, "download", params).unwrap();
    between();
    loop {
        let reply = replies.recv_timeout(Duration::from_secs(20)).unwrap();
        assert!(reply["error"].is_null(), "{reply}");
        if !reply["result"].is_null() {
            return started.elapsed().as_secs_f64();
        }
    }
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_new_transfer_core_gets_the_speed_limits_again() {
    let (cp, dir) = temp_control_plane("limits");
    let session: SharedCoreSession = Arc::new(Mutex::new(None));
    let limits: Arc<SpeedLimits> = Arc::default();
    let mut sent = SentLimits::default();
    let stop = || session.lock().unwrap().as_mut().unwrap().kill_now();

    let free = seconds(&session, &limits, &dir, "free.bin", || {});
    assert!(free < 1.5, "an unlimited download took {free:.1}s");

    let caps = |id: &str| HashMap::from([(id.to_owned(), 256 * KIB)]);
    sent.sync(&limits, &session, None, caps("capped.bin")).unwrap();
    stop();
    let capped = seconds(&session, &limits, &dir, "capped.bin", || {
        sent.sync(&limits, &session, None, caps("capped.bin")).unwrap();
    });
    assert!(capped > 1.5, "the download's own limit was lost: {capped:.1}s");

    sent.sync(&limits, &session, Some(256 * KIB), HashMap::new()).unwrap();
    stop();
    let global = seconds(&session, &limits, &dir, "global.bin", || {});
    assert!(global > 1.5, "the global limit was lost: {global:.1}s");
    drop(session.lock().unwrap().take());
    drop(cp);
    let _ = std::fs::remove_dir_all(dir);
}

/// A program that ends at once, as a broken transfer-core would.
fn broken_core() -> PathBuf {
    if cfg!(windows) { PathBuf::from(r"C:\Windows\System32\hostname.exe") } else { PathBuf::from("/bin/true") }
}

#[test]
fn a_transfer_core_that_keeps_stopping_fails_the_download() {
    let (cp, dir) = temp_control_plane("core-stops");
    cp.set_transfer_core(broken_core());
    cp.store().unwrap().unwrap().update_settings(&json!({ "general": { "orchestratorMode": "rust_direct" } })).unwrap();
    let db = dir.join("downloads.sqlite3");
    seed_direct_task(&db, "t", "http://127.0.0.1:9/f.bin", &dir.join("files"), "f.bin", 64, "default");
    cp.try_handle_native("download_task", &json!({ "id": "t" }), false).unwrap();
    let start = Instant::now();
    let task = loop {
        let task = cp.store().unwrap().unwrap().get_task("t").unwrap().unwrap();
        if task["state"] == "failed" {
            break task;
        }
        assert!(start.elapsed() < Duration::from_secs(20), "still trying: {task}");
        std::thread::sleep(Duration::from_millis(25));
    };
    assert!(task["error"].as_str().unwrap().contains(&format!("{MAX_CORE_STOPS} times")), "{task}");
    let tries: u32 = Connection::open(&db).unwrap().query_row("SELECT count(*) FROM retry_attempts", [], |r| r.get(0)).unwrap();
    assert_eq!(tries, MAX_CORE_STOPS - 1);
    cp.shutdown_orchestrator();
    drop(cp);
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn an_expired_link_is_looked_up_again_and_never_stored() {
    let base = Arc::new(Mutex::new(String::new()));
    let (known, lookups) = (Arc::clone(&base), Arc::new(AtomicUsize::new(0)));
    let app = App::new("expired-link", "rust_authoritative", Box::new(move |method, _| {
        (method == "resolve_task_for_rust").then(|| {
            let page = known.lock().unwrap().replace("page.html", "");
            let name = if lookups.fetch_add(1, Ordering::AcqRel) == 0 { "gone.bin?sig=OLDSECRET" } else { "file.bin?sig=FRESHSECRET" };
            let item = json!({ "direct_url": format!("{page}{name}"), "relative_path": "file.bin", "size": 4096, "metadata": { "accept_ranges": true } });
            json!({ "outcome": "resolved", "provider": "demo_locker", "items": [item] })
        })
    }));
    *base.lock().unwrap() = app.url.clone();
    app.add("t", "rust");
    app.ask("download_task", "t").unwrap();
    // A new link that is refused at once is the engine's to sort out. It fails there, and Retry starts here again.
    app.until("handover", || app.count("download_task:t") == 1 && app.state("t") == "downloading");
    super::handover_tests::set(&app.db(), "t", "failed", None);
    app.ask("retry_task", "t").unwrap();
    app.until("completion", || app.state("t") == "completed");
    assert_eq!(app.count("resolve_task_for_rust:t"), 2);
    let stored: Vec<u8> = ["downloads.sqlite3", "downloads.sqlite3-wal"].iter()
        .flat_map(|name| std::fs::read(app.dir.join(name)).unwrap_or_default()).collect();
    for secret in ["OLDSECRET", "FRESHSECRET"] {
        assert!(!stored.windows(secret.len()).any(|w| w == secret.as_bytes()), "{secret} is in the database");
    }
    app.done();
}

#[test]
fn an_error_that_quotes_a_signed_link_still_ends_the_download() {
    let (cp, dir) = temp_control_plane("secret-error");
    let db = dir.join("downloads.sqlite3");
    seed_direct_task(&db, "t", "http://127.0.0.1/f.bin", &dir, "f.bin", 64, "default");
    let actor = super::db_actor::DbActor::spawn(&db, cp.store().unwrap().unwrap(), None).unwrap();
    assert!(actor.enqueue_task("t", None).unwrap());
    let lease = actor.acquire_rust_lease("t", 1, "downloading").unwrap().unwrap();
    let error = "HTTP 403 for https://cdn.example/f.bin?token=TOPSECRET";
    actor.record_retry_attempt("t", "http", error, Some(403), 1.0).unwrap();
    assert!(actor.complete_or_fail("t", &lease.lease_id, "failed", None, None, Some(error), Some(error), false, None).unwrap());
    let conn = Connection::open(&db).unwrap();
    let row: (String, Value, Value, String) = conn.query_row(
        "SELECT state, json_quote(error), json_quote(paused_reason), (SELECT error FROM retry_attempts) FROM tasks",
        [], |r| Ok((r.get(0)?, json!(r.get::<_, String>(1)?), json!(r.get::<_, String>(2)?), r.get(3)?)),
    ).unwrap();
    assert_eq!(row.0, "failed");
    let all = format!("{} {} {}", row.1, row.2, row.3);
    assert_eq!((all.matches("HTTP 403 for https://cdn.example/f.bin").count(), all.contains("TOPSECRET")), (3, false), "{all}");
    drop(actor);
    drop(cp);
    let _ = std::fs::remove_dir_all(dir);
}

/// The pump reads the pause and the list one after the other, so it can plan a start that was just forbidden.
#[test]
fn nothing_starts_once_everything_is_paused() {
    let (cp, dir) = temp_control_plane("paused-lease");
    let db = dir.join("downloads.sqlite3");
    let actor = super::db_actor::DbActor::spawn(&db, cp.store().unwrap().unwrap(), None).unwrap();
    seed_direct_task(&db, "a", "http://127.0.0.1:9/a.bin", &dir, "a.bin", 10, "default");
    rusqlite::Connection::open(&db).unwrap().execute("UPDATE tasks SET state='queued'", []).unwrap();
    actor.set_engine_paused(true).unwrap();
    assert!(actor.acquire_rust_lease("a", 1, "downloading").unwrap().is_none());
    actor.set_engine_paused(false).unwrap();
    assert!(actor.acquire_rust_lease("a", 2, "downloading").unwrap().is_some());
}
