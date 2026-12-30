//! Shared in-memory Explore session state for the atomic crawl + shortlink + follow group.
//!
//! Ephemeral cookies, clearance tokens, visit jars, and Page Window finds stay strictly
//! in memory (never written to SQLite or plaintext logs).

use std::collections::{BTreeMap, HashMap};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use mossdl_stealth_cdp::request::CancelToken;
use url::Url;

use crate::host_deps::{ExploreHostDeps, SavedDomainAuth};

const CLEARANCE_TTL: Duration = Duration::from_secs(30 * 60);
const VISIT_TTL: Duration = Duration::from_secs(15 * 60);
const FIND_TTL: Duration = Duration::from_secs(10 * 60);
const HOST_CAP_TTL: Duration = Duration::from_secs(20 * 60);

#[derive(Debug, Clone)]
pub struct DomainClearance {
    pub cookies: BTreeMap<String, String>,
    pub user_agent: String,
    pub created_at: Instant,
}

#[derive(Debug, Clone)]
pub struct HostCapability {
    pub host: String,
    pub preferred_engine: String,
    pub requires_headless: bool,
    pub updated_at: Instant,
}

/// Per-visit cookie jar scoped by domain, matching `engine/explore_session.py::HopSession`.
#[derive(Debug, Clone, Default)]
pub struct HopSession {
    cookies_by_domain: HashMap<String, BTreeMap<String, String>>,
    pub cookies_set_at: Option<Instant>,
}

impl HopSession {
    pub fn store_set_cookies(&mut self, url: &str, set_cookies: &[String]) {
        let Some(host) = Url::parse(url)
            .ok()
            .and_then(|u| u.host_str().map(|s| s.to_ascii_lowercase()))
        else {
            return;
        };
        let mut changed = false;
        for raw in set_cookies {
            let mut parts = raw.split(';');
            let Some(first) = parts.next() else { continue };
            let Some((name, val)) = first.split_once('=') else { continue };
            let name = name.trim();
            if name.is_empty() {
                continue;
            }
            let mut domain = host.clone();
            for attr in parts {
                if let Some((k, v)) = attr.split_once('=') {
                    if k.trim().eq_ignore_ascii_case("domain") {
                        let d = v.trim().trim_start_matches('.').to_ascii_lowercase();
                        if !d.is_empty() && (host == d || host.ends_with(&format!(".{d}"))) {
                            domain = d;
                        }
                    }
                }
            }
            self.cookies_by_domain
                .entry(domain)
                .or_default()
                .insert(name.to_string(), val.trim().to_string());
            changed = true;
        }
        if changed {
            self.cookies_set_at = Some(Instant::now());
        }
    }

    pub fn cookies_for(&self, url: &str) -> BTreeMap<String, String> {
        let Some(host) = Url::parse(url)
            .ok()
            .and_then(|u| u.host_str().map(|s| s.to_ascii_lowercase()))
        else {
            return BTreeMap::new();
        };
        let mut out = BTreeMap::new();
        for (domain, jar) in &self.cookies_by_domain {
            if host == *domain || host.ends_with(&format!(".{domain}")) {
                out.extend(jar.clone());
            }
        }
        out
    }
}

/// Ephemeral cookies/UA captured by `page_window` when a user clicks through to a file.
#[derive(Debug, Clone)]
pub struct PageWindowFind {
    pub address: String,
    pub page: String,
    pub cookies: BTreeMap<String, String>,
    pub user_agent: String,
    pub at: Instant,
}

#[derive(Debug, Clone, Default)]
pub struct ExploreAuth {
    pub username: String,
    pub password: String,
    pub cookies: String,
    pub save_for_domain: bool,
    pub use_saved: bool,
}

impl ExploreAuth {
    pub fn from_value(raw: Option<&serde_json::Value>) -> Self {
        let Some(obj) = raw.and_then(serde_json::Value::as_object) else {
            return Self {
                use_saved: true,
                ..Default::default()
            };
        };
        Self {
            username: obj
                .get("username")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string(),
            password: obj
                .get("password")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("")
                .to_string(),
            cookies: obj
                .get("cookies")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string(),
            save_for_domain: obj
                .get("save_for_domain")
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(false),
            use_saved: obj
                .get("use_saved")
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(true),
        }
    }

    pub fn domain_key(url: &str) -> String {
        Url::parse(url)
            .ok()
            .and_then(|u| u.host_str().map(|s| s.to_ascii_lowercase()))
            .unwrap_or_default()
            .trim_start_matches("www.")
            .to_string()
    }

    pub fn resolve(url: &str, raw: Option<&serde_json::Value>, deps: &dyn ExploreHostDeps) -> Self {
        let mut auth = Self::from_value(raw);
        let key = Self::domain_key(url);
        if auth.save_for_domain && !key.is_empty() && (!auth.username.is_empty() || !auth.cookies.is_empty()) {
            let _ = deps.save_domain_auth(
                &key,
                &SavedDomainAuth {
                    username: auth.username.clone(),
                    password: auth.password.clone(),
                    cookies: auth.cookies.clone(),
                },
            );
        } else if auth.use_saved
            && auth.username.is_empty()
            && auth.password.is_empty()
            && auth.cookies.is_empty()
            && !key.is_empty()
        {
            if let Some(saved) = deps.load_domain_auth(&key) {
                auth.username = saved.username;
                auth.password = saved.password;
                auth.cookies = saved.cookies;
            }
        }
        auth
    }

    pub fn parse_cookies(&self) -> BTreeMap<String, String> {
        let mut out = BTreeMap::new();
        let mut raw = self.cookies.trim();
        if raw.is_empty() {
            return out;
        }
        if let Some(rest) = raw
            .strip_prefix("Cookie:")
            .or_else(|| raw.strip_prefix("cookie:"))
        {
            raw = rest.trim();
        }
        let lines: Vec<&str> = raw
            .lines()
            .map(str::trim)
            .filter(|l| !l.is_empty() && !l.starts_with('#'))
            .collect();
        let is_netscape = lines.iter().any(|l| l.split('\t').count() >= 7);
        if is_netscape {
            for line in lines {
                let parts: Vec<&str> = line.split('\t').collect();
                if parts.len() >= 7 {
                    let name = parts[5].trim();
                    if !name.is_empty() {
                        out.insert(name.to_string(), parts[6].trim().to_string());
                    }
                }
            }
            return out;
        }
        for chunk in lines.join(";").split(';') {
            if let Some((k, v)) = chunk.split_once('=') {
                let name = k.trim();
                if !name.is_empty() {
                    out.insert(name.to_string(), v.trim().to_string());
                }
            }
        }
        out
    }

    pub fn basic_auth_header(&self) -> Option<String> {
        if self.username.is_empty() && self.password.is_empty() {
            return None;
        }
        use base64::Engine as _;
        let tok = base64::engine::general_purpose::STANDARD
            .encode(format!("{}:{}", self.username, self.password));
        Some(format!("Basic {tok}"))
    }
}

#[derive(Default)]
pub struct ExploreSessionState {
    clearances: Mutex<HashMap<String, DomainClearance>>,
    visits: Mutex<HashMap<String, (Instant, HopSession)>>,
    host_caps: Mutex<HashMap<String, HostCapability>>,
    cancels: Mutex<HashMap<String, CancelToken>>,
    page_window_finds: Mutex<HashMap<String, PageWindowFind>>,
}

impl ExploreSessionState {
    pub fn set_clearance(&self, url: &str, cookies: BTreeMap<String, String>, ua: String) {
        let host = ExploreAuth::domain_key(url);
        if host.is_empty() || cookies.is_empty() {
            return;
        }
        let mut map = self.clearances.lock().unwrap_or_else(|e| e.into_inner());
        map.retain(|_, v| v.created_at.elapsed() < CLEARANCE_TTL);
        let entry = map.entry(host).or_insert_with(|| DomainClearance {
            cookies: BTreeMap::new(),
            user_agent: ua.clone(),
            created_at: Instant::now(),
        });
        entry.cookies.extend(cookies);
        entry.user_agent = ua;
        entry.created_at = Instant::now();
    }

    pub fn get_clearance(&self, url: &str) -> Option<DomainClearance> {
        let host = ExploreAuth::domain_key(url);
        let map = self.clearances.lock().unwrap_or_else(|e| e.into_inner());
        map.get(&host)
            .filter(|c| c.created_at.elapsed() < CLEARANCE_TTL)
            .cloned()
    }

    pub fn keep_visit(&self, input_url: &str, final_url: &str, visit: HopSession) {
        let mut map = self.visits.lock().unwrap_or_else(|e| e.into_inner());
        map.retain(|_, (at, _)| at.elapsed() < VISIT_TTL);
        let now = Instant::now();
        map.insert(input_url.to_string(), (now, visit.clone()));
        if !final_url.is_empty() {
            map.insert(final_url.to_string(), (now, visit));
        }
    }

    pub fn visit_for(&self, url: &str) -> Option<HopSession> {
        let map = self.visits.lock().unwrap_or_else(|e| e.into_inner());
        map.get(url)
            .filter(|(at, _)| at.elapsed() < VISIT_TTL)
            .map(|(_, v)| v.clone())
    }

    pub fn remember_host_cap(&self, url: &str, preferred_engine: &str, requires_headless: bool) {
        let host = ExploreAuth::domain_key(url);
        if host.is_empty() {
            return;
        }
        let mut map = self.host_caps.lock().unwrap_or_else(|e| e.into_inner());
        map.retain(|_, v| v.updated_at.elapsed() < HOST_CAP_TTL);
        map.insert(
            host.clone(),
            HostCapability {
                host,
                preferred_engine: preferred_engine.to_string(),
                requires_headless,
                updated_at: Instant::now(),
            },
        );
    }

    pub fn host_cap(&self, url: &str) -> Option<HostCapability> {
        let host = ExploreAuth::domain_key(url);
        let map = self.host_caps.lock().unwrap_or_else(|e| e.into_inner());
        map.get(&host)
            .filter(|c| c.updated_at.elapsed() < HOST_CAP_TTL)
            .cloned()
    }

    pub fn register_cancel(&self, progress_id: &str) -> CancelToken {
        let token = CancelToken::default();
        if !progress_id.is_empty() {
            let mut map = self.cancels.lock().unwrap_or_else(|e| e.into_inner());
            map.insert(progress_id.to_string(), token.clone());
        }
        token
    }

    pub fn finish_cancel(&self, progress_id: &str) {
        if !progress_id.is_empty() {
            let mut map = self.cancels.lock().unwrap_or_else(|e| e.into_inner());
            map.remove(progress_id);
        }
    }

    pub fn cancel_progress(&self, progress_id: &str) -> bool {
        let map = self.cancels.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(tok) = map.get(progress_id) {
            tok.cancel();
            true
        } else {
            false
        }
    }

    pub fn remember_page_window_find(&self, find: PageWindowFind) {
        let mut map = self.page_window_finds.lock().unwrap_or_else(|e| e.into_inner());
        map.retain(|_, f| f.at.elapsed() < FIND_TTL);
        map.insert(find.address.clone(), find);
    }

    pub fn take_page_window_find(&self, url: &str) -> Option<PageWindowFind> {
        let map = self.page_window_finds.lock().unwrap_or_else(|e| e.into_inner());
        map.get(url)
            .filter(|f| f.at.elapsed() < FIND_TTL)
            .cloned()
    }
}
