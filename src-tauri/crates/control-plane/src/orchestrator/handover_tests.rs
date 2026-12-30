//! Downloads the Python engine takes over in `rust_authoritative` and `rust_direct`. The engine is
//! played here and asked the way `EngineHost` does: the control plane sees every request first.

use super::torture_tests::{payload_bytes, seed_direct_task, start_loopback_server, temp_control_plane, transfer_core_bin};
use crate::control_plane::router::{RouteDecision, RustControlPlane};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, Weak};
use std::time::{Duration, Instant};

/// Answers for the engine; None plays the usual engine.
pub(super) type Script = Box<dyn Fn(&str, &Value) -> Option<Value> + Send + Sync>;

pub(super) struct App {
    pub(super) cp: Arc<RustControlPlane>,
    pub(super) dir: PathBuf,
    calls: Arc<Mutex<Vec<String>>>,
    hits: Arc<AtomicUsize>,
    pub(super) url: String,
}

pub(super) fn set(db: &PathBuf, id: &str, state: &str, lease: Option<&str>) {
    Connection::open(db).unwrap()
        .execute("UPDATE tasks SET state=?2, lease_id=?3, backend='rust', revision=revision+1 WHERE id=?1", params![id, state, lease])
        .unwrap();
}

impl App {
    pub(super) fn new(name: &str, mode: &str, script: Script) -> Self {
        let (cp, dir) = temp_control_plane(name);
        let cp = Arc::new(cp);
        cp.set_transfer_core(transfer_core_bin());
        let calls: Arc<Mutex<Vec<String>>> = Arc::default();
        let (weak, log, db): (Weak<RustControlPlane>, _, _) = (Arc::downgrade(&cp), Arc::clone(&calls), dir.join("downloads.sqlite3"));
        cp.set_engine_caller(Arc::new(move |method, params| {
            let cp = weak.upgrade().ok_or("closing")?;
            if let RouteDecision::Handled(value) = cp.try_handle_native(method, &params, true)? {
                return Ok(value);
            }
            let id = params["id"].as_str().unwrap_or_default().to_owned();
            log.lock().unwrap().push(format!("{method}:{id}"));
            if let Some(answer) = script(method, &params) {
                return Ok(answer);
            }
            let (state, lease) = match method {
                "download_task" => ("downloading", Some("python-lease")),
                "pause_task" => ("paused", None),
                "cancel_task" => ("canceled", None),
                _ => return Ok(json!({ "outcome": "resolved", "hand_back_to_python": true, "items": [{}] })),
            };
            set(&db, &id, state, lease);
            Ok(json!({ "id": id, "state": state }))
        }));
        let (base, hits) = start_loopback_server(vec![
            ("page.html".into(), payload_bytes(3, 4096)),
            ("file.bin?sig=FRESHSECRET".into(), payload_bytes(3, 4096)),
        ], 0, Duration::ZERO);
        let app = Self { cp, dir, calls, hits, url: format!("{base}/page.html") };
        app.cp.store().unwrap().unwrap().update_settings(&json!({ "general": { "orchestratorMode": mode, "maxConcurrent": 3 } })).unwrap();
        app
    }

    pub(super) fn db(&self) -> PathBuf {
        self.dir.join("downloads.sqlite3")
    }

    /// A download from a page only the engine can open.
    pub(super) fn add(&self, id: &str, backend: &str) {
        seed_direct_task(&self.db(), id, &self.url, &self.dir.join("files"), "page.html", 4096, "default");
        Connection::open(self.db()).unwrap()
            .execute("UPDATE tasks SET provider='demo_locker', backend=?2 WHERE id=?1", params![id, backend]).unwrap();
    }

    /// As the host asks: what the control plane does not answer goes to the engine.
    pub(super) fn ask(&self, method: &str, id: &str) -> Result<Value, String> {
        match self.cp.try_handle_native(method, &json!({ "id": id }), true)? {
            RouteDecision::Handled(value) => Ok(value),
            RouteDecision::ForwardToPython { .. } => {
                let engine = self.cp.engine_caller_for_test();
                engine(method, json!({ "id": id, "_rust_handed_off": true }))
            }
        }
    }

    pub(super) fn state(&self, id: &str) -> String {
        Connection::open(self.db()).unwrap().query_row("SELECT state FROM tasks WHERE id=?1", [id], |r| r.get(0)).unwrap()
    }

    pub(super) fn until(&self, what: &str, done: impl Fn() -> bool) {
        let start = Instant::now();
        while !done() {
            assert!(start.elapsed() < Duration::from_secs(10), "{what} timed out: {:?}", self.calls.lock().unwrap());
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    pub(super) fn count(&self, call: &str) -> usize {
        self.calls.lock().unwrap().iter().filter(|c| *c == call).count()
    }

    fn handed_over(&self, id: &str) {
        self.ask("download_task", id).unwrap();
        self.until("handover", || self.state(id) == "downloading" && self.count(&format!("download_task:{id}")) == 1);
        let orch = self.cp.ensure_orchestrator().unwrap().unwrap();
        self.until("runner", || orch.active_count() == 0);
    }

    pub(super) fn done(self) {
        self.cp.shutdown_orchestrator();
        let dir = self.dir.clone();
        drop(self);
        let _ = std::fs::remove_dir_all(dir);
    }
}

fn usual() -> Script {
    Box::new(|_, _| None)
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn pause_and_cancel_reach_the_engine() {
    for (method, state) in [("pause_task", "paused"), ("cancel_task", "canceled")] {
        let app = App::new(&format!("handover-{method}"), "rust_authoritative", usual());
        app.add("t", "rust");
        app.handed_over("t");
        app.ask(method, "t").unwrap();
        assert_eq!((app.count(&format!("{method}:t")), app.state("t").as_str()), (1, state));
        app.done();
    }
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn pause_all_and_pause_engine_reach_the_engine() {
    let app = App::new("handover-pause-engine", "rust_authoritative", usual());
    app.add("t", "rust");
    app.handed_over("t");
    app.cp.try_handle_native("pause_engine", &json!({}), true).unwrap();
    assert_eq!((app.count("pause_task:t"), app.state("t").as_str()), (1, "paused"));
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_direct_download_is_not_handed_back_and_forth() {
    let app = App::new("handover-loop", "rust_direct", usual());
    app.add("t", "rust-direct");
    app.handed_over("t");
    std::thread::sleep(Duration::from_millis(600));
    assert_eq!(app.count("download_task:t"), 1);
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn what_the_engine_keeps_queued_is_left_to_it() {
    let app = App::new("handover-queued", "rust_authoritative", usual());
    app.add("t", "rust");
    app.handed_over("t");
    set(&app.db(), "t", "queued", None); // Between two tries of the engine.
    std::thread::sleep(Duration::from_millis(700));
    assert_eq!((app.count("resolve_task_for_rust:t"), app.state("t").as_str()), (1, "queued"));
    // Failed there, then Retry: it is ours again, and goes over once more.
    set(&app.db(), "t", "failed", None);
    app.ask("retry_task", "t").unwrap();
    app.until("second handover", || app.count("download_task:t") == 2);
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_dead_engine_takes_only_its_own_downloads_along() {
    let app = App::new("handover-dead", "rust_authoritative", usual());
    for id in ["t", "waits"] {
        app.add(id, "rust");
    }
    app.handed_over("t");
    set(&app.db(), "t", "queued", None);
    app.cp.store().unwrap().unwrap().update_settings(&json!({ "general": { "autoStart": false } })).unwrap();
    set(&app.db(), "waits", "queued", None);
    app.cp.engine_stopped(true);
    assert_eq!((app.state("t").as_str(), app.state("waits").as_str()), ("paused", "queued"));
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_download_that_needs_the_user_can_be_started_again() {
    let first = AtomicBool::new(true);
    let app = App::new("handover-needs-user", "rust_authoritative", Box::new(move |method, _| {
        (method == "resolve_task_for_rust" && first.swap(false, Ordering::AcqRel))
            .then(|| json!({ "outcome": "needs_user", "message": "Password needed" }))
    }));
    app.add("t", "rust");
    app.ask("download_task", "t").unwrap();
    app.until("question", || app.state("t") == "needs_user");
    app.ask("resume_task", "t").unwrap();
    app.until("second try", || app.count("download_task:t") == 1);
    app.done();
}

/// No answer that lacks the file's address may end in a request for the page.
fn page_is_never_saved(name: &str, answer: fn(&str) -> Value) {
    let url = Arc::new(Mutex::new(String::new()));
    let known = Arc::clone(&url);
    let app = App::new(name, "rust_authoritative", Box::new(move |method, _| {
        (method == "resolve_task_for_rust").then(|| answer(&known.lock().unwrap()))
    }));
    *url.lock().unwrap() = app.url.clone();
    app.add("t", "rust");
    app.handed_over("t");
    assert_eq!(app.hits.load(Ordering::Relaxed), 0, "the page was fetched as the file");
    assert!(!app.dir.join("files/page.html").exists());
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn an_answer_without_an_address_goes_to_the_engine() {
    page_is_never_saved("handover-empty", |_| json!({ "outcome": "resolved", "items": [{ "direct_url": "", "relative_path": "page.html" }] }));
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn an_answer_with_the_page_itself_goes_to_the_engine() {
    page_is_never_saved("handover-page", |page| json!({ "outcome": "resolved", "items": [{ "direct_url": page, "relative_path": "page.html" }] }));
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_pause_does_not_wait_for_a_slow_lookup() {
    let (entered, open) = (Arc::new(AtomicBool::new(false)), Arc::new(AtomicBool::new(false)));
    let (inside, gate) = (Arc::clone(&entered), Arc::clone(&open));
    let app = App::new("handover-slow", "rust_authoritative", Box::new(move |method, _| {
        if method == "resolve_task_for_rust" {
            inside.store(true, Ordering::Release);
            while !gate.load(Ordering::Acquire) {
                std::thread::sleep(Duration::from_millis(5));
            }
        }
        None
    }));
    app.add("t", "rust");
    app.ask("download_task", "t").unwrap();
    app.until("lookup", || entered.load(Ordering::Acquire));
    app.ask("pause_task", "t").unwrap();
    app.until("pause during the lookup", || app.state("t") == "paused");
    open.store(true, Ordering::Release);
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!((app.state("t").as_str(), app.count("download_task:t")), ("paused", 0));
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn without_an_engine_the_page_is_not_saved_either() {
    let (cp, dir) = temp_control_plane("handover-none");
    cp.set_transfer_core(transfer_core_bin());
    cp.store().unwrap().unwrap().update_settings(&json!({ "general": { "orchestratorMode": "rust_authoritative" } })).unwrap();
    let (base, hits) = start_loopback_server(vec![("page.html".into(), vec![1; 64])], 0, Duration::ZERO);
    let db = dir.join("downloads.sqlite3");
    seed_direct_task(&db, "t", &format!("{base}/page.html"), &dir.join("files"), "page.html", 64, "default");
    Connection::open(&db).unwrap().execute("UPDATE tasks SET provider='demo_locker'", []).unwrap();
    cp.try_handle_native("download_task", &json!({ "id": "t" }), false).unwrap();
    let start = Instant::now();
    loop {
        let task = cp.store().unwrap().unwrap().get_task("t").unwrap().unwrap();
        if task["state"] == "paused" {
            assert!(task["error"].as_str().unwrap().contains("Python engine"), "{task}");
            break;
        }
        assert!(start.elapsed() < Duration::from_secs(10), "{task}");
        std::thread::sleep(Duration::from_millis(20));
    }
    assert_eq!(hits.load(Ordering::Relaxed), 0);
    cp.shutdown_orchestrator();
    drop(cp);
    let _ = std::fs::remove_dir_all(dir);
}
