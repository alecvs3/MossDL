//! In-memory-only Ephemeral Direct Link & Cookie Cache (`ORCH-G2`, Step 6B).
//!
//! Stores signed/direct URLs, cookies, and auth headers resolved by `mossdl-plugins`
//! or Python's `resolve_task_for_rust` RPC strictly in RAM with a bounded 600s TTL.
//! Never persisted to SQLite.

use std::collections::HashMap;
use std::sync::Mutex;
use std::time::{Duration, Instant};

pub const DEFAULT_LINK_TTL: Duration = Duration::from_secs(600);

#[derive(Debug, Clone)]
pub struct EphemeralResolvedLink {
    pub direct_url: String,
    pub filename: String,
    pub size: Option<u64>,
    pub accept_ranges: bool,
    pub headers: HashMap<String, String>,
    pub cookies: HashMap<String, String>,
    pub provider: String,
    pub checksum: Option<String>,
    pub cached_at: Instant,
}

impl EphemeralResolvedLink {
    /// Merge explicit HTTP headers with `Cookie: k=v; ...` for `transfer-core` in memory.
    pub fn merged_headers(&self) -> HashMap<String, String> {
        let mut out = self.headers.clone();
        if !self.cookies.is_empty() && !out.keys().any(|k| k.eq_ignore_ascii_case("cookie")) {
            let mut pairs: Vec<String> = self
                .cookies
                .iter()
                .map(|(k, v)| format!("{k}={v}"))
                .collect();
            pairs.sort();
            out.insert("Cookie".into(), pairs.join("; "));
        }
        out
    }
}

#[derive(Default)]
pub struct EphemeralLinkCache {
    inner: Mutex<HashMap<(String, String), EphemeralResolvedLink>>,
}

impl EphemeralLinkCache {
    pub fn get(&self, task_id: &str, route_id: &str) -> Option<EphemeralResolvedLink> {
        let mut map = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        let key = (task_id.to_string(), route_id.to_string());
        if let Some(entry) = map.get(&key) {
            if entry.cached_at.elapsed() < DEFAULT_LINK_TTL {
                return Some(entry.clone());
            }
            map.remove(&key);
        }
        None
    }

    pub fn put(&self, task_id: &str, route_id: &str, link: EphemeralResolvedLink) {
        let mut map = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        map.retain(|_, v| v.cached_at.elapsed() < DEFAULT_LINK_TTL);
        map.insert((task_id.to_string(), route_id.to_string()), link);
    }

    pub fn evict(&self, task_id: &str) {
        let mut map = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        map.retain(|(tid, _), _| tid != task_id);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ephemeral_cache_merges_cookies_and_evicts_cleanly() {
        let cache = EphemeralLinkCache::default();
        let mut headers = HashMap::new();
        headers.insert("Referer".into(), "https://example.com/page".into());
        let mut cookies = HashMap::new();
        cookies.insert("session".into(), "secret123".into());
        cookies.insert("cf_clearance".into(), "tok456".into());

        cache.put(
            "t1",
            "direct",
            EphemeralResolvedLink {
                direct_url: "https://cdn.example.com/file.bin?sig=abc".into(),
                filename: "file.bin".into(),
                size: Some(4096),
                accept_ranges: true,
                headers,
                cookies,
                provider: "example".into(),
                checksum: None,
                cached_at: Instant::now(),
            },
        );

        let hit = cache.get("t1", "direct").unwrap();
        let merged = hit.merged_headers();
        assert_eq!(merged["Referer"], "https://example.com/page");
        assert_eq!(merged["Cookie"], "cf_clearance=tok456; session=secret123");
        assert!(cache.get("t1", "vpn-1").is_none(), "route-bound lookup");
        cache.evict("t1");
        assert!(cache.get("t1", "direct").is_none());
    }
}
