//! Wave 7 `explore_file_details` service: real file names/sizes for opaque host links,
//! bounded concurrency (4 total / 2 per host / 40 per request), 30m/10m TTL LRU (1000),
//! host resting backoff, 404/410 `{dead: true}`, `confirmed_score`, and async `ExploreFileDetails` events.

use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use regex::Regex;
use serde_json::{json, Value};
use url::Url;

use crate::host_deps::{ExploreHostDeps, ExploreOutcome, ExploreRoute};
use crate::http::{ExploreHttpClient, HttpRequest};

pub const TOTAL_WORKERS: usize = 4;
pub const PER_HOST_WORKERS: usize = 2;
pub const PER_REQUEST_LIMIT: usize = 40;
pub const KEEP_OK: Duration = Duration::from_secs(30 * 60);
pub const KEEP_FAILURE: Duration = Duration::from_secs(10 * 60);
pub const MAX_KEPT: usize = 1000;
pub const CONFIRMED_SCORE: i32 = 97;

#[derive(Debug, Clone)]
pub struct CachedDetail {
    pub expires_at: Instant,
    pub details: Option<Value>,
}

struct ServiceInner {
    kept: HashMap<String, CachedDetail>,
    kept_order: VecDeque<String>,
    resting: HashMap<String, Instant>,
    in_flight: HashSet<String>,
    active_by_host: HashMap<String, usize>,
    total_active: usize,
}

impl Default for ServiceInner {
    fn default() -> Self {
        Self {
            kept: HashMap::new(),
            kept_order: VecDeque::new(),
            resting: HashMap::new(),
            in_flight: HashSet::new(),
            active_by_host: HashMap::new(),
            total_active: 0,
        }
    }
}

pub struct FileDetailsService {
    deps: Arc<dyn ExploreHostDeps>,
    http: Arc<dyn ExploreHttpClient>,
    inner: Arc<Mutex<ServiceInner>>,
}

impl FileDetailsService {
    pub fn new(deps: Arc<dyn ExploreHostDeps>, http: Arc<dyn ExploreHttpClient>) -> Self {
        Self {
            deps,
            http,
            inner: Arc::new(Mutex::new(ServiceInner::default())),
        }
    }

    pub fn host_of(url: &str) -> String {
        Url::parse(url)
            .ok()
            .and_then(|u| u.host_str().map(|s| s.to_ascii_lowercase()))
            .unwrap_or_default()
            .trim_start_matches("www.")
            .to_string()
    }

    pub fn known(&self, url: &str) -> (bool, Option<Value>) {
        let now = Instant::now();
        let guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        match guard.kept.get(url) {
            Some(c) if c.expires_at > now => (true, c.details.clone()),
            _ => (false, None),
        }
    }

    pub fn mark_host_resting(&self, host: &str) {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        guard.resting.insert(host.to_string(), Instant::now() + KEEP_FAILURE);
    }

    pub fn store_result(&self, url: &str, details: Option<Value>) {
        let ttl = if details.is_some() { KEEP_OK } else { KEEP_FAILURE };
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        guard.kept.insert(
            url.to_string(),
            CachedDetail {
                expires_at: Instant::now() + ttl,
                details,
            },
        );
        guard.kept_order.push_back(url.to_string());
        while guard.kept.len() > MAX_KEPT {
            if let Some(oldest) = guard.kept_order.pop_front() {
                guard.kept.remove(&oldest);
            } else {
                break;
            }
        }
    }

    /// RPC entry point: returns `{known, pending}` immediately and spawns async lookups emitting `ExploreFileDetails`.
    /// Escalates explicitly to Python when a URL belongs to an unmigrated Python `describe` plugin.
    pub fn request_details(&self, params: &Value) -> ExploreOutcome {
        let route = self.deps.resolve_route();
        let proxy_url = match route {
            ExploreRoute::FallbackToPython { reason } => {
                return ExploreOutcome::fallback(format!("file_details_route:{reason}"));
            }
            ExploreRoute::Blocked { reason } => {
                return ExploreOutcome::Handled(json!({ "known": {}, "pending": [], "error": reason }));
            }
            ExploreRoute::Direct => None,
            ExploreRoute::Proxy { proxy_url, .. } => Some(proxy_url),
        };

        let mut urls: Vec<String> = Vec::new();
        let mut seen = HashSet::new();
        if let Some(arr) = params.get("urls").and_then(Value::as_array) {
            for item in arr {
                if let Some(s) = item.as_str() {
                    if !s.is_empty() && seen.insert(s.to_string()) {
                        urls.push(s.to_string());
                    }
                }
            }
        }
        let pages = params.get("pages").cloned().unwrap_or_else(|| json!({}));

        // Preserve all 25 Python `describe` plugins until plugin recipes gain `describe` operations.
        for u in &urls {
            if let Some(plugin_id) = self.deps.match_dedicated_plugin(u) {
                if !self.deps.has_native_plugin(&plugin_id) {
                    return ExploreOutcome::fallback(format!("plugin_describe_python:{plugin_id}"));
                }
            }
        }

        let mut known = serde_json::Map::new();
        let mut pending: Vec<String> = Vec::new();
        let now = Instant::now();

        for u in urls {
            let (fresh, cached) = self.known(&u);
            if let Some(det) = cached {
                known.insert(u.clone(), with_confirmed_scores(&u, &det, &pages));
                continue;
            }
            if fresh || pending.len() >= PER_REQUEST_LIMIT {
                continue;
            }
            if !(u.starts_with("http://") || u.starts_with("https://")) {
                continue;
            }
            let host = Self::host_of(&u);
            let should_spawn = {
                let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
                let resting = guard.resting.get(&host).is_some_and(|t| *t > now);
                if resting {
                    false
                } else if guard.in_flight.contains(&u) {
                    pending.push(u.clone());
                    false
                } else if guard.total_active < TOTAL_WORKERS
                    && *guard.active_by_host.get(&host).unwrap_or(&0) < PER_HOST_WORKERS
                {
                    guard.in_flight.insert(u.clone());
                    guard.total_active += 1;
                    *guard.active_by_host.entry(host.clone()).or_insert(0) += 1;
                    pending.push(u.clone());
                    true
                } else {
                    false
                }
            };

            if should_spawn {
                let deps = Arc::clone(&self.deps);
                let http = Arc::clone(&self.http);
                let inner = Arc::clone(&self.inner);
                let pages_cl = pages.clone();
                let proxy_cl = proxy_url.clone();
                let url_cl = u.clone();
                let host_cl = host.clone();
                tokio::spawn(async move {
                    let result = probe_file_details(http.as_ref(), &url_cl, proxy_cl.as_deref()).await;
                    let details = match result {
                        Ok(Some(det)) => Some(det),
                        Ok(None) => None,
                        Err((status, msg)) => {
                            if status == Some(404) || status == Some(410) {
                                Some(json!({
                                    "name": "",
                                    "size": null,
                                    "files": 0,
                                    "kind": "",
                                    "dead": true,
                                    "status": status.unwrap_or(404),
                                    "error": msg.chars().take(160).collect::<String>(),
                                }))
                            } else {
                                if matches!(status, Some(403) | Some(429) | Some(503)) {
                                    let mut g = inner.lock().unwrap_or_else(|e| e.into_inner());
                                    g.resting.insert(host_cl.clone(), Instant::now() + KEEP_FAILURE);
                                }
                                None
                            }
                        }
                    };
                    {
                        let ttl = if details.is_some() { KEEP_OK } else { KEEP_FAILURE };
                        let mut g = inner.lock().unwrap_or_else(|e| e.into_inner());
                        g.kept.insert(
                            url_cl.clone(),
                            CachedDetail { expires_at: Instant::now() + ttl, details: details.clone() },
                        );
                        g.kept_order.push_back(url_cl.clone());
                        while g.kept.len() > MAX_KEPT {
                            if let Some(old) = g.kept_order.pop_front() {
                                g.kept.remove(&old);
                            } else {
                                break;
                            }
                        }
                        g.in_flight.remove(&url_cl);
                        g.total_active = g.total_active.saturating_sub(1);
                        if let Some(c) = g.active_by_host.get_mut(&host_cl) {
                            *c = c.saturating_sub(1);
                            if *c == 0 {
                                g.active_by_host.remove(&host_cl);
                            }
                        }
                    }
                    if let Some(det) = details {
                        let mut payload = with_confirmed_scores(&url_cl, &det, &pages_cl);
                        if let Some(obj) = payload.as_object_mut() {
                            obj.insert("url".to_string(), json!(url_cl));
                        }
                        deps.emit_event("ExploreFileDetails", None, payload);
                    }
                });
            }
        }

        ExploreOutcome::Handled(json!({
            "known": Value::Object(known),
            "pending": pending,
        }))
    }
}

async fn probe_file_details(
    http: &dyn ExploreHttpClient,
    url: &str,
    proxy_url: Option<&str>,
) -> Result<Option<Value>, (Option<u16>, String)> {
    let mut req = HttpRequest::get(url);
    req.method = "HEAD".to_string();
    req.proxy_url = proxy_url.map(str::to_string);
    req.timeout_ms = 8_000;
    req.max_bytes = 0;
    let resp = http.send(req).await.map_err(|e| (None, e))?;
    if resp.status == 404 || resp.status == 410 {
        return Err((Some(resp.status), format!("HTTP {}", resp.status)));
    }
    if resp.status >= 400 {
        return Err((Some(resp.status), format!("HTTP {}", resp.status)));
    }
    let cd = resp.header("content-disposition");
    let fname = parse_cd_filename(cd).or_else(|| {
        Url::parse(&resp.final_url)
            .ok()
            .and_then(|u| u.path_segments().and_then(|s| s.last().map(str::to_string)))
            .filter(|n| n.contains('.'))
    });
    let Some(name) = fname.filter(|n| !n.is_empty()) else {
        return Ok(None);
    };
    let size = resp.header("content-length").parse::<u64>().ok();
    let kind = mossdl_file_types::name_category(&name).unwrap_or("");
    Ok(Some(json!({
        "name": name,
        "size": size,
        "files": 1,
        "kind": kind,
    })))
}

fn parse_cd_filename(cd: &str) -> Option<String> {
    static CD_RE: OnceLock<Regex> = OnceLock::new();
    let re = CD_RE.get_or_init(|| Regex::new(r#"(?i)filename\*?=(?:UTF-8'')?["']?([^"';\r\n]+)"#).unwrap());
    re.captures(cd).map(|c| c[1].trim().to_string())
}

/// Port of `engine/explore_confirmed.py::confirmed_score`.
pub fn confirmed_score(name: &str, page_title: &str, page_url: &str) -> Option<i32> {
    let trimmed = name.trim();
    let (stem_raw, ext) = trimmed.rsplit_once('.')?;
    if mossdl_file_types::extension_category(&ext.to_ascii_lowercase()).is_none() {
        return None;
    }
    let host = FileDetailsService::host_of(page_url);
    let site = host.rsplit_once('.').map(|(a, _)| a).unwrap_or(&host).rsplit('.').next().unwrap_or("");
    let clean = |s: &str| -> Vec<String> {
        let low = s.to_ascii_lowercase();
        let mut words = Vec::new();
        for tok in low.split(|c: char| !c.is_alphanumeric()) {
            if tok.len() <= 2 || tok.chars().all(|c| c.is_ascii_digit()) {
                continue;
            }
            if !site.is_empty() && tok == site {
                continue;
            }
            if matches!(
                tok,
                "setup" | "installer" | "portable" | "download" | "file" | "archive" | "zip" | "rar" | "exe" | "msi" | "dmg" | "x64" | "x86" | "win64" | "win32" | "macos" | "linux" | "part"
            ) {
                continue;
            }
            words.push(tok.to_string());
        }
        words
    };
    let name_words = clean(stem_raw);
    if name_words.is_empty() {
        return None;
    }
    let title_words: HashSet<String> = clean(page_title).into_iter().collect();
    let matched = name_words.iter().filter(|w| title_words.contains(*w)).count();
    if matched * 4 >= name_words.len() * 3 {
        Some(CONFIRMED_SCORE)
    } else {
        None
    }
}

fn with_confirmed_scores(url: &str, details: &Value, pages: &Value) -> Value {
    if details.get("dead").and_then(Value::as_bool).unwrap_or(false) {
        return details.clone();
    }
    let mut out = details.clone();
    let name = details.get("name").and_then(Value::as_str).unwrap_or("");
    let mut scores = serde_json::Map::new();
    if let Some(map) = pages.as_object() {
        for (page, about) in map {
            let contains = about
                .get("urls")
                .and_then(Value::as_array)
                .is_some_and(|arr| arr.iter().any(|v| v.as_str() == Some(url)));
            if contains {
                let title = about.get("title").and_then(Value::as_str).unwrap_or("");
                if let Some(score) = confirmed_score(name, title, page) {
                    scores.insert(page.clone(), json!(score));
                }
            }
        }
    }
    if let Some(obj) = out.as_object_mut() {
        obj.insert("scores".to_string(), Value::Object(scores));
    }
    out
}

use std::sync::OnceLock;
