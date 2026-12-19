use super::*;
use crate::control_plane::router::{RouteDecision, RustControlPlane};
use std::{
    io::{Read, Write},
    net::TcpListener,
    sync::Arc,
    thread,
    time::{Duration, Instant},
};

#[test]
fn policy_precedes_probe() {
    let dir = temp_test_dir("direct_policy");
    drop(create_v8_db(&dir.join("downloads.sqlite3")));
    let cp =
        RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {}));
    cp.set_transfer_core(dir.join("absent"));
    for url in [
        "https://example.com/a.zip",
        "https://example.com/page",
        "https://mega.nz/file/test.pdf",
        "ftp://x/a.bin",
    ] {
        assert_eq!(
            cp.try_handle_native("intake_analyze", &json!({"url":url}), false)
                .unwrap(),
            RouteDecision::ForwardToPython {
                reason: "provider_or_non_file"
            }
        );
    }
    cp.try_handle_native(
        "ui_settings_update",
        &json!({"settings":{"network":{"proxy":true}}}),
        false,
    )
    .unwrap();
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
        RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {}));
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
    assert!(matches!(
        cp.try_handle_native(
            "intake_analyze",
            &json!({"url":url.replace("test","page")}),
            false
        )
        .unwrap(),
        RouteDecision::ForwardToPython {
            reason: "direct_probe_failed"
        }
    ));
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
