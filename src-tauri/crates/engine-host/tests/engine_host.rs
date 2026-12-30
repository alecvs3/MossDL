//! Runs the host the way a shell does. The ignored tests need `cargo build -p transfer-core` and,
//! for the Python one, the project's Python: `cargo test -p mossdl-engine-host -- --include-ignored`.

use mossdl_engine_host::{EngineHost, HostConfig};
use serde_json::{json, Value};
use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};

const SIZE: usize = 3 << 20;

fn body() -> Vec<u8> {
    (0..SIZE).map(|i| (i * 31 % 251) as u8).collect()
}

/// Serves `body()` slowly enough to pause it, with byte ranges.
fn serve() -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/sample.bin", listener.local_addr().unwrap());
    std::thread::spawn(move || {
        for socket in listener.incoming() {
            let mut socket = socket.unwrap();
            std::thread::spawn(move || {
                let mut buf = [0; 4096];
                let read = socket.read(&mut buf).unwrap_or(0);
                let request = String::from_utf8_lossy(&buf[..read]).to_lowercase();
                let range = request.lines().find_map(|line| line.strip_prefix("range: bytes=")).map(|range| {
                    let (from, to) = range.trim().split_once('-').unwrap();
                    (from.parse::<usize>().unwrap(), to.parse::<usize>().unwrap_or(SIZE - 1).min(SIZE - 1))
                });
                let (from, to) = range.unwrap_or((0, SIZE - 1));
                let status = if range.is_some() { "206 Partial Content" } else { "200 OK" };
                let head = format!(
                    "HTTP/1.1 {status}\r\nContent-Type: application/octet-stream\r\nAccept-Ranges: bytes\r\nETag: \"a\"\r\n\
                     Content-Range: bytes {from}-{to}/{SIZE}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    to + 1 - from
                );
                if socket.write_all(head.as_bytes()).is_err() || request.starts_with("head") {
                    return;
                }
                for chunk in body()[from..=to].chunks(16 << 10) {
                    if socket.write_all(chunk).is_err() {
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(8));
                }
            });
        }
    });
    url
}

fn start(name: &str, native_only: bool) -> (Arc<EngineHost>, PathBuf) {
    let dir = std::env::temp_dir().join(format!("mossdl-host-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    let config = HostConfig {
        data_dir: dir.join("data"),
        resource_dir: None,
        workspace: Some(PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap()),
        cnl_port: Some(0),
        native_only,
        rust_starts_all: false,
    };
    (EngineHost::start(config, Arc::new(|_, _| {})).unwrap(), dir)
}

fn wait_for(host: &EngineHost, id: &Value, what: &str, ready: impl Fn(&Value) -> bool) -> Value {
    let started = Instant::now();
    loop {
        let task = host.request("task_status", json!({ "id": id })).unwrap();
        if ready(&task) {
            return task;
        }
        assert_ne!(task["state"], "failed", "{task}");
        assert!(started.elapsed() < Duration::from_secs(20), "no {what}: {task}");
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn a_new_profile_works_without_python() {
    let (host, dir) = start("fresh", true);
    let snapshot = host.request("ui_snapshot", json!({})).unwrap();
    assert_eq!(snapshot["tasks"], json!([]));
    assert_eq!(snapshot["settings"]["general"]["onboardingCompleted"], false);

    let known = json!({ "sections": ["tasks", "settings"], "known_revisions": snapshot["section_revisions"] });
    assert_eq!(host.request("ui_snapshot", known.clone()).unwrap()["unchanged_sections"], json!(["tasks", "settings"]));
    host.request("ui_settings_update", json!({ "settings": { "appearance": { "themeName": "daylight" } } })).unwrap();
    assert_eq!(host.request("ui_snapshot", known).unwrap()["settings"]["appearance"]["themeName"], "daylight");
    assert!(host.request("ui_settings_update", json!({ "settings": { "appearance": { "nope": 1 } } })).is_err());

    let refused = host.request("engine_background_work", json!({})).unwrap_err();
    assert!(refused.contains("needs the Python engine"), "{refused}");
    assert!(!host.python_running());

    host.shutdown();
    assert_eq!(host.request("ui_snapshot", json!({})).unwrap_err(), "MossDL is closing");
    drop(host);
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn downloads_pause_resume_and_delete_without_python() {
    let (host, dir) = start("download", true);
    let files = dir.join("files");
    std::fs::create_dir_all(&files).unwrap();
    let task = host.request("add_task", json!({ "url": serve(), "destination": files })).unwrap();
    let id = task["id"].clone();
    host.request("download_task", json!({ "id": id })).unwrap();
    wait_for(&host, &id, "progress", |t| t["completed_bytes"].as_u64() > Some(0));
    assert_eq!(host.request("tasks_pause_all", json!({})).unwrap()["affected_ids"], json!([id]));
    assert_eq!(wait_for(&host, &id, "pause", |_| true)["state"], "paused");
    host.request("resume_task", json!({ "id": id })).unwrap();
    wait_for(&host, &id, "completion", |t| t["state"] == "completed");
    assert!(std::fs::read(files.join("sample.bin")).unwrap() == body(), "the file differs from what was served");
    let deleted = host.request("delete_task", json!({ "ids": [id], "delete_files": true, "recycle": false })).unwrap();
    assert_eq!(deleted["affected_ids"], json!([id]));
    assert!(!files.join("sample.bin").exists());
    assert!(!host.python_running());
    host.shutdown();
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
#[ignore = "starts the Python engine"]
fn python_starts_only_when_needed_and_stops_with_the_host() {
    let (host, dir) = start("python", false);
    host.request("ui_snapshot", json!({})).unwrap();
    assert!(!host.python_running());
    // Only the engine knows this, so it never becomes a native answer.
    let found = host.request("engine_background_work", json!({})).unwrap();
    assert!(found["work"].is_array(), "{found}");
    assert!(host.python_running());
    assert!(host.request("no_such_method", json!({})).is_err());
    assert!(host.python_running(), "an engine error must not stop the engine");
    host.shutdown();
    assert!(!host.python_running());
    let _ = std::fs::remove_dir_all(dir);
}

/// `inside.txt` holding "unpacked".
const ZIP: &[u8] = b"\x50\x4b\x03\x04\x14\x00\x00\x00\x00\x00\x00\x00\x21\x5c\x96\x62\x2f\xca\x08\x00\x00\x00\x08\x00\x00\x00\x0a\x00\x00\x00\x69\x6e\x73\x69\x64\x65\x2e\x74\x78\x74\x75\x6e\x70\x61\x63\x6b\x65\x64\x50\x4b\x01\x02\x14\x00\x14\x00\x00\x00\x00\x00\x00\x00\x21\x5c\x96\x62\x2f\xca\x08\x00\x00\x00\x08\x00\x00\x00\x0a\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x80\x01\x00\x00\x00\x00\x69\x6e\x73\x69\x64\x65\x2e\x74\x78\x74\x50\x4b\x05\x06\x00\x00\x00\x00\x01\x00\x01\x00\x38\x00\x00\x00\x30\x00\x00\x00\x00\x00";

#[test]
#[ignore = "starts the Python engine; requires cargo build -p transfer-core -p archive-worker"]
fn an_archive_downloaded_by_rust_is_unpacked_by_python() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/pack.zip", listener.local_addr().unwrap());
    std::thread::spawn(move || {
        for socket in listener.incoming() {
            let (mut socket, mut buf) = (socket.unwrap(), [0; 4096]);
            let read = socket.read(&mut buf).unwrap_or(0);
            let head = format!("HTTP/1.1 200 OK\r\nContent-Type: application/zip\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", ZIP.len());
            let _ = socket.write_all(head.as_bytes());
            if !buf[..read].starts_with(b"HEAD") {
                let _ = socket.write_all(ZIP);
            }
        }
    });
    let (host, dir) = start("unpack", false);
    let files = dir.join("files");
    let task = host.request("add_task", json!({ "url": url, "destination": files, "package_subfolder": false })).unwrap();
    assert_eq!(task["backend"], "rust-direct");
    host.request("download_task", json!({ "id": task["id"] })).unwrap();
    wait_for(&host, &task["id"], "completion", |t| t["state"] == "completed");
    let started = Instant::now();
    while std::fs::read(files.join("inside.txt")).ok().as_deref() != Some(b"unpacked") {
        let jobs = host.request("list_archive_jobs", json!({}));
        assert!(started.elapsed() < Duration::from_secs(40), "not unpacked: {jobs:?} {}", host.request("task_status", json!({ "id": task["id"] })).unwrap());
        std::thread::sleep(Duration::from_millis(100));
    }
    host.shutdown();
    let _ = std::fs::remove_dir_all(dir);
}

/// Real sites: `MOSSDL_LIVE_PAGES="https://… https://…"`. Stops each download after its first megabyte.
#[test]
#[ignore = "opens the pages named in MOSSDL_LIVE_PAGES"]
fn live_pages_download_without_python() {
    let pages = std::env::var("MOSSDL_LIVE_PAGES").expect("MOSSDL_LIVE_PAGES");
    let (host, dir) = start("live", true);
    let ids: Vec<Value> = pages.split_whitespace().map(|url| {
        let task = host.request("add_task", json!({ "url": url, "destination": dir.join("files"), "auto_extract": false }))
            .unwrap_or_else(|e| panic!("{url}: {e}"));
        println!("added {url}: {} {}", task["provider"], task["display_name"]);
        host.request("download_task", json!({ "id": task["id"] })).unwrap();
        task["id"].clone()
    }).collect();
    let (started, mut seen) = (Instant::now(), std::collections::HashMap::new());
    let mut missing = Vec::new();
    for id in &ids {
        loop {
            let task = host.request("task_status", json!({ "id": id })).unwrap();
            let step = format!("{} {} {}", task["state"], task["stage"], task["stage_detail"]);
            if seen.insert(id.to_string(), step.clone()).as_ref() != Some(&step) {
                println!("{:>5.1}s {} {step}", started.elapsed().as_secs_f32(), task["display_name"]);
            }
            let got = task["completed_bytes"].as_u64().unwrap_or(0);
            if got > 1 << 20 || task["state"] == "completed" {
                println!("OK {} {got} of {} bytes", task["display_name"], task["size"]);
                host.request("cancel_task", json!({ "id": id })).ok();
                break;
            }
            if task["state"] == "failed" || started.elapsed() > Duration::from_secs(150) {
                missing.push(format!("{} {}", task["source_url"], task["error"]));
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
    host.shutdown();
    let _ = std::fs::remove_dir_all(dir);
    assert!(missing.is_empty(), "{missing:#?}");
}

fn start_in_target_tmp(name: &str, native_only: bool) -> (Arc<EngineHost>, PathBuf) {
    let workspace = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let dir = workspace
        .join("src-tauri/target/tmp-host-tests")
        .join(format!("mossdl-host-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    let config = HostConfig {
        data_dir: dir.join("data"),
        resource_dir: None,
        workspace: Some(workspace),
        cnl_port: Some(0),
        native_only,
        rust_starts_all: false,
    };
    (EngineHost::start(config, Arc::new(|_, _| {})).unwrap(), dir)
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn orchestrator_rust_direct_downloads_and_extracts_zip_without_python() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/native_pack.zip", listener.local_addr().unwrap());
    std::thread::spawn(move || {
        for socket in listener.incoming().flatten() {
            let (mut socket, mut buf) = (socket, [0u8; 4096]);
            let read = socket.read(&mut buf).unwrap_or(0);
            let head = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/zip\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                ZIP.len()
            );
            let _ = socket.write_all(head.as_bytes());
            if !buf[..read].starts_with(b"HEAD") {
                let _ = socket.write_all(ZIP);
            }
        }
    });

    let (host, dir) = start_in_target_tmp("orch-zip", true);
    host.request(
        "ui_settings_update",
        json!({
            "settings": {
                "general": {
                    "orchestratorMode": "rust_direct",
                    "autoExtractArchives": true,
                    "packageSubfolder": false,
                    "deleteArchivesAfterExtract": false
                }
            }
        }),
    )
    .unwrap();

    let files = dir.join("files");
    std::fs::create_dir_all(&files).unwrap();
    let task = host
        .request(
            "add_task",
            json!({ "url": url, "destination": files, "package_subfolder": false }),
        )
        .unwrap();
    assert_eq!(task["backend"], "rust-direct");
    host.request("download_task", json!({ "id": task["id"] })).unwrap();
    wait_for(&host, &task["id"], "completion", |t| t["state"] == "completed");

    let started = Instant::now();
    while std::fs::read(files.join("inside.txt")).ok().as_deref() != Some(b"unpacked") {
        assert!(
            started.elapsed() < Duration::from_secs(20),
            "ArchiveSupervisor did not extract inside.txt natively"
        );
        std::thread::sleep(Duration::from_millis(50));
    }
    assert!(
        !host.python_running(),
        "rust_direct download + archive extraction must never wake Python"
    );

    host.shutdown();
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
#[ignore = "starts the Python engine; requires cargo build -p transfer-core"]
fn orchestrator_rust_authoritative_wakes_python_only_for_resolve_and_keeps_sqlite_clean() {
    let payload: Vec<u8> = (0..128 * 1024).map(|i| ((i * 17 + 9) % 251) as u8).collect();
    let expected = payload.clone();
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    std::thread::spawn(move || {
        for stream in listener.incoming().flatten() {
            let payload = payload.clone();
            std::thread::spawn(move || {
                let mut stream = stream;
                let mut buf = [0u8; 4096];
                let n = stream.read(&mut buf).unwrap_or(0);
                let req = String::from_utf8_lossy(&buf[..n]);
                let first_line = req.lines().next().unwrap_or("");
                let is_head = first_line.starts_with("HEAD ");
                if first_line.contains("/resolve-me") {
                    let loc = format!("http://{addr}/secret_payload.bin?sig=SECRET_HOST_E2E_TOKEN");
                    let resp = format!(
                        "HTTP/1.1 302 Found\r\nLocation: {loc}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                    );
                    let _ = stream.write_all(resp.as_bytes());
                    return;
                }
                if first_line.contains("/secret_payload.bin") && first_line.contains("sig=SECRET_HOST_E2E_TOKEN") {
                    let head = format!(
                        "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Disposition: attachment; filename=\"secret_payload.bin\"\r\nAccept-Ranges: bytes\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        payload.len()
                    );
                    let _ = stream.write_all(head.as_bytes());
                    if !is_head {
                        let _ = stream.write_all(&payload);
                    }
                    return;
                }
                let _ = stream.write_all(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
            });
        }
    });

    let (host, dir) = start_in_target_tmp("orch-auth-py", false);
    host.request(
        "ui_settings_update",
        json!({ "settings": { "general": { "orchestratorMode": "rust_authoritative" } } }),
    )
    .unwrap();
    assert!(!host.python_running(), "setting orchestratorMode must not wake Python");

    let files = dir.join("files");
    std::fs::create_dir_all(&files).unwrap();
    let resolve_url = format!("http://{addr}/resolve-me");

    // Seed an unresolved non-generic task directly in SQLite so RustOrchestrator owns the
    // lease and wakes real Python strictly for `resolve_task_for_rust`.
    let db_path = dir.join("data/downloads.sqlite3");
    {
        let conn = rusqlite::Connection::open(&db_path).unwrap();
        conn.execute(
            "INSERT INTO tasks (id, source_url, destination, display_name, provider, state, resolved_json, backend, queue_id, created_at, updated_at)
             VALUES ('e2e-resolve-1', ?1, ?2, '', 'custom_locker', 'paused', '[]', 'rust', 'default', 1750000000.0, 1750000000.0)",
            rusqlite::params![resolve_url, files.to_string_lossy()],
        )
        .unwrap();
    }

    host.request("download_task", json!({ "id": "e2e-resolve-1" })).unwrap();
    let started = Instant::now();
    loop {
        let task = host.request("task_status", json!({ "id": "e2e-resolve-1" })).unwrap();
        if task["state"] == "completed" {
            break;
        }
        assert_ne!(task["state"], "failed", "authoritative resolve E2E failed: {task}");
        assert!(started.elapsed() < Duration::from_secs(30), "authoritative resolve E2E timed out: {task}");
        std::thread::sleep(Duration::from_millis(60));
    }

    assert!(
        host.python_running(),
        "Python should have woken lazily to handle resolve_task_for_rust"
    );
    assert_eq!(std::fs::read(files.join("secret_payload.bin")).unwrap(), expected);

    // ORCH-G2: signed redirect token must NEVER appear anywhere in SQLite!
    let conn = rusqlite::Connection::open(&db_path).unwrap();
    let (rjson, hjson, src): (String, String, String) = conn
        .query_row(
            "SELECT resolved_json, request_headers_json, source_url FROM tasks WHERE id='e2e-resolve-1'",
            [],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .unwrap();
    let combined = format!("{rjson} {hjson} {src}");
    assert!(
        !combined.contains("SECRET_HOST_E2E_TOKEN"),
        "ephemeral signed token leaked into SQLite: {combined}"
    );

    host.shutdown();
    let _ = std::fs::remove_dir_all(dir);
}

/// Serves each file whole, by its name.
fn serve_files(files: Vec<(&'static str, Vec<u8>)>) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    std::thread::spawn(move || {
        for mut socket in listener.incoming().flatten() {
            let mut buf = [0u8; 4096];
            let read = socket.read(&mut buf).unwrap_or(0);
            let request = String::from_utf8_lossy(&buf[..read]).into_owned();
            let path = request.split_whitespace().nth(1).unwrap_or("/").trim_start_matches('/').to_owned();
            let Some((_, body)) = files.iter().find(|(name, _)| *name == path) else {
                let _ = socket.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                continue;
            };
            let head = format!("HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len());
            let _ = socket.write_all(head.as_bytes());
            if !request.starts_with("HEAD") {
                let _ = socket.write_all(body);
            }
        }
    });
    base
}

/// The parts of a set and a locked archive, downloaded by the Rust scheduler and unpacked by the real engine.
#[test]
#[ignore = "starts the Python engine; requires cargo build -p transfer-core -p archive-worker"]
fn sets_and_locked_archives_of_the_rust_scheduler_are_unpacked_by_python_once() {
    let mut locked = ZIP.to_vec();
    locked[6] = 1; // "encrypted", in both headers
    locked[48 + 8] = 1;
    let base = serve_files(vec![("set.zip.001", ZIP[..60].to_vec()), ("set.zip.002", ZIP[60..].to_vec()), ("locked.zip", locked)]);
    let (host, dir) = start_in_target_tmp("orch-sets", false);
    host.request("ui_settings_update", json!({ "settings": { "general": { "orchestratorMode": "rust_authoritative" } } })).unwrap();
    let files = dir.join("files");
    let add = |name: &str| {
        let task = host.request("add_task", json!({ "url": format!("{base}/{name}"), "destination": files })).unwrap();
        host.request("download_task", json!({ "id": task["id"] })).unwrap();
        wait_for(&host, &task["id"], name, |t| t["state"] == "completed");
        task["id"].clone()
    };
    let jobs = || host.request("list_archive_jobs", json!({})).unwrap().as_array().cloned().unwrap_or_default();

    add("set.zip.001");
    std::thread::sleep(Duration::from_secs(1));
    assert!(jobs().is_empty(), "unpacking began with one part of two: {:?}", jobs());
    add("set.zip.002");
    let id = add("locked.zip");

    let started = Instant::now();
    loop {
        let all = jobs();
        let set = all.iter().filter(|j| j["input_path"].as_str().is_some_and(|p| p.contains("set.zip"))).collect::<Vec<_>>();
        let lock = all.iter().filter(|j| j["task_id"] == id).collect::<Vec<_>>();
        if set.len() == 1 && set[0]["state"] == "completed" && lock.len() == 1 && lock[0]["state"] == "needs_user" {
            assert!(!lock[0]["id"].as_str().unwrap().starts_with("arc-"), "the engine's own job was expected");
            break;
        }
        assert!(started.elapsed() < Duration::from_secs(60), "not unpacked: {all:#?} {}", host.request("task_status", json!({ "id": id })).unwrap());
        std::thread::sleep(Duration::from_millis(100));
    }
    let unpacked = std::fs::read_dir(&files).unwrap().flatten().filter(|e| e.path().join("inside.txt").is_file()).count();
    assert!(unpacked == 1 || files.join("inside.txt").is_file(), "the set's file is missing");
    host.shutdown();
    let _ = std::fs::remove_dir_all(dir);
}

/// The proxy setting is the engine's to follow on another route, so Rust hands this download over.
#[test]
#[ignore = "starts the Python engine; requires cargo build -p transfer-core"]
fn a_download_handed_to_python_can_be_paused_resumed_and_cancelled() {
    let (host, dir) = start_in_target_tmp("orch-handover", false);
    let url = serve(); // Also the proxy: it answers any address with the file.
    let proxy = url.trim_start_matches("http://").trim_end_matches("/sample.bin");
    for settings in [
        json!({ "general": { "orchestratorMode": "rust_authoritative" } }), // Python reads the mode when it starts.
        json!({ "network": { "proxy": true, "proxyAddr": proxy, "connectionsPerFile": 1 } }),
    ] {
        host.request("ui_settings_update", json!({ "settings": settings })).unwrap();
    }
    let files = dir.join("files");
    std::fs::create_dir_all(&files).unwrap();
    let db_path = dir.join("data/downloads.sqlite3");
    let lease = |id: &str| -> Option<String> {
        rusqlite::Connection::open(&db_path).unwrap().query_row("SELECT lease_id FROM tasks WHERE id=?1", [id], |r| r.get(0)).unwrap()
    };
    let on_disk = || -> u64 {
        std::fs::read_dir(&files).unwrap().flatten().filter(|f| f.path().extension().is_some_and(|e| e == "part"))
            .map(|f| f.metadata().map(|m| m.len()).unwrap_or(0)).sum()
    };
    let begin = |id: &str| {
        let item = json!([{ "provider": "generic", "source_url": url, "display_name": format!("{id}.bin"), "relative_path": format!("{id}.bin"), "size": SIZE }]);
        rusqlite::Connection::open(&db_path).unwrap().execute(
            "INSERT INTO tasks (id, source_url, destination, display_name, provider, state, size, resolved_json, backend, queue_id, route_profile_id, created_at, updated_at)
             VALUES (?1, ?2, ?3, ?1 || '.bin', 'generic', 'paused', ?4, ?5, 'rust', 'default', 'direct', 1750000000.0, 1750000000.0)",
            rusqlite::params![id, url, files.to_string_lossy(), SIZE as i64, item.to_string()],
        ).unwrap();
        host.request("download_task", json!({ "id": id })).unwrap();
        wait_for(&host, &json!(id), "progress", |t| t["state"] == "downloading" && t["completed_bytes"].as_u64() > Some(0));
        let owner = lease(id);
        assert!(owner.as_deref().is_some_and(|l| !l.starts_with("rust:")), "Python does not run {id}: {owner:?}");
    };

    begin("one");
    host.request("pause_task", json!({ "id": "one" })).unwrap();
    wait_for(&host, &json!("one"), "pause", |t| t["state"] == "paused" && t["speed_bytes_per_second"] == 0.0);
    std::thread::sleep(Duration::from_millis(500)); // For blocks that were already on their way.
    let before = on_disk();
    std::thread::sleep(Duration::from_secs(1));
    assert_eq!((on_disk(), host.request("task_status", json!({ "id": "one" })).unwrap()["state"].as_str()), (before, Some("paused")));
    host.request("resume_task", json!({ "id": "one" })).unwrap();
    wait_for(&host, &json!("one"), "finish", |t| t["state"] == "completed");
    assert_eq!(std::fs::read(files.join("one.bin")).unwrap(), body());

    begin("two");
    host.request("cancel_task", json!({ "id": "two" })).unwrap();
    std::thread::sleep(Duration::from_secs(4)); // Longer than the rest of the file would take.
    assert_eq!(host.request("task_status", json!({ "id": "two" })).unwrap()["state"], "canceled");
    assert!(!files.join("two.bin").exists());
    host.shutdown();
    let _ = std::fs::remove_dir_all(dir);
}
