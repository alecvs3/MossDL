//! The decisions of a solve, without a browser.

use std::time::{Duration, Instant};

use serde_json::json;

use crate::cookies::{clearance_ttl, for_url};
use crate::guard::{GuardConfig, PageGuard};
use crate::guard_requests::{judge, Verdict};
use crate::links::{is_direct_file_url, names_match, reject_reason};
use crate::proxy::browser_proxy;
use crate::request::{CancelToken, RouteGate};
use crate::solve_step::{may_press, Control, Countdown, PageState, Presses};
use crate::timer::from_visible_text;
use crate::transport::{CdpEvent, CdpTransport, BROWSER_GONE};

#[test]
fn adverts_and_pages_are_not_files() {
    let page = "https://filekeeper.net/download?f=abc";
    assert!(reject_reason(page, "https://filekeeper.net/download?f=abc#").is_some());
    assert!(reject_reason(page, "javascript:void(0)").is_some());
    assert!(reject_reason(page, "https://edge.example/f/token/data.7z").is_none());
    assert!(is_direct_file_url("https://s3.example/x?X-Amz-Signature=1&response-content-disposition=attachment"));
    assert!(names_match("https://h/a/My%20Mod_v1.rar.html", "https://cdn/My.Mod.v1.rar"));
    assert!(!names_match("https://h/a/part1.rar", "https://cdn/part2.rar"));
    assert!(names_match("https://h/f/85WABc", "https://cdn/anything.rar"));
}

#[test]
fn the_tab_stays_on_its_site_unless_the_server_sends_it() {
    assert_eq!(judge("https://shop.example/buy", true, false, false), Verdict::LeavesSite);
    assert_eq!(judge("https://cdn.example/get/1", true, true, false), Verdict::Send);
    assert_eq!(judge("https://cdn.example/a.zip", true, false, false), Verdict::File);
    assert_eq!(judge("https://cdn.example/lib.js", false, false, false), Verdict::Send);
    assert_eq!(judge("https://challenges.cloudflare.com/turnstile/v0/api.js", false, false, false), Verdict::Send);
}

#[test]
fn waits_are_read_in_the_ways_sites_write_them() {
    let seconds = |t: &str| from_visible_text(t).map(|t| t.seconds);
    assert_eq!(seconds("Try downloading the file again after 0 hours, 9 minutes, 54 seconds"), Some(594));
    assert_eq!(seconds("You have to wait 1:53:30 till the next download"), Some(6810));
    assert_eq!(seconds("Please wait 45 seconds"), Some(45));
    let label = |t: &str| crate::timer::from_label(t).map(|t| t.seconds);
    assert_eq!(label("16 minutes 17 seconds"), Some(977));
    assert_eq!(label("Download in 5 seconds"), None);
    assert_eq!(seconds("Uploaded 3 hours ago, 45 seconds long"), None);
}

#[test]
fn cookies_go_only_where_a_browser_would_send_them() {
    let jar = vec![
        json!({ "name": "s", "value": "site", "domain": "host.example", "path": "/" }),
        json!({ "name": "wide", "value": "1", "domain": ".host.example", "path": "/" }),
        json!({ "name": "deep", "value": "1", "domain": ".host.example", "path": "/files" }),
        json!({ "name": "s", "value": "advert", "domain": ".ads.example", "path": "/" }),
        json!({ "name": "safe", "value": "1", "domain": ".host.example", "path": "/", "secure": true }),
    ];
    let names = |url: &str| for_url(&jar, url).into_iter().map(|(k, v)| format!("{k}={v}")).collect::<Vec<_>>().join(";");
    assert_eq!(names("https://host.example/x"), "s=site;safe=1;wide=1");
    assert_eq!(names("http://cdn.host.example/files/a"), "deep=1;wide=1");
    assert_eq!(names("https://nothost.example/"), "");
    assert_eq!(clearance_ttl(&jar, "host.example"), None);
}

#[test]
fn a_proxy_sign_in_is_kept_out_of_the_address() {
    let proxy = browser_proxy(Some("http://user:p%40ss@10.0.0.1:8080")).unwrap().unwrap();
    assert!(!proxy.server.contains("user"));
    assert!(proxy.auth.is_some());
    // Chromium cannot sign in to SOCKS, and going on without would leave the route.
    assert!(browser_proxy(Some("socks5://user:pass@10.0.0.1:1080")).is_err());
    assert!(browser_proxy(None).unwrap().is_none());
}

fn button(text: &str) -> Control {
    Control { tag: "button".into(), text: text.into(), visible: true, ..Control::default() }
}

#[test]
fn nothing_is_pressed_before_the_page_is_ready_for_it() {
    let go = button("Download");
    let mut state = PageState::default();
    assert_eq!(may_press(&state, None, false, &go), Ok(()));
    assert!(may_press(&state, Some(3), true, &go).is_err());
    assert_eq!(may_press(&state, Some(3), false, &go), Ok(()), "a number in a script does not hold back a live button");
    assert!(may_press(&state, None, false, &Control { disabled: true, ..go.clone() }).is_err());
    state.widget = true;
    assert!(may_press(&state, None, false, &go).is_err());
    state.token = Some("answer".into());
    assert_eq!(may_press(&state, None, false, &go), Ok(()));
    state.title = "Just a moment...".into();
    assert!(may_press(&state, None, false, &go).is_err());
}

#[test]
fn a_press_is_repeated_only_when_nothing_came_of_it() {
    let start = Instant::now();
    let later = |ms| start + Duration::from_millis(ms);
    let go = button("Download");
    let mut presses = Presses::default();
    presses.on_document(1);
    presses.made(go.key(), start);
    assert!(!presses.allows(&go.key(), later(1000)));
    assert!(presses.allows(&go.key(), later(3100)));
    presses.last_worked();
    assert!(!presses.allows(&go.key(), later(9000)));
    let filled = Control { href: "https://files.example/d/1".into(), ..go.clone() };
    assert!(presses.changed(&filled) && !presses.changed(&go));
    presses.on_document(2);
    assert!(presses.allows(&go.key(), later(9000)), "the next page has its own button");
}

#[test]
fn a_countdown_goes_on_when_its_display_stops() {
    let start = Instant::now();
    let mut count = Countdown::new(5, "html", true, start);
    count.observe(4);
    assert_eq!(count.remaining(start), 4);
    assert_eq!(count.remaining(start + Duration::from_millis(4200)), 1);
    assert_eq!(count.remaining(start + Duration::from_secs(5)), 0);
}

#[tokio::test]
async fn cancel_and_route_are_noticed() {
    let token = CancelToken::default();
    let other = token.clone();
    let waiting = tokio::spawn(async move { other.cancelled().await });
    tokio::task::yield_now().await;
    token.cancel();
    tokio::time::timeout(Duration::from_secs(1), waiting).await.expect("woken").unwrap();
    assert!(!RouteGate::new(|| false).is_open().await);
    assert!(!RouteGate::new(|| panic!("adapter list unreadable")).is_open().await, "a failed check is a closed route");
}

fn event(method: &str, session: Option<&str>, params: serde_json::Value) -> CdpEvent {
    CdpEvent { method: method.into(), params, session_id: session.map(str::to_owned) }
}

/// Answers every command and hands back what was sent.
async fn guarded(auth: Option<crate::intercept::ProxyAuth>) -> (PageGuard, CdpTransport, tokio::sync::mpsc::UnboundedReceiver<serde_json::Value>) {
    let (transport, mut out, _events, pending) = CdpTransport::new_mock();
    let (seen_tx, seen) = tokio::sync::mpsc::unbounded_channel();
    tokio::spawn(async move {
        while let Some(raw) = out.recv().await {
            let sent: serde_json::Value = serde_json::from_str(&raw).unwrap();
            if let Some(waiter) = pending.lock().await.remove(&sent["id"].as_u64().unwrap()) {
                let _ = waiter.send(Ok(json!({})));
            }
            let _ = seen_tx.send(sent);
        }
    });
    let config = GuardConfig { page_url: "https://host.example/f/1".into(), allowed_hosts: vec![], proxy_auth: auth, gate: None, disable_adblock: false };
    let guard = PageGuard::start(&transport, "TAB", "S1", "CTX", config).await.unwrap();
    (guard, transport, seen)
}

async fn sent(out: &mut tokio::sync::mpsc::UnboundedReceiver<serde_json::Value>, method: &str) -> serde_json::Value {
    loop {
        let next = tokio::time::timeout(Duration::from_secs(2), out.recv()).await.expect("command sent").expect("open");
        if next["method"] == method {
            return next;
        }
    }
}

#[tokio::test]
async fn a_lane_does_not_take_another_lanes_download() {
    let (guard, transport, mut out) = guarded(None).await;
    let begin = |frame: &str, url: &str| event("Browser.downloadWillBegin", None, json!({ "frameId": frame, "url": url, "suggestedFilename": "" }));
    transport.deliver(begin("OTHER", "https://cdn.example/theirs.zip"));
    transport.deliver(begin("TAB", "https://cdn.example/ours.zip"));
    // A request answered afterwards shows that both were handled.
    transport.deliver(event("Fetch.requestPaused", Some("S1"), json!({ "requestId": "r", "frameId": "x", "request": { "url": "https://host.example/a.js" } })));
    sent(&mut out, "Fetch.continueRequest").await;
    let found: Vec<String> = guard.shared.seen().downloads.iter().map(|d| d.url.clone()).collect();
    assert_eq!(found, ["https://cdn.example/ours.zip"]);
}

#[tokio::test]
async fn a_site_does_not_get_the_proxys_password_and_checks_are_left_alone() {
    let auth = crate::intercept::ProxyAuth { username: "u".into(), password: "secret".into() };
    let (_guard, transport, mut out) = guarded(Some(auth)).await;
    let ask = |source: &str| event("Fetch.authRequired", Some("S1"), json!({ "requestId": "r", "authChallenge": { "source": source } }));
    transport.deliver(ask("Server"));
    assert!(!sent(&mut out, "Fetch.continueWithAuth").await.to_string().contains("secret"));
    transport.deliver(ask("Proxy"));
    assert!(sent(&mut out, "Fetch.continueWithAuth").await.to_string().contains("secret"));
    transport.deliver(event("Target.attachedToTarget", Some("S1"), json!({ "sessionId": "S2", "targetInfo": { "targetId": "F2", "type": "iframe", "url": "" } })));
    loop {
        let next = tokio::time::timeout(Duration::from_secs(2), out.recv()).await.unwrap().unwrap();
        assert!(!(next["method"] == "Fetch.enable" && next["sessionId"] == "S2"), "holding a check's requests stops it");
        if next["method"] == "Runtime.runIfWaitingForDebugger" {
            break;
        }
    }
}

#[tokio::test]
async fn a_known_host_can_be_asked_for_while_the_page_is_looked_at() {
    // Both happen in one event handler; with a shared lock the whole solve stood still.
    let (guard, transport, mut out) = guarded(None).await;
    transport.deliver(event("Page.frameNavigated", Some("S1"), json!({ "frame": { "id": "TAB", "url": "https://host-two.example/f/1" } })));
    transport.deliver(event("Network.responseReceived", Some("S1"), json!({ "type": "XHR", "requestId": "j", "response": { "url": "https://host-two.example/api", "status": 200, "mimeType": "application/json" } })));
    transport.deliver(event("Network.loadingFinished", Some("S1"), json!({ "requestId": "j", "encodedDataLength": 10 })));
    sent(&mut out, "Network.getResponseBody").await;
    assert_eq!(guard.shared.seen().documents, 1);
}

#[tokio::test]
async fn commands_after_the_browser_is_gone_fail_at_once() {
    let (transport, out, events, _pending) = CdpTransport::new_mock();
    drop((out, events));
    let answer = tokio::time::timeout(Duration::from_secs(2), transport.send("Page.enable", json!({}), None)).await;
    assert_eq!(answer.expect("no hang"), Err(BROWSER_GONE.to_owned()));
}
