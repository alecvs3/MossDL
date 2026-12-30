//! Unit & adversarial integration tests for `mossdl-explore`.

use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use serde_json::{json, Value};

use crate::crawl::{crawl_page_matrix, CrawlOptions};
use crate::extractors::{assets_from_github_release_json, parse_github_release_url, parse_huggingface_url, parse_opendir_html, parse_xml_feed_or_s3};
use crate::file_details::confirmed_score;
use crate::follower::guards::{detect_adblock_locked, detect_countdown_seconds, detect_monetized_ad_gate, detect_redirect_to_gate};
use crate::follower::state::{attach_followed_parts, match_button_hint, pick_best_candidate, DomCandidate, FollowState};
use crate::host_deps::{ExploreHostDeps, ExploreOutcome, ExploreRoute, SavedDomainAuth, TaskRefusalSnapshot};
use crate::http::{BoxHttpFuture, ExploreHttpClient, HttpRequest, HttpResponse, TapeHttpClient};
use crate::page_window::region_moved;
use crate::search::cancel_search;
use crate::shortlink::{self, ShortlinkParams};
use crate::shortlink::decode::{deep_param_decode, is_catalogued, safe_url, specialized_rewrite};
use crate::simple::{extract_urls, hosts_refusing};
use crate::ExploreRuntime;

struct MockDeps {
    dir: PathBuf,
    route: Mutex<ExploreRoute>,
    tasks: Mutex<Vec<TaskRefusalSnapshot>>,
    events: Mutex<Vec<(String, Value)>>,
    plugins: Mutex<BTreeMap<String, String>>,
}

impl MockDeps {
    fn new(route: ExploreRoute) -> Arc<Self> {
        let dir = std::env::temp_dir().join(format!(
            "mossdl-explore-test-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos()
        ));
        let _ = std::fs::create_dir_all(&dir);
        Arc::new(Self {
            dir,
            route: Mutex::new(route),
            tasks: Mutex::new(Vec::new()),
            events: Mutex::new(Vec::new()),
            plugins: Mutex::new(BTreeMap::new()),
        })
    }
}

impl Drop for MockDeps {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

impl ExploreHostDeps for MockDeps {
    fn data_dir(&self) -> PathBuf { self.dir.clone() }
    fn plugins_dir(&self) -> Option<PathBuf> { None }
    fn resolve_route(&self) -> ExploreRoute { self.route.lock().unwrap().clone() }
    fn host_cooldown_remaining_secs(&self, _host: &str) -> f64 { 0.0 }
    fn list_tasks_for_refusal(&self) -> Vec<TaskRefusalSnapshot> { self.tasks.lock().unwrap().clone() }
    fn ui_settings(&self) -> Value { json!({ "general": { "exploreRequest": true } }) }
    fn load_domain_auth(&self, _domain_key: &str) -> Option<SavedDomainAuth> { None }
    fn save_domain_auth(&self, _domain_key: &str, _auth: &SavedDomainAuth) -> Result<(), String> { Ok(()) }
    fn match_dedicated_plugin(&self, url: &str) -> Option<String> {
        let map = self.plugins.lock().unwrap();
        map.iter().find(|(k, _)| url.contains(k.as_str())).map(|(_, v)| v.clone())
    }
    fn has_native_plugin(&self, _plugin_id: &str) -> bool { false }
    fn call_helper_rpc(&self, _method: &str, _params: Value, _timeout_ms: u64) -> Result<Value, String> {
        Err("helper disabled in unit test".to_string())
    }
    fn emit_event(&self, kind: &str, _task_id: Option<&str>, payload: Value) {
        self.events.lock().unwrap().push((kind.to_string(), payload));
    }
    fn log(&self, _level: &str, _subsystem: &str, _message: &str, _context: Option<Value>) {}
    fn record_shortlink_chain(&self, _task_id: Option<&str>, _input: &str, _final_url: &str, _hops: &Value) {}
    fn list_shortlink_history(&self, _limit: usize) -> Value { json!([]) }
}

struct StubHttp {
    hits: AtomicUsize,
    responses: BTreeMap<String, HttpResponse>,
}

impl StubHttp {
    fn new(responses: BTreeMap<String, HttpResponse>) -> Arc<Self> {
        Arc::new(Self { hits: AtomicUsize::new(0), responses })
    }
}

impl ExploreHttpClient for StubHttp {
    fn send<'a>(&'a self, req: HttpRequest) -> BoxHttpFuture<'a> {
        self.hits.fetch_add(1, Ordering::SeqCst);
        let resp = self.responses.get(&req.url).cloned();
        Box::pin(async move { resp.ok_or_else(|| format!("stub miss: {}", req.url)) })
    }
}

#[test]
fn test_urls_extract_and_hosts_refusing() {
    let urls = extract_urls("Download https://example.com/a.zip and www.demo.org/b.tar.gz!");
    assert_eq!(urls.len(), 2);
    assert_eq!(urls[0], "https://example.com/a.zip");
    assert_eq!(urls[1], "https://www.demo.org/b.tar.gz");

    let deps = MockDeps::new(ExploreRoute::Direct);
    deps.tasks.lock().unwrap().push(TaskRefusalSnapshot {
        source_url: "https://refuse.example/file.zip".into(),
        state: "needs_user".into(),
        user_action: Some("captcha".into()),
        failure_code: None,
        solver_active: false,
        stage_entered_at: 0.0,
    });
    let refused = hosts_refusing(deps.as_ref(), &["refuse.example".to_string()]);
    assert_eq!(refused["refuse.example"]["why"], "captcha");
}

#[test]
fn test_shortlink_tier0_ssrf_and_catalog() {
    // Base64 encoded destination
    let b64 = "https://short.example/go?u=aHR0cHM6Ly9maWxlcy5leGFtcGxlLmNvbS9hcHAuemlw";
    assert_eq!(deep_param_decode(b64).as_deref(), Some("https://files.example.com/app.zip"));

    // Hex encoded destination
    let hex_url = "https://short.example/?url=68747470733a2f2f63646e2e6578616d706c652e636f6d2f612e377a";
    assert_eq!(deep_param_decode(hex_url).as_deref(), Some("https://cdn.example.com/a.7z"));

    // SSRF guard: external -> private IP or loopback must be rejected; loopback -> loopback allowed.
    assert!(safe_url("http://127.0.0.1:8080/secret", "https://evil.example/x").is_none());
    assert!(safe_url("http://192.168.1.1/admin", "https://evil.example/x").is_none());
    assert!(safe_url("http://127.0.0.1:8080/next", "http://127.0.0.1:8080/start").is_some());
    assert!(safe_url("https://example.com/cdn-cgi/l/email-protection", "https://example.com/").is_none());

    // Specialized Tier 1 rewrites
    assert_eq!(specialized_rewrite("https://ouo.io/abc123").as_deref(), Some("https://ouo.io/xreallcygo/abc123"));
    assert_eq!(specialized_rewrite("https://shrink-service.it/btn/xyz").as_deref(), Some("https://adshnk.com/xyz"));

    // Embedded catalog loaded
    assert!(shortlink::shortlink_catalog()["count"].as_u64().unwrap() > 100);
    assert!(is_catalogued("https://youtube.com/redirect?q=https://example.com"));
    assert!(!is_catalogued("https://youtube.com/watch?v=123"));
}

#[tokio::test]
async fn test_shortlink_multihop_and_loop_detection() {
    let mut map = BTreeMap::new();
    map.insert(
        "http://127.0.0.1:9999/h0".into(),
        HttpResponse {
            status: 302,
            final_url: "http://127.0.0.1:9999/h0".into(),
            headers: BTreeMap::from([("location".into(), "/h1".into())]),
            set_cookies: vec!["sid=abc; Path=/".into()],
            body: Vec::new(),
        },
    );
    map.insert(
        "http://127.0.0.1:9999/h1".into(),
        HttpResponse {
            status: 302,
            final_url: "http://127.0.0.1:9999/h1".into(),
            headers: BTreeMap::from([("location".into(), "/done.zip".into())]),
            set_cookies: Vec::new(),
            body: Vec::new(),
        },
    );
    map.insert(
        "http://127.0.0.1:9999/done.zip".into(),
        HttpResponse {
            status: 200,
            final_url: "http://127.0.0.1:9999/done.zip".into(),
            headers: BTreeMap::from([("content-type".into(), "application/zip".into())]),
            set_cookies: Vec::new(),
            body: b"PK\x03\x04".to_vec(),
        },
    );
    map.insert(
        "http://127.0.0.1:9999/loop_a".into(),
        HttpResponse {
            status: 302,
            final_url: "http://127.0.0.1:9999/loop_a".into(),
            headers: BTreeMap::from([("location".into(), "/loop_b".into())]),
            set_cookies: Vec::new(),
            body: Vec::new(),
        },
    );
    map.insert(
        "http://127.0.0.1:9999/loop_b".into(),
        HttpResponse {
            status: 302,
            final_url: "http://127.0.0.1:9999/loop_b".into(),
            headers: BTreeMap::from([("location".into(), "/loop_a".into())]),
            set_cookies: Vec::new(),
            body: Vec::new(),
        },
    );

    let deps = MockDeps::new(ExploreRoute::Direct);
    let http = StubHttp::new(map);
    let rt = ExploreRuntime::with_http(deps, http);

    let out = shortlink::resolve_rpc(&rt, ShortlinkParams::from_value(&json!({
        "url": "http://127.0.0.1:9999/h0",
        "explore": true,
    })).unwrap()).await;
    match out {
        ExploreOutcome::Handled(v) => {
            assert_eq!(v["final_url"], "http://127.0.0.1:9999/done.zip");
            assert_eq!(v["hops"].as_array().unwrap().len(), 2);
        }
        _ => panic!("expected Handled"),
    }

    let loop_out = shortlink::resolve_rpc(&rt, ShortlinkParams::from_value(&json!({
        "url": "http://127.0.0.1:9999/loop_a",
    })).unwrap()).await;
    match loop_out {
        ExploreOutcome::Handled(v) => {
            assert!(v["error"].as_str().unwrap().contains("loop"));
        }
        _ => panic!("expected Handled"),
    }
}

#[tokio::test]
async fn test_fallback_route_never_opens_direct_socket() {
    let deps = MockDeps::new(ExploreRoute::FallbackToPython { reason: "wireguard_active".into() });
    let http = StubHttp::new(BTreeMap::new());
    let rt = ExploreRuntime::with_http(deps, Arc::clone(&http) as Arc<dyn ExploreHttpClient>);

    let res = crawl_page_matrix(&rt, CrawlOptions {
        url: "https://example.com/release".into(),
        force_headless: false,
        auth: None,
        source_url: String::new(),
        request: String::new(),
        search_id: String::new(),
        allow_headless: false,
    }).await;

    assert!(matches!(res, ExploreOutcome::FallbackToPython { .. }));
    assert_eq!(http.hits.load(Ordering::SeqCst), 0, "FallbackToPython must never make a direct HTTP call");
}

#[tokio::test]
async fn test_crawl_and_search_on_stub_html_and_media_fallback() {
    let mut map = BTreeMap::new();
    map.insert(
        "https://soft.example/app".into(),
        HttpResponse {
            status: 200,
            final_url: "https://soft.example/app".into(),
            headers: BTreeMap::from([("content-type".into(), "text/html".into())]),
            set_cookies: Vec::new(),
            body: br#"<html><head><title>SuperTool 2.0 Download</title></head><body>
                <h1>SuperTool 2.0</h1>
                <a href="https://soft.example/files/SuperTool-2.0-win64.zip">Download SuperTool 2.0 (Windows 64-bit)</a>
            </body></html>"#.to_vec(),
        },
    );
    let deps = MockDeps::new(ExploreRoute::Direct);
    let rt = ExploreRuntime::with_http(deps, StubHttp::new(map));

    let res = crawl_page_matrix(&rt, CrawlOptions {
        url: "https://soft.example/app".into(),
        force_headless: false,
        auth: None,
        source_url: String::new(),
        request: String::new(),
        search_id: String::new(),
        allow_headless: false,
    }).await;
    match res {
        ExploreOutcome::Handled(v) => {
            assert!(v["total_elements"].as_u64().unwrap() >= 1);
            assert_eq!(v["elements"][0]["target_url"], "https://soft.example/files/SuperTool-2.0-win64.zip");
        }
        _ => panic!("expected Handled"),
    }

    // Media extractor boundary (YouTube -> explicit Python fallback)
    let yt = crawl_page_matrix(&rt, CrawlOptions {
        url: "https://www.youtube.com/watch?v=dQw4w9WgXcQ".into(),
        force_headless: false,
        auth: None,
        source_url: String::new(),
        request: String::new(),
        search_id: String::new(),
        allow_headless: false,
    }).await;
    assert!(matches!(yt, ExploreOutcome::FallbackToPython { .. }));

    // Universal cancel registry
    let tok = rt.session.register_cancel("search-123");
    assert!(!tok.is_cancelled());
    let cancel_res = cancel_search(&rt, "search-123");
    assert_eq!(cancel_res["cancelled"], true);
    assert!(tok.is_cancelled());
}

#[test]
fn test_follower_state_hint_guards_and_parts() {
    let cands = vec![
        DomCandidate {
            id: "b1".into(), tag: "button".into(), text: "Buy Premium Now".into(), href: String::new(),
            x: 100.0, y: 100.0, width: 140.0, height: 40.0, visible: true, disabled: false, in_shadow: false, form_action: String::new(),
        },
        DomCandidate {
            id: "b2".into(), tag: "button".into(), text: "Direct Download".into(), href: String::new(),
            x: 200.0, y: 200.0, width: 160.0, height: 42.0, visible: true, disabled: false, in_shadow: false, form_action: String::new(),
        },
    ];
    let state = FollowState::default();
    let best = pick_best_candidate(&cands, &state, "https://files.example/get").unwrap();
    assert_eq!(best.id, "b2");

    let hint = json!({ "text": "Direct Download", "tag": "button" });
    assert_eq!(match_button_hint(&hint, &cands).unwrap().id, "b2");
    assert!(match_button_hint(&json!({ "text": "Nonexistent" }), &cands).is_none());

    assert!(detect_adblock_locked("<div>Please disable your ad blocker to continue</div>"));
    assert_eq!(detect_countdown_seconds("Download will start in 5 seconds"), Some(5));
    assert!(detect_monetized_ad_gate("https://linkvertise.com/123/test", "").is_some());
    assert_eq!(detect_redirect_to_gate("https://a.com/dl", "https://a.com/login", "<input type=\"password\">"), Some("login_gate"));

    let with_p = attach_followed_parts(json!({
        "final_url": "https://host.example/Game.part1.rar",
        "links": [
            "https://host.example/Game.part2.rar",
            "https://host.example/Game.part1.rar",
        ]
    }));
    let parts = with_p["parts"].as_array().unwrap();
    assert_eq!(parts.len(), 2);
    assert_eq!(parts[0]["multipart_part"], 1);
    assert_eq!(parts[1]["multipart_part"], 2);
    assert_eq!(parts[0]["is_multipart"], true);
}

#[test]
fn test_page_window_pure_rust_pixel_shift() {
    use image::{ImageBuffer, Rgb};
    let encode = |color: [u8; 3]| -> Vec<u8> {
        let img: ImageBuffer<Rgb<u8>, Vec<u8>> = ImageBuffer::from_pixel(120, 120, Rgb(color));
        let mut buf = std::io::Cursor::new(Vec::new());
        img.write_to(&mut buf, image::ImageFormat::Jpeg).unwrap();
        buf.into_inner()
    };
    let img_white = encode([240, 240, 240]);
    let img_dark = encode([20, 20, 20]);
    assert!(!region_moved(&img_white, &img_white, 60.0, 60.0));
    assert!(region_moved(&img_white, &img_dark, 60.0, 60.0));
}

#[test]
fn test_extractors_and_confirmed_score() {
    assert_eq!(
        parse_github_release_url("https://github.com/alecvs3/MossDL/releases/tag/v0.5.0"),
        Some(("alecvs3".into(), "MossDL".into(), "v0.5.0".into()))
    );
    assert_eq!(
        parse_huggingface_url("https://huggingface.co/datasets/org/ds/tree/main/sub"),
        Some(("datasets".into(), "org".into(), "ds".into(), "main".into(), "sub".into()))
    );
    let (assets, skipped) = assets_from_github_release_json(&json!({
        "assets": [
            { "name": "app.zip", "browser_download_url": "https://github.com/a/b/releases/download/v1/app.zip", "size": 1024 },
            { "name": "../evil.zip", "browser_download_url": "https://github.com/a/b/releases/download/v1/evil.zip" }
        ]
    }));
    assert_eq!(assets.len(), 1);
    assert_eq!(skipped, 1);

    let dir_items = parse_opendir_html("https://mirror.example/files/", "<html><title>Index of /files/</title><pre><a href=\"../\">Parent Directory</a><a href=\"iso-1.iso\">iso-1.iso</a></pre></html>");
    assert_eq!(dir_items.len(), 1);

    let s3_items = parse_xml_feed_or_s3("https://bucket.example/", "<ListBucketResult><Contents><Key>pkg/a.zip</Key><Size>99</Size></Contents></ListBucketResult>");
    assert_eq!(s3_items.len(), 1);
    assert_eq!(s3_items[0]["size"], 99);

    assert_eq!(confirmed_score("SuperTool_v2.1.zip", "SuperTool 2.1 Official Release", "https://site.example/supertool"), Some(97));
    assert_eq!(confirmed_score("setup.exe", "SuperTool 2.1 Official Release", "https://site.example/supertool"), None);
}

#[tokio::test]
async fn test_tape_http_client_replay_determinism() {
    let tape_path = std::env::temp_dir().join(format!(
        "mossdl-tape-test-{}.jsonl",
        std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_nanos()
    ));
    let entry = json!({
        "key": "GET|https://replay.example/page|true",
        "response": {
            "status": 200,
            "final_url": "https://replay.example/page",
            "headers": { "content-type": "text/html" },
            "set_cookies": [],
            "body": [60, 104, 116, 109, 108, 62]
        }
    });
    std::fs::write(&tape_path, format!("{entry}\n")).unwrap();
    let client = TapeHttpClient::replay(&tape_path).unwrap();
    let resp = client.send(HttpRequest::get("https://replay.example/page")).await.unwrap();
    assert_eq!(resp.status, 200);
    assert_eq!(resp.text_lossy(), "<html>");
    let _ = std::fs::remove_file(&tape_path);
}
