//! Phase 2 Simple Explore RPCs: `urls_extract`, `hosts_refusing`, `favicons_get`, `probe_links`.
//! Exact Python parity with route-fallback discipline.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::net::IpAddr;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use base64::Engine as _;
use regex::Regex;
use serde_json::{json, Value};
use tokio::sync::Semaphore;
use url::Url;

use crate::host_deps::{ExploreHostDeps, ExploreOutcome, ExploreRoute, TaskRefusalSnapshot};
use crate::http::{ExploreHttpClient, HttpRequest};

const RECENT_REFUSAL_SECS: f64 = 3600.0;
const FAVICON_MAX_BYTES: usize = 256 * 1024;
const FAVICON_MISS_TTL_SECS: u64 = 3 * 24 * 3600;
const FAVICON_MEM_MAX: usize = 512;

fn now_unix_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn bare_host(url_or_host: &str) -> String {
    let raw = url_or_host.trim().to_ascii_lowercase();
    let host = if raw.contains("://") {
        Url::parse(&raw)
            .ok()
            .and_then(|u| u.host_str().map(str::to_string))
            .unwrap_or_default()
    } else {
        raw.split('/').next().unwrap_or("").split(':').next().unwrap_or("").to_string()
    };
    host.trim_start_matches("www.").to_string()
}

/// Pure `urls_extract` fallback (when `control-plane` passes text directly; control-plane
/// should prefer its shared `link_text.rs` once `python-calls-to-rust` merges).
pub fn extract_urls(text: &str) -> Vec<String> {
    static URL_RE: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();
    let re = URL_RE.get_or_init(|| {
        Regex::new(r#"(?i)\b(?:https?://[^\s<>"'`]+|magnet:\?[^\s<>"'`]+|(?:www\.)?[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9-]+)+/[^\s<>"'`]*)"#).unwrap()
    });
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for m in re.find_iter(text) {
        let mut s = m
            .as_str()
            .trim_end_matches(['.', ',', ';', ')', ']', '}', '!', '?'])
            .to_string();
        if !s.contains("://") && !s.starts_with("magnet:") {
            s = format!("https://{s}");
        }
        if seen.insert(s.clone()) {
            out.push(s);
        }
    }
    out
}

fn why_stopped(task: &TaskRefusalSnapshot) -> Option<&'static str> {
    if task.state == "needs_user" {
        return match task.user_action.as_deref().unwrap_or("") {
            "captcha" | "solve_captcha" | "click_picture" | "turnstile" | "hcaptcha" | "recaptcha"
            | "recaptcha_v2" | "recaptcha_v3" | "cloudflare" => Some("captcha"),
            "browser_handoff" => Some("browser"),
            "login" | "account" | "session_required" => Some("sign_in"),
            _ => None,
        };
    }
    if task.state == "failed" {
        return match task.failure_code.as_deref().unwrap_or("") {
            "login" => Some("sign_in"),
            "denied" => Some("refused"),
            _ => None,
        };
    }
    None
}

/// Exact port of `engine/other_hosts.py::refusing`.
pub fn hosts_refusing(deps: &dyn ExploreHostDeps, hosts: &[String]) -> Value {
    let now = now_unix_secs();
    let mut stopped: HashMap<String, &'static str> = HashMap::new();
    for task in deps.list_tasks_for_refusal() {
        if let Some(why) = why_stopped(&task) {
            let entered = if task.stage_entered_at > 0.0 {
                task.stage_entered_at
            } else {
                now
            };
            if why != "refused" && !task.solver_active && (now - entered) < RECENT_REFUSAL_SECS {
                let h = bare_host(&task.source_url);
                if !h.is_empty() {
                    stopped.insert(h, why);
                }
            }
        }
    }
    let mut found = serde_json::Map::new();
    for name in hosts.iter().take(200) {
        let host = bare_host(name);
        if host.is_empty() {
            continue;
        }
        let wait = deps
            .host_cooldown_remaining_secs(&host)
            .max(deps.host_cooldown_remaining_secs(&format!("www.{host}")));
        if wait > 0.0 {
            found.insert(name.clone(), json!({ "why": "cooldown", "until": now + wait }));
        } else if let Some(&why) = stopped.get(&host) {
            found.insert(name.clone(), json!({ "why": why, "until": Value::Null }));
        }
    }
    Value::Object(found)
}

/// Route-checked `probe_links` delegating to crash-isolated `transfer-core`.
pub fn probe_links(deps: &dyn ExploreHostDeps, params: &Value) -> Result<ExploreOutcome, String> {
    let route = deps.resolve_route();
    match &route {
        ExploreRoute::FallbackToPython { reason } => {
            return Ok(ExploreOutcome::fallback(format!("probe_links route={reason}")));
        }
        ExploreRoute::Blocked { reason } => {
            return Err(reason.clone());
        }
        _ => {}
    }
    let urls: Vec<String> = params
        .get("urls")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(str::trim)
        .filter(|u| u.starts_with("http://") || u.starts_with("https://"))
        .take(40)
        .map(str::to_string)
        .collect();
    if urls.is_empty() {
        return Ok(ExploreOutcome::Handled(json!({ "outcomes": [] })));
    }
    let mut capsule = params.get("capsule").cloned().unwrap_or_else(|| json!({}));
    if let (Some(proxy), Some(obj)) = (route.proxy_url(), capsule.as_object_mut()) {
        if !obj.contains_key("proxy") {
            obj.insert("proxy".to_string(), json!(proxy));
        }
    }
    let req = json!({
        "urls": urls,
        "capsule": capsule,
        "max_concurrency": params.get("max_concurrency").and_then(Value::as_u64).unwrap_or(8),
        "timeout_ms": params.get("timeout_ms").and_then(Value::as_u64).unwrap_or(5000),
    });
    let mut res = deps.call_helper_rpc("probe_links", req, 15_000)?;
    if let Some(arr) = res.get_mut("outcomes").and_then(Value::as_array_mut) {
        let order: HashMap<&str, usize> = urls
            .iter()
            .enumerate()
            .map(|(i, u)| (u.as_str(), i))
            .collect();
        arr.sort_by_key(|o| {
            o.get("url")
                .and_then(Value::as_str)
                .and_then(|u| order.get(u).copied())
                .unwrap_or(usize::MAX)
        });
    }
    Ok(ExploreOutcome::Handled(res))
}

// ---------------------------------------------------------------------------
// Favicons (`engine/favicons.py` exact port)
// ---------------------------------------------------------------------------

pub fn normalize_favicon_host(value: &str) -> Option<String> {
    let mut v = value.trim().to_ascii_lowercase();
    if v.contains("://") {
        v = Url::parse(&v).ok()?.host_str()?.to_ascii_lowercase();
    }
    v = v.split('/').next().unwrap_or("").split(':').next().unwrap_or("").to_string();
    if let Some(rest) = v.strip_prefix("www.") {
        v = rest.to_string();
    }
    if v.is_empty()
        || !v.contains('.')
        || !v.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'.' || b == b'-')
    {
        return None;
    }
    if v.parse::<IpAddr>().is_ok() {
        return None;
    }
    Some(v)
}

pub fn sniff_icon_mime(data: &[u8], declared: Option<&str>) -> Option<&'static str> {
    if data.starts_with(&[0x00, 0x00, 0x01, 0x00]) {
        return Some("image/x-icon");
    }
    if data.starts_with(b"\x89PNG") {
        return Some("image/png");
    }
    if data.starts_with(b"GIF8") {
        return Some("image/gif");
    }
    if data.starts_with(&[0xFF, 0xD8, 0xFF]) {
        return Some("image/jpeg");
    }
    if data.starts_with(b"RIFF") {
        return Some("image/webp");
    }
    let head_len = data.len().min(1024);
    let head = String::from_utf8_lossy(&data[..head_len]).trim_start().to_ascii_lowercase();
    if head.starts_with("<svg") || (head.starts_with("<?xml") && head.contains("<svg")) {
        return Some("image/svg+xml");
    }
    if let Some(d) = declared {
        let dl = d.split(';').next().unwrap_or("").trim().to_ascii_lowercase();
        if dl.starts_with("image/") && !head.starts_with('<') {
            return match dl.as_str() {
                "image/png" => Some("image/png"),
                "image/jpeg" => Some("image/jpeg"),
                "image/gif" => Some("image/gif"),
                "image/webp" => Some("image/webp"),
                "image/x-icon" | "image/vnd.microsoft.icon" => Some("image/x-icon"),
                "image/svg+xml" => Some("image/svg+xml"),
                _ => None,
            };
        }
    }
    None
}

pub struct FaviconService {
    dir: PathBuf,
    deps: Arc<dyn ExploreHostDeps>,
    http: Arc<dyn ExploreHttpClient>,
    hints: Mutex<HashMap<String, String>>,
    mem: Mutex<BTreeMap<String, (u64, Option<String>)>>,
    sem: Arc<Semaphore>,
}

impl FaviconService {
    pub fn new(
        dir: PathBuf,
        deps: Arc<dyn ExploreHostDeps>,
        http: Arc<dyn ExploreHttpClient>,
    ) -> Self {
        let _ = std::fs::create_dir_all(&dir);
        Self {
            dir,
            deps,
            http,
            hints: Mutex::new(HashMap::new()),
            mem: Mutex::new(BTreeMap::new()),
            sem: Arc::new(Semaphore::new(6)),
        }
    }

    pub fn remember_hint(&self, page_url: &str, icon_url: &str) {
        if let Some(host) = normalize_favicon_host(page_url) {
            if icon_url.starts_with("http://") || icon_url.starts_with("https://") {
                self.hints
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .entry(host)
                    .or_insert_with(|| icon_url.to_string());
            }
        }
    }

    fn cached(&self, host: &str) -> Option<Option<String>> {
        let now = now_unix_secs() as u64;
        {
            let mem = self.mem.lock().unwrap_or_else(|e| e.into_inner());
            if let Some((at, url)) = mem.get(host) {
                if url.is_some() || now.saturating_sub(*at) < FAVICON_MISS_TTL_SECS {
                    return Some(url.clone());
                }
            }
        }
        let meta_path = self.dir.join(format!("{host}.json"));
        let bin_path = self.dir.join(format!("{host}.bin"));
        if let Ok(raw_meta) = std::fs::read_to_string(&meta_path) {
            if let Ok(meta) = serde_json::from_str::<Value>(&raw_meta) {
                let at = meta.get("checked_at").and_then(Value::as_u64).unwrap_or(0);
                if let Some(mime) = meta.get("mime").and_then(Value::as_str) {
                    if let Ok(bytes) = std::fs::read(&bin_path) {
                        if !bytes.is_empty() {
                            let b64 = base64::engine::general_purpose::STANDARD.encode(bytes);
                            let data_url = format!("data:{mime};base64,{b64}");
                            self.store_mem(host, Some(data_url.clone()), at);
                            return Some(Some(data_url));
                        }
                    }
                } else if now.saturating_sub(at) < FAVICON_MISS_TTL_SECS {
                    self.store_mem(host, None, at);
                    return Some(None);
                }
            }
        }
        None
    }

    fn store_mem(&self, host: &str, data_url: Option<String>, checked_at: u64) {
        let mut mem = self.mem.lock().unwrap_or_else(|e| e.into_inner());
        if mem.len() >= FAVICON_MEM_MAX {
            if let Some(first_k) = mem.keys().next().cloned() {
                mem.remove(&first_k);
            }
        }
        mem.insert(host.to_string(), (checked_at, data_url));
    }

    fn save_disk(&self, host: &str, mime: Option<&str>, data: Option<&[u8]>) {
        let now = now_unix_secs() as u64;
        let _ = std::fs::create_dir_all(&self.dir);
        let meta_path = self.dir.join(format!("{host}.json"));
        let bin_path = self.dir.join(format!("{host}.bin"));
        if let (Some(m), Some(bytes)) = (mime, data) {
            let _ = std::fs::write(&bin_path, bytes);
            let _ = std::fs::write(&meta_path, json!({ "checked_at": now, "mime": m }).to_string());
            let b64 = base64::engine::general_purpose::STANDARD.encode(bytes);
            self.store_mem(host, Some(format!("data:{m};base64,{b64}")), now);
        } else {
            let _ = std::fs::write(&meta_path, json!({ "checked_at": now, "mime": Value::Null }).to_string());
            self.store_mem(host, None, now);
        }
    }

    async fn fetch_one(&self, host: String, proxy_url: Option<String>) -> Option<String> {
        let _permit = self.sem.acquire().await.ok()?;
        let hint = self
            .hints
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get(&host)
            .cloned();
        let mut urls = Vec::new();
        if let Some(h) = hint {
            urls.push(h);
        }
        urls.push(format!("https://{host}/favicon.ico"));
        for u in urls {
            let mut req = HttpRequest::get(u);
            req.proxy_url = proxy_url.clone();
            req.timeout_ms = 2_000;
            req.max_bytes = FAVICON_MAX_BYTES;
            if let Ok(resp) = self.http.send(req).await {
                if (200..300).contains(&resp.status) && !resp.body.is_empty() {
                    if let Some(mime) = sniff_icon_mime(&resp.body, Some(resp.header("content-type"))) {
                        self.save_disk(&host, Some(mime), Some(&resp.body));
                        let b64 = base64::engine::general_purpose::STANDARD.encode(&resp.body);
                        return Some(format!("data:{mime};base64,{b64}"));
                    }
                }
            }
        }
        self.save_disk(&host, None, None);
        None
    }

    pub async fn get_many_with_pending(&self, raw_hosts: &[String]) -> Result<ExploreOutcome, String> {
        let route = self.deps.resolve_route();
        let mut icons = serde_json::Map::new();
        let mut to_fetch: Vec<(String, String)> = Vec::new();

        for raw in raw_hosts {
            let Some(host) = normalize_favicon_host(raw) else {
                continue;
            };
            if let Some(hit) = self.cached(&host) {
                if let Some(data_url) = hit {
                    icons.insert(raw.clone(), Value::String(data_url));
                }
            } else {
                to_fetch.push((raw.clone(), host));
            }
        }
        if to_fetch.is_empty() {
            return Ok(ExploreOutcome::Handled(json!({ "icons": icons, "pending": [] })));
        }
        match &route {
            ExploreRoute::FallbackToPython { reason } => {
                return Ok(ExploreOutcome::fallback(format!("favicons_get route={reason}")));
            }
            ExploreRoute::Blocked { .. } => {
                return Ok(ExploreOutcome::Handled(json!({ "icons": icons, "pending": [] })));
            }
            _ => {}
        }
        let proxy = route.proxy_url().map(str::to_string);
        let mut pending: Vec<String> = Vec::new();
        let budget = tokio::time::sleep(Duration::from_millis(1500));
        tokio::pin!(budget);

        for (raw, host) in to_fetch {
            tokio::select! {
                _ = &mut budget => {
                    pending.push(raw);
                }
                res = self.fetch_one(host, proxy.clone()) => {
                    if let Some(data_url) = res {
                        icons.insert(raw, Value::String(data_url));
                    }
                }
            }
        }
        Ok(ExploreOutcome::Handled(json!({
            "icons": icons,
            "pending": pending,
        })))
    }
}
