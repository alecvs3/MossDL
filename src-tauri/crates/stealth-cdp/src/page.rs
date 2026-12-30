//! Stealth CDP page operations (zero Runtime.enable, in-process Fetch interception,
//! download capture, dialog/popup guards, and OOPIF Turnstile support).

use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use tokio::task::JoinHandle;

use crate::intercept::{
    build_auth_response, extract_http_urls_fast, extract_json_direct_urls,
    extract_redirect_location, is_nav_host_allowed, spawn_dialog_guard, spawn_download_listener,
    spawn_popup_guard, CapturedDownload, CapturedPost, InterceptConfig, InterceptState,
};
use crate::transport::CdpTransport;

pub use crate::intercept::{is_protected_challenge_url, should_prune_asset, AdblockPruner};

pub struct StealthPage {
    target_id: String,
    session_id: String,
    transport: CdpTransport,
    tasks: Vec<JoinHandle<()>>,
    fetch_hits: Arc<AtomicU64>,
    state: Arc<InterceptState>,
    /// The isolated world of the document last read; a navigation ends it.
    world: tokio::sync::Mutex<Option<i64>>,
}

impl StealthPage {
    pub(crate) fn new(target_id: String, session_id: String, transport: CdpTransport) -> Self {
        Self {
            target_id,
            session_id,
            transport,
            tasks: Vec::new(),
            fetch_hits: Arc::new(AtomicU64::new(0)),
            state: Arc::new(InterceptState::default()),
            world: tokio::sync::Mutex::new(None),
        }
    }

    pub fn target_id(&self) -> &str {
        &self.target_id
    }

    pub fn session_id(&self) -> &str {
        &self.session_id
    }

    pub fn transport(&self) -> &CdpTransport {
        &self.transport
    }

    pub fn fetch_hits(&self) -> u64 {
        self.fetch_hits.load(Ordering::Relaxed)
    }

    pub fn sniffed_urls(&self) -> Vec<String> {
        self.state.sniffed_urls.lock().map(|g| g.clone()).unwrap_or_default()
    }

    pub fn redirect_locations(&self) -> Vec<String> {
        self.state.redirect_locations.lock().map(|g| g.clone()).unwrap_or_default()
    }

    pub fn json_direct_urls(&self) -> Vec<String> {
        self.state.json_direct_urls.lock().map(|g| g.clone()).unwrap_or_default()
    }

    pub fn post_requests(&self) -> Vec<CapturedPost> {
        self.state.post_requests.lock().map(|g| g.clone()).unwrap_or_default()
    }

    pub fn captured_downloads(&self) -> Vec<CapturedDownload> {
        self.state.downloads.lock().map(|g| g.clone()).unwrap_or_default()
    }

    /// Set extra HTTP headers for all requests on this page via `Network.setExtraHTTPHeaders`.
    pub async fn set_extra_http_headers(
        &self,
        headers: HashMap<String, String>,
    ) -> Result<(), String> {
        self.transport
            .send("Network.enable", json!({}), Some(&self.session_id))
            .await?;
        self.transport
            .send(
                "Network.setExtraHTTPHeaders",
                json!({ "headers": headers }),
                Some(&self.session_id),
            )
            .await?;
        Ok(())
    }

    /// Deny browser disk downloads and capture `Browser.downloadWillBegin` events.
    pub async fn enable_download_capture(
        &mut self,
        browser_context_id: Option<&str>,
    ) -> Result<(), String> {
        let mut params = json!({
            "behavior": "deny",
            "eventsEnabled": true,
        });
        if let Some(ctx_id) = browser_context_id {
            params["browserContextId"] = Value::String(ctx_id.to_owned());
        }
        self.transport
            .send("Browser.setDownloadBehavior", params, None)
            .await?;
        let handle = spawn_download_listener(self.transport.clone(), Arc::clone(&self.state));
        self.tasks.push(handle);
        Ok(())
    }

    /// Auto-dismiss JS alert/confirm/prompt dialogs (`Page.javascriptDialogOpening`).
    pub fn enable_dialog_guard(&mut self) {
        let handle = spawn_dialog_guard(self.transport.clone(), self.session_id.clone());
        self.tasks.push(handle);
    }

    /// Auto-close ad popunder pages spawned from this page (`Target.targetCreated`).
    pub async fn enable_popup_guard(&mut self, allowed_hosts: Vec<String>) -> Result<(), String> {
        self.transport
            .send("Target.setDiscoverTargets", json!({ "discover": true }), None)
            .await?;
        let handle = spawn_popup_guard(
            self.transport.clone(),
            self.target_id.clone(),
            allowed_hosts,
        );
        self.tasks.push(handle);
        Ok(())
    }

    /// Enable in-process CDP `Network` sniffer capturing AJAX URLs, JSON direct links,
    /// 3xx `Location` redirects, and `POST` requests directly off the CDP wire.
    pub async fn enable_ajax_sniffer(&mut self) -> Result<(), String> {
        self.transport
            .send("Network.enable", json!({}), Some(&self.session_id))
            .await?;
        let mut rx = self.transport.subscribe();
        let transport = self.transport.clone();
        let sid = self.session_id.clone();
        let state = Arc::clone(&self.state);

        let handle = tokio::spawn(async move {
            loop {
                match rx.recv().await {
                    Ok(evt) if evt.session_id.as_deref() == Some(sid.as_str()) => {
                        match evt.method.as_str() {
                            "Network.requestWillBeSent" => {
                                let method = evt
                                    .params
                                    .pointer("/request/method")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("");
                                if method.eq_ignore_ascii_case("POST") {
                                    let url = evt
                                        .params
                                        .pointer("/request/url")
                                        .and_then(|v| v.as_str())
                                        .unwrap_or("")
                                        .to_owned();
                                    let post_data = evt
                                        .params
                                        .pointer("/request/postData")
                                        .and_then(|v| v.as_str())
                                        .map(ToOwned::to_owned);
                                    if let Ok(mut guard) = state.post_requests.lock() {
                                        if guard.len() < 120 {
                                            guard.push(CapturedPost {
                                                url,
                                                method: "POST".to_owned(),
                                                post_data,
                                            });
                                        }
                                    }
                                }
                                if let Some(redirect_resp) = evt.params.get("redirectResponse") {
                                    let status = redirect_resp
                                        .get("status")
                                        .and_then(|v| v.as_u64())
                                        .unwrap_or(0) as u16;
                                    let base = redirect_resp
                                        .get("url")
                                        .and_then(|v| v.as_str())
                                        .unwrap_or("");
                                    let headers = redirect_resp
                                        .get("headers")
                                        .unwrap_or(&Value::Null);
                                    if let Some(loc) = extract_redirect_location(status, headers, base) {
                                        InterceptState::push_unique(&state.redirect_locations, loc, 120);
                                    }
                                }
                            }
                            "Network.responseReceived" => {
                                let status = evt
                                    .params
                                    .pointer("/response/status")
                                    .and_then(|v| v.as_u64())
                                    .unwrap_or(0) as u16;
                                let resp_url = evt
                                    .params
                                    .pointer("/response/url")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("");
                                if let Some(headers) = evt.params.pointer("/response/headers") {
                                    if let Some(loc) = extract_redirect_location(status, headers, resp_url) {
                                        InterceptState::push_unique(&state.redirect_locations, loc, 120);
                                    }
                                }
                                let rtype = evt.params.get("type").and_then(|v| v.as_str()).unwrap_or("");
                                if rtype != "XHR" && rtype != "Fetch" {
                                    continue;
                                }
                                let Some(req_id) = evt.params.get("requestId").and_then(|v| v.as_str()).map(ToOwned::to_owned) else {
                                    continue;
                                };
                                let mime = evt
                                    .params
                                    .pointer("/response/mimeType")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .to_ascii_lowercase();
                                if (!mime.contains("json") && !mime.contains("html") && !mime.contains("text"))
                                    || is_protected_challenge_url(resp_url)
                                {
                                    continue;
                                }
                                let t_req = transport.clone();
                                let s_req = sid.clone();
                                let st_req = Arc::clone(&state);
                                tokio::spawn(async move {
                                    if let Ok(body_val) = t_req
                                        .send("Network.getResponseBody", json!({ "requestId": req_id }), Some(&s_req))
                                        .await
                                    {
                                        if let Some(body) = body_val.get("body").and_then(|v| v.as_str()) {
                                            for u in extract_json_direct_urls(body) {
                                                InterceptState::push_unique(&st_req.json_direct_urls, u, 120);
                                            }
                                            for u in extract_http_urls_fast(body) {
                                                InterceptState::push_unique(&st_req.sniffed_urls, u, 120);
                                            }
                                        }
                                    }
                                });
                            }
                            _ => {}
                        }
                    }
                    Ok(_) => continue,
                    Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                    Err(_) => break,
                }
            }
        });
        self.tasks.push(handle);
        Ok(())
    }

    /// Start a navigation. Answers with the browser's error when it did not lead to a document.
    pub async fn navigate(&self, url: &str) -> Result<Option<String>, String> {
        self.navigate_with_referer(url, None).await
    }

    /// Start a navigation with an optional HTTP Referer header.
    pub async fn navigate_with_referer(
        &self,
        url: &str,
        referer: Option<&str>,
    ) -> Result<Option<String>, String> {
        let mut params = json!({ "url": url });
        if let Some(r) = referer.filter(|s| !s.is_empty()) {
            params["referrer"] = Value::String(r.to_owned());
        }
        let res = self.transport.send("Page.navigate", params, Some(&self.session_id)).await?;
        Ok(res["errorText"].as_str().filter(|e| !e.is_empty()).map(str::to_owned))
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
        Ok(res.get("result").and_then(|r| r.get("value")).cloned().unwrap_or(Value::Null))
    }

    /// Evaluate in an isolated world, which the page can neither see nor tamper with. The world is kept between calls,
    /// so what one call stores on `window` the next one finds, until the page navigates.
    pub async fn evaluate_isolated(&self, expression: &str) -> Result<Value, String> {
        let mut world = self.world.lock().await;
        if let Some(id) = *world {
            match self.evaluate_in(id, expression).await {
                Err(e) if e.contains("Cannot find context") || e.contains("context was destroyed") => *world = None,
                other => return other,
            }
        }
        let made = self
            .transport
            .send(
                "Page.createIsolatedWorld",
                // The top frame's id is the page's target id.
                json!({ "frameId": self.target_id, "worldName": "", "grantUniveralAccess": true }),
                Some(&self.session_id),
            )
            .await?;
        let id = made
            .get("executionContextId")
            .and_then(Value::as_i64)
            .ok_or_else(|| "Page.createIsolatedWorld missing executionContextId".to_owned())?;
        *world = Some(id);
        self.evaluate_in(id, expression).await
    }

    async fn evaluate_in(&self, context: i64, expression: &str) -> Result<Value, String> {
        let res = self
            .transport
            .send(
                "Runtime.evaluate",
                json!({ "expression": expression, "contextId": context, "awaitPromise": true, "returnByValue": true }),
                Some(&self.session_id),
            )
            .await?;
        if let Some(exc) = res.get("exceptionDetails") {
            return Err(format!("Isolated JS evaluation exception: {exc}"));
        }
        Ok(res.pointer("/result/value").cloned().unwrap_or(Value::Null))
    }

    pub async fn content(&self) -> Result<String, String> {
        let val = self
            .evaluate_isolated("document.documentElement ? document.documentElement.outerHTML : ''")
            .await?;
        Ok(val.as_str().unwrap_or_default().to_owned())
    }

    pub async fn title(&self) -> Result<String, String> {
        let val = self.evaluate_isolated("document.title || ''").await?;
        Ok(val.as_str().unwrap_or_default().to_owned())
    }

    pub async fn url(&self) -> Result<String, String> {
        let val = self.evaluate_isolated("location.href || ''").await?;
        Ok(val.as_str().unwrap_or_default().to_owned())
    }

    pub async fn user_agent(&self) -> Result<String, String> {
        let val = self.evaluate_isolated("navigator.userAgent || ''").await?;
        Ok(val.as_str().unwrap_or_default().to_owned())
    }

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
        Ok(res.get("cookies").and_then(|v| v.as_array()).cloned().unwrap_or_default())
    }

    pub async fn set_cookies(&self, cookies: Vec<Value>) -> Result<(), String> {
        self.transport
            .send("Network.setCookies", json!({ "cookies": cookies }), Some(&self.session_id))
            .await?;
        Ok(())
    }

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

    pub async fn wheel_at(&self, x: f64, y: f64, delta_y: f64) -> Result<(), String> {
        self.transport
            .send(
                "Input.dispatchMouseEvent",
                json!({ "type": "mouseMoved", "x": x, "y": y, "button": "none" }),
                Some(&self.session_id),
            )
            .await?;
        self.transport
            .send(
                "Input.dispatchMouseEvent",
                json!({ "type": "mouseWheel", "x": x, "y": y, "deltaX": 0.0, "deltaY": delta_y }),
                Some(&self.session_id),
            )
            .await?;
        Ok(())
    }

    pub async fn go_back(&self) -> Result<bool, String> {
        let hist = self
            .transport
            .send("Page.getNavigationHistory", json!({}), Some(&self.session_id))
            .await?;
        let idx = hist.get("currentIndex").and_then(Value::as_u64).unwrap_or(0) as usize;
        let Some(entries) = hist.get("entries").and_then(Value::as_array) else {
            return Ok(false);
        };
        if idx == 0 || idx > entries.len() {
            return Ok(false);
        }
        let Some(prev_id) = entries.get(idx - 1).and_then(|e| e.get("id")).and_then(Value::as_i64) else {
            return Ok(false);
        };
        self.transport
            .send("Page.navigateToHistoryEntry", json!({ "entryId": prev_id }), Some(&self.session_id))
            .await?;
        Ok(true)
    }

    pub async fn screenshot_jpeg_base64(&self, quality: u8) -> Result<String, String> {
        let res = self
            .transport
            .send(
                "Page.captureScreenshot",
                json!({ "format": "jpeg", "quality": quality, "fromSurface": true }),
                Some(&self.session_id),
            )
            .await?;
        res.get("data")
            .and_then(Value::as_str)
            .map(ToOwned::to_owned)
            .ok_or_else(|| "Page.captureScreenshot missing data".to_owned())
    }

    /// Enable in-process Rust `Fetch.requestPaused` interception with a simple predicate.
    pub async fn enable_fetch_intercept<F>(&mut self, should_block: F) -> Result<(), String>
    where
        F: Fn(&str, &str) -> bool + Send + Sync + 'static,
    {
        self.enable_intercept_with_config(InterceptConfig {
            block_predicate: Some(Arc::new(should_block)),
            ..Default::default()
        })
        .await
    }

    /// Enable full Fetch interception with navigation-host allowlist, `Fetch.authRequired`
    /// -> `Fetch.continueWithAuth`, and subresource pruning.
    pub async fn enable_intercept_with_config(&mut self, config: InterceptConfig) -> Result<(), String> {
        let handle_auth = config.proxy_auth.is_some();
        self.transport
            .send(
                "Fetch.enable",
                json!({
                    "patterns": [{ "urlPattern": "*" }],
                    "handleAuthRequests": handle_auth,
                }),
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
                    Ok(evt) if evt.session_id.as_deref() == Some(sid.as_str()) => {
                        match evt.method.as_str() {
                            "Fetch.requestPaused" => {
                                hits.fetch_add(1, Ordering::Relaxed);
                                let Some(req_id) = evt.params.get("requestId").and_then(|v| v.as_str()).map(ToOwned::to_owned) else {
                                    continue;
                                };
                                let url = evt.params.pointer("/request/url").and_then(|v| v.as_str()).unwrap_or("");
                                let rtype = evt.params.get("resourceType").and_then(|v| v.as_str()).unwrap_or("Other");

                                let nav_blocked = rtype == "Document"
                                    && !is_nav_host_allowed(url, &config.allowed_nav_hosts);
                                let pred_blocked = config
                                    .block_predicate
                                    .as_ref()
                                    .is_some_and(|p| p(url, rtype));

                                let t_req = transport.clone();
                                let s_req = sid.clone();
                                tokio::spawn(async move {
                                    if nav_blocked || pred_blocked {
                                        let _ = t_req
                                            .send(
                                                "Fetch.failRequest",
                                                json!({ "requestId": req_id, "errorReason": "BlockedByClient" }),
                                                Some(&s_req),
                                            )
                                            .await;
                                    } else {
                                        let _ = t_req
                                            .send(
                                                "Fetch.continueRequest",
                                                json!({ "requestId": req_id }),
                                                Some(&s_req),
                                            )
                                            .await;
                                    }
                                });
                            }
                            "Fetch.authRequired" => {
                                if let Some(req_id) = evt.params.get("requestId").and_then(|v| v.as_str()) {
                                    let payload = build_auth_response(req_id, config.proxy_auth.as_ref());
                                    let t_req = transport.clone();
                                    let s_req = sid.clone();
                                    tokio::spawn(async move {
                                        let _ = t_req
                                            .send("Fetch.continueWithAuth", payload, Some(&s_req))
                                            .await;
                                    });
                                }
                            }
                            _ => {}
                        }
                    }
                    Ok(_) => continue,
                    Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                    Err(_) => break,
                }
            }
        });
        self.tasks.push(handle);
        Ok(())
    }

    pub async fn close(mut self) -> Result<(), String> {
        for handle in self.tasks.drain(..) {
            handle.abort();
        }
        let _ = self
            .transport
            .send("Target.closeTarget", json!({ "targetId": self.target_id }), None)
            .await;
        Ok(())
    }
}

impl Drop for StealthPage {
    fn drop(&mut self) {
        for handle in self.tasks.drain(..) {
            handle.abort();
        }
    }
}
