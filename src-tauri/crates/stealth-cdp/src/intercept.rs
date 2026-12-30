//! Network interception, download capture, proxy auth, and dialog/popup guards.

use std::sync::{Arc, Mutex};

use adblock::request::Request as AdblockRequest;
use adblock::Engine as AdblockEngine;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tokio::task::JoinHandle;
use url::Url;

use crate::transport::CdpTransport;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CapturedDownload {
    pub guid: String,
    pub url: String,
    pub suggested_filename: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CapturedPost {
    pub url: String,
    pub method: String,
    pub post_data: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProxyAuth {
    pub username: String,
    pub password: String,
}

pub type BlockPredicate = Arc<dyn Fn(&str, &str) -> bool + Send + Sync>;

#[derive(Clone, Default)]
pub struct InterceptConfig {
    /// If non-empty, `Document` navigations to hosts not matching any entry are blocked
    /// (except protected challenge hosts).
    pub allowed_nav_hosts: Vec<String>,
    /// Optional proxy credentials for `Fetch.authRequired` -> `Fetch.continueWithAuth`.
    pub proxy_auth: Option<ProxyAuth>,
    /// Optional custom subresource block predicate `(url, resource_type) -> should_block`.
    pub block_predicate: Option<BlockPredicate>,
}

#[derive(Debug, Default)]
pub struct InterceptState {
    pub sniffed_urls: Mutex<Vec<String>>,
    pub redirect_locations: Mutex<Vec<String>>,
    pub json_direct_urls: Mutex<Vec<String>>,
    pub post_requests: Mutex<Vec<CapturedPost>>,
    pub downloads: Mutex<Vec<CapturedDownload>>,
}

impl InterceptState {
    pub fn push_unique(target: &Mutex<Vec<String>>, value: String, cap: usize) {
        if let Ok(mut guard) = target.lock() {
            if guard.len() < cap && !guard.contains(&value) {
                guard.push(value);
            }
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

/// Check whether a navigation URL is allowed by `allowed_hosts`.
/// Empty `allowed_hosts` allows everything; protected challenge URLs are always allowed.
pub fn is_nav_host_allowed(url: &str, allowed_hosts: &[String]) -> bool {
    if allowed_hosts.is_empty() || is_protected_challenge_url(url) {
        return true;
    }
    let Ok(parsed) = Url::parse(url) else {
        return true;
    };
    if !matches!(parsed.scheme(), "http" | "https") {
        return true;
    }
    let Some(host) = parsed.host_str().map(|h| h.to_ascii_lowercase()) else {
        return false;
    };
    allowed_hosts.iter().any(|allowed| {
        let a = allowed.trim().to_ascii_lowercase();
        !a.is_empty() && (host == a || host.ends_with(&format!(".{a}")))
    })
}

/// Extract a resolved 3xx `Location` header from a CDP response object.
pub fn extract_redirect_location(status: u16, headers: &Value, base_url: &str) -> Option<String> {
    if !(300..400).contains(&status) {
        return None;
    }
    let loc = headers.as_object().and_then(|map| {
        map.iter()
            .find(|(k, _)| k.eq_ignore_ascii_case("location"))
            .and_then(|(_, v)| v.as_str())
    })?;
    let trimmed = loc.trim();
    if trimmed.is_empty() {
        return None;
    }
    if trimmed.starts_with("http://") || trimmed.starts_with("https://") {
        return Some(trimmed.to_owned());
    }
    Url::parse(base_url)
        .ok()
        .and_then(|base| base.join(trimmed).ok())
        .map(|u| u.to_string())
}

/// Recursively extract direct download URLs from JSON response keys:
/// `link`, `direct-link`, `direct_link`, `url`, `direct`.
pub fn extract_json_direct_urls(body: &str) -> Vec<String> {
    let Ok(val) = serde_json::from_str::<Value>(body) else {
        return Vec::new();
    };
    let mut out = Vec::new();
    collect_json_urls(&val, &mut out);
    out
}

fn collect_json_urls(val: &Value, out: &mut Vec<String>) {
    const DIRECT_KEYS: &[&str] = &["link", "direct-link", "direct_link", "url", "direct"];
    match val {
        Value::Object(map) => {
            for (k, v) in map {
                let kl = k.to_ascii_lowercase();
                if DIRECT_KEYS.contains(&kl.as_str()) {
                    if let Some(s) = v.as_str() {
                        let trimmed = s.trim();
                        if (trimmed.starts_with("http://") || trimmed.starts_with("https://"))
                            && !out.iter().any(|e| e == trimmed)
                        {
                            out.push(trimmed.to_owned());
                        }
                    }
                }
                collect_json_urls(v, out);
            }
        }
        Value::Array(items) => {
            for item in items {
                collect_json_urls(item, out);
            }
        }
        _ => {}
    }
}

pub fn extract_http_urls_fast(body: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut rest = body;
    while let Some(pos) = rest.find("http") {
        let slice = &rest[pos..];
        if slice.starts_with("http://") || slice.starts_with("https://") {
            let end = slice
                .find(|c: char| {
                    c.is_whitespace() || matches!(c, '"' | '\'' | '<' | '>' | ')' | ']' | '}' | '\\')
                })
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

/// Build the `Fetch.continueWithAuth` CDP payload for a `Fetch.authRequired` event.
pub fn build_auth_response(request_id: &str, auth: Option<&ProxyAuth>) -> Value {
    match auth {
        Some(creds) => json!({
            "requestId": request_id,
            "authChallengeResponse": {
                "response": "ProvideCredentials",
                "username": creds.username,
                "password": creds.password,
            }
        }),
        None => json!({
            "requestId": request_id,
            "authChallengeResponse": {
                "response": "CancelAuth",
            }
        }),
    }
}

/// Spawn a listener that captures `Browser.downloadWillBegin` events.
pub fn spawn_download_listener(
    transport: CdpTransport,
    state: Arc<InterceptState>,
) -> JoinHandle<()> {
    let mut rx = transport.subscribe();
    tokio::spawn(async move {
        loop {
            match rx.recv().await {
                Ok(evt) if evt.method == "Browser.downloadWillBegin" => {
                    let guid = evt.params.get("guid").and_then(|v| v.as_str()).unwrap_or("").to_owned();
                    let url = evt.params.get("url").and_then(|v| v.as_str()).unwrap_or("").to_owned();
                    let suggested = evt
                        .params
                        .get("suggestedFilename")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_owned();
                    if !url.is_empty() {
                        if let Ok(mut guard) = state.downloads.lock() {
                            guard.push(CapturedDownload {
                                guid,
                                url,
                                suggested_filename: suggested,
                            });
                        }
                    }
                }
                Ok(_) => continue,
                Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                Err(_) => break,
            }
        }
    })
}

/// Spawn a guard that auto-dismisses JS alert/confirm/prompt dialogs.
pub fn spawn_dialog_guard(transport: CdpTransport, session_id: String) -> JoinHandle<()> {
    let mut rx = transport.subscribe();
    tokio::spawn(async move {
        loop {
            match rx.recv().await {
                Ok(evt)
                    if evt.session_id.as_deref() == Some(session_id.as_str())
                        && evt.method == "Page.javascriptDialogOpening" =>
                {
                    let t = transport.clone();
                    let sid = session_id.clone();
                    tokio::spawn(async move {
                        let _ = t
                            .send(
                                "Page.handleJavaScriptDialog",
                                json!({ "accept": false }),
                                Some(&sid),
                            )
                            .await;
                    });
                }
                Ok(_) => continue,
                Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                Err(_) => break,
            }
        }
    })
}

/// Spawn a guard that auto-closes ad popunder pages spawned from `opener_target_id`.
pub fn spawn_popup_guard(
    transport: CdpTransport,
    opener_target_id: String,
    allowed_hosts: Vec<String>,
) -> JoinHandle<()> {
    let mut rx = transport.subscribe();
    tokio::spawn(async move {
        loop {
            match rx.recv().await {
                Ok(evt) if evt.method == "Target.targetCreated" => {
                    let info = &evt.params["targetInfo"];
                    let ttype = info.get("type").and_then(|v| v.as_str()).unwrap_or("");
                    let opener = info.get("openerId").and_then(|v| v.as_str()).unwrap_or("");
                    let target_id = info.get("targetId").and_then(|v| v.as_str()).unwrap_or("");
                    let url = info.get("url").and_then(|v| v.as_str()).unwrap_or("");
                    if ttype == "page"
                        && opener == opener_target_id
                        && !target_id.is_empty()
                        && (allowed_hosts.is_empty() || !is_nav_host_allowed(url, &allowed_hosts))
                    {
                        let t = transport.clone();
                        let tid = target_id.to_owned();
                        tokio::spawn(async move {
                            let _ = t
                                .send("Target.closeTarget", json!({ "targetId": tid }), None)
                                .await;
                        });
                    }
                }
                Ok(_) => continue,
                Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                Err(_) => break,
            }
        }
    })
}

/// Real `adblock-rust` EasyList-compatible filter engine wrapped with
/// fingerprint-safe challenge preservation and heavy media/font pruning.
pub struct AdblockPruner {
    engine: AdblockEngine,
}

impl AdblockPruner {
    pub fn from_rules(rules: &[&str]) -> Self {
        Self {
            engine: AdblockEngine::new_with_list_text(rules.join("\n")),
        }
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

pub(crate) fn decode_base64(text: &str) -> Vec<u8> {
    let value = |b: u8| match b {
        b'A'..=b'Z' => Some(b - b'A'),
        b'a'..=b'z' => Some(b - b'a' + 26),
        b'0'..=b'9' => Some(b - b'0' + 52),
        b'+' => Some(62),
        b'/' => Some(63),
        _ => None,
    };
    let sextets: Vec<u8> = text.bytes().filter_map(value).collect();
    let triple = |c: &[u8]| {
        let n = c.iter().fold(0u32, |n, s| n << 6 | u32::from(*s)) << (6 * (4 - c.len()));
        n.to_be_bytes()[1..c.len()].to_vec()
    };
    sextets.chunks(4).flat_map(triple).collect()
}
