//! Solves on a small site of our own, in the real browser. Needs an installed Clearcote or Chrome, so it is asked for:
//! `cargo test -p mossdl-stealth-cdp --test local_site -- --ignored`

use std::io::{BufRead, BufReader, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

use mossdl_stealth_cdp::pool;
use mossdl_stealth_cdp::request::{CancelToken, RouteGate, SolveRequest, SolveResult};

static CLOSED_ROUTE_VISITS: AtomicU32 = AtomicU32::new(0);

fn page(path: &str) -> (&'static str, String, String) {
    let html = |body: &str| ("200 OK", "text/html".to_owned(), format!("<!doctype html><title>file</title><body>{body}"));
    let (name, id) = path.split_once('/').map_or((path, ""), |(a, b)| (a, b));
    match name {
        // Step one asks for step two; step two counts down before its button works. An empty box lies over the first.
        "locker" => html(&format!(
            "<div style='position:fixed;inset:0;z-index:2147483647'></div><a href='http://localhost:1/x'>Download now</a>\
             <button id=free onclick=\"location='/second/{id}'\">Free download</button>"
        )),
        "second" => {
            CLOSED_ROUTE_VISITS.fetch_add(u32::from(id == "never"), Ordering::Relaxed);
            html(&format!(
                "<div id=countdown>2</div><button id=free disabled onclick=\"window.open('http://localhost:1/advert');location='/file/{id}'\">Create link</button>\
                 <script>let n=2;const t=setInterval(()=>{{countdown.textContent=--n;if(n<=0){{clearInterval(t);free.disabled=false}}}},1000)</script>"
            ))
        }
        "file" => ("200 OK", format!("application/octet-stream\r\nContent-Disposition: attachment; filename=\"{id}.bin\""), "data".into()),
        // Says its wait in words only, beside a link to the page itself.
        "words" => html("<a id=free aria-current=page href='#'>Free mode</a><p id=say></p><script>let n=3;const t=setInterval(()=>{say.textContent=n>0?`Your link will be available in ${n} seconds`:'';if(n--<=0){clearInterval(t);say.innerHTML=\"<a class=btn href='/file/words'>Click here to download</a>\"}},1000)</script>"),
        "slow" => html("<div id=countdown>60</div><button id=free disabled>Download</button>"),
        "down" => ("503 Service Unavailable", "text/html".into(), "<title>down</title>sorry".into()),
        "later" => html("<button id=free disabled data-wait-seconds=6810>Download</button>"),
        "leave" => html("<button id=free onclick=\"window.onbeforeunload=e=>{e.preventDefault();return 'stay?'};location='/file/left'\">Download</button>"),
        _ => ("404 Not Found", "text/plain".into(), String::new()),
    }
}

fn serve(mut stream: TcpStream) {
    let mut line = String::new();
    let mut reader = BufReader::new(stream.try_clone().unwrap());
    if reader.read_line(&mut line).is_err() {
        return;
    }
    let mut header = String::new();
    while reader.read_line(&mut header).is_ok_and(|n| n > 2) {
        header.clear();
    }
    let path = line.split(' ').nth(1).unwrap_or("/").trim_start_matches('/').to_owned();
    let (status, kind, body) = page(&path);
    let _ = write!(stream, "HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
}

fn site() -> &'static str {
    static SITE: OnceLock<String> = OnceLock::new();
    SITE.get_or_init(|| {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = format!("http://{}", listener.local_addr().unwrap());
        std::thread::spawn(move || listener.incoming().flatten().for_each(|s| drop(std::thread::spawn(move || serve(s)))));
        address
    })
}

fn request(path: &str) -> SolveRequest {
    SolveRequest { url: format!("{}/{path}", site()), click_selector: Some("#free".into()), timeout: Duration::from_secs(20), ..SolveRequest::default() }
}

fn solve(request: SolveRequest) -> Result<SolveResult, String> {
    pool::shared().unwrap().solve_blocking(request)
}

#[test]
#[ignore = "needs a browser"]
fn three_downloads_at_once_each_get_their_own_file() {
    let stages = Arc::new(Mutex::new(Vec::new()));
    let solves: Vec<_> = ["one", "two", "three"]
        .map(|id| {
            let stages = Arc::clone(&stages);
            let mut request = request(&format!("locker/{id}"));
            request.stage = Some(Arc::new(move |name, _| stages.lock().unwrap().push(name.to_owned())));
            std::thread::spawn(move || (id, solve(request).unwrap()))
        })
        .into_iter()
        .collect();
    for thread in solves {
        let (id, result) = thread.join().unwrap();
        assert_eq!(result.direct_url, Some(format!("{}/file/{id}", site())), "{:?}", result.notes);
        assert_eq!(result.filename, Some(format!("{id}.bin")));
        assert!(result.presses >= 2 && result.direct_headers.contains_key("User-Agent"));
    }
    let stages = stages.lock().unwrap();
    for expected in ["solver_queued", "navigating", "step_advance", "countdown", "step2_clicked", "primed"] {
        assert!(stages.iter().any(|s| s == expected), "{expected} missing in {stages:?}");
    }
    assert!(stages.iter().filter(|s| *s == "browser_start").count() <= 1, "lanes share one browser");
}

#[test]
#[ignore = "needs a browser"]
fn stopping_a_download_stops_its_browser_step() {
    let mut request = request("slow");
    request.task_id = Some("task-1".into());
    let started = Arc::new(AtomicBool::new(false));
    let flag = Arc::clone(&started);
    request.stage = Some(Arc::new(move |name, _| flag.store(name == "countdown" || flag.load(Ordering::Acquire), Ordering::Release)));
    let running = std::thread::spawn(move || solve(request));
    let limit = Instant::now() + Duration::from_secs(25);
    while !started.load(Ordering::Acquire) && Instant::now() < limit {
        std::thread::sleep(Duration::from_millis(50));
    }
    assert_eq!(pool::cancel_task("another"), 0);
    let asked = Instant::now();
    assert_eq!(pool::cancel_task("task-1"), 1);
    assert_eq!(running.join().unwrap().unwrap_err(), "cancelled");
    assert!(asked.elapsed() < Duration::from_secs(3));
}

#[test]
#[ignore = "needs a browser"]
fn a_lost_route_ends_the_step_and_a_closed_one_opens_nothing() {
    let open = Arc::new(AtomicBool::new(true));
    let checked = Arc::clone(&open);
    let mut request = request("slow");
    request.gate = Some(RouteGate::new(move || checked.load(Ordering::Acquire)));
    let switch = Arc::clone(&open);
    request.stage = Some(Arc::new(move |name, _| if name == "countdown" { switch.store(false, Ordering::Release) }));
    assert_eq!(solve(request).unwrap_err(), "route_down");
    let mut closed = self::request("second/never");
    closed.gate = Some(RouteGate::new(|| false));
    assert_eq!(solve(closed).unwrap_err(), "route_down");
    assert_eq!(CLOSED_ROUTE_VISITS.load(Ordering::Relaxed), 0);
}

#[test]
#[ignore = "needs a browser"]
fn pages_say_why_there_is_no_file() {
    let down = solve(request("down")).unwrap();
    assert_eq!((down.gate.as_deref(), down.server_status), (Some("site_down"), Some(503)));
    let later = solve(request("later")).unwrap();
    assert_eq!((later.gate.as_deref(), later.timer.unwrap().remaining), (Some("site_wait"), 6810));
    let left = solve(request("leave")).unwrap();
    assert_eq!(left.direct_url, Some(format!("{}/file/left", site())), "a 'leave this page?' question must not hold the tab");
    let words = solve(request("words")).unwrap();
    assert_eq!((words.direct_url, words.presses), (Some(format!("{}/file/words", site())), 1));
    let mut cancelled = request("slow");
    cancelled.cancel = CancelToken::default();
    cancelled.cancel.cancel();
    assert_eq!(solve(cancelled).unwrap_err(), "cancelled");
}
