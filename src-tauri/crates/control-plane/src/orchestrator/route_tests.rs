//! The route a download is on must hold for every request it makes, as on the native path
//! (`direct_route.rs`, `vpn_watch.rs`). Local servers and a test VPN probe only.
//!
//! `cargo test -p mossdl-control-plane --lib orchestrator::route_tests -- --include-ignored`

use super::torture_tests::{
    call_native, payload_bytes, seed_direct_task, start_loopback_server, temp_control_plane,
    transfer_core_bin,
};
use crate::control_plane::router::RustControlPlane;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

type Calls = Arc<Mutex<Vec<(String, Value)>>>;
type Lookup = Box<dyn Fn() -> Value + Send + Sync>;

struct App {
    cp: RustControlPlane,
    dir: PathBuf,
    url: String,
    /// Requests that reached the file server.
    hits: Arc<AtomicUsize>,
    vpn: Arc<AtomicBool>,
    calls: Calls,
    lookup: Arc<Mutex<Option<Lookup>>>,
    body: Vec<u8>,
}

impl App {
    fn new(name: &str, engine: bool) -> Self {
        let (cp, dir) = temp_control_plane(name);
        cp.set_transfer_core(transfer_core_bin());
        let vpn = Arc::new(AtomicBool::new(true));
        let up = Arc::clone(&vpn);
        cp.set_vpn_up_for_test(Arc::new(move |_| up.load(Ordering::Acquire)));
        let calls: Calls = Arc::default();
        let lookup: Arc<Mutex<Option<Lookup>>> = Arc::default();
        if engine {
            let (calls, lookup) = (Arc::clone(&calls), Arc::clone(&lookup));
            cp.set_engine_caller(Arc::new(move |method, params| {
                calls.lock().unwrap().push((method.to_string(), params));
                Ok(match (method, lookup.lock().unwrap().as_ref()) {
                    ("resolve_task_for_rust", Some(answer)) => answer(),
                    _ => json!({}),
                })
            }));
        }
        let body = payload_bytes(5, 64 * 1024);
        let (base, hits) = start_loopback_server(vec![("f.bin".into(), body.clone())], 0, Duration::ZERO);
        let app = Self { cp, dir, url: format!("{base}/f.bin"), hits, vpn, calls, lookup, body };
        app.settings(json!({"general": {"orchestratorMode": "rust_direct"}}));
        seed_direct_task(&app.db(), "t", &app.url, &app.files(), "f.bin", app.body.len() as u64, "default");
        app
    }

    fn db(&self) -> PathBuf {
        self.dir.join("downloads.sqlite3")
    }

    fn files(&self) -> PathBuf {
        self.dir.join("downloads")
    }

    fn settings(&self, patch: Value) {
        self.cp.store().unwrap().unwrap().update_settings(&patch).unwrap();
    }

    fn sql(&self, sql: &str, value: &str) {
        Connection::open(self.db()).unwrap().execute(sql, params![value]).unwrap();
    }

    /// Put the task on a new route.
    fn route(&self, id: &str, kind: &str, endpoint: &str, credential: Option<&str>, health: Option<&str>) {
        Connection::open(self.db()).unwrap().execute(
            "INSERT INTO route_profiles (id, kind, endpoint, credential_ref, healthcheck_url, enabled, config_json)
             VALUES (?1, ?2, ?3, ?4, ?5, 1, '{}')",
            params![id, kind, endpoint, credential, health],
        ).unwrap();
        self.sql("UPDATE tasks SET route_profile_id=?1", id);
    }

    /// A strict or forgiving VPN route whose leak check asks a local server.
    fn vpn_route(&self, allow_direct: bool) -> Arc<AtomicUsize> {
        let (base, asked) = start_loopback_server(vec![("ip".into(), b"203.0.113.7".to_vec())], 0, Duration::ZERO);
        self.route("sys-nosuchvpn", "system_vpn", "", None, Some(&format!("{base}/ip")));
        self.settings(json!({"routes": {"allowDirectFallback": allow_direct}}));
        asked
    }

    /// The address has to be found by the engine; `answer` plays it.
    fn looked_up(&self, answer: impl Fn() -> Value + Send + Sync + 'static) {
        self.sql("UPDATE tasks SET provider=?1", "demo_locker");
        *self.lookup.lock().unwrap() = Some(Box::new(answer));
    }

    fn found(&self) -> impl Fn() -> Value + Send + Sync + 'static {
        let url = self.url.clone();
        move || json!({"outcome": "resolved", "provider": "demo_locker",
                       "items": [{"direct_url": url, "relative_path": "f.bin", "accept_ranges": true}]})
    }

    fn task(&self) -> Value {
        call_native(&self.cp, "task_status", json!({"id": "t"}))
    }

    fn start(&self) {
        call_native(&self.cp, "download_task", json!({"id": "t"}));
    }

    fn until(&self, what: &str, done: impl Fn(&Value) -> bool) -> Value {
        let start = Instant::now();
        loop {
            let task = self.task();
            if done(&task) {
                return task;
            }
            assert!(start.elapsed() < Duration::from_secs(10), "{what} timed out: {task}");
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    /// Start, and wait until the runner is finished with it.
    fn run(&self) -> Value {
        self.start();
        let task = self.until("run", |t| matches!(t["state"].as_str(), Some("paused" | "failed" | "completed" | "canceled")));
        std::thread::sleep(Duration::from_millis(300));
        task
    }

    fn called(&self, method: &str) -> Vec<Value> {
        self.calls.lock().unwrap().iter().filter(|c| c.0 == method).map(|c| c.1.clone()).collect()
    }

    fn file_requests(&self) -> usize {
        self.hits.load(Ordering::Relaxed)
    }

    fn assert_handed_over(&self) {
        self.run();
        assert_eq!(self.file_requests(), 0, "Rust fetched the file itself");
        let calls = self.called("download_task");
        assert_eq!(calls.len(), 1, "not handed to the engine: {}", self.task());
        assert_eq!(calls[0]["_rust_handed_off"], true);
        assert_eq!(calls[0]["route_profile_id"], self.task()["route_profile_id"]);
    }

    fn done(self) {
        self.cp.shutdown_orchestrator();
        let dir = self.dir.clone();
        drop(self);
        let _ = std::fs::remove_dir_all(dir);
    }
}

fn proxy() -> (String, Arc<AtomicUsize>) {
    start_loopback_server(vec![], 0, Duration::ZERO)
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_proxy_is_used_only_with_its_sign_in() {
    let app = App::new("route-cred", true);
    let (endpoint, used) = proxy();
    app.route("px", "http_proxy", &endpoint, Some("keychain://proxy/px"), None);
    let task = app.run();
    assert_eq!((task["state"].as_str(), used.load(Ordering::Relaxed), app.file_requests()), (Some("failed"), 0, 0), "{task}");
    assert!(task["error"].as_str().unwrap().contains("missing from the keychain"), "{task}");
    app.cp.secrets.set("proxy/px", "me:hidden").unwrap();
    call_native(&app.cp, "retry_task", json!({"id": "t"}));
    app.until("the proxy", |_| used.load(Ordering::Relaxed) > 0);
    assert_eq!(app.file_requests(), 0, "the proxy was bypassed");
    assert!(!app.task().to_string().contains("hidden"));
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_proxy_address_that_is_not_allowed_is_not_used() {
    let app = App::new("route-bad-proxy", true);
    let (endpoint, used) = proxy();
    app.route("px", "http_proxy", &endpoint.replace("http://", "http://user:pw@"), None, None);
    let task = app.run();
    assert_eq!(used.load(Ordering::Relaxed) + app.file_requests(), 0, "{task}");
    assert_eq!(task["state"], "failed");
    assert!(task["error"].as_str().unwrap().contains("keychain"), "{task}");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn the_proxy_setting_is_not_bypassed() {
    let app = App::new("route-setting-proxy", true);
    app.settings(json!({"network": {"proxy": true}}));
    app.sql("UPDATE tasks SET route_profile_id=?1", "direct");
    app.assert_handed_over();
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn wireguard_is_left_to_the_engine() {
    let app = App::new("route-wireguard", true);
    app.route("wg", "wireguard", "", None, None);
    app.assert_handed_over();
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn tailscale_that_is_off_is_not_replaced_by_the_normal_connection() {
    let app = App::new("route-tailscale", true);
    app.route("sys-tailscale", "system_vpn", "", None, None);
    app.settings(json!({"routes": {"allowDirectFallback": false}}));
    app.vpn.store(false, Ordering::Release);
    let task = app.run();
    assert_eq!((task["state"].as_str(), app.file_requests()), (Some("paused"), 0), "{task}");
    assert!(app.called("download_task").is_empty(), "handed to the engine");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_route_rust_cannot_serve_waits_with_a_reason_when_there_is_no_engine() {
    let app = App::new("route-no-engine", false);
    app.route("wg", "wireguard", "", None, None);
    let task = app.run();
    assert_eq!((task["state"].as_str(), app.file_requests()), (Some("paused"), 0), "{task}");
    assert!(task["error"].as_str().unwrap().contains("Python engine"), "{task}");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_failed_leak_check_holds_the_download() {
    let app = App::new("route-leak", true);
    let (base, _) = proxy(); // Answers 404, so the check fails.
    app.route("sys-nosuchvpn", "system_vpn", "", None, Some(&format!("{base}/ip")));
    app.settings(json!({"routes": {"allowDirectFallback": false}}));
    let task = app.run();
    assert_eq!((task["state"].as_str(), app.file_requests()), (Some("paused"), 0), "{task}");
    assert!(task["error"].as_str().unwrap().contains("internet check failed"), "{task}");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_working_vpn_is_leak_checked_once_and_then_used() {
    let app = App::new("route-leak-ok", true);
    let asked = app.vpn_route(false);
    let task = app.run();
    assert_eq!(task["state"], "completed", "{task}");
    assert!(asked.load(Ordering::Relaxed) >= 1, "no leak check");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_vpn_that_drops_during_the_lookup_sends_nothing() {
    let app = App::new("route-drop-lookup", true);
    app.vpn_route(false);
    let (vpn, found) = (Arc::clone(&app.vpn), app.found());
    app.looked_up(move || {
        vpn.store(false, Ordering::Release);
        found()
    });
    let task = app.run();
    assert_eq!((task["state"].as_str(), app.file_requests()), (Some("paused"), 0), "{task}");
    assert_eq!(task["error"], "sys-nosuchvpn is off. Reconnect it, then press Resume");
    assert_eq!(app.called("resolve_task_for_rust")[0]["route_profile_id"], "sys-nosuchvpn");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_lookup_that_fails_because_the_vpn_dropped_pauses() {
    let app = App::new("route-drop-fail", true);
    app.vpn_route(false);
    let vpn = Arc::clone(&app.vpn);
    app.looked_up(move || {
        vpn.store(false, Ordering::Release);
        json!({"outcome": "failed", "message": "connection reset"})
    });
    let task = app.run();
    assert_eq!(task["state"], "paused", "{task}");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_hold_reported_by_the_engine_pauses() {
    let app = App::new("route-engine-held", true);
    app.looked_up(|| json!({"outcome": "held", "message": "NoSuchVPN is off. Reconnect it, then press Resume"}));
    let task = app.run();
    assert_eq!((task["state"].as_str(), app.file_requests()), (Some("paused"), 0), "{task}");
    app.done();
}

/// Stop the download while its address is being looked up.
fn stopped_during_lookup(name: &str, method: &str, state: &str) {
    let app = App::new(name, true);
    let (entered, gate) = (Arc::new(AtomicBool::new(false)), Arc::new(AtomicBool::new(false)));
    let (inside, open, found) = (Arc::clone(&entered), Arc::clone(&gate), app.found());
    app.looked_up(move || {
        inside.store(true, Ordering::Release);
        while !open.load(Ordering::Acquire) {
            std::thread::sleep(Duration::from_millis(10));
        }
        found()
    });
    app.start();
    app.until("lookup", |_| entered.load(Ordering::Acquire));
    call_native(&app.cp, method, json!({"id": "t"}));
    gate.store(true, Ordering::Release);
    app.until(method, |t| t["state"] == state || t["state"] == "completed");
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!((app.task()["state"].as_str(), app.file_requests()), (Some(state), 0), "{}", app.task());
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_pause_during_the_lookup_sends_nothing() {
    stopped_during_lookup("route-pause-lookup", "pause_task", "paused");
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_cancel_during_the_lookup_sends_nothing() {
    stopped_during_lookup("route-cancel-lookup", "cancel_task", "canceled");
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn going_without_the_vpn_is_said_once() {
    let app = App::new("route-fallback", true);
    app.vpn_route(true);
    app.vpn.store(false, Ordering::Release);
    let task = app.run();
    assert_eq!(task["state"], "completed", "{task}");
    assert_eq!(task["route_profile_id"], "sys-nosuchvpn", "the choice is kept");
    assert_eq!(std::fs::read(app.files().join("f.bin")).unwrap(), app.body);
    let told: String = Connection::open(app.db()).unwrap()
        .query_row("SELECT payload_json FROM event_outbox WHERE event_type='VpnOffUsingDirect'", [], |r| r.get(0))
        .expect("the user was not told the VPN is off");
    assert_eq!(serde_json::from_str::<Value>(&told).unwrap()["route_id"], "sys-nosuchvpn");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn turning_direct_fallback_off_mid_download_pauses_it() {
    let app = App::new("route-flip", true);
    app.vpn_route(true);
    app.vpn.store(false, Ordering::Release);
    // Slow enough to still be running when the setting changes.
    let body = payload_bytes(9, 2 * 1024 * 1024);
    let (base, _) = start_loopback_server(vec![("slow.bin".into(), body)], 0, Duration::from_millis(60));
    app.sql("UPDATE tasks SET source_url=?1, size=NULL", &format!("{base}/slow.bin"));
    app.settings(json!({"network": {"connectionsPerFile": 1}}));
    app.start();
    app.until("first bytes", |t| t["completed_bytes"].as_u64().unwrap_or(0) > 0);
    app.settings(json!({"routes": {"allowDirectFallback": false}}));
    let task = app.until("hold", |t| t["state"] == "paused" || t["state"] == "completed");
    assert_eq!(task["error"], "sys-nosuchvpn is off. Reconnect it, then press Resume", "{task}");
    app.done();
}
