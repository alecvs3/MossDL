//! The real Python engine on a WireGuard route: the tunnel is Rust's, and the engine asks for its address, also
//! while it is still starting. In a file of its own because it turns the system keychain off for the whole process.
//!
//! `cargo build -p transfer-core --features transfer-core/test-helpers`, then
//! `cargo test -p mossdl-engine-host --test tunnels -- --include-ignored`

use mossdl_engine_host::{EngineHost, HostConfig};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::time::{Duration, Instant};

#[test]
#[ignore = "starts the Python engine; needs transfer-core and wg-test-peer"]
fn the_engine_uses_the_tunnel_rust_owns_from_its_first_moment() {
    std::env::set_var("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring");
    let workspace = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
    let peer = workspace.join("src-tauri/target/debug").join(format!("wg-test-peer{}", std::env::consts::EXE_SUFFIX));
    let mut peer = Command::new(peer).stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().expect("build wg-test-peer first");
    let mut line = String::new();
    BufReader::new(peer.stdout.take().unwrap()).read_line(&mut line).unwrap();
    let conf = serde_json::from_str::<Value>(&line).unwrap()["conf"].clone();

    let dir = std::env::temp_dir().join(format!("mossdl-host-tunnels-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    let config = HostConfig { data_dir: dir.join("data"), resource_dir: None, workspace: Some(workspace), cnl_port: Some(0), native_only: false, rust_starts_all: false };
    let host = EngineHost::start(config, Arc::new(|_, _| {})).unwrap();
    let ask = |method: &str, params: Value| host.request(method, params).unwrap_or_else(|e| panic!("{method}: {e}"));
    let connected = || {
        let started = Instant::now();
        loop {
            let status = ask("vpn_status", json!({}));
            if status["route_state"]["proxy"] == true {
                return status;
            }
            assert!(started.elapsed() < Duration::from_secs(30), "not connected: {status}");
            std::thread::sleep(Duration::from_millis(100));
        }
    };

    let saved = ask("route_save_wireguard", json!({ "id": "wg", "conf_text": conf }));
    ask("route_save", json!({ "id": "wg", "kind": "wireguard", "tunnel": "core", "endpoint": saved["endpoint"],
        "credential_ref": saved["credential_ref"], "healthcheck_url": "http://test.internal/small" }));
    assert!(!host.python_running());
    ask("ui_settings_update", json!({ "settings": { "routes": { "activeLocation": "wg" } } }));
    assert!(!host.python_running(), "Rust activates a route by itself");
    ask("engine_background_work", json!({})); // Only the engine knows this, so it starts, with the route already active.
    assert!(host.python_running());
    let first = connected();
    let health = ask("route_health", json!({ "profile_id": "wg" }));
    assert_eq!((&health["healthy"], &health["public_ip"]), (&json!(true), &json!("hello")), "{health}");
    let owned = ask("tunnel_status", json!({}));
    assert_eq!(first["tunnels"]["wg"]["socks"], owned["wg"]["socks"], "there is one tunnel");

    // A new engine asks before it reads any request, and finds the tunnel still open.
    host.restart_python().unwrap();
    assert_eq!(connected()["tunnels"]["wg"]["socks"], owned["wg"]["socks"]);

    ask("vpn_disconnect", json!({}));
    assert_eq!(ask("tunnel_status", json!({})), json!({}));
    host.shutdown();
    let _ = peer.kill();
    let _ = peer.wait();
    let _ = std::fs::remove_dir_all(dir);
}
