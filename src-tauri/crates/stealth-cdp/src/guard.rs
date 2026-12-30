//! Watches one solve's tab and everything that belongs to it: frames, popups, requests, downloads and answers.
//!
//! Lanes share a browser, and download and target events arrive for all of them. Only events of this tab's own frames
//! and popups count, otherwise one download is given another one's link.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use serde_json::{json, Value};
use tokio::sync::Notify;
use tokio::task::JoinHandle;

use crate::guard_requests::on_request;
use crate::intercept::{build_auth_response, extract_json_direct_urls, extract_redirect_location, is_protected_challenge_url, CapturedDownload, ProxyAuth};
use crate::links::{host_of, is_ad_url, names_match, percent_decode, reject_reason, same_site};
use crate::request::RouteGate;
use crate::transport::{CdpEvent, CdpTransport};

/// A popup may start the download itself, so it gets this long before it is closed.
const POPUP_LIFE: Duration = Duration::from_millis(2500);
const MAX_JSON_BYTES: u64 = 262_144;
const MAX_KEPT: usize = 60;

pub struct GuardConfig {
    pub page_url: String,
    pub allowed_hosts: Vec<String>,
    pub proxy_auth: Option<ProxyAuth>,
    pub gate: Option<RouteGate>,
    pub disable_adblock: bool,
}

#[derive(Default)]
pub struct Seen {
    pub(crate) frames: HashSet<String>,
    pub(crate) sessions: HashSet<String>,
    pub(crate) popups: HashMap<String, String>,
    /// Tabs of a Cloudflare check: target id to session.
    pub challenge_sessions: HashMap<String, String>,
    json_requests: HashMap<(String, String), String>,
    pub downloads: Vec<CapturedDownload>,
    pub json_urls: Vec<String>,
    pub redirects: Vec<String>,
    /// Same-site pages that opened in a tab of their own.
    pub popup_pages: Vec<String>,
    pub notes: Vec<String>,
    pub status: Option<u16>,
    pub challenged: bool,
    pub documents: u32,
    pub dom_ready: bool,
    pub posts: u32,
    /// Popups and navigations that a press opened instead of the file.
    pub adverts_opened: u32,
    pub adverts_blocked: u32,
    pub route_down: bool,
    pub crashed: bool,
}

impl Seen {
    pub fn note(&mut self, text: String) {
        if self.notes.len() < MAX_KEPT && !self.notes.contains(&text) {
            self.notes.push(text);
        }
    }

    /// Counts everything that shows a press had an effect.
    pub fn progress(&self) -> u64 {
        u64::from(self.documents) + u64::from(self.posts) + (self.downloads.len() + self.json_urls.len() + self.popup_pages.len()) as u64
    }
}

pub struct Shared {
    pub config: GuardConfig,
    pub(crate) target: String,
    pub(crate) transport: CdpTransport,
    seen: Mutex<Seen>,
    /// Hosts whose documents the tab showed: a site may send its visitors to another of its names.
    /// Has a lock of its own, as `trusts` is also asked while `seen` is held.
    hosts: Mutex<Vec<String>>,
    pub changed: Notify,
}

impl Shared {
    pub fn seen(&self) -> MutexGuard<'_, Seen> {
        self.seen.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Whether a host belongs to the site being solved.
    pub(crate) fn trusts(&self, host: &str) -> bool {
        same_site(host, &host_of(&self.config.page_url)) || self.hosts.lock().unwrap_or_else(|e| e.into_inner()).iter().any(|h| same_site(host, h)) || self.config.allowed_hosts.iter().any(|a| same_site(host, a.trim_start_matches("*.")))
    }

    pub(crate) fn add_download(&self, url: &str, name: &str, how: &str) {
        let mut seen = self.seen();
        if let Some(reason) = reject_reason(&self.config.page_url, url) {
            seen.note(format!("{how} refused: {reason} ({})", host_of(url)));
        } else if !names_match(&self.config.page_url, url) || !names_match(&self.config.page_url, &format!("https://named/{name}")) {
            seen.adverts_opened += 1;
            seen.note(format!("{how} refused: another file's name ({name}, {})", host_of(url)));
        } else if !seen.downloads.iter().any(|d| d.url == url) {
            seen.downloads.push(CapturedDownload { guid: String::new(), url: url.to_owned(), suggested_filename: name.to_owned() });
        }
        drop(seen);
        self.changed.notify_waiters();
    }

    /// `top`: the tab itself. Frames of other processes keep their requests to themselves: a Turnstile check whose
    /// requests are held, even for a moment, never finishes. Their documents are still requested by the tab, which
    /// keeps advert frames out, and the solve ends when the route does.
    fn prepare_session(&self, session: &str, top: bool) {
        let t = &self.transport;
        t.post("Page.enable", json!({}), Some(session));
        if top {
            t.post("Fetch.enable", json!({ "patterns": [{ "urlPattern": "*" }], "handleAuthRequests": self.config.proxy_auth.is_some() }), Some(session));
        }
        t.post("Target.setAutoAttach", json!({ "autoAttach": true, "waitForDebuggerOnStart": true, "flatten": true }), Some(session));
    }
}

pub struct PageGuard {
    pub shared: Arc<Shared>,
    task: JoinHandle<()>,
}

impl PageGuard {
    /// Start watching. Call before the first navigation.
    pub async fn start(transport: &CdpTransport, target: &str, session: &str, context: &str, config: GuardConfig) -> Result<Self, String> {
        let mut events = transport.tap();
        let seen = Seen { frames: HashSet::from([target.to_owned()]), sessions: HashSet::from([session.to_owned()]), ..Seen::default() };
        let shared = Arc::new(Shared { config, target: target.to_owned(), transport: transport.clone(), seen: Mutex::new(seen), hosts: Mutex::default(), changed: Notify::new() });
        let watched = Arc::clone(&shared);
        let task = tokio::spawn(async move {
            while let Some(event) = events.recv().await {
                on_event(&watched, &event);
            }
            watched.seen().crashed = true;
            watched.changed.notify_waiters();
        });
        let guard = Self { shared, task };
        transport.send("Target.setDiscoverTargets", json!({ "discover": true }), None).await?;
        transport
            .send("Browser.setDownloadBehavior", json!({ "behavior": "deny", "browserContextId": context, "eventsEnabled": true }), None)
            .await?;
        guard.shared.prepare_session(session, true);
        // Answered after the commands above, which therefore are in force.
        transport.send("Network.enable", json!({}), Some(session)).await?;
        Ok(guard)
    }
}

impl Drop for PageGuard {
    fn drop(&mut self) {
        self.task.abort();
    }
}

fn text<'a>(params: &'a Value, pointer: &str) -> &'a str {
    params.pointer(pointer).and_then(Value::as_str).unwrap_or_default()
}

fn on_event(shared: &Arc<Shared>, event: &CdpEvent) {
    let p = &event.params;
    let Some(session) = event.session_id.as_deref() else { return on_browser_event(shared, &event.method, p) };
    if !shared.seen().sessions.contains(session) {
        return;
    }
    let is_page = |frame: &str| frame == shared.target;
    match event.method.as_str() {
        "Fetch.requestPaused" => on_request(shared, session, p),
        "Fetch.authRequired" => {
            // The proxy's credentials are for the proxy. A site that asks for a sign-in does not get them.
            let auth = shared.config.proxy_auth.as_ref().filter(|_| text(p, "/authChallenge/source") == "Proxy");
            shared.transport.post("Fetch.continueWithAuth", build_auth_response(text(p, "/requestId"), auth), Some(session));
        }
        "Target.attachedToTarget" => {
            let (child, id) = (text(p, "/sessionId"), text(p, "/targetInfo/targetId"));
            let kind = text(p, "/targetInfo/type");
            {
                let mut seen = shared.seen();
                seen.sessions.insert(child.to_owned());
                seen.frames.insert(id.to_owned());
                if kind == "iframe" {
                    seen.challenge_sessions.insert(id.to_owned(), child.to_owned());
                }
            }
            if matches!(kind, "iframe" | "page") {
                shared.prepare_session(child, false);
            }
            // Every child starts paused, workers too, and stays so until told.
            shared.transport.post("Runtime.runIfWaitingForDebugger", json!({}), Some(child));
        }
        "Target.detachedFromTarget" => {
            let child = text(p, "/sessionId");
            let mut seen = shared.seen();
            seen.sessions.remove(child);
            seen.challenge_sessions.retain(|_, s| s != child);
        }
        "Page.frameAttached" => {
            shared.seen().frames.insert(text(p, "/frameId").to_owned());
        }
        "Page.frameNavigated" if is_page(text(p, "/frame/id")) => {
            let host = host_of(text(p, "/frame/url"));
            if !host.is_empty() && !shared.trusts(&host) {
                shared.hosts.lock().unwrap_or_else(|e| e.into_inner()).push(host);
            }
            let mut seen = shared.seen();
            seen.documents += 1;
            seen.dom_ready = false;
            drop(seen);
            shared.changed.notify_waiters();
        }
        "Page.domContentEventFired" => {
            shared.seen().dom_ready = true;
            shared.changed.notify_waiters();
        }
        "Page.javascriptDialogOpening" => {
            // Refusing "leave this page?" would keep the tab from ever moving on.
            let accept = text(p, "/type") == "beforeunload";
            shared.transport.post("Page.handleJavaScriptDialog", json!({ "accept": accept }), Some(session));
        }
        "Inspector.targetCrashed" => {
            shared.seen().crashed = true;
            shared.changed.notify_waiters();
        }
        "Network.requestWillBeSent" => {
            let url = text(p, "/request/url");
            // Cloudflare's own reports go to the site's address and say nothing about a press.
            if text(p, "/request/method") == "POST" && !url.contains("/cdn-cgi/") && shared.trusts(&host_of(url)) {
                shared.seen().posts += 1;
                shared.changed.notify_waiters();
            }
            if let Some(answer) = p.get("redirectResponse") {
                let status = answer["status"].as_u64().unwrap_or(0) as u16;
                if let Some(to) = extract_redirect_location(status, &answer["headers"], answer["url"].as_str().unwrap_or_default()) {
                    let mut seen = shared.seen();
                    if seen.redirects.len() < MAX_KEPT && !seen.redirects.contains(&to) && !is_ad_url(&to) {
                        seen.redirects.push(to);
                    }
                }
            }
        }
        "Network.responseReceived" => on_response(shared, session, p),
        "Network.loadingFinished" => {
            let key = (session.to_owned(), text(p, "/requestId").to_owned());
            let wanted = shared.seen().json_requests.remove(&key);
            if wanted.is_some() && p["encodedDataLength"].as_u64().unwrap_or(0) <= MAX_JSON_BYTES {
                let shared = Arc::clone(shared);
                tokio::spawn(async move { read_json(&shared, &key.0, &key.1).await });
            }
        }
        _ => {}
    }
}

fn on_response(shared: &Arc<Shared>, session: &str, p: &Value) {
    let (kind, url) = (text(p, "/type"), text(p, "/response/url"));
    let status = p.pointer("/response/status").and_then(Value::as_u64).unwrap_or(0) as u16;
    if kind == "Document" && text(p, "/frameId") == shared.target {
        let challenged = p.pointer("/response/headers").and_then(Value::as_object).is_some_and(|h| {
            h.iter().any(|(k, v)| k.eq_ignore_ascii_case("cf-mitigated") && v.as_str().is_some_and(|v| v.eq_ignore_ascii_case("challenge")))
        });
        let mut seen = shared.seen();
        (seen.status, seen.challenged) = (Some(status), challenged);
    } else if matches!(kind, "XHR" | "Fetch") && status == 200 && !is_protected_challenge_url(url) {
        let mime = text(p, "/response/mimeType");
        if mime.contains("json") || mime.contains("text/plain") || url.contains("/download") {
            let mut seen = shared.seen();
            // Another site's script, such as an advert, also answers with addresses.
            if shared.trusts(&host_of(url)) {
                seen.json_requests.insert((session.to_owned(), text(p, "/requestId").to_owned()), url.to_owned());
            } else if mime.contains("json") {
                seen.note(format!("answer not read: other site ({})", host_of(url)));
            }
        }
    }
}

async fn read_json(shared: &Shared, session: &str, request: &str) {
    let answer = shared.transport.send("Network.getResponseBody", json!({ "requestId": request }), Some(session)).await;
    let body = match answer {
        Ok(v) => v["body"].as_str().unwrap_or_default().to_owned(),
        Err(e) => return shared.seen().note(format!("answer unreadable: {e}")),
    };
    // Some hosts put the whole address percent-encoded into the answer.
    let body = if body.to_ascii_lowercase().contains("http%3a") || body.to_ascii_lowercase().contains("https%3a") { percent_decode(&body) } else { body };
    let found = extract_json_direct_urls(&body);
    let mut seen = shared.seen();
    if found.is_empty() {
        // Often the site's own reason, such as "Server error".
        if let Some(said) = serde_json::from_str::<Value>(&body).ok().and_then(|v| ["msg", "message", "error"].iter().find_map(|k| v[k].as_str().map(str::to_owned))) {
            seen.note(format!("the site answered: {}", said.chars().take(100).collect::<String>()));
        }
    }
    for url in found {
        match reject_reason(&shared.config.page_url, &url) {
            Some(reason) => seen.note(format!("answer's link refused: {reason} ({})", host_of(&url))),
            None if seen.json_urls.len() < MAX_KEPT && !seen.json_urls.contains(&url) => seen.json_urls.push(url),
            None => {}
        }
    }
    drop(seen);
    shared.changed.notify_waiters();
}

fn on_browser_event(shared: &Arc<Shared>, method: &str, p: &Value) {
    match method {
        "Browser.downloadWillBegin" => {
            if shared.seen().frames.contains(text(p, "/frameId")) {
                shared.add_download(text(p, "/url"), text(p, "/suggestedFilename"), "download");
            }
        }
        "Target.targetCreated" => {
            let (id, opener) = (text(p, "/targetInfo/targetId"), text(p, "/targetInfo/openerId"));
            let mut seen = shared.seen();
            if text(p, "/targetInfo/type") != "page" || !(opener == shared.target || seen.popups.contains_key(opener)) {
                return;
            }
            seen.frames.insert(id.to_owned());
            seen.popups.insert(id.to_owned(), text(p, "/targetInfo/url").to_owned());
            drop(seen);
            let (shared, id) = (Arc::clone(shared), id.to_owned());
            tokio::spawn(async move { end_popup(&shared, &id).await });
        }
        "Target.targetInfoChanged" => {
            let (id, url) = (text(p, "/targetInfo/targetId"), text(p, "/targetInfo/url"));
            if let Some(known) = shared.seen().popups.get_mut(id) {
                *known = url.to_owned();
            }
        }
        "Target.targetCrashed" | "Target.targetDestroyed" if text(p, "/targetId") == shared.target => {
            shared.seen().crashed = true;
            shared.changed.notify_waiters();
        }
        _ => {}
    }
}

async fn end_popup(shared: &Shared, id: &str) {
    let started = tokio::time::Instant::now();
    let before = shared.seen().downloads.len();
    loop {
        tokio::time::sleep(Duration::from_millis(100)).await;
        let (url, found) = {
            let seen = shared.seen();
            (seen.popups.get(id).cloned().unwrap_or_default(), seen.downloads.len() > before)
        };
        // Its requests are not held one by one, so a tab must not outlive the route.
        let route_down = match &shared.config.gate {
            Some(gate) => !gate.is_open().await,
            None => false,
        };
        let known = url.starts_with("http");
        let foreign = known && (is_ad_url(&url) || !shared.trusts(&host_of(&url)));
        if !(found || route_down || foreign || started.elapsed() >= POPUP_LIFE) {
            continue;
        }
        let mut seen = shared.seen();
        if route_down {
            seen.route_down = true;
        } else if known && !foreign && !found {
            seen.popup_pages.push(url);
        } else if foreign && !found {
            seen.adverts_opened += 1;
            seen.note(format!("popup closed ({})", host_of(&url)));
        }
        drop(seen);
        shared.transport.post("Target.closeTarget", json!({ "targetId": id }), None);
        shared.changed.notify_waiters();
        return;
    }
}
