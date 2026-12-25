//! Rust-native Explore Tier 1 fast fetch, bidirectional Session Capsule, and
//! parallel mirror link prober (`explore_fetch` / `probe_links` RPCs).

use std::collections::HashMap;
use std::time::{Duration, Instant};

use futures_util::stream::{self, StreamExt};
use reqwest::header::{HeaderMap, HeaderName, HeaderValue, ACCEPT, ACCEPT_LANGUAGE, COOKIE, RANGE, REFERER, USER_AGENT};
use reqwest::{Client, StatusCode};
use serde::{Deserialize, Serialize};

const DEFAULT_CHROME_UA: &str =
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36";
const DEFAULT_SEC_CH_UA: &str = r#""Chromium";v="136", "Google Chrome";v="136", "Not.A/Brand";v="99""#;

/// Shared session state passed bidirectionally between `transfer-core`,
/// `mossdl-stealth-cdp` (Clearcote), and Python `clearance_cache`.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct SessionCapsule {
    #[serde(default)]
    pub cookies: HashMap<String, String>,
    #[serde(default)]
    pub user_agent: Option<String>,
    #[serde(default)]
    pub sec_ch_ua: Option<String>,
    #[serde(default)]
    pub referer: Option<String>,
    #[serde(default)]
    pub proxy: Option<String>,
}

impl SessionCapsule {
    pub fn build_headers(&self) -> HeaderMap {
        let mut map = HeaderMap::new();
        let ua = self.user_agent.as_deref().unwrap_or(DEFAULT_CHROME_UA);
        if let Ok(v) = HeaderValue::from_str(ua) {
            map.insert(USER_AGENT, v);
        }
        let ch_ua = self.sec_ch_ua.as_deref().unwrap_or(DEFAULT_SEC_CH_UA);
        if let Ok(v) = HeaderValue::from_str(ch_ua) {
            map.insert(HeaderName::from_static("sec-ch-ua"), v);
        }
        map.insert(HeaderName::from_static("sec-ch-ua-mobile"), HeaderValue::from_static("?0"));
        map.insert(HeaderName::from_static("sec-ch-ua-platform"), HeaderValue::from_static("\"Windows\""));
        map.insert(
            ACCEPT,
            HeaderValue::from_static("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"),
        );
        map.insert(ACCEPT_LANGUAGE, HeaderValue::from_static("en-US,en;q=0.9"));
        if let Some(ref_url) = self.referer.as_deref().filter(|s| !s.trim().is_empty()) {
            if let Ok(v) = HeaderValue::from_str(ref_url) {
                map.insert(REFERER, v);
            }
        }
        if !self.cookies.is_empty() {
            let cookie_str = self
                .cookies
                .iter()
                .map(|(k, v)| format!("{k}={v}"))
                .collect::<Vec<_>>()
                .join("; ");
            if let Ok(v) = HeaderValue::from_str(&cookie_str) {
                map.insert(COOKIE, v);
            }
        }
        map
    }
}

#[derive(Debug, Deserialize)]
pub struct ExploreFetchRequest {
    pub url: String,
    #[serde(default)]
    pub capsule: SessionCapsule,
    #[serde(default = "default_fetch_timeout_ms")]
    pub timeout_ms: u64,
    #[serde(default = "default_max_bytes")]
    pub max_bytes: usize,
}

fn default_fetch_timeout_ms() -> u64 {
    12_000
}

fn default_max_bytes() -> usize {
    512 * 1024
}

#[derive(Debug, Serialize)]
pub struct ExploreFetchResult {
    pub status: u16,
    pub final_url: String,
    pub content_type: String,
    pub headers: HashMap<String, String>,
    pub html: String,
    pub is_direct_binary: bool,
    pub bot_hint: Option<String>,
    pub elapsed_ms: u64,
}

pub async fn explore_fetch(client: &Client, req: ExploreFetchRequest) -> Result<ExploreFetchResult, String> {
    let t0 = Instant::now();
    let timeout = Duration::from_millis(req.timeout_ms.clamp(1_000, 30_000));
    let headers = req.capsule.build_headers();
    let resp = tokio::time::timeout(timeout, client.get(&req.url).headers(headers).send())
        .await
        .map_err(|_| "explore_fetch timeout".to_owned())?
        .map_err(|e| format!("explore_fetch error: {e}"))?;

    let status = resp.status().as_u16();
    let final_url = resp.url().to_string();
    let mut out_headers = HashMap::new();
    for (k, v) in resp.headers() {
        if let Ok(val) = v.to_str() {
            out_headers.insert(k.as_str().to_ascii_lowercase(), val.to_owned());
        }
    }
    let content_type = out_headers.get("content-type").cloned().unwrap_or_default();
    let disp = out_headers.get("content-disposition").cloned().unwrap_or_default();
    let is_direct_binary = disp.to_ascii_lowercase().contains("attachment")
        || (!content_type.is_empty()
            && !content_type.to_ascii_lowercase().contains("text/")
            && !content_type.to_ascii_lowercase().contains("json")
            && !content_type.to_ascii_lowercase().contains("xml"));

    let mut html = String::new();
    if !is_direct_binary {
        let mut stream = resp.bytes_stream();
        let mut buf = Vec::with_capacity(req.max_bytes.min(64 * 1024));
        while let Some(chunk) = stream.next().await {
            let bytes = chunk.map_err(|e| format!("explore_fetch read error: {e}"))?;
            let remaining = req.max_bytes.saturating_sub(buf.len());
            if remaining == 0 {
                break;
            }
            buf.extend_from_slice(&bytes[..bytes.len().min(remaining)]);
            if buf.len() >= req.max_bytes {
                break;
            }
        }
        html = String::from_utf8_lossy(&buf).into_owned();
    }

    let bot_hint = detect_quick_bot_hint(status, &out_headers, &html);
    Ok(ExploreFetchResult {
        status,
        final_url,
        content_type,
        headers: out_headers,
        html,
        is_direct_binary,
        bot_hint,
        elapsed_ms: t0.elapsed().as_millis() as u64,
    })
}

fn detect_quick_bot_hint(status: u16, headers: &HashMap<String, String>, html: &str) -> Option<String> {
    if headers.get("cf-mitigated").map(|v| v.to_ascii_lowercase().contains("challenge")).unwrap_or(false) {
        return Some("cloudflare_challenge".to_owned());
    }
    if status == 403 || status == 503 {
        let sample = &html[..html.len().min(8192)];
        let low = sample.to_ascii_lowercase();
        if low.contains("just a moment") || low.contains("cf-turnstile") || low.contains("cdn-cgi/challenge") {
            return Some("cloudflare_challenge".to_owned());
        }
        if low.contains("ddos-guard") {
            return Some("ddos_guard".to_owned());
        }
        return Some(format!("http_{status}"));
    }
    None
}

#[derive(Debug, Deserialize)]
pub struct ProbeLinksRequest {
    pub urls: Vec<String>,
    #[serde(default)]
    pub capsule: SessionCapsule,
    #[serde(default = "default_probe_concurrency")]
    pub max_concurrency: usize,
    #[serde(default = "default_probe_timeout_ms")]
    pub timeout_ms: u64,
}

fn default_probe_concurrency() -> usize {
    8
}

fn default_probe_timeout_ms() -> u64 {
    5_000
}

#[derive(Debug, Serialize)]
pub struct LinkProbeOutcome {
    pub url: String,
    pub final_url: String,
    pub status: Option<u16>,
    pub alive: bool,
    pub size_bytes: Option<u64>,
    pub accept_ranges: bool,
    pub filename: Option<String>,
    pub content_type: String,
    pub is_trap_exe: bool,
    pub latency_ms: u64,
    pub error: Option<String>,
}

pub async fn probe_links(client: &Client, req: ProbeLinksRequest) -> Vec<LinkProbeOutcome> {
    let concurrency = req.max_concurrency.clamp(1, 16);
    let timeout = Duration::from_millis(req.timeout_ms.clamp(1_000, 15_000));
    let headers = req.capsule.build_headers();

    stream::iter(req.urls.into_iter().take(40))
        .map(|url| {
            let client = client.clone();
            let headers = headers.clone();
            async move { probe_one(&client, url, headers, timeout).await }
        })
        .buffer_unordered(concurrency)
        .collect()
        .await
}

async fn probe_one(client: &Client, url: String, headers: HeaderMap, timeout: Duration) -> LinkProbeOutcome {
    let t0 = Instant::now();
    let head = tokio::time::timeout(timeout, client.head(&url).headers(headers.clone()).send()).await;
    let resp = match head {
        Ok(Ok(r)) if r.status() != StatusCode::METHOD_NOT_ALLOWED && r.status() != StatusCode::NOT_IMPLEMENTED => Ok(r),
        _ => {
            let mut range_hdrs = headers;
            range_hdrs.insert(RANGE, HeaderValue::from_static("bytes=0-0"));
            match tokio::time::timeout(timeout, client.get(&url).headers(range_hdrs).send()).await {
                Ok(Ok(r)) => Ok(r),
                Ok(Err(e)) => Err(e.to_string()),
                Err(_) => Err("probe timeout".to_owned()),
            }
        }
    };

    match resp {
        Ok(r) => {
            let status = r.status().as_u16();
            let final_url = r.url().to_string();
            let alive = (200..400).contains(&status);
            let content_type = r
                .headers()
                .get(reqwest::header::CONTENT_TYPE)
                .and_then(|v| v.to_str().ok())
                .unwrap_or("")
                .to_owned();
            let accept_ranges = r
                .headers()
                .get(reqwest::header::ACCEPT_RANGES)
                .and_then(|v| v.to_str().ok())
                .map(|v| v.to_ascii_lowercase().contains("bytes"))
                .unwrap_or(false)
                || status == 206;
            let size_bytes = extract_size_bytes(r.headers());
            let filename = extract_filename(r.headers(), &final_url);
            let is_trap_exe = detect_trap_exe(filename.as_deref(), size_bytes);
            LinkProbeOutcome {
                url,
                final_url,
                status: Some(status),
                alive,
                size_bytes,
                accept_ranges,
                filename,
                content_type,
                is_trap_exe,
                latency_ms: t0.elapsed().as_millis() as u64,
                error: None,
            }
        }
        Err(err) => LinkProbeOutcome {
            url: url.clone(),
            final_url: url,
            status: None,
            alive: false,
            size_bytes: None,
            accept_ranges: false,
            filename: None,
            content_type: String::new(),
            is_trap_exe: false,
            latency_ms: t0.elapsed().as_millis() as u64,
            error: Some(err),
        },
    }
}

fn extract_size_bytes(headers: &HeaderMap) -> Option<u64> {
    if let Some(cr) = headers.get(reqwest::header::CONTENT_RANGE).and_then(|v| v.to_str().ok()) {
        if let Some(total) = cr.rsplit('/').next().and_then(|s| s.trim().parse::<u64>().ok()) {
            return Some(total);
        }
    }
    headers
        .get(reqwest::header::CONTENT_LENGTH)
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.trim().parse::<u64>().ok())
}

fn extract_filename(headers: &HeaderMap, final_url: &str) -> Option<String> {
    if let Some(cd) = headers.get(reqwest::header::CONTENT_DISPOSITION).and_then(|v| v.to_str().ok()) {
        for part in cd.split(';') {
            let trimmed = part.trim();
            if let Some(rest) = trimmed.strip_prefix("filename=") {
                let cleaned = rest.trim_matches('"').trim_matches('\'').trim();
                if !cleaned.is_empty() {
                    return Some(cleaned.to_owned());
                }
            }
        }
    }
    url::Url::parse(final_url)
        .ok()
        .and_then(|u| u.path_segments().and_then(|s| s.last().map(str::to_owned)))
        .filter(|s| !s.is_empty() && s.contains('.'))
}

pub fn detect_trap_exe(filename: Option<&str>, size_bytes: Option<u64>) -> bool {
    let Some(name) = filename else { return false };
    let low = name.to_ascii_lowercase();
    let suspicious_ext = low.ends_with(".exe") || low.ends_with(".scr") || low.ends_with(".bat") || low.ends_with(".msi");
    if !suspicious_ext {
        return false;
    }
    // Tiny (< 3 MiB) executable stub served where an archive/media file is expected is a classic ad-downloader trap.
    matches!(size_bytes, Some(sz) if sz > 0 && sz < 3 * 1024 * 1024)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn capsule_builds_chrome_headers_and_cookies() {
        let mut cookies = HashMap::new();
        cookies.insert("cf_clearance".to_owned(), "tok123".to_owned());
        let cap = SessionCapsule {
            cookies,
            referer: Some("https://origin.example/".to_owned()),
            ..Default::default()
        };
        let hdrs = cap.build_headers();
        assert!(hdrs.get(USER_AGENT).is_some());
        assert!(hdrs.get("sec-ch-ua").is_some());
        assert_eq!(hdrs.get(COOKIE).unwrap().to_str().unwrap(), "cf_clearance=tok123");
    }

    #[test]
    fn trap_exe_flags_tiny_stubs_only() {
        assert!(detect_trap_exe(Some("Game_Downloader.exe"), Some(420_000)));
        assert!(!detect_trap_exe(Some("setup_real.exe"), Some(85_000_000)));
        assert!(!detect_trap_exe(Some("release.part01.rar"), Some(500_000)));
    }
}
