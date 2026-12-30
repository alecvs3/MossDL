//! HTTP transport abstraction, per-task cookie jar pool, route/UA-bound ClearanceCache,
//! and anti-bot challenge classifier for `mossdl-plugins`.

use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap, VecDeque};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use url::Url;

pub const DEFAULT_USER_AGENT: &str =
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

const CLEARANCE_DEFAULT_TTL_SECS: u64 = 7200; // 2 hours (matches engine/http_client.py)
const MAX_TASK_COOKIE_JARS: usize = 64;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HttpRequest {
    pub method: String,
    pub url: String,
    #[serde(default)]
    pub headers: BTreeMap<String, String>,
    #[serde(default)]
    pub body: Option<String>,
    #[serde(default = "default_timeout_ms")]
    pub timeout_ms: u64,
    #[serde(default = "default_true")]
    pub allow_redirects: bool,
    #[serde(default)]
    pub proxy_url: Option<String>,
    #[serde(default)]
    pub task_id: Option<String>,
    #[serde(default)]
    pub route_key: String,
}

fn default_timeout_ms() -> u64 {
    20_000
}
fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HttpResponse {
    pub status: u16,
    pub url: String,
    pub headers: BTreeMap<String, String>,
    pub body: String,
}

impl HttpResponse {
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }
}

/// Lightweight challenge classifier matching `engine/http_client.py` `ChallengeVerdict`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ChallengeVerdict {
    Clear,
    CloudflareTurnstile { site_key: Option<String> },
    CloudflareInterstitial,
    GenericBotChallenge { reason: String },
}

pub fn classify_challenge(resp: &HttpResponse) -> ChallengeVerdict {
    if let Some(mit) = resp.header("cf-mitigated") {
        if mit.eq_ignore_ascii_case("challenge") {
            return ChallengeVerdict::CloudflareInterstitial;
        }
    }
    let mut end = resp.body.len().min(8192);
    while end > 0 && !resp.body.is_char_boundary(end) {
        end -= 1;
    }
    let prefix = &resp.body[..end];
    let low = prefix.to_ascii_lowercase();
    if low.contains("cf-turnstile") || low.contains("challenges.cloudflare.com/turnstile") {
        return ChallengeVerdict::CloudflareTurnstile { site_key: None };
    }
    if matches!(resp.status, 403 | 503)
        && (low.contains("just a moment...")
            || low.contains("checking your browser")
            || low.contains("__cf_chl_")
            || low.contains("cf-browser-verification"))
    {
        return ChallengeVerdict::CloudflareInterstitial;
    }
    ChallengeVerdict::Clear
}

#[derive(Debug, Clone)]
pub struct DomainClearance {
    pub cookies: BTreeMap<String, String>,
    pub user_agent: String,
    pub route_key: String,
    pub expires_at: Instant,
}

/// Route- & UA-bound clearance cache (2h TTL, exact/parent/subdomain lookup, quarantine).
#[derive(Default)]
pub struct ClearanceCache {
    entries: Mutex<HashMap<String, DomainClearance>>,
}

impl ClearanceCache {
    pub fn new() -> Self {
        Self::default()
    }

    fn normalize_domain(domain: &str) -> String {
        domain.trim().trim_start_matches('.').to_ascii_lowercase()
    }

    pub fn set(
        &self,
        domain: &str,
        cookies: BTreeMap<String, String>,
        user_agent: &str,
        route_key: &str,
        ttl: Option<Duration>,
    ) {
        let key = Self::normalize_domain(domain);
        if key.is_empty() || cookies.is_empty() {
            return;
        }
        let expires_at = Instant::now() + ttl.unwrap_or(Duration::from_secs(CLEARANCE_DEFAULT_TTL_SECS));
        let mut guard = self.entries.lock().unwrap_or_else(|e| e.into_inner());
        guard.insert(
            key,
            DomainClearance {
                cookies,
                user_agent: user_agent.to_string(),
                route_key: route_key.to_string(),
                expires_at,
            },
        );
    }

    /// The browser name a host's clearance was given to. The clearance is void with any other.
    pub fn user_agent_for(&self, host: &str, route_key: &str) -> Option<String> {
        let norm = Self::normalize_domain(host);
        let guard = self.entries.lock().unwrap_or_else(|e| e.into_inner());
        let parts: Vec<&str> = norm.split('.').collect();
        let parent = parts[parts.len().saturating_sub(2)..].join(".");
        let now = Instant::now();
        let agent = |domain: &str| {
            let entry = guard.get(domain)?;
            (entry.route_key == route_key && entry.expires_at > now).then(|| entry.user_agent.clone())
        };
        let found = agent(&norm).or_else(|| agent(&parent));
        found
    }

    /// Look up exact domain or parent domain clearance matching route & UA.
    pub fn get(&self, host: &str, route_key: &str, user_agent: &str) -> Option<DomainClearance> {
        let norm = Self::normalize_domain(host);
        let now = Instant::now();
        let mut guard = self.entries.lock().unwrap_or_else(|e| e.into_inner());
        let mut candidates = vec![norm.clone()];
        let parts: Vec<&str> = norm.split('.').collect();
        if parts.len() > 2 {
            candidates.push(parts[parts.len() - 2..].join("."));
        }
        for cand in candidates {
            if let Some(entry) = guard.get(&cand) {
                if entry.expires_at <= now {
                    guard.remove(&cand);
                    continue;
                }
                if entry.route_key == route_key && entry.user_agent == user_agent {
                    return Some(entry.clone());
                }
            }
        }
        None
    }

    pub fn quarantine(&self, domain: &str) {
        let key = Self::normalize_domain(domain);
        let mut guard = self.entries.lock().unwrap_or_else(|e| e.into_inner());
        guard.remove(&key);
    }

    pub fn evict_cookie(&self, domain: &str, cookie_name: &str) {
        let key = Self::normalize_domain(domain);
        let mut guard = self.entries.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(entry) = guard.get_mut(&key) {
            entry.cookies.remove(cookie_name);
        }
    }
}

/// Bounded LRU per-task cookie jar pool (max 64) preventing cross-task cookie collisions.
#[derive(Default)]
pub struct TaskCookiePool {
    inner: Mutex<TaskCookiePoolState>,
}

#[derive(Default)]
struct TaskCookiePoolState {
    order: VecDeque<String>,
    jars: HashMap<String, BTreeMap<String, String>>,
}

impl TaskCookiePool {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn get_cookies(&self, task_id: &str) -> BTreeMap<String, String> {
        let guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        guard.jars.get(task_id).cloned().unwrap_or_default()
    }

    pub fn merge_cookies(&self, task_id: &str, cookies: &BTreeMap<String, String>) {
        if cookies.is_empty() {
            return;
        }
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if !guard.jars.contains_key(task_id) {
            if guard.order.len() >= MAX_TASK_COOKIE_JARS {
                if let Some(oldest) = guard.order.pop_front() {
                    guard.jars.remove(&oldest);
                }
            }
            guard.order.push_back(task_id.to_string());
        }
        let jar = guard.jars.entry(task_id.to_string()).or_default();
        for (k, v) in cookies {
            jar.insert(k.clone(), v.clone());
        }
    }
}

/// Host allowlist validator enforced before every recipe/JS network call.
pub fn is_host_allowed(raw_url: &str, allowed_hosts: &[String]) -> Result<(), String> {
    let parsed = Url::parse(raw_url).map_err(|e| format!("invalid url: {e}"))?;
    if !matches!(parsed.scheme(), "http" | "https") {
        return Err(format!("disallowed scheme '{}'", parsed.scheme()));
    }
    if allowed_hosts.is_empty() {
        return Ok(());
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| "missing host".to_string())?
        .to_ascii_lowercase();
    let ok = allowed_hosts.iter().any(|allowed| {
        let a = allowed.trim().trim_start_matches("*.").to_ascii_lowercase();
        host == a || host.ends_with(&format!(".{a}"))
    });
    if ok {
        Ok(())
    } else {
        Err(format!("host '{host}' is outside plugin manifest allowlist"))
    }
}

/// Transport trait implemented by `LiveHttpClient` (production) and `VcrHttpClient` (offline tests).
pub trait PluginHttpClient: Send + Sync {
    fn execute(&self, req: &HttpRequest) -> Result<HttpResponse, String>;
    fn is_offline_replay(&self) -> bool {
        false
    }
    fn record_clearance(
        &self,
        _host: &str,
        _cookies: BTreeMap<String, String>,
        _user_agent: &str,
        _route_key: &str,
        _ttl: Option<Duration>,
    ) {
    }
}

/// Production HTTP client backed by `reqwest` with route-aware proxy support,
/// per-task cookie pool, and `ClearanceCache`.
pub struct LiveHttpClient {
    pub clearance: ClearanceCache,
    pub task_cookies: TaskCookiePool,
}

impl Default for LiveHttpClient {
    fn default() -> Self {
        Self::new()
    }
}

impl LiveHttpClient {
    pub fn new() -> Self {
        Self {
            clearance: ClearanceCache::new(),
            task_cookies: TaskCookiePool::new(),
        }
    }

    async fn execute_async(&self, req: &HttpRequest) -> Result<HttpResponse, String> {
        let mut builder = reqwest::Client::builder()
            .timeout(Duration::from_millis(req.timeout_ms.max(1000)))
            .redirect(if req.allow_redirects {
                reqwest::redirect::Policy::limited(10)
            } else {
                reqwest::redirect::Policy::none()
            });
        if let Some(ref proxy_url) = req.proxy_url {
            if !proxy_url.trim().is_empty() {
                let proxy = reqwest::Proxy::all(proxy_url)
                    .map_err(|e| format!("invalid proxy '{proxy_url}': {e}"))?;
                builder = builder.proxy(proxy);
            }
        }
        let client = builder
            .build()
            .map_err(|e| format!("http client build failed: {e}"))?;

        let method = reqwest::Method::from_bytes(req.method.to_ascii_uppercase().as_bytes())
            .map_err(|e| format!("invalid method '{}': {e}", req.method))?;

        let mut rb = client.request(method, &req.url);
        let ua = req
            .headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case("user-agent"))
            .map(|(_, v)| v.clone())
            .or_else(|| self.clearance.user_agent_for(Url::parse(&req.url).ok()?.host_str()?, &req.route_key))
            .unwrap_or_else(|| DEFAULT_USER_AGENT.to_string());
        rb = rb.header("User-Agent", &ua);

        let mut merged_cookies = BTreeMap::new();
        if let Ok(parsed) = Url::parse(&req.url) {
            if let Some(host) = parsed.host_str() {
                if let Some(cl) = self.clearance.get(host, &req.route_key, &ua) {
                    merged_cookies.extend(cl.cookies);
                }
            }
        }
        if let Some(ref tid) = req.task_id {
            merged_cookies.extend(self.task_cookies.get_cookies(tid));
        }

        for (k, v) in &req.headers {
            if k.eq_ignore_ascii_case("cookie") {
                for pair in v.split(';') {
                    if let Some((ck, cv)) = pair.split_once('=') {
                        merged_cookies.insert(ck.trim().to_string(), cv.trim().to_string());
                    }
                }
            } else if !k.eq_ignore_ascii_case("user-agent") {
                rb = rb.header(k, v);
            }
        }
        if !merged_cookies.is_empty() {
            let cookie_header = merged_cookies
                .iter()
                .map(|(k, v)| format!("{k}={v}"))
                .collect::<Vec<_>>()
                .join("; ");
            rb = rb.header("Cookie", cookie_header);
        }
        if let Some(ref body) = req.body {
            rb = rb.body(body.clone());
        }

        let resp = rb.send().await.map_err(|e| format!("http request failed: {e}"))?;
        let status = resp.status().as_u16();
        let final_url = resp.url().to_string();
        let mut headers = BTreeMap::new();
        let mut harvested = BTreeMap::new();
        for (name, val) in resp.headers() {
            if let Ok(s) = val.to_str() {
                let k = name.as_str().to_ascii_lowercase();
                if k == "set-cookie" {
                    if let Some(first) = s.split(';').next() {
                        if let Some((ck, cv)) = first.split_once('=') {
                            harvested.insert(ck.trim().to_string(), cv.trim().to_string());
                        }
                    }
                }
                headers.insert(k, s.to_string());
            }
        }
        if !harvested.is_empty() {
            if let Some(ref tid) = req.task_id {
                self.task_cookies.merge_cookies(tid, &harvested);
            }
            if harvested.contains_key("cf_clearance") {
                if let Ok(parsed) = Url::parse(&final_url) {
                    if let Some(host) = parsed.host_str() {
                        self.clearance.set(host, harvested, &ua, &req.route_key, None);
                    }
                }
            }
        }
        let body = resp.text().await.map_err(|e| format!("http body read failed: {e}"))?;
        Ok(HttpResponse {
            status,
            url: final_url,
            headers,
            body,
        })
    }
}

impl PluginHttpClient for LiveHttpClient {
    fn execute(&self, req: &HttpRequest) -> Result<HttpResponse, String> {
        if let Ok(handle) = tokio::runtime::Handle::try_current() {
            tokio::task::block_in_place(|| handle.block_on(self.execute_async(req)))
        } else {
            let rt = tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
                .map_err(|e| format!("tokio runtime init failed: {e}"))?;
            rt.block_on(self.execute_async(req))
        }
    }

    fn record_clearance(
        &self,
        host: &str,
        cookies: BTreeMap<String, String>,
        user_agent: &str,
        route_key: &str,
        ttl: Option<Duration>,
    ) {
        self.clearance.set(host, cookies, user_agent, route_key, ttl);
    }
}
