//! Stealth CDP page operations (zero Runtime.enable, in-process Fetch interception).

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use adblock::request::Request as AdblockRequest;
use adblock::Engine as AdblockEngine;
use serde_json::{json, Value};
use tokio::task::JoinHandle;

use crate::transport::CdpTransport;

pub struct StealthPage {
    target_id: String,
    session_id: String,
    transport: CdpTransport,
    fetch_task: Option<JoinHandle<()>>,
    fetch_hits: Arc<AtomicU64>,
    sniffer_task: Option<JoinHandle<()>>,
    sniffed_urls: Arc<Mutex<Vec<String>>>,
}

impl StealthPage {
    pub(crate) fn new(target_id: String, session_id: String, transport: CdpTransport) -> Self {
        Self {
            target_id,
            session_id,
            transport,
            fetch_task: None,
            fetch_hits: Arc::new(AtomicU64::new(0)),
            sniffer_task: None,
            sniffed_urls: Arc::new(Mutex::new(Vec::new())),
        }
    }

    pub fn sniffed_urls(&self) -> Vec<String> {
        self.sniffed_urls.lock().map(|g| g.clone()).unwrap_or_default()
    }

    /// Enable in-process CDP `Network.responseReceived` AJAX/JSON sniffer.
    /// Captures download/mirror URLs returned by `fetch`/`XHR` (e.g. `admin-ajax.php`,
    /// `/api/mirrors`, Passster, React APIs) directly off the CDP wire.
    pub async fn enable_ajax_sniffer(&mut self) -> Result<(), String> {
        self.transport
            .send("Network.enable", json!({}), Some(&self.session_id))
            .await?;
        let mut rx = self.transport.subscribe();
        let transport = self.transport.clone();
        let sid = self.session_id.clone();
        let out = Arc::clone(&self.sniffed_urls);

        let handle = tokio::spawn(async move {
            loop {
                match rx.recv().await {
                    Ok(evt)
                        if evt.session_id.as_deref() == Some(sid.as_str())
                            && evt.method == "Network.responseReceived" =>
                    {
                        let rtype = evt.params.get("type").and_then(|v| v.as_str()).unwrap_or("");
                        if rtype != "XHR" && rtype != "Fetch" {
                            continue;
                        }
                        let req_id = match evt.params.get("requestId").and_then(|v| v.as_str()) {
                            Some(id) => id.to_owned(),
                            None => continue,
                        };
                        let resp_url = evt
                            .params
                            .pointer("/response/url")
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        let mime = evt
                            .params
                            .pointer("/response/mimeType")
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .to_ascii_lowercase();
                        if !mime.contains("json") && !mime.contains("html") && !mime.contains("text") {
                            continue;
                        }
                        if is_protected_challenge_url(resp_url) {
                            continue;
                        }
                        let transport_req = transport.clone();
                        let sid_req = sid.clone();
                        let out_req = Arc::clone(&out);
                        tokio::spawn(async move {
                            if let Ok(body_val) = transport_req
                                .send("Network.getResponseBody", json!({ "requestId": req_id }), Some(&sid_req))
                                .await
                            {
                                if let Some(body) = body_val.get("body").and_then(|v| v.as_str()) {
                                    let found = extract_http_urls_fast(body);
                                    if !found.is_empty() {
                                        if let Ok(mut guard) = out_req.lock() {
                                            for u in found {
                                                if guard.len() < 120 && !guard.contains(&u) {
                                                    guard.push(u);
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        });
                    }
                    Ok(_) => continue,
                    Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                    Err(_) => break,
                }
            }
        });
        self.sniffer_task = Some(handle);
        Ok(())
    }

    pub fn session_id(&self) -> &str {
        &self.session_id
    }

    pub fn fetch_hits(&self) -> u64 {
        self.fetch_hits.load(Ordering::Relaxed)
    }

    /// Navigate to `url` and wait for `Page.loadEventFired`.
    pub async fn goto(&self, url: &str, timeout: Duration) -> Result<(), String> {
        let mut rx = self.transport.subscribe();
        let res = self
            .transport
            .send("Page.navigate", json!({ "url": url }), Some(&self.session_id))
            .await?;
        if let Some(err) = res.get("errorText").and_then(|v| v.as_str()) {
            return Err(format!("Page.navigate failed ({url}): {err}"));
        }

        let sid = self.session_id.clone();
        tokio::time::timeout(timeout, async move {
            loop {
                match rx.recv().await {
                    Ok(evt)
                        if evt.session_id.as_deref() == Some(sid.as_str())
                            && evt.method == "Page.loadEventFired" =>
                    {
                        return Ok(());
                    }
                    Ok(_) => continue,
                    Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                    Err(_) => return Err("CDP event stream closed during goto".to_owned()),
                }
            }
        })
        .await
        .map_err(|_| format!("Timed out waiting for loadEventFired on {url}"))?
    }

    /// Evaluate a JS expression in the main world WITHOUT calling `Runtime.enable`.
    pub async fn evaluate(&self, expression: &str) -> Result<Value, String> {
        let res = self
            .transport
            .send(
                "Runtime.evaluate",
                json!({
                    "expression": expression,
                    "awaitPromise": true,
                    "returnByValue": true,
                }),
                Some(&self.session_id),
            )
            .await?;
        if let Some(exc) = res.get("exceptionDetails") {
            return Err(format!("JS evaluation exception: {exc}"));
        }
        Ok(res
            .get("result")
            .and_then(|r| r.get("value"))
            .cloned()
            .unwrap_or(Value::Null))
    }

    /// Evaluate a JS expression in an isolated world (zero main-world pollution).
    pub async fn evaluate_isolated(&self, expression: &str) -> Result<Value, String> {
        let tree = self
            .transport
            .send("Page.getFrameTree", json!({}), Some(&self.session_id))
            .await?;
        let frame_id = tree
            .pointer("/frameTree/frame/id")
            .and_then(|v| v.as_str())
            .ok_or_else(|| "Page.getFrameTree missing root frame id".to_owned())?;

        let world = self
            .transport
            .send(
                "Page.createIsolatedWorld",
                json!({
                    "frameId": frame_id,
                    "worldName": "",
                    "grantUniveralAccess": true,
                }),
                Some(&self.session_id),
            )
            .await?;
        let ctx_id = world
            .get("executionContextId")
            .and_then(|v| v.as_i64())
            .ok_or_else(|| "Page.createIsolatedWorld missing executionContextId".to_owned())?;

        let res = self
            .transport
            .send(
                "Runtime.evaluate",
                json!({
                    "expression": expression,
                    "contextId": ctx_id,
                    "awaitPromise": true,
                    "returnByValue": true,
                }),
                Some(&self.session_id),
            )
            .await?;
        if let Some(exc) = res.get("exceptionDetails") {
            return Err(format!("Isolated JS evaluation exception: {exc}"));
        }
        Ok(res
            .get("result")
            .and_then(|r| r.get("value"))
            .cloned()
            .unwrap_or(Value::Null))
    }

    pub async fn content(&self) -> Result<String, String> {
        let val = self
            .evaluate("document.documentElement ? document.documentElement.outerHTML : ''")
            .await?;
        Ok(val.as_str().unwrap_or_default().to_owned())
    }

    pub async fn title(&self) -> Result<String, String> {
        let val = self.evaluate("document.title || ''").await?;
        Ok(val.as_str().unwrap_or_default().to_owned())
    }

    pub async fn url(&self) -> Result<String, String> {
        let val = self.evaluate("location.href || ''").await?;
        Ok(val.as_str().unwrap_or_default().to_owned())
    }

    pub async fn user_agent(&self) -> Result<String, String> {
        let val = self.evaluate("navigator.userAgent || ''").await?;
        Ok(val.as_str().unwrap_or_default().to_owned())
    }

    /// Wait until interactive links/controls stop changing instead of blocking 4s on networkidle.
    pub async fn wait_for_link_stability(
        &self,
        max_wait: Duration,
        quiet: Duration,
        poll: Duration,
    ) -> Duration {
        const SIG_JS: &str = r#"(() => {
            const ready = document.readyState || 'loading';
            const links = document.querySelectorAll('a[href]').length;
            const controls = document.querySelectorAll('button, input[type=submit], input[type=button], [role=button], form').length;
            const textLen = (document.body && document.body.innerText || '').length;
            return ready + '|' + links + ':' + controls + ':' + Math.floor(textLen / 64);
        })()"#;

        let start = tokio::time::Instant::now();
        let mut last_sig: Option<String> = None;
        let mut stable_for = Duration::ZERO;

        while start.elapsed() < max_wait {
            match self.evaluate_isolated(SIG_JS).await {
                Ok(val) => {
                    let s = val.as_str().unwrap_or("");
                    if let Some((ready, sig)) = s.split_once('|') {
                        if ready != "loading" && last_sig.as_deref() == Some(sig) {
                            stable_for += poll;
                            if stable_for >= quiet {
                                return start.elapsed();
                            }
                        } else {
                            last_sig = Some(sig.to_owned());
                            stable_for = Duration::ZERO;
                        }
                    }
                }
                Err(_) => {
                    last_sig = None;
                    stable_for = Duration::ZERO;
                }
            }
            tokio::time::sleep(poll).await;
        }
        start.elapsed()
    }

    pub async fn cookies(&self) -> Result<Vec<Value>, String> {
        let res = self
            .transport
            .send("Network.getCookies", json!({}), Some(&self.session_id))
            .await?;
        Ok(res
            .get("cookies")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default())
    }

    pub async fn set_cookies(&self, cookies: Vec<Value>) -> Result<(), String> {
        self.transport
            .send(
                "Network.setCookies",
                json!({ "cookies": cookies }),
                Some(&self.session_id),
            )
            .await?;
        Ok(())
    }

    /// Click an element's center using real trusted mouse events (`isTrusted: true`).
    pub async fn click_point(&self, x: f64, y: f64) -> Result<(), String> {
        for evt_type in ["mouseMoved", "mousePressed", "mouseReleased"] {
            let mut params = json!({
                "type": evt_type,
                "x": x,
                "y": y,
                "button": if evt_type == "mouseMoved" { "none" } else { "left" },
            });
            if evt_type != "mouseMoved" {
                params["clickCount"] = json!(1);
            }
            self.transport
                .send("Input.dispatchMouseEvent", params, Some(&self.session_id))
                .await?;
        }
        Ok(())
    }

    /// Enable in-process Rust `Fetch.requestPaused` interception (zero Node/Python IPC hops).
    /// `should_block(url, resource_type)` returns `true` to abort with `BlockedByClient`.
    pub async fn enable_fetch_intercept<F>(&mut self, should_block: F) -> Result<(), String>
    where
        F: Fn(&str, &str) -> bool + Send + Sync + 'static,
    {
        self.transport
            .send(
                "Fetch.enable",
                json!({ "patterns": [{ "urlPattern": "*" }] }),
                Some(&self.session_id),
            )
            .await?;

        let mut rx = self.transport.subscribe();
        let transport = self.transport.clone();
        let sid = self.session_id.clone();
        let hits = Arc::clone(&self.fetch_hits);

        let handle = tokio::spawn(async move {
            loop {
                match rx.recv().await {
                    Ok(evt)
                        if evt.session_id.as_deref() == Some(sid.as_str())
                            && evt.method == "Fetch.requestPaused" =>
                    {
                        hits.fetch_add(1, Ordering::Relaxed);
                        let req_id = match evt.params.get("requestId").and_then(|v| v.as_str()) {
                            Some(id) => id.to_owned(),
                            None => continue,
                        };
                        let url = evt
                            .params
                            .pointer("/request/url")
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        let rtype = evt
                            .params
                            .get("resourceType")
                            .and_then(|v| v.as_str())
                            .unwrap_or("Other");

                        let block = should_block(url, rtype);
                        let transport_req = transport.clone();
                        let sid_req = sid.clone();
                        tokio::spawn(async move {
                            if block {
                                let _ = transport_req
                                    .send(
                                        "Fetch.failRequest",
                                        json!({
                                            "requestId": req_id,
                                            "errorReason": "BlockedByClient",
                                        }),
                                        Some(&sid_req),
                                    )
                                    .await;
                            } else {
                                let _ = transport_req
                                    .send(
                                        "Fetch.continueRequest",
                                        json!({ "requestId": req_id }),
                                        Some(&sid_req),
                                    )
                                    .await;
                            }
                        });
                    }
                    Ok(_) => continue,
                    Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                    Err(_) => break,
                }
            }
        });
        self.fetch_task = Some(handle);
        Ok(())
    }

    pub async fn close(mut self) -> Result<(), String> {
        if let Some(handle) = self.fetch_task.take() {
            handle.abort();
        }
        if let Some(handle) = self.sniffer_task.take() {
            handle.abort();
        }
        let _ = self
            .transport
            .send(
                "Target.closeTarget",
                json!({ "targetId": self.target_id }),
                None,
            )
            .await;
        Ok(())
    }
}

impl Drop for StealthPage {
    fn drop(&mut self) {
        if let Some(handle) = self.fetch_task.take() {
            handle.abort();
        }
        if let Some(handle) = self.sniffer_task.take() {
            handle.abort();
        }
    }
}

pub fn is_protected_challenge_url(url: &str) -> bool {
    let low = url.to_ascii_lowercase();
    const PROTECTED_MARKERS: &[&str] = &[
        "challenges.cloudflare.com",
        "cdn-cgi/",
        "turnstile",
        "hcaptcha.com",
        "recaptcha",
        "gstatic.com/recaptcha",
        "arkoselabs.com",
        "funcaptcha.com",
        "ddos-guard",
    ];
    PROTECTED_MARKERS.iter().any(|m| low.contains(m))
}

/// Real `adblock-rust` EasyList-compatible filter engine wrapped with
/// fingerprint-safe challenge preservation and heavy media/font pruning.
pub struct AdblockPruner {
    engine: AdblockEngine,
}

impl AdblockPruner {
    pub fn from_rules(rules: &[&str]) -> Self {
        let engine = AdblockEngine::new_with_list_text(rules.join("\n"));
        Self { engine }
    }

    pub fn default_pruner() -> Self {
        const BUILTIN_RULES: &[&str] = &[
            "||doubleclick.net^",
            "||googlesyndication.com^",
            "||googletagmanager.com^",
            "||google-analytics.com^",
            "||adnxs.com^",
            "||popads.net^",
            "||popcash.net^",
            "||exoclick.com^",
            "||juicyads.com^",
            "||propellerads.com^",
            "||mc.yandex.ru^",
            "||connect.facebook.net^",
            "||histats.com^",
            "||adsterra.com^",
            "||onclickalgo.com^",
            "||hilltopads.net^",
        ];
        Self::from_rules(BUILTIN_RULES)
    }

    pub fn should_block(&self, url: &str, source_url: &str, resource_type: &str) -> bool {
        if is_protected_challenge_url(url) {
            return false;
        }
        if matches!(resource_type, "Image" | "Media" | "Font") {
            return true;
        }
        let rtype = match resource_type {
            "Script" => "script",
            "Stylesheet" => "stylesheet",
            "XHR" | "Fetch" => "xmlhttprequest",
            "SubFrame" => "subdocument",
            _ => "other",
        };
        if let Ok(req) = AdblockRequest::new(url, source_url, rtype, "") {
            let res = self.engine.check_network_request(&req);
            if res.filter.is_some() && res.exception.is_none() {
                return true;
            }
        }
        false
    }
}

fn extract_http_urls_fast(body: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut rest = body;
    while let Some(pos) = rest.find("http") {
        let slice = &rest[pos..];
        if slice.starts_with("http://") || slice.starts_with("https://") {
            let end = slice
                .find(|c: char| c.is_whitespace() || matches!(c, '"' | '\'' | '<' | '>' | ')' | ']' | '}' | '\\'))
                .unwrap_or(slice.len());
            let candidate = &slice[..end];
            let low = candidate.to_ascii_lowercase();
            let is_asset = [".webp", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".css", ".js", ".woff", ".woff2"]
                .iter()
                .any(|ext| low.split('?').next().unwrap_or(&low).ends_with(ext))
                || low.contains("w3.org/2000/svg");
            if candidate.len() > 12 && !is_asset {
                out.push(candidate.to_owned());
            }
            rest = &slice[end..];
        } else {
            rest = &slice[4..];
        }
    }
    out
}

/// Fingerprint-safe subresource pruning for Clearcote renders (stateless helper).
pub fn should_prune_asset(url: &str, resource_type: &str) -> bool {
    if is_protected_challenge_url(url) {
        return false;
    }
    if matches!(resource_type, "Image" | "Media" | "Font") {
        return true;
    }
    const AD_HOSTS: &[&str] = &[
        "doubleclick.net",
        "googlesyndication.com",
        "googletagmanager.com",
        "google-analytics.com",
        "adnxs.com",
        "popads.net",
        "popcash.net",
        "exoclick.com",
        "juicyads.com",
        "propellerads.com",
        "yandex.ru/metrika",
        "mc.yandex.ru",
        "facebook.net/en_us/fbevents",
    ];
    let low = url.to_ascii_lowercase();
    AD_HOSTS.iter().any(|h| low.contains(h))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn asset_pruner_preserves_challenges_and_blocks_bloat() {
        assert!(!should_prune_asset("https://challenges.cloudflare.com/turnstile/v0/api.js", "Script"));
        assert!(!should_prune_asset("https://example.com/cdn-cgi/challenge-platform/h/b/orchestrate", "Image"));
        assert!(!should_prune_asset("https://site.example/app.js", "Script"));
        assert!(should_prune_asset("https://site.example/banner.png", "Image"));
        assert!(should_prune_asset("https://site.example/font.woff2", "Font"));
        assert!(should_prune_asset("https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js", "Script"));
    }

    #[test]
    fn adblock_engine_blocks_ads_and_preserves_turnstile() {
        let pruner = AdblockPruner::default_pruner();
        assert!(pruner.should_block("https://cdn.popads.net/pop.js", "https://game.example/", "Script"));
        assert!(!pruner.should_block("https://challenges.cloudflare.com/turnstile/v0/api.js", "https://game.example/", "Script"));
        assert!(!pruner.should_block("https://game.example/api/mirrors", "https://game.example/", "Fetch"));
    }

    #[test]
    fn ajax_url_extractor_filters_static_assets() {
        let body = r#"{"mirror":"https://vikingfile.com/f/abc","icon":"https://site.test/a.webp","ns":"http://www.w3.org/2000/svg"}"#;
        let urls = extract_http_urls_fast(body);
        assert_eq!(urls, vec!["https://vikingfile.com/f/abc".to_owned()]);
    }
}
