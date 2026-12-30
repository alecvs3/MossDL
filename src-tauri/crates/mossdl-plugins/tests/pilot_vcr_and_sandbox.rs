//! Integration tests for `mossdl-plugins`:
//! 1. Offline VCR parity against real recorded cassettes in `tests/canary/vcr/cassettes/`.
//! 2. `rquickjs` sandbox enforcement (timeout, heap cap, host allowlist).
//! 3. `ClearanceCache`, `TaskCookiePool`, and `classify_challenge` invariants.

use mossdl_plugins::http::{
    classify_challenge, is_host_allowed, ChallengeVerdict, ClearanceCache, HttpResponse,
    PluginHttpClient, TaskCookiePool,
};
use mossdl_plugins::js::run_js_source;
use mossdl_plugins::vcr::{VcrCassette, VcrHttpClient};
use mossdl_plugins::{PluginEngine, PluginOutcome, ResolveContext};
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

fn repo_root() -> PathBuf {
    // src-tauri/crates/mossdl-plugins -> repo root is 3 levels up
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf()
}

fn run_vcr_plugin(plugin_id: &str) -> (VcrCassette, PluginOutcome) {
    let root = repo_root();
    let cassette_path = root
        .join("tests/canary/vcr/cassettes")
        .join(format!("{plugin_id}.vcr.json"));
    let cassette = VcrCassette::load(&cassette_path).expect("load cassette");
    let http: Arc<dyn PluginHttpClient> = Arc::new(VcrHttpClient::from_cassette(&cassette));
    let engine = PluginEngine::new(root.join("plugins"), http);
    let outcome = engine.execute(plugin_id, &cassette.input_url, ResolveContext::new("resolve"));
    (cassette, outcome)
}

#[test]
fn vcr_pilot_catbox_recipe() {
    let (cassette, outcome) = run_vcr_plugin("catbox");
    match outcome {
        PluginOutcome::Items { items } => {
            assert_eq!(items.len(), 1);
            assert_eq!(items[0].provider, "catbox");
            assert_eq!(items[0].filename, "ph41ul.png");
            assert_eq!(items[0].direct_url.as_deref(), Some(cassette.input_url.as_str()));
        }
        other => panic!("expected Items, got {other:?}"),
    }
}

#[test]
fn vcr_pilot_pixeldrain_recipe() {
    let (_cassette, outcome) = run_vcr_plugin("pixeldrain");
    match outcome {
        PluginOutcome::Items { items } => {
            assert_eq!(items.len(), 1);
            assert_eq!(items[0].provider, "pixeldrain");
            assert!(items[0].filename.contains("Little Garden 04"));
            assert_eq!(items[0].size, Some(1053808288));
            assert_eq!(
                items[0].direct_url.as_deref(),
                Some("https://pixeldrain.com/api/file/QMMLJjmb?download")
            );
        }
        other => panic!("expected Items, got {other:?}"),
    }
}

#[test]
fn vcr_pilot_modrinth_recipe() {
    let (_cassette, outcome) = run_vcr_plugin("modrinth");
    match outcome {
        PluginOutcome::Items { items } => {
            assert_eq!(items.len(), 1);
            assert_eq!(items[0].provider, "modrinth");
            assert!(items[0].filename.ends_with(".jar"));
            assert!(items[0].size.unwrap_or(0) > 1_000_000);
            assert!(items[0]
                .direct_url
                .as_deref()
                .unwrap_or("")
                .starts_with("https://cdn.modrinth.com/"));
        }
        other => panic!("expected Items, got {other:?}"),
    }
}

#[test]
fn vcr_pilot_huggingface_recipe() {
    let (_cassette, outcome) = run_vcr_plugin("huggingface");
    match outcome {
        PluginOutcome::Items { items } => {
            assert_eq!(items.len(), 1);
            assert_eq!(items[0].provider, "huggingface");
            assert_eq!(items[0].filename, "config.json");
            assert_eq!(items[0].size, Some(807));
            assert_eq!(
                items[0].direct_url.as_deref(),
                Some("https://huggingface.co/hf-internal-testing/tiny-random-gpt2/resolve/main/config.json?download=true")
            );
        }
        other => panic!("expected Items, got {other:?}"),
    }
}

#[test]
fn vcr_pilot_gofile_rquickjs() {
    let (_cassette, outcome) = run_vcr_plugin("gofile");
    match outcome {
        PluginOutcome::Items { items } => {
            assert_eq!(items.len(), 1);
            assert_eq!(items[0].provider, "gofile");
            assert_eq!(items[0].size, Some(439212854));
            assert!(items[0]
                .direct_url
                .as_deref()
                .unwrap_or("")
                .contains("gofile.io/download/web/"));
            assert!(items[0]
                .headers
                .get("Cookie")
                .map(|c| c.contains("accountToken="))
                .unwrap_or(false));
        }
        other => panic!("expected Items, got {other:?}"),
    }
}

struct MockGofileHttp {
    contents_body: &'static str,
}

impl PluginHttpClient for MockGofileHttp {
    fn execute(&self, req: &mossdl_plugins::http::HttpRequest) -> Result<HttpResponse, String> {
        let body = if req.url.contains("/accounts") {
            r#"{"status":"ok","data":{"token":"guest-tok"}}"#
        } else {
            self.contents_body
        };
        Ok(HttpResponse {
            status: 200,
            url: req.url.clone(),
            headers: BTreeMap::new(),
            body: body.to_string(),
        })
    }
}

#[test]
fn gofile_plugin_avoids_false_password_prompt() {
    let root = repo_root().join("plugins");
    let false_flag = MockGofileHttp {
        contents_body: r#"{"status":"ok","data":{"canAccess":false,"password":"false","id":"f1","type":"folder","name":"F","children":{"a":{"id":"a","type":"file","name":"a.bin","size":10,"link":"https://store1.gofile.io/download/web/a/a.bin"}}}}"#,
    };
    let engine = PluginEngine::new(root.clone(), Arc::new(false_flag));
    let outcome = engine.execute("gofile", "https://gofile.io/d/f1", ResolveContext::new("resolve"));
    assert!(
        matches!(outcome, PluginOutcome::FallbackToPython { .. }),
        "expected fallback instead of false password prompt, got {outcome:?}"
    );

    let owner_access = MockGofileHttp {
        contents_body: r#"{"status":"ok","data":{"canAccess":true,"password":true,"id":"f2","type":"folder","name":"F","children":{"a":{"id":"a","type":"file","name":"a.bin","size":10,"link":"https://store1.gofile.io/download/web/a/a.bin"}}}}"#,
    };
    let engine = PluginEngine::new(root.clone(), Arc::new(owner_access));
    let outcome = engine.execute("gofile", "https://gofile.io/d/f2", ResolveContext::new("resolve"));
    assert!(
        matches!(outcome, PluginOutcome::Items { ref items } if items.len() == 1),
        "expected items when canAccess=true, got {outcome:?}"
    );

    let real_pwd = MockGofileHttp {
        contents_body: r#"{"status":"ok","data":{"canAccess":false,"password":true,"passwordStatus":"passwordRequired","id":"f3","type":"folder"}}"#,
    };
    let engine = PluginEngine::new(root, Arc::new(real_pwd));
    let outcome = engine.execute("gofile", "https://gofile.io/d/f3", ResolveContext::new("resolve"));
    assert!(
        matches!(outcome, PluginOutcome::NeedsUser { ref kind, .. } if kind == "password"),
        "expected password prompt when required, got {outcome:?}"
    );
}

struct DummyHttp;
impl PluginHttpClient for DummyHttp {
    fn execute(&self, _req: &mossdl_plugins::http::HttpRequest) -> Result<HttpResponse, String> {
        Ok(HttpResponse {
            status: 200,
            url: "https://example.com".into(),
            headers: BTreeMap::new(),
            body: "ok".into(),
        })
    }
}

#[test]
fn rquickjs_sandbox_blocks_infinite_loop_and_disallowed_hosts() {
    let http: Arc<dyn PluginHttpClient> = Arc::new(DummyHttp);
    let mut ctx = ResolveContext::new("resolve");
    ctx.allowed_hosts = vec!["allowed.example".into()];

    // 1. Infinite loop must trip 500ms interrupt handler cleanly.
    let loop_outcome = run_js_source(
        "test_loop",
        "function resolve() { while (true) {} }",
        "https://allowed.example/a",
        &ctx,
        http.clone(),
    );
    assert!(matches!(loop_outcome, PluginOutcome::FallbackToPython { .. }));

    // 2. Host outside allowlist must be rejected.
    let host_outcome = run_js_source(
        "test_host",
        "function resolve() { http.get('https://evil.example/steal'); return { items: [] }; }",
        "https://allowed.example/a",
        &ctx,
        http,
    );
    match host_outcome {
        PluginOutcome::FallbackToPython { reason, .. } => {
            assert!(reason.contains("allowlist"), "unexpected reason: {reason}");
        }
        other => panic!("expected allowlist rejection, got {other:?}"),
    }
}

#[test]
fn clearance_cache_cookie_pool_and_challenge_classifier() {
    let cache = ClearanceCache::new();
    let mut cookies = BTreeMap::new();
    cookies.insert("cf_clearance".into(), "tok123".into());
    cookies.insert("__cf_bm".into(), "bm456".into());
    cache.set("example.com", cookies, "UA-A", "direct", Some(Duration::from_secs(60)));

    // Subdomain lookup with matching route & UA succeeds.
    let hit = cache.get("dl.example.com", "direct", "UA-A").expect("subdomain hit");
    assert_eq!(hit.cookies.get("cf_clearance").map(String::as_str), Some("tok123"));

    // Mismatched route or UA misses.
    assert!(cache.get("dl.example.com", "vpn-1", "UA-A").is_none());
    assert!(cache.get("dl.example.com", "direct", "UA-B").is_none());

    // Evict single cookie + quarantine.
    cache.evict_cookie("example.com", "__cf_bm");
    let after_evict = cache.get("example.com", "direct", "UA-A").unwrap();
    assert!(!after_evict.cookies.contains_key("__cf_bm"));
    cache.quarantine("example.com");
    assert!(cache.get("example.com", "direct", "UA-A").is_none());

    // Per-task cookie pool isolates tasks.
    let pool = TaskCookiePool::new();
    let mut c1 = BTreeMap::new();
    c1.insert("sid".into(), "task1".into());
    pool.merge_cookies("t1", &c1);
    assert!(pool.get_cookies("t2").is_empty());
    assert_eq!(pool.get_cookies("t1").get("sid").map(String::as_str), Some("task1"));

    // Allowlist check.
    assert!(is_host_allowed("https://sub.gofile.io/d/1", &["gofile.io".into()]).is_ok());
    assert!(is_host_allowed("https://evil.com/d/1", &["gofile.io".into()]).is_err());

    // Challenge classifier.
    let mut cf_headers = BTreeMap::new();
    cf_headers.insert("cf-mitigated".into(), "challenge".into());
    let cf_resp = HttpResponse {
        status: 403,
        url: "https://host.example/file".into(),
        headers: cf_headers,
        body: "<html>Just a moment...</html>".into(),
    };
    assert_eq!(classify_challenge(&cf_resp), ChallengeVerdict::CloudflareInterstitial);
}
