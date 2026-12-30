use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::daemon::{DaemonConfig, StealthDaemon, WarmTabEntry, WarmTabKey, WarmTabPool};
use crate::intercept::{
    build_auth_response, extract_http_urls_fast, extract_json_direct_urls,
    extract_redirect_location, is_nav_host_allowed, is_protected_challenge_url, should_prune_asset,
    spawn_dialog_guard, spawn_download_listener, spawn_popup_guard, AdblockPruner, InterceptState,
    ProxyAuth,
};
use crate::manager::{
    detect_chromium_version_fast, exe_fingerprint, find_clearcote_executable_in,
    is_clearcote_platform_supported, is_clearcote_stripped_member, read_status_manifest,
    sha256_file, verify_sha256, write_status_manifest, ClearcoteStatusManifest,
};
use crate::transport::{is_blocked_stealth_method, CdpEvent, CdpTransport};
use crate::turnstile::{
    find_turnstile_node_ids, human_click_delays_ms, jittered_point_in_box, quad_bounding_box,
    BoundingBox,
};
use crate::CLEARCOTE_SAFE_ARGS;

#[test]
fn safe_args_preserve_anti_bot_surface() {
    for flag in ["--disable-gpu", "--single-process", "--enable-automation", "--headless=old"] {
        assert!(!CLEARCOTE_SAFE_ARGS.contains(&flag));
    }
    assert!(CLEARCOTE_SAFE_ARGS.contains(&"--headless=new"));
    assert!(CLEARCOTE_SAFE_ARGS.contains(&"--no-startup-window"));
}

#[test]
fn stealth_guardrail_blocks_runtime_and_console_enable() {
    assert!(is_blocked_stealth_method("Runtime.enable"));
    assert!(is_blocked_stealth_method("Console.enable"));
    assert!(!is_blocked_stealth_method("Runtime.evaluate"));
    assert!(!is_blocked_stealth_method("Storage.getCookies"));
    assert!(!is_blocked_stealth_method("Fetch.continueWithAuth"));
}

#[test]
fn asset_pruner_and_adblock_preserve_challenges() {
    assert!(!should_prune_asset("https://challenges.cloudflare.com/turnstile/v0/api.js", "Script"));
    assert!(!should_prune_asset("https://example.com/cdn-cgi/challenge-platform/h/b", "Image"));
    assert!(should_prune_asset("https://site.example/banner.png", "Image"));
    assert!(should_prune_asset("https://site.example/font.woff2", "Font"));
    assert!(is_protected_challenge_url("https://hcaptcha.com/1/api.js"));

    let pruner = AdblockPruner::default_pruner();
    assert!(pruner.should_block("https://cdn.popads.net/pop.js", "https://game.example/", "Script"));
    assert!(!pruner.should_block("https://challenges.cloudflare.com/turnstile/v0/api.js", "https://game.example/", "Script"));
}

#[test]
fn nav_host_allowlist_and_redirects_and_json_urls() {
    let allowed = vec!["vikingfile.com".to_owned(), "example.org".to_owned()];
    assert!(is_nav_host_allowed("https://vikingfile.com/f/123", &allowed));
    assert!(is_nav_host_allowed("https://cdn.vikingfile.com/dl/abc", &allowed));
    assert!(is_nav_host_allowed("https://challenges.cloudflare.com/turnstile", &allowed));
    assert!(!is_nav_host_allowed("https://evil-popunder.biz/ad", &allowed));

    let headers = json!({ "Location": "/files/archive.zip" });
    assert_eq!(
        extract_redirect_location(302, &headers, "https://host.example/dl/1").as_deref(),
        Some("https://host.example/files/archive.zip")
    );
    assert_eq!(extract_redirect_location(200, &headers, "https://host.example/"), None);

    let json_body = r#"{
        "status": "ok",
        "direct-link": "https://cdn1.example/a.bin",
        "nested": { "link": "https://cdn2.example/b.bin", "direct": "https://cdn3.example/c.bin" },
        "items": [{ "url": "https://cdn4.example/d.bin" }, { "url": "not-a-url" }]
    }"#;
    let mut extracted = extract_json_direct_urls(json_body);
    extracted.sort();
    assert_eq!(
        extracted,
        vec![
            "https://cdn1.example/a.bin",
            "https://cdn2.example/b.bin",
            "https://cdn3.example/c.bin",
            "https://cdn4.example/d.bin",
        ]
    );

    let ajax_body = r#"{"mirror":"https://vikingfile.com/f/abc","icon":"https://site.test/a.webp"}"#;
    assert_eq!(extract_http_urls_fast(ajax_body), vec!["https://vikingfile.com/f/abc".to_owned()]);
}

#[test]
fn auth_response_builds_credentials_or_cancel() {
    let creds = ProxyAuth {
        username: "alice".to_owned(),
        password: "secret".to_owned(),
    };
    let with_creds = build_auth_response("req-1", Some(&creds));
    assert_eq!(with_creds["requestId"], "req-1");
    assert_eq!(with_creds["authChallengeResponse"]["response"], "ProvideCredentials");
    assert_eq!(with_creds["authChallengeResponse"]["username"], "alice");
    assert_eq!(with_creds["authChallengeResponse"]["password"], "secret");

    let cancelled = build_auth_response("req-2", None);
    assert_eq!(cancelled["authChallengeResponse"]["response"], "CancelAuth");
}

#[test]
fn turnstile_quad_math_and_dom_pierce_finder() {
    let quad = [100.0, 200.0, 400.0, 200.0, 400.0, 265.0, 100.0, 265.0];
    let bbox = quad_bounding_box(&quad).expect("valid quad");
    assert_eq!(bbox, BoundingBox { x: 100.0, y: 200.0, width: 300.0, height: 65.0 });
    assert_eq!(bbox.center(), (250.0, 232.5));

    for seed in 1..25u64 {
        let (x, y) = jittered_point_in_box(bbox, seed);
        assert!(x > bbox.x && x < bbox.x + bbox.width);
        assert!(y > bbox.y && y < bbox.y + bbox.height);
        let (d1, d2) = human_click_delays_ms(seed);
        assert!((35..=95).contains(&d1));
        assert!((40..=110).contains(&d2));
    }

    assert!(quad_bounding_box(&[0.0; 4]).is_none());

    let dom = json!({
        "nodeId": 1,
        "nodeName": "#document",
        "children": [{
            "nodeId": 2,
            "nodeName": "DIV",
            "attributes": ["class", "cf-turnstile"],
            "shadowRoots": [{
                "nodeId": 3,
                "nodeName": "#document-fragment",
                "children": [{
                    "nodeId": 4,
                    "nodeName": "IFRAME",
                    "attributes": ["src", "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/g/turnstile/if/ov2/av0/rcv0/0/abc"],
                    "contentDocument": {
                        "nodeId": 5,
                        "nodeName": "INPUT",
                        "attributes": ["type", "checkbox"]
                    }
                }]
            }]
        }]
    });
    let ids = find_turnstile_node_ids(&dom);
    assert_eq!(ids, vec![2, 4, 5]);
}

#[tokio::test]
async fn daemon_lanes_stagger_and_warm_tab_ttl() {
    let cfg = DaemonConfig {
        max_lanes: 2,
        launch_stagger: Duration::from_millis(20),
        idle_timeout: Duration::from_millis(30),
        warm_tab_ttl: Duration::from_secs(25),
        max_warm_tabs: 2,
    };
    let daemon = StealthDaemon::new(cfg);
    assert_eq!(daemon.available_lanes(), 2);

    let g1 = daemon.acquire_lane().await.unwrap();
    let g2 = daemon.acquire_lane().await.unwrap();
    assert_eq!(daemon.available_lanes(), 0);
    assert!(!daemon.is_idle_expired().await);
    drop(g1);
    drop(g2);
    assert_eq!(daemon.available_lanes(), 2);

    let now = Instant::now();
    let mut pool = WarmTabPool::new(Duration::from_secs(25), 2);
    let k1 = WarmTabKey::new("https://a.test", "direct");
    let k2 = WarmTabKey::new("https://b.test", "vpn");
    let k3 = WarmTabKey::new("https://c.test", "direct");

    pool.put(k1.clone(), WarmTabEntry { target_id: "t1".into(), session_id: "s1".into(), context_id: "c1".into(), created_at: now });
    pool.put(k2.clone(), WarmTabEntry { target_id: "t2".into(), session_id: "s2".into(), context_id: "c2".into(), created_at: now + Duration::from_secs(1) });
    // Inserting 3rd entry evicts oldest (k1)
    pool.put(k3.clone(), WarmTabEntry { target_id: "t3".into(), session_id: "s3".into(), context_id: "c3".into(), created_at: now + Duration::from_secs(2) });
    assert_eq!(pool.len(), 2);
    assert!(pool.take_at(&k1, now + Duration::from_secs(3)).is_none());
    // k2 is valid at +10s
    assert!(pool.take_at(&k2, now + Duration::from_secs(10)).is_some());
    // k3 is expired at +30s (created at +2s, ttl 25s -> expires at +27s)
    assert!(pool.take_at(&k3, now + Duration::from_secs(30)).is_none());
}

#[test]
fn manager_manifest_discovery_and_sha256() {
    assert_eq!(is_clearcote_platform_supported("macos", "x86_64").0, false);
    assert_eq!(is_clearcote_platform_supported("macos", "aarch64").0, true);
    assert_eq!(is_clearcote_platform_supported("windows", "x86_64").0, true);

    assert!(is_clearcote_stripped_member("chrome/locales/fr.pak"));
    assert!(!is_clearcote_stripped_member("chrome/locales/en-US.pak"));
    assert!(is_clearcote_stripped_member("chrome/clearcote_lab.exe"));

    let dir = std::env::temp_dir().join(format!("mossdl-clearcote-test-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();

    let exe_name = if cfg!(windows) { "chrome.exe" } else { "chrome" };
    let exe = dir.join(exe_name);
    std::fs::write(&exe, b"mossdl-clearcote-binary-stub").unwrap();
    std::fs::write(dir.join("149.0.7827.114.manifest"), b"<assembly/>").unwrap();

    assert_eq!(find_clearcote_executable_in(&dir), Some(exe.clone()));
    assert_eq!(detect_chromium_version_fast(&exe).as_deref(), Some("149.0.7827.114"));

    let (exe_path, exe_size, exe_mtime_ns) = exe_fingerprint(&exe).unwrap();
    let manifest = ClearcoteStatusManifest {
        exe_path,
        exe_size,
        exe_mtime_ns,
        version: Some("149.0.7827.114".into()),
        size_mb: 120.5,
        can_run: true,
        verification: "verified".into(),
        verified_at: Some(1_700_000_000.0),
    };
    write_status_manifest(&exe, &manifest).unwrap();
    let loaded = read_status_manifest(&exe).expect("manifest should validate");
    assert_eq!(loaded.verification, "verified");
    assert_eq!(loaded.version.as_deref(), Some("149.0.7827.114"));

    let digest = sha256_file(&exe).unwrap();
    assert_eq!(digest.len(), 64);
    assert!(verify_sha256(&exe, &digest.to_uppercase()).unwrap());
    assert!(!verify_sha256(&exe, "0000").unwrap());

    let _ = std::fs::remove_dir_all(&dir);
}

#[tokio::test]
async fn mock_cdp_guards_and_download_capture() {
    let (transport, mut out_rx, event_tx, _pending) = CdpTransport::new_mock();
    let state = std::sync::Arc::new(InterceptState::default());

    let dl_task = spawn_download_listener(transport.clone(), std::sync::Arc::clone(&state));
    let dlg_task = spawn_dialog_guard(transport.clone(), "sess-1".to_owned());
    let pop_task = spawn_popup_guard(
        transport.clone(),
        "opener-1".to_owned(),
        vec!["allowed.example".to_owned()],
    );

    // 1. Download capture event
    let _ = event_tx.send(CdpEvent {
        session_id: None,
        method: "Browser.downloadWillBegin".to_owned(),
        params: json!({
            "guid": "dl-42",
            "url": "https://cdn.example/file.7z",
            "suggestedFilename": "file.7z"
        }),
    });

    // 2. Dialog guard event -> should send Page.handleJavaScriptDialog(accept: false)
    let _ = event_tx.send(CdpEvent {
        session_id: Some("sess-1".to_owned()),
        method: "Page.javascriptDialogOpening".to_owned(),
        params: json!({ "type": "alert", "message": "Click OK!" }),
    });

    // 3. Popunder guard event -> should send Target.closeTarget
    let _ = event_tx.send(CdpEvent {
        session_id: None,
        method: "Target.targetCreated".to_owned(),
        params: json!({
            "targetInfo": {
                "targetId": "ad-tab-99",
                "type": "page",
                "openerId": "opener-1",
                "url": "https://popads.net/click"
            }
        }),
    });

    let mut sent_methods = Vec::new();
    for _ in 0..2 {
        let raw = tokio::time::timeout(Duration::from_secs(2), out_rx.recv())
            .await
            .expect("expected outgoing CDP frame")
            .expect("channel open");
        let v: Value = serde_json::from_str(&raw).unwrap();
        sent_methods.push(v["method"].as_str().unwrap_or("").to_owned());
    }
    sent_methods.sort();
    assert_eq!(sent_methods, vec!["Page.handleJavaScriptDialog", "Target.closeTarget"]);

    let downloads = state.downloads.lock().unwrap().clone();
    assert_eq!(downloads.len(), 1);
    assert_eq!(downloads[0].url, "https://cdn.example/file.7z");
    assert_eq!(downloads[0].suggested_filename, "file.7z");

    dl_task.abort();
    dlg_task.abort();
    pop_task.abort();
}
