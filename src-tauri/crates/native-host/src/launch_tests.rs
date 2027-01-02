use super::*;
use crate::{read_frame, write_frame, BRIDGE_INFO_FILENAME};
use serde_json::json;
use std::net::TcpListener;

#[test]
fn only_explicit_hello_can_launch() {
    let mut hello = json!({
        "version": PROTOCOL_VERSION, "type":"hello", "request_id":"req",
        "origin":{"extension_origin":"moz-extension://test"}
    });
    let check = |v: &Value| requested(&serde_json::to_vec(v).unwrap());
    assert!(!check(&hello));
    hello["launch_app"] = json!("true");
    assert!(!check(&hello));
    hello["launch_app"] = json!(true);
    assert!(check(&hello));
    for kind in [
        "candidate_batch",
        "session_sync",
        "challenge_return",
        "status",
    ] {
        hello["type"] = json!(kind);
        assert!(!check(&hello));
    }
    hello["type"] = json!("hello");
    hello["version"] = json!("browser-capture/2");
    assert!(!check(&hello));
}

#[test]
fn startup_is_bounded_and_a_second_host_never_launches() {
    let dir = std::env::temp_dir().join(format!("mossdl-lock-{}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    let _lock = fs::File::create(dir.join("browser_launch.lock")).unwrap();
    _lock.try_lock().unwrap();
    let result = wait_for_bridge(&dir, Duration::from_millis(5), || {
        panic!("duplicate launch")
    });
    assert!(result.unwrap_err().contains("timed out"));
    drop(_lock);
    fs::remove_dir_all(dir).unwrap();
}

#[test]
fn readiness_requires_auth_and_reloads_stale_metadata() {
    let dir = std::env::temp_dir().join(format!("mossdl-auth-{}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
    let port = listener.local_addr().unwrap().port();
    let path = dir.join(BRIDGE_INFO_FILENAME);
    fs::write(&path, json!({"port":port,"token":"stale"}).to_string()).unwrap();
    let server = std::thread::spawn(move || {
        for token in ["stale", "current"] {
            let (mut socket, _) = listener.accept().unwrap();
            let auth = read_frame(&mut socket).unwrap().unwrap();
            assert_eq!(
                serde_json::from_slice::<Value>(&auth).unwrap()["auth"],
                token
            );
            write_frame(
                &mut socket,
                json!({"ok":token=="current"}).to_string().as_bytes(),
            )
            .unwrap();
        }
    });
    let stream = wait_for_bridge(&dir, Duration::from_secs(3), || {
        fs::write(path, json!({"port":port,"token":"current"}).to_string()).unwrap();
        Command::new(std::env::current_exe().unwrap())
            .arg("--list")
            .stdout(Stdio::null())
            .spawn()
            .map_err(|e| e.to_string())
    })
    .unwrap();
    assert_eq!(stream.peer_addr().unwrap().port(), port);
    server.join().unwrap();
    fs::remove_dir_all(dir).unwrap();
}
