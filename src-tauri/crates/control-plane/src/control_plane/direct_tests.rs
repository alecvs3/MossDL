use super::*;
use crate::control_plane::direct_url::DirectProbeMeta;
use crate::control_plane::router::{RouteDecision, RustControlPlane};
use std::{
    io::{Read, Write},
    net::TcpListener,
    sync::Arc,
    thread,
    time::{Duration, Instant},
};

fn store_settings(dir: &std::path::Path, patch: Value) {
    RustTaskStore::open(&dir.join("downloads.sqlite3")).unwrap().update_settings(&patch).unwrap();
}

#[test]
fn policy_precedes_probe() {
    let dir = temp_test_dir("direct_policy");
    drop(create_v8_db(&dir.join("downloads.sqlite3")));
    let cp =
        RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {})).without_scheduler();
    cp.set_transfer_core(dir.join("absent"));
    for url in [
        "https://example.com/a.part1.rar",
        "https://example.com/page",
        "https://mega.nz/file/test.pdf",
        "ftp://x/a.bin",
    ] {
        assert_eq!(
            cp.direct.intake(&cp.store().unwrap().unwrap(), "intake_analyze", &json!({"url":url})).unwrap(),
            RouteDecision::ForwardToPython {
                reason: "provider_or_non_file"
            }
        );
    }
    // Stored by an older version: route changes are now forwarded to the engine.
    store_settings(&dir, json!({"network":{"proxy":true}}));
    assert_eq!(
        cp.try_handle_native(
            "add_task",
            &json!({"url":"https://example.com/test.bin"}),
            false
        )
        .unwrap(),
        RouteDecision::ForwardToPython {
            reason: "route_or_bandwidth_policy"
        }
    );
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn direct_lifecycle_without_python() {
    let dir = temp_test_dir("direct_e2e");
    drop(create_v8_db(&dir.join("downloads.sqlite3")));
    let cp =
        RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {})).without_scheduler();
    let executable = std::env::current_exe().unwrap();
    let helper_name = format!("transfer-core{}", std::env::consts::EXE_SUFFIX);
    let helper = executable
        .ancestors()
        .map(|directory| directory.join(&helper_name))
        .find(|candidate| candidate.is_file())
        .expect("build transfer-core in the test target directory first");
    cp.set_transfer_core(helper);
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/test.bin", listener.local_addr().unwrap());
    let server = thread::spawn(move || {
        for stream in listener.incoming() {
            let mut socket = stream.unwrap();
            let mut buf = [0; 4096];
            let n = socket.read(&mut buf).unwrap();
            let req = String::from_utf8_lossy(&buf[..n]);
            if req.starts_with("QUIT") {
                break;
            }
            let mime = if req.contains("/page.bin") {
                "text/html"
            } else {
                "application/octet-stream"
            };
            thread::spawn(move || {
                if write!(socket,"HTTP/1.1 200 OK\r\nContent-Type: {mime}\r\nContent-Length: 1048576\r\nConnection: close\r\n\r\n").is_ok()&&!buf.starts_with(b"HEAD"){
         for _ in 0..64 {
           if socket.write_all(&[42;16384]).is_err(){break}
           thread::sleep(Duration::from_millis(10));
         }
       }
            });
        }
    });
    let call = |method: &str, p: Value| match cp.try_handle_native(method, &p, false).unwrap() {
        RouteDecision::Handled(v) => v,
        other => panic!("{method} would wake Python: {other:?}"),
    };
    assert_eq!(call("intake_analyze", json!({"url":url.replace("test","page")}))["kind"], "page");
    assert_eq!(call("intake_analyze", json!({"url":url}))["kind"], "file");
    assert_eq!(
        call("inspect_url", json!({"url":url}))["provider_id"],
        "generic"
    );
    let task = call(
        "add_task",
        json!({"url":url,"destination":dir,"auto_extract":true,"package_subfolder":true}),
    );
    let id = json!({"id":task["id"]});
    let wait = |complete: bool| {
        let start = Instant::now();
        loop {
            let t = call("task_status", id.clone());
            assert_ne!(t["state"], "failed", "{t}");
            if complete && t["state"] == "completed"
                || !complete && t["speed_bytes_per_second"].as_f64().unwrap() > 0.
            {
                break;
            }
            assert!(start.elapsed() < Duration::from_secs(8), "{t}");
            thread::sleep(Duration::from_millis(10));
        }
    };
    call("download_task", id.clone());
    wait(false);
    assert_eq!(call("pause_task", id.clone())["state"], "paused");
    call("resume_task", id.clone());
    assert_eq!(call("cancel_task", id.clone())["state"], "canceled");
    call("retry_task", id.clone());
    wait(true);
    assert_eq!(fs::read(dir.join("test.bin")).unwrap(), vec![42; 1048576]);
    assert_eq!(call("history_list", json!({}))[0]["id"], task["id"]);
    // "Download again": only when the finished file is gone.
    assert!(cp.try_handle_native("retry_task", &id, false).unwrap_err().contains("already exists"));
    assert_eq!(call("task_status", id.clone())["state"], "completed");
    fs::remove_file(dir.join("test.bin")).unwrap();
    assert!(cp.try_handle_native("resume_task", &id, false).is_err());
    call("retry_task", id.clone());
    wait(true);
    assert_eq!(fs::read(dir.join("test.bin")).unwrap(), vec![42; 1048576]);
    call(
        "delete_task",
        json!({"id":task["id"],"delete_files":true,"recycle":false}),
    );
    assert!(!dir.join("test.bin").exists());
    assert_eq!(call("history_list", json!({}))[0]["id"], task["id"]);
    let second = call("add_task", json!({"url":url,"destination":dir}));
    let id = json!({"id":second["id"]});
    fs::write(dir.join("test.bin"), b"existing file").unwrap();
    assert!(cp
        .try_handle_native("download_task", &id, false)
        .unwrap_err()
        .contains("already exists"));
    assert_eq!(fs::read(dir.join("test.bin")).unwrap(), b"existing file");
    fs::remove_file(dir.join("test.bin")).unwrap();
    call("download_task", id.clone());
    assert!(cp
        .try_handle_native(
            "pause_task",
            &json!({"id":id["id"],"expected_revision":-1}),
            false
        )
        .is_err());
    let deleted = call(
        "delete_task",
        json!({"ids":[id["id"]],"delete_files":true,"recycle":false}),
    );
    assert_eq!(deleted["affected_ids"][0], id["id"]);
    assert!(!dir.join("test.bin").exists());
    std::net::TcpStream::connect(url.split('/').nth(2).unwrap())
        .unwrap()
        .write_all(b"QUIT")
        .unwrap();
    server.join().unwrap();
}

#[test]
fn route_policy_blocks_invalid_or_disabled_routes() {
    let dir = temp_test_dir("direct_route_policy");
    let conn = create_v8_db(&dir.join("downloads.sqlite3"));
    conn.execute_batch(
        "INSERT INTO route_profiles (id, kind, endpoint, credential_ref, region, healthcheck_url, enabled, config_json) VALUES
         ('disabled-vpn', 'system_vpn', NULL, NULL, 'Test', NULL, 0, '{}'),
         ('bad-proxy', 'http_proxy', 'ftp://127.0.0.1:8080', NULL, NULL, NULL, 1, '{}'),
         ('cred-proxy', 'http_proxy', 'http://127.0.0.1:8080', 'keychain://proxy/none', NULL, NULL, 1, '{}'),
         ('wg-1', 'wireguard', NULL, NULL, NULL, NULL, 1, '{}'),
         ('settings-proxy', 'http_proxy', 'http://127.0.0.1:8080', NULL, NULL, NULL, 1, '{}'),
         ('missing-vpn', 'system_vpn', NULL, NULL, 'Nowhere', NULL, 1, '{}');",
    )
    .unwrap();
    drop(conn);
    let cp =
        RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {})).without_scheduler();
    cp.set_transfer_core(dir.join("absent"));
    store_settings(&dir, json!({"routes":{"allowDirectFallback":false}}));

    assert!(cp
        .try_handle_native(
            "intake_analyze",
            &json!({"url":"https://example.com/a.bin","route_profile_id":"disabled-vpn"}),
            true,
        )
        .unwrap_err()
        .contains("disabled"));
    assert!(cp
        .try_handle_native(
            "intake_analyze",
            &json!({"url":"https://example.com/a.bin","route_profile_id":"bad-proxy"}),
            true,
        )
        .unwrap_err()
        .contains("scheme"));
    let missing_vpn = cp.try_handle_native(
        "intake_analyze",
        &json!({"url":"https://example.com/a.bin","route_profile_id":"missing-vpn"}),
        true,
    );
    assert!(missing_vpn
        .unwrap_err()
        .contains("Nowhere is off. Reconnect it, then press Resume"));
    assert!(cp
        .try_handle_native(
            "intake_analyze",
            &json!({"url":"https://example.com/a.bin","route_profile_id":"cred-proxy"}),
            true,
        )
        .unwrap_err()
        .contains("missing from the keychain"));
    assert_eq!(
        cp.try_handle_native(
            "intake_analyze",
            &json!({"url":"https://example.com/a.bin","route_profile_id":"wg-1"}),
            true,
        )
        .unwrap(),
        RouteDecision::ForwardToPython {
            reason: "wireguard_requires_python"
        }
    );
    store_settings(&dir, json!({"network":{"proxy":true},"routes":{"activeLocation":"settings-proxy"}}));
    assert_eq!(
        cp.direct.intake(&cp.store().unwrap().unwrap(), "intake_analyze", &json!({"url":"https://example.com/a.bin"})).unwrap(),
        RouteDecision::ForwardToPython {
            reason: "direct_core_unavailable"
        }
    );
    assert_eq!(
        cp.try_handle_native(
            "add_task",
            &json!({"url":"https://example.com/a.bin","referrer":"https://example.com/page"}),
            true,
        )
        .unwrap(),
        RouteDecision::ForwardToPython {
            reason: "requires_password_or_origin_context"
        }
    );
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn intake_runs_natively_while_python_running_and_counts_python_tasks() {
    let dir = temp_test_dir("direct_py_running");
    let db_path = dir.join("downloads.sqlite3");
    drop(create_v8_db(&db_path));
    let cp =
        RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {})).without_scheduler();
    let executable = std::env::current_exe().unwrap();
    let helper_name = format!("transfer-core{}", std::env::consts::EXE_SUFFIX);
    let helper = executable
        .ancestors()
        .map(|directory| directory.join(&helper_name))
        .find(|candidate| candidate.is_file())
        .expect("build transfer-core in the test target directory first");
    cp.set_transfer_core(helper);

    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    let url = format!("http://{addr}/item.bin");
    let server = thread::spawn(move || {
        for stream in listener.incoming() {
            let mut socket = stream.unwrap();
            let mut buf = [0; 4096];
            let n = socket.read(&mut buf).unwrap();
            let req = String::from_utf8_lossy(&buf[..n]);
            if req.starts_with("QUIT") {
                break;
            }
            let _ = write!(socket, "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: 4096\r\nConnection: close\r\n\r\n");
        }
    });

    // Eligible direct URL stays native even when python_running=true.
    match cp
        .try_handle_native("intake_analyze", &json!({"url":url}), true)
        .unwrap()
    {
        RouteDecision::Handled(v) => assert_eq!(v["kind"], "file"),
        other => panic!("expected native intake while python runs, got {other:?}"),
    }
    let task = match cp
        .try_handle_native("add_task", &json!({"url":url,"destination":dir}), true)
        .unwrap()
    {
        RouteDecision::Handled(v) => v,
        other => panic!("expected native add_task while python runs, got {other:?}"),
    };
    assert_eq!(task["backend"], "rust-direct");

    // Combined maxConcurrent cap counts active non-direct Python rows.
    cp.try_handle_native(
        "ui_settings_update",
        &json!({"settings":{"general":{"maxConcurrent":1}}}),
        false,
    )
    .unwrap();
    let conn = rusqlite::Connection::open(&db_path).unwrap();
    conn.execute(
        "INSERT INTO tasks (id, source_url, destination, display_name, provider, state, resolved_json, backend, created_at, updated_at)
         VALUES ('py-active', 'https://example.com/other.bin', ?1, 'other.bin', 'generic', 'downloading', '[]', 'rust', 1.0, 1.0)",
        [dir.to_string_lossy().to_string()],
    )
    .unwrap();
    drop(conn);
    assert_eq!(
        cp.try_handle_native("download_task", &json!({"id":task["id"]}), true)
            .unwrap(),
        RouteDecision::ForwardToPython {
            reason: "direct_scheduler_policy"
        }
    );

    // Dead proxy URL fails closed during probe (never connects directly).
    let dead_port = {
        let sock = TcpListener::bind("127.0.0.1:0").unwrap();
        sock.local_addr().unwrap().port()
    };
    let dead_proxy = format!("http://127.0.0.1:{dead_port}");
    let conn = rusqlite::Connection::open(&db_path).unwrap();
    conn.execute(
        "INSERT INTO route_profiles (id, kind, endpoint, credential_ref, region, healthcheck_url, enabled, config_json)
         VALUES ('dead-proxy', 'http_proxy', ?1, NULL, NULL, NULL, 1, '{}')",
        [dead_proxy],
    )
    .unwrap();
    drop(conn);
    let seen = cp.try_handle_native("intake_analyze", &json!({"url":url,"route_profile_id":"dead-proxy"}), true).unwrap();
    assert!(matches!(&seen, RouteDecision::Handled(answer) if answer["kind"] == "unknown"), "the server answers, so it was asked without the proxy: {seen:?}");

    std::net::TcpStream::connect(addr)
        .unwrap()
        .write_all(b"QUIT")
        .unwrap();
    server.join().unwrap();
}

#[test]
fn stale_attempt_cannot_mutate_a_restarted_transfer() {
    let dir = temp_test_dir("direct_generation");
    let path = dir.join("downloads.sqlite3");
    let db = create_v8_db(&path);
    db.execute_batch(
        "INSERT INTO tasks(id,source_url,destination,state,backend)
        VALUES ('native','https://example.com/a.bin','tmp','paused','rust-direct'),
               ('provider','https://example.com/b','tmp','downloading','python');",
    )
    .unwrap();
    let store = RustTaskStore::open(&path).unwrap();
    let old = store.start_direct("native", 0, "downloading").unwrap();
    store
        .update_direct("native", old, "canceled", None, None, 0., None)
        .unwrap();
    let current = store.start_direct("native", 2, "downloading").unwrap();
    for state in ["downloading", "completed", "failed", "paused", "canceled"] {
        assert!(store
            .update_direct("native", old, state, Some(99), None, 0., None)
            .is_err());
    }
    assert_eq!(
        store.get_task("native").unwrap().unwrap()["completed_bytes"],
        0
    );
    assert_eq!(
        store.get_task("provider").unwrap().unwrap()["state"],
        "downloading"
    );
    assert!(store.list_history(10).unwrap().is_empty());
    store
        .update_direct("native", current, "completed", Some(10), Some(10), 0., None)
        .unwrap();
    assert_eq!(store.list_history(10).unwrap().len(), 1);
}

#[test]
fn live_progress_overlays_reads_without_db_write_and_fences_stale_attempts() {
    let dir = temp_test_dir("direct_live_overlay");
    let path = dir.join("downloads.sqlite3");
    let db = create_v8_db(&path);
    db.execute_batch(
        "INSERT INTO tasks(id,source_url,destination,state,backend)
         VALUES ('t1','https://example.com/a.bin','tmp','paused','rust-direct');",
    )
    .unwrap();
    let store = RustTaskStore::open(&path).unwrap();
    let attempt1 = store.start_direct("t1", 0, "downloading").unwrap();
    let rev_before = store.live_progress_revision();

    // Live progress updates get_task/list_tasks in memory without touching SQLite.
    store.record_live_progress("t1", attempt1, Some(4096), Some(8192), 1024.0);
    assert!(store.live_progress_revision() > rev_before);
    let task = store.get_task("t1").unwrap().unwrap();
    assert_eq!(task["completed_bytes"], 4096);
    assert_eq!(task["size"], 8192);
    assert_eq!(task["speed_bytes_per_second"], 1024.0);
    let db_bytes: i64 = db
        .query_row("SELECT completed_bytes FROM tasks WHERE id='t1'", [], |r| r.get(0))
        .unwrap();
    assert_eq!(db_bytes, 0, "live overlay must not write SQLite on intermediate ticks");

    // Pausing clears the live overlay and commits durably.
    store
        .update_direct("t1", attempt1, "paused", Some(4096), Some(8192), 0.0, None)
        .unwrap();
    let attempt2 = store.start_direct("t1", 2, "downloading").unwrap();
    // Stale attempt1 tick must NOT overlay attempt2.
    store.record_live_progress("t1", attempt1, Some(9999), Some(8192), 500.0);
    assert_eq!(store.get_task("t1").unwrap().unwrap()["completed_bytes"], 4096);
    // Current attempt2 tick overlays cleanly.
    store.record_live_progress("t1", attempt2, Some(6144), Some(8192), 2048.0);
    assert_eq!(store.get_task("t1").unwrap().unwrap()["completed_bytes"], 6144);
}

#[test]
#[ignore = "needs the transfer-core helper"]
fn pause_resume_and_stop_all_include_native_downloads() {
    let dir = temp_test_dir("direct_bulk");
    let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {})).without_scheduler();
    let name = format!("transfer-core{}", std::env::consts::EXE_SUFFIX);
    let exe = std::env::current_exe().unwrap();
    cp.set_transfer_core(exe.ancestors().map(|d| d.join(&name)).find(|c| c.is_file()).expect("build transfer-core first"));
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/slow.bin", listener.local_addr().unwrap());
    thread::spawn(move || {
        for stream in listener.incoming() {
            let mut socket = stream.unwrap();
            thread::spawn(move || {
                let mut buf = [0; 4096];
                let _ = socket.read(&mut buf);
                if write!(socket, "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: 8388608\r\nConnection: close\r\n\r\n").is_ok()
                    && !buf.starts_with(b"HEAD")
                {
                    while socket.write_all(&[42; 8192]).is_ok() {
                        thread::sleep(Duration::from_millis(20));
                    }
                }
            });
        }
    });
    let call = |method: &str, p: Value| match cp.try_handle_native(method, &p, false).unwrap() {
        RouteDecision::Handled(v) => v,
        other => panic!("{method}: {other:?}"),
    };
    let id = call("add_task", json!({"url":url,"destination":dir}))["id"].as_str().unwrap().to_owned();
    call("download_task", json!({"id":id}));
    let state = || cp.store().unwrap().unwrap().get_task(&id).unwrap().unwrap()["state"].clone();
    for (method, expected) in [("tasks_pause_all", "paused"), ("tasks_resume_all", "downloading"), ("tasks_stop_all", "canceled")] {
        let done = cp.bulk_native(method).unwrap().unwrap();
        assert_eq!(done["affected_ids"], json!([id]), "{method}: {done}");
        assert_eq!(done["engine_needed"], false);
        assert_eq!(state(), expected);
    }
}

#[test]
fn a_link_that_is_already_listed_is_left_to_python() {
    let dir = temp_test_dir("direct_same_link");
    let path = dir.join("downloads.sqlite3");
    drop(create_v8_db(&path));
    let store = RustTaskStore::open(&path).unwrap();
    let add = |url: &str, folder: &str, name: &str| {
        let meta = DirectProbeMeta {
            final_url: url.into(),
            filename: name.into(),
            size: Some(10),
            accept_ranges: true,
            content_type: None,
        };
        store
            .add_direct(url, &dir.join(folder), &meta, "direct", &json!({}))
            .unwrap()
            .is_some()
    };
    assert!(add("https://example.com/a.bin", "one", "a.bin"));
    assert!(!add("https://example.com/a.bin", "two", "a.bin"));
    assert!(!add("https://example.com/a.bin", "one", "renamed.bin"));
    assert!(add("https://example.com/b.bin", "two", "a.bin"));
}
