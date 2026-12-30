//! Real tunnels to `wg-test-peer`, a WireGuard server on this computer. Only through a tunnel does `test.internal` exist.
//!
//! `cargo build -p transfer-core --features transfer-core/test-helpers`, then
//! `cargo test -p mossdl-control-plane --lib tunnels -- --include-ignored`

use crate::control_plane::router::{RouteDecision, RustControlPlane};
use crate::orchestrator::torture_tests::{payload_bytes, start_loopback_server, transfer_core_bin};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

struct Peer {
    child: Child,
    conf: String,
}

impl Peer {
    fn start() -> Self {
        let path = transfer_core_bin().with_file_name(format!("wg-test-peer{}", std::env::consts::EXE_SUFFIX));
        let mut child = Command::new(path).stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().expect("build wg-test-peer first");
        let mut line = String::new();
        BufReader::new(child.stdout.take().unwrap()).read_line(&mut line).unwrap();
        let conf = serde_json::from_str::<Value>(&line).unwrap()["conf"].as_str().unwrap().to_owned();
        Self { child, conf }
    }
}

impl Drop for Peer {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

struct App {
    dir: PathBuf,
    cp: Arc<RustControlPlane>,
}

impl App {
    fn new(name: &str) -> Self {
        static SEQ: AtomicU64 = AtomicU64::new(0);
        let dir = std::env::temp_dir().join(format!("mossdl_tunnel_{name}_{}_{}", std::process::id(), SEQ.fetch_add(1, Ordering::Relaxed)));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        drop(crate::control_plane::store::RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).unwrap());
        let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {}));
        cp.set_transfer_core(transfer_core_bin());
        Self { dir, cp: Arc::new(cp) }
    }

    fn ask(&self, method: &str, params: Value) -> Result<Value, String> {
        match self.cp.try_handle_native(method, &params, false)? {
            RouteDecision::Handled(value) => Ok(value),
            RouteDecision::ForwardToPython { reason } => panic!("{method} would wake Python: {reason}"),
        }
    }

    fn call(&self, method: &str, params: Value) -> Value {
        self.ask(method, params).unwrap()
    }

    fn save(&self, id: &str, conf: &str) -> Value {
        self.call("route_save_wireguard", json!({ "id": id, "conf_text": conf }))
    }

    fn up(&self) -> Vec<String> {
        self.call("tunnel_status", json!({})).as_object().unwrap().keys().cloned().collect()
    }

    fn download(&self, url: &str, size: u64) -> Value {
        self.cp.store().unwrap().unwrap().with_conn(|c| c.execute(
            "INSERT INTO tasks(id,source_url,destination,display_name,provider,state,size,resolved_json,backend,queue_id,route_profile_id,created_at,updated_at)
             VALUES ('t',?1,?2,'f.bin','generic','paused',?3,?4,'rust-direct','default','wg',1,1)",
            rusqlite::params![url, self.dir.join("files").to_string_lossy(), size as i64, json!([{ "provider": "generic", "source_url": url,
                "display_name": "f.bin", "relative_path": "f.bin", "size": size, "metadata": { "accept_ranges": true } }]).to_string()],
        ).map_err(|e| e.to_string())).unwrap();
        let _ = self.ask("download_task", json!({ "id": "t" }));
        let started = Instant::now();
        loop {
            let task = self.call("task_status", json!({ "id": "t" }));
            if started.elapsed() > Duration::from_millis(500) && matches!(task["state"].as_str(), Some("paused" | "failed" | "completed")) {
                return task;
            }
            assert!(started.elapsed() < Duration::from_secs(60), "{task}");
            std::thread::sleep(Duration::from_millis(50));
        }
    }
}

impl Drop for App {
    fn drop(&mut self) {
        self.cp.clear_on_exit();
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

#[test]
#[ignore = "needs transfer-core and wg-test-peer"]
fn a_download_a_check_and_the_status_use_one_tunnel_without_python() {
    let (peer, app) = (Peer::start(), App::new("download"));
    let saved = app.save("wg", &peer.conf);
    assert!(!app.call("route_list", json!({})).to_string().contains("PrivateKey"), "keys belong in the keychain");
    app.call("route_save", json!({ "id": "wg", "kind": "wireguard", "tunnel": "core", "endpoint": saved["endpoint"],
        "credential_ref": saved["credential_ref"], "healthcheck_url": "http://test.internal/small" }));
    let health = app.call("route_health", json!({ "profile_id": "wg" }));
    assert_eq!((&health["healthy"], &health["public_ip"]), (&json!(true), &json!("hello")), "{health}");
    let socks = app.call("tunnel_status", json!({}))["wg"]["socks"].clone();
    let done = app.download("http://test.internal/bulk", 32 << 20);
    assert_eq!((&done["state"], done["completed_bytes"].as_u64()), (&json!("completed"), Some(32 << 20)), "{done}");
    assert_eq!(app.call("tunnel_status", json!({}))["wg"]["socks"], socks);
}

#[test]
#[ignore = "needs transfer-core and wg-test-peer"]
fn without_its_tunnel_a_download_waits_and_nothing_goes_out() {
    let app = App::new("down");
    let conf = { Peer::start().conf.clone() }; // the server is gone again
    app.save("wg", &conf);
    let (base, hits) = start_loopback_server(vec![("f.bin".into(), payload_bytes(1, 1000))], 0, Duration::ZERO);
    let task = app.download(&format!("{base}/f.bin"), 1000);
    assert_eq!(task["state"], "paused", "{task}");
    assert!(task["error"].as_str().is_some_and(|why| why.contains("wg did not connect")), "{task}");
    assert_eq!(hits.load(Ordering::Relaxed), 0, "the server was asked without the tunnel");
    let started = Instant::now();
    std::thread::scope(|all| (0..4).for_each(|_| { all.spawn(|| assert!(app.cp.host_call("tunnel_ensure", &json!({ "route_id": "wg" })).is_err())); }));
    assert!(started.elapsed() < Duration::from_secs(18), "those who wait together share one try");
    let health = app.call("route_health", json!({ "profile_id": "wg" }));
    assert!(health["healthy"] == false && health["error"].as_str().unwrap().starts_with("Tunnel unavailable: "), "{health}");
}

#[test]
#[ignore = "needs transfer-core and wg-test-peer"]
fn a_tunnel_is_made_again_after_a_crash_and_closed_when_unused() {
    let (peer, app) = (Peer::start(), App::new("again"));
    app.save("wg", &peer.conf);
    let ensure = || app.cp.host_call("tunnel_ensure", &json!({ "route_id": "wg" })).unwrap()["socks"].as_str().unwrap().to_owned();
    let first = ensure();
    assert_eq!(first, ensure());
    app.cp.tunnels.kill_core_for_test();
    assert!(std::net::TcpStream::connect(&first).is_err(), "a lost tunnel must refuse connections");
    assert!(app.up().is_empty());
    assert!(std::net::TcpStream::connect(ensure()).is_ok());

    let store = app.cp.store().unwrap().unwrap();
    store.set_setting("active_route_profile", &json!("wg")).unwrap();
    app.cp.tunnels.retain(&HashSet::new());
    assert_eq!(app.up(), ["wg"], "the active route keeps its tunnel");
    store.set_setting("active_route_profile", &json!("direct")).unwrap();
    app.cp.host_call("tunnel_retain", &json!({ "keep": ["wg"] })).unwrap();
    assert_eq!(app.up(), ["wg"], "the engine uses it");
    app.cp.host_call("tunnel_retain", &json!({ "keep": ["direct"] })).unwrap();
    assert!(app.up().is_empty());
}

#[test]
#[ignore = "needs transfer-core and wg-test-peer"]
fn new_keys_and_a_deleted_route_close_the_tunnel() {
    let (peer, app) = (Peer::start(), App::new("keys"));
    let reference = app.save("wg", &peer.conf)["credential_ref"].as_str().unwrap().to_owned();
    let ensure = || app.cp.host_call("tunnel_ensure", &json!({ "route_id": "wg" })).unwrap();
    ensure();
    assert_eq!(app.save("wg", &peer.conf)["credential_ref"], reference.as_str(), "one route has one key");
    assert!(app.up().is_empty());
    ensure();
    app.call("route_save", json!({ "id": "twin", "kind": "wireguard", "credential_ref": reference }));
    app.call("route_delete", json!({ "profile_id": "wg" }));
    assert!(app.up().is_empty());
    assert!(app.cp.secrets.resolve(&reference).unwrap().is_some(), "another route still uses the key");
    app.call("route_delete", json!({ "profile_id": "twin" }));
    assert_eq!(app.cp.secrets.resolve(&reference).unwrap(), None);
}

#[test]
fn a_provider_with_a_key_per_connection_never_wakes_python() {
    let app = App::new("exchange");
    let reference = app.cp.secrets.put(r#"{"provider":"pia"}"#, "wireguard_device", None).unwrap();
    app.call("route_save", json!({ "id": "wg-pia-x", "kind": "wireguard", "endpoint": "192.0.2.1:1337", "credential_ref": reference }));
    let refused = app.cp.host_call("tunnel_ensure", &json!({ "route_id": "wg-pia-x" })).unwrap_err();
    assert!(refused.contains("PIA: sign in again"), "{refused}");
    let health = app.call("route_health", json!({ "profile_id": "wg-pia-x" }));
    assert_ne!(health["healthy"], true, "{health}");
    assert!(app.up().is_empty());
    assert!(app.cp.host_call("tunnel_ensure", &json!({ "route_id": "never" })).is_err());
    assert!(app.cp.host_call("delete_task", &json!({})).is_err());
}
