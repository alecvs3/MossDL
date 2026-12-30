//! Downloads whose address is found at the start, with a made-up site in place of the plugins.
use super::*;
use crate::control_plane::direct_transfer::link::{FindRequest, FoundLink, NoLink};
use crate::control_plane::router::{RouteDecision, RustControlPlane};
use std::{
    io::{Read, Write},
    net::TcpListener,
    sync::{atomic::{AtomicUsize, Ordering}, mpsc, Arc, Mutex},
    thread,
    time::{Duration, Instant},
};

const SIZE: usize = 1 << 20;
const PAGE: &str = "https://files.example/abc";

/// Serves a file to who sends the cookie of the newest link, and refuses everyone else like a file server does.
fn file_server(valid: Arc<AtomicUsize>, slow: bool) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    thread::spawn(move || {
        for socket in listener.incoming() {
            let (mut socket, valid) = (socket.unwrap(), Arc::clone(&valid));
            thread::spawn(move || {
                let mut buf = [0; 4096];
                let n = socket.read(&mut buf).unwrap_or(0);
                let request = String::from_utf8_lossy(&buf[..n]).to_lowercase();
                if !request.contains(&format!("cookie: pass={}\r\n", valid.load(Ordering::SeqCst))) {
                    let _ = socket.write_all(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                    return;
                }
                let from = request.lines().find_map(|l| l.strip_prefix("range: bytes=")).and_then(|r| r.split('-').next()?.trim().parse::<usize>().ok());
                let status = if from.is_some() { "206 Partial Content" } else { "200 OK" };
                let from = from.unwrap_or(0);
                let head = format!("HTTP/1.1 {status}\r\nContent-Type: application/octet-stream\r\nAccept-Ranges: bytes\r\nETag: \"a\"\r\nContent-Range: bytes {from}-{}/{SIZE}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", SIZE - 1, SIZE - from);
                if socket.write_all(head.as_bytes()).is_err() || request.starts_with("head") {
                    return;
                }
                for _ in 0..(SIZE - from).div_ceil(16 << 10) {
                    if socket.write_all(&[42; 16 << 10]).is_err() {
                        return;
                    }
                    if slow {
                        thread::sleep(Duration::from_millis(15));
                    }
                }
            });
        }
    });
    base
}

type Find = dyn Fn(FindRequest) -> Result<FoundLink, NoLink> + Send + Sync;

struct App {
    cp: RustControlPlane,
    dir: PathBuf,
    id: String,
    asked: mpsc::Receiver<(String, Value)>,
}

impl App {
    fn new(name: &str, options: Value, find: Arc<Find>) -> Self {
        let dir = temp_test_dir(name);
        drop(create_v8_db(&dir.join("downloads.sqlite3")));
        let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {})).without_scheduler();
        let helper = format!("transfer-core{}", std::env::consts::EXE_SUFFIX);
        cp.set_transfer_core(std::env::current_exe().unwrap().ancestors().map(|d| d.join(&helper)).find(|p| p.is_file()).expect("build transfer-core first"));
        let (tx, asked) = mpsc::channel();
        let tx = Mutex::new(tx);
        cp.set_engine_caller(Arc::new(move |method, params| {
            tx.lock().unwrap().send((method.to_owned(), params)).unwrap();
            Ok(json!({}))
        }));
        cp.set_link_finder(find);
        let task = cp.store().unwrap().unwrap().add_native(PAGE, &dir.join("files"), "site", "abc", None, &json!([]), "direct", &options).unwrap().unwrap();
        let app = Self { cp, dir, id: task["id"].as_str().unwrap().to_owned(), asked };
        app.call("download_task");
        app
    }

    fn call(&self, method: &str) -> Value {
        match self.cp.try_handle_native(method, &json!({ "id": self.id }), false).unwrap() {
            RouteDecision::Handled(task) => task,
            other => panic!("{method} would wake Python: {other:?}"),
        }
    }

    fn wait(&self, what: impl Fn(&Value) -> bool) -> Value {
        let start = Instant::now();
        loop {
            let task = self.call("task_status");
            if what(&task) {
                return task;
            }
            // The helper retries a refused address four times, with random waits, before giving up on it.
            assert!(start.elapsed() < Duration::from_secs(40), "{task}");
            thread::sleep(Duration::from_millis(10));
        }
    }

    fn engine_call(&self) -> (String, Value) {
        self.asked.recv_timeout(Duration::from_secs(40)).expect("the engine was not asked")
    }
}

/// Every find gives out a new cookie; `stale` of them no longer work by the time they are used.
fn site(name: &'static str, slow: bool, stale: usize) -> (Arc<Find>, Arc<AtomicUsize>, Arc<AtomicUsize>) {
    let (valid, finds) = (Arc::new(AtomicUsize::new(0)), Arc::new(AtomicUsize::new(0)));
    let base = file_server(Arc::clone(&valid), slow);
    let (v, f) = (Arc::clone(&valid), Arc::clone(&finds));
    let find = Arc::new(move |req: FindRequest| {
        assert_eq!(req.url, PAGE);
        let n = f.fetch_add(1, Ordering::SeqCst) + 1;
        if n > stale {
            v.store(n, Ordering::SeqCst);
        }
        Ok(FoundLink {
            provider: "site".into(), url: format!("{base}/get?sig={n}"), filename: name.into(), size: None, accept_ranges: true,
            headers: [("Cookie".to_owned(), format!("pass={n}"))].into(),
        })
    });
    (find, valid, finds)
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn an_archive_is_fetched_with_its_cookies_and_unpacked_by_the_engine() {
    let (find, _, _) = site("pack.rar", false, 0);
    let app = App::new("link_archive", json!({ "package_subfolder": false }), find);
    let task = app.wait(|t| t["state"] == "completed");
    assert_eq!((&task["display_name"], &task["source_url"], &task["backend"]), (&json!("pack.rar"), &json!(PAGE), &json!("rust-direct")));
    assert_eq!(fs::read(app.dir.join("files/pack.rar")).unwrap(), vec![42; SIZE]);
    assert_eq!(app.engine_call(), ("native_download_completed".into(), json!({ "id": app.id })));
    assert_eq!(app.cp.store().unwrap().unwrap().pending_unpacks().unwrap(), [app.id.clone()]);
    // The address and its cookie are secrets: never in the database.
    let raw = [fs::read(app.dir.join("downloads.sqlite3")), fs::read(app.dir.join("downloads.sqlite3-wal"))].map(Result::unwrap_or_default).concat();
    assert!(![b"pass=1".as_slice(), b"sig=1"].iter().any(|secret| raw.windows(secret.len()).any(|w| w == *secret)));
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn an_archive_stays_packed_when_unpacking_is_off() {
    let (find, _, _) = site("pack.zip", false, 0);
    let app = App::new("link_packed", json!({ "auto_extract": false }), find);
    app.wait(|t| t["state"] == "completed");
    assert!(app.asked.recv_timeout(Duration::from_millis(500)).is_err());
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_link_that_expired_during_a_pause_is_found_again() {
    let (find, valid, finds) = site("mod.scs", true, 0);
    let app = App::new("link_expired", json!({}), find);
    app.wait(|t| t["completed_bytes"].as_u64() > Some(100_000));
    let paused = app.call("pause_task");
    assert_eq!(paused["state"], "paused");
    valid.store(99, Ordering::SeqCst);
    app.call("resume_task");
    let done = app.wait(|t| t["state"] == "completed");
    assert_eq!((finds.load(Ordering::SeqCst), done["size"].as_u64()), (2, Some(SIZE as u64)));
    assert_eq!(fs::read(app.dir.join("files/mod.scs")).unwrap(), vec![42; SIZE]);
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_site_that_refuses_its_own_link_goes_to_the_engine() {
    let (find, _, finds) = site("mod.scs", false, 9);
    let app = App::new("link_refused", json!({}), find);
    assert_eq!(app.engine_call(), ("download_task".into(), json!({ "id": app.id })));
    let task = app.wait(|_| true);
    assert_eq!((&task["backend"], &task["state"], finds.load(Ordering::SeqCst)), (&json!("rust"), &json!("paused"), 1));
}

#[test]
fn a_plugin_that_is_turned_off_opens_nothing_here() {
    let dir = temp_test_dir("link_off");
    let conn = create_v8_db(&dir.join("downloads.sqlite3"));
    let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {})).without_scheduler();
    cp.set_transfer_core(dir.join("absent"));
    let url = "https://pixeldrain.com/u/QMMLJjmb";
    assert!(matches!(cp.try_handle_native("inspect_url", &json!({ "url": url }), false).unwrap(), RouteDecision::Handled(_)));
    conn.execute("INSERT INTO plugin_health(plugin_id,enabled,quarantined,failure_count,updated_at) VALUES('pixeldrain',0,0,0,0)", []).unwrap();
    for method in ["inspect_url", "intake_analyze", "add_task"] {
        let decision = cp.try_handle_native(method, &json!({ "url": url, "destination": dir }), false).unwrap();
        assert_eq!(decision, RouteDecision::ForwardToPython { reason: "plugin_turned_off" }, "{method}");
    }
    // Native plugins cannot sign in, so a saved account means the engine looks.
    conn.execute("DELETE FROM plugin_health", []).unwrap();
    conn.execute("INSERT INTO provider_accounts(id,provider_id,label,credential_ref,enabled,updated_at) VALUES('a','pixeldrain','me','',1,0)", []).unwrap();
    let looked = cp.try_handle_native("intake_analyze", &json!({ "url": url }), false).unwrap();
    assert!(matches!(&looked, RouteDecision::Handled(answer) if answer["provider_id"] == "pixeldrain"), "whose link it is needs no account: {looked:?}");
    for method in ["inspect_url", "add_task"] {
        let decision = cp.try_handle_native(method, &json!({ "url": url, "destination": dir }), false).unwrap();
        assert_eq!(decision, RouteDecision::ForwardToPython { reason: "plugin_has_account" }, "{method}");
    }
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn pausing_does_not_wait_for_the_search_and_a_missing_file_says_so() {
    let (tx, rx) = mpsc::channel::<()>();
    let rx = Mutex::new(rx);
    let app = App::new("link_pause", json!({}), Arc::new(move |req: FindRequest| {
        (req.hooks.stage.as_ref().unwrap())("countdown", json!({ "countdown_seconds": 42 }));
        let _ = rx.lock().unwrap().recv();
        assert!(req.hooks.cancel.is_cancelled(), "the browser was not told");
        Err(NoLink::Failed("File not found".into()))
    }));
    app.wait(|t| t["stage"] == "hoster_wait_timer" && t["stage_detail"]["countdown_seconds"] == 42 && t["state"] == "resolving");
    let start = Instant::now();
    let paused = app.call("pause_task");
    assert_eq!((&paused["state"], &paused["stage"]), (&json!("paused"), &Value::Null));
    assert!(start.elapsed() < Duration::from_secs(2));
    drop(tx);

    let app = App::new("link_gone", json!({}), Arc::new(|_: FindRequest| Err(NoLink::Failed("File not found".into()))));
    let failed = app.wait(|t| t["state"] == "failed");
    assert_eq!(failed["error"], "File not found");
}

/// What an engine that ended left behind: the download waits for a captcha that nobody works on.
fn left_waiting(app: &App, url: &str) {
    let store = app.cp.store().unwrap().unwrap();
    store.change("UPDATE tasks SET source_url=?2,backend='transfer-core',provider='old',state='needs_user',user_action='turnstile',resolved_json='[]',
                  completed_bytes=0,size=NULL,display_name=NULL,user_challenge_json='{\"id\":\"c\"}' WHERE id=?1", &[&app.id, &url]).unwrap();
    store.change("INSERT OR REPLACE INTO captcha_challenges(id,task_id,provider_id,captcha_type,status,params_json,created_at,expires_at)
                  VALUES ('c',?1,'old','turnstile','pending','{}',1,9e9)", &[&app.id]).unwrap();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn solve_starts_a_waiting_download_again_without_the_engine() {
    let (first, _, _) = site("one.bin", false, 0);
    let page = "https://krakenfiles.com/view/abc/file.html";
    let find = Arc::new(move |mut req: FindRequest| {
        req.url = PAGE.into();
        first(req)
    });
    let app = App::new("captcha_again", json!({}), find);
    app.wait(|t| t["state"] == "completed");
    std::fs::remove_dir_all(app.dir.join("files")).unwrap();

    // Without a plugin in Rust the engine has to, and the download still waits for it.
    left_waiting(&app, "https://nobody.test/page");
    let solve = || app.cp.try_handle_native("captcha_solve", &json!({ "challenge_id": "c" }), false).unwrap();
    assert_eq!(solve(), RouteDecision::ForwardToPython { reason: "no_native_plugin" });
    assert_eq!(app.call("task_status")["state"], "needs_user");

    left_waiting(&app, page);
    let RouteDecision::Handled(answer) = solve() else { panic!("the engine was woken") };
    assert_eq!(answer["started"], true, "{answer}");
    let task = app.wait(|t| t["state"] == "completed");
    assert_eq!((&task["provider"], &task["user_action"], &task["user_challenge"]), (&json!("site"), &Value::Null, &json!({})));
    let RouteDecision::Handled(waiting) = app.cp.try_handle_native("captcha_list_pending", &json!({}), false).unwrap() else { panic!() };
    assert_eq!(waiting, json!([]));
    assert!(app.asked.try_recv().is_err(), "the engine was asked");
}
