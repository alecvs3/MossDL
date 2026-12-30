//! Downloads whose VPN is off, or goes off, for both values of `routes.allowDirectFallback`.
use super::*;
use crate::control_plane::direct_transfer::VpnProbe;
use crate::control_plane::router::{RouteDecision, RustControlPlane};
use std::io::{Read, Write};
use std::net::TcpListener;
use std::sync::atomic::{AtomicBool, AtomicUsize};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

const HELD: &str = "NoSuchVPN is off. Reconnect it, then press Resume";
const SIZE: usize = 3 * 1024 * 1024;

fn body() -> Vec<u8> {
    (0..SIZE).map(|n| (n / 7 % 251) as u8).collect()
}

/// A slow file server. While `down`, open connections break and new ones get no answer.
fn serve(down: Arc<AtomicBool>, refused: Arc<AtomicUsize>) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut socket) = stream else { return };
            let (down, refused) = (Arc::clone(&down), Arc::clone(&refused));
            thread::spawn(move || {
                let mut buf = [0; 4096];
                let n = socket.read(&mut buf).unwrap_or(0);
                if down.load(Ordering::Acquire) {
                    refused.fetch_add(1, Ordering::AcqRel);
                    return;
                }
                let request = String::from_utf8_lossy(&buf[..n]).to_ascii_lowercase();
                if request.contains("/ip") {
                    let _ = write!(socket, "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 7\r\nConnection: close\r\n\r\n8.8.8.8");
                    return;
                }
                let range = request.split("range: bytes=").nth(1).and_then(|r| r.lines().next()).unwrap_or("0-");
                let (from, to) = range.trim().split_once('-').unwrap();
                let from: usize = from.parse().unwrap();
                let to = to.parse().unwrap_or(SIZE - 1).min(SIZE - 1);
                let _ = write!(socket, "HTTP/1.1 206 Partial Content\r\nContent-Type: application/octet-stream\r\nETag: \"a\"\r\nAccept-Ranges: bytes\r\n\
                    Content-Range: bytes {from}-{to}/{SIZE}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", to + 1 - from);
                if request.starts_with("head") {
                    return;
                }
                for piece in body()[from..=to].chunks(16 * 1024) {
                    if down.load(Ordering::Acquire) || socket.write_all(piece).is_err() {
                        return;
                    }
                    thread::sleep(Duration::from_millis(15));
                }
            });
        }
    });
    base
}

struct App {
    cp: RustControlPlane,
    dir: PathBuf,
    url: String,
    down: Arc<AtomicBool>,
    refused: Arc<AtomicUsize>,
    vpn: Arc<AtomicBool>,
}

impl App {
    fn new(label: &str, allow: bool, vpn_on: bool, core: bool) -> Self {
        let dir = temp_test_dir(label);
        let conn = create_v8_db(&dir.join("downloads.sqlite3"));
        let (down, refused, vpn) = (Arc::new(AtomicBool::new(false)), Arc::new(AtomicUsize::new(0)), Arc::new(AtomicBool::new(vpn_on)));
        let base = serve(Arc::clone(&down), Arc::clone(&refused));
        conn.execute(
            "INSERT INTO route_profiles (id, kind, region, healthcheck_url, enabled, config_json)
             VALUES ('sys-nosuchvpn', 'system_vpn', 'NoSuchVPN · Oslo', ?1, 1, '{}')", [format!("{base}/ip")]).unwrap();
        let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {})).without_scheduler();
        let name = format!("transfer-core{}", std::env::consts::EXE_SUFFIX);
        let exe = std::env::current_exe().unwrap();
        cp.set_transfer_core(if core {
            exe.ancestors().map(|d| d.join(&name)).find(|c| c.is_file()).expect("build transfer-core first")
        } else {
            dir.join("absent")
        });
        let (up, ready) = (Arc::clone(&vpn), Arc::clone(&vpn));
        let _ = cp.direct.vpn.set(VpnProbe {
            up: Arc::new(move |_| up.load(Ordering::Acquire)),
            ready: Arc::new(move |_| if ready.load(Ordering::Acquire) { Ok(None) } else { Err("signed out".into()) }),
            tunnels: None,
            secrets: None,
        });
        let app = Self { cp, dir, url: format!("{base}/file.bin"), down, refused, vpn };
        app.settings(json!({"routes": {"allowDirectFallback": allow, "activeLocation": "sys-nosuchvpn"}}));
        app
    }

    fn settings(&self, patch: Value) {
        self.cp.store().unwrap().unwrap().update_settings(&patch).unwrap();
    }

    fn call(&self, method: &str, params: Value) -> Result<Value, String> {
        self.cp.try_handle_native(method, &params, false).map(|decision| match decision {
            RouteDecision::Handled(value) => value,
            other => panic!("{method} would wake Python: {other:?}"),
        })
    }

    /// Add and start the download, and wait until bytes arrive.
    fn begin(&self) -> String {
        let id = self.call("add_task", json!({"url": self.url, "destination": self.dir})).unwrap()["id"].as_str().unwrap().to_owned();
        self.call("download_task", json!({"id": id})).unwrap();
        self.until(&id, "bytes", |t| t["completed_bytes"].as_u64().unwrap_or(0) > 0);
        id
    }

    /// Wait for a condition; the download must never be seen failed on the way.
    fn until(&self, id: &str, what: &str, met: impl Fn(&Value) -> bool) -> Value {
        let start = Instant::now();
        loop {
            let task = self.cp.store().unwrap().unwrap().get_task(id).unwrap().unwrap();
            if met(&task) {
                return task;
            }
            assert_ne!(task["state"], "failed", "waiting for {what}: {task}");
            assert!(start.elapsed() < Duration::from_secs(60), "waiting for {what}: {task}");
            thread::sleep(Duration::from_millis(20));
        }
    }

    fn logged(&self, name: &str) -> usize {
        fs::read_to_string(self.dir.join("logs").join("shell.jsonl")).unwrap_or_default().lines().filter(|l| l.contains(name)).count()
    }

    fn complete(&self, id: &str) {
        self.until(id, "the end", |t| t["state"] == "completed");
        assert!(fs::read(self.dir.join("file.bin")).unwrap() == body(), "the file differs");
    }
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn starting_with_the_vpn_off_uses_the_normal_connection() {
    let app = App::new("vpn_off_start", true, false, true);
    let id = app.begin();
    app.complete(&id);
    let task = app.cp.store().unwrap().unwrap().get_task(&id).unwrap().unwrap();
    assert_eq!(task["route_profile_id"], "sys-nosuchvpn", "the choice is kept for when the VPN is back");
    assert_eq!((app.logged("[VPN_OFF]"), app.logged("signed out")), (1, 1));
    let conn = Connection::open(app.dir.join("downloads.sqlite3")).unwrap();
    let told: (i64, String) = conn.query_row(
        "SELECT count(*), max(payload_json) FROM event_outbox WHERE event_type='VpnOffUsingDirect'", [], |r| Ok((r.get(0)?, r.get(1)?))).unwrap();
    assert_eq!((told.0, serde_json::from_str::<Value>(&told.1).unwrap()), (1, json!({"route_id": "sys-nosuchvpn", "vpn": "NoSuchVPN"})));
}

#[test]
fn starting_with_the_vpn_off_waits_when_the_normal_connection_is_not_allowed() {
    let app = App::new("vpn_off_hold", false, false, false);
    assert_eq!(app.call("add_task", json!({"url": app.url, "destination": app.dir})).unwrap_err(), HELD);
    let conn = Connection::open(app.dir.join("downloads.sqlite3")).unwrap();
    conn.execute(
        "INSERT INTO tasks(id,source_url,destination,state,backend,route_profile_id,paused_reason,resolved_json)
         VALUES ('t',?1,'tmp','paused','rust-direct','sys-nosuchvpn','Paused by user','[{}]')", [&app.url]).unwrap();
    assert_eq!(app.call("download_task", json!({"id": "t"})).unwrap_err(), HELD);
    let task = app.cp.store().unwrap().unwrap().get_task("t").unwrap().unwrap();
    assert_eq!((&task["state"], &task["paused_reason"], &task["error"]), (&json!("paused"), &json!(HELD), &json!(HELD)));
    assert_eq!((app.logged("[VPN_OFF_HELD]"), app.logged("[VPN_OFF]")), (2, 0));
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_vpn_that_drops_does_not_stop_the_download() {
    let app = App::new("vpn_drop", true, true, true);
    let id = app.begin();
    app.vpn.store(false, Ordering::Release);
    app.down.store(true, Ordering::Release);
    // Longer than transfer-core keeps trying by itself.
    app.until(&id, "a new try", |t| {
        assert_eq!(t["state"], "downloading", "{t}");
        app.logged("[VPN_OFF_RESUME]") > 0
    });
    app.down.store(false, Ordering::Release);
    app.complete(&id);
    assert_eq!((app.logged("[VPN_OFF]"), app.logged("[VPN_LOST]")), (1, 0));
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_vpn_that_drops_pauses_the_download_when_the_normal_connection_is_not_allowed() {
    let app = App::new("vpn_drop_hold", false, true, true);
    let id = app.begin();
    app.vpn.store(false, Ordering::Release);
    let task = app.until(&id, "the reason", |t| t["state"] == "paused" && !t["paused_reason"].is_null());
    assert_eq!((&task["paused_reason"], &task["error"]), (&json!(HELD), &json!(HELD)));
    assert_eq!((app.logged("[VPN_LOST]"), app.logged("[VPN_OFF]")), (1, 0));
    app.vpn.store(true, Ordering::Release);
    app.call("resume_task", json!({"id": id})).unwrap();
    app.complete(&id);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn turning_the_setting_off_while_the_vpn_is_off_pauses_the_download() {
    let app = App::new("vpn_flip", true, false, true);
    let id = app.begin();
    app.settings(json!({"routes": {"allowDirectFallback": false}}));
    let task = app.until(&id, "the reason", |t| t["state"] == "paused" && !t["paused_reason"].is_null());
    assert_eq!(task["paused_reason"], HELD);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn pause_and_cancel_work_while_the_download_waits_to_try_again() {
    for (method, state) in [("pause_task", "paused"), ("cancel_task", "canceled")] {
        let app = App::new("vpn_stop", true, true, true);
        let id = app.begin();
        app.vpn.store(false, Ordering::Release);
        app.down.store(true, Ordering::Release);
        app.until(&id, "a new try", |_| app.logged("[VPN_OFF_RESUME]") > 0);
        assert_eq!(app.call(method, json!({"id": id})).unwrap()["state"], state);
        let asked = app.refused.load(Ordering::Acquire);
        thread::sleep(Duration::from_secs(3));
        assert_eq!(app.refused.load(Ordering::Acquire), asked, "{method}: it kept trying");
    }
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn an_ordinary_failure_with_the_vpn_on_still_fails() {
    let app = App::new("vpn_on_failure", true, true, true);
    let id = app.begin();
    app.down.store(true, Ordering::Release);
    let start = Instant::now();
    while app.cp.store().unwrap().unwrap().get_task(&id).unwrap().unwrap()["state"] != "failed" {
        assert!(start.elapsed() < Duration::from_secs(60));
        thread::sleep(Duration::from_millis(50));
    }
    assert_eq!(app.logged("[VPN_OFF"), 0);
}
