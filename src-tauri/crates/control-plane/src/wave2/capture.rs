//! Exact Rust port of `engine/capture.py` (URL redaction, normalization, ranking, noise).

use crate::wave1::url_cleanup::strip_tracking_params;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;

const SECRET_HEADERS: &[&str] = &["authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"];
const SAFE_HEADERS: &[&str] = &["accept", "accept-language", "content-type", "range", "referer", "user-agent"];
const SECRET_QUERY_KEYS: &[&str] = &[
    "sig", "signature", "token", "expires", "expiry", "x-amz-signature",
    "x-amz-credential", "x-amz-security-token", "auth", "authorization",
];
const INFRASTRUCTURE_HOSTS: &[&str] = &[
    "challenges.cloudflare.com", "translate.googleapis.com", "translate.google.com",
    "googletagmanager.com", "google-analytics.com", "fonts.googleapis.com", "fonts.gstatic.com",
    "hcaptcha.com", "recaptcha.net", "gstatic.com", "cloudflareinsights.com",
];
use mossdl_plugins::browser_bridge::AD_DOMAINS;

struct SplitUrl<'a> { scheme: String, netloc: &'a str, path: &'a str, query: &'a str }

fn urlsplit(url: &str) -> SplitUrl<'_> {
    let (before_query, query) = url.split_once('#').map_or(url, |(b, _)| b).split_once('?').unwrap_or((url.split_once('#').map_or(url, |(b, _)| b), ""));
    let (scheme, rest) = match before_query.find(':').filter(|&i| i > 0) {
        Some(idx) if before_query.as_bytes()[0].is_ascii_alphabetic()
            && before_query[..idx].bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'+' | b'-' | b'.')) =>
            (before_query[..idx].to_ascii_lowercase(), &before_query[idx + 1..]),
        _ => (String::new(), before_query),
    };
    let (netloc, path) = match rest.strip_prefix("//") {
        Some(a) => match a.find('/') { Some(i) => (&a[..i], &a[i..]), None => (a, "") },
        None => ("", rest),
    };
    SplitUrl { scheme, netloc, path, query }
}

fn extract_hostname(netloc: &str) -> Option<String> {
    let hp = netloc.rsplit_once('@').map_or(netloc, |(_, h)| h);
    let host = hp.strip_prefix('[').map_or_else(|| Some(hp.split_once(':').map_or(hp, |(h, _)| h)), |r| r.split_once(']').map(|(h, _)| h))?;
    (!host.is_empty()).then(|| host.to_ascii_lowercase())
}

fn unquote_plus_lossy(input: &str) -> String {
    let (b, mut out, mut i) = (input.as_bytes(), Vec::with_capacity(input.len()), 0);
    let hex = |c: u8| match c { b'0'..=b'9' => Some(c - b'0'), b'a'..=b'f' => Some(c - b'a' + 10), b'A'..=b'F' => Some(c - b'A' + 10), _ => None };
    while i < b.len() {
        if b[i] == b'+' { out.push(b' '); i += 1; }
        else if b[i] == b'%' && i + 2 < b.len() {
            if let (Some(hi), Some(lo)) = (hex(b[i + 1]), hex(b[i + 2])) { out.push((hi << 4) | lo); i += 3; continue; }
            out.push(b'%'); i += 1;
        } else { out.push(b[i]); i += 1; }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// Remove fragments and known ephemeral query values before persistence.
pub fn redacted_url(url: &str) -> String {
    let p = urlsplit(url);
    let kept: Vec<&str> = p.query.split('&').filter(|f| {
        let key = unquote_plus_lossy(f.split_once('=').map_or(*f, |(k, _)| k)).to_lowercase();
        !SECRET_QUERY_KEYS.contains(&key.as_str())
    }).collect();
    let (query, netloc) = (kept.join("&"), p.netloc.to_lowercase());
    let mut out = String::with_capacity(url.len());
    if !p.scheme.is_empty() { out.push_str(&p.scheme); out.push(':'); }
    if !netloc.is_empty() { out.push_str("//"); out.push_str(&netloc); }
    out.push_str(p.path);
    if !query.is_empty() { out.push('?'); out.push_str(&query); }
    out
}

pub fn canonical_source(url: &str) -> String { redacted_url(url) }

pub fn source_fingerprint(url: &str) -> String {
    let digest = Sha256::digest(canonical_source(url).as_bytes());
    let mut hex = String::with_capacity(64);
    for byte in digest { use std::fmt::Write; let _ = write!(&mut hex, "{byte:02x}"); }
    hex
}

fn filename_from_url(url: &str) -> Option<String> {
    let name = urlsplit(url).path.trim_end_matches('/').rsplit(['/', '\\']).next().unwrap_or("");
    (!name.is_empty()).then(|| name.to_string())
}

fn guess_mime(filename: &str) -> Option<&'static str> {
    match filename.rsplit_once('.')?.1.to_ascii_lowercase().as_str() {
        "mp4" => Some("video/mp4"), "webm" => Some("video/webm"), "mkv" => Some("video/x-matroska"),
        "mp3" => Some("audio/mpeg"), "png" => Some("image/png"), "jpg" | "jpeg" => Some("image/jpeg"),
        "gif" => Some("image/gif"), "webp" => Some("image/webp"), "pdf" => Some("application/pdf"),
        "bin" => Some("application/octet-stream"), "txt" => Some("text/plain"),
        "json" => Some("application/json"), "html" | "htm" => Some("text/html"),
        "tar" => Some("application/x-tar"), _ => None,
    }
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct RawCaptureCandidate {
    #[serde(default)]
    pub url: String,
    pub method: Option<String>,
    #[serde(default)]
    pub headers: BTreeMap<String, String>,
    pub referrer: Option<String>,
    pub referer: Option<String>,
    pub credential_ref: Option<String>,
    pub mime: Option<String>,
    pub mime_type: Option<String>,
    pub filename: Option<String>,
    pub display_name: Option<String>,
    pub size: Option<i64>,
    pub confidence: Option<f64>,
    pub request_id: Option<String>,
    pub page_url: Option<String>,
    pub page_context: Option<BTreeMap<String, serde_json::Value>>,
    pub page_origin: Option<String>,
    pub session_ref: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CaptureCandidate {
    pub url: String,
    pub method: String,
    pub headers: BTreeMap<String, String>,
    pub referrer: Option<String>,
    pub credential_ref: Option<String>,
    pub mime: Option<String>,
    pub filename: Option<String>,
    pub size: Option<i64>,
    pub confidence: f64,
    pub source: String,
    pub request_id: Option<String>,
    pub canonical_source: String,
    pub source_fingerprint: String,
    pub page_url: Option<String>,
    pub page_origin: Option<String>,
    pub session_ref: Option<String>,
}

fn non_empty(opt: Option<&str>) -> Option<String> { opt.filter(|s| !s.is_empty()).map(str::to_string) }

pub fn normalize_candidate(value: &RawCaptureCandidate, source: &str) -> Result<CaptureCandidate, String> {
    let url = strip_tracking_params(value.url.trim());
    let parsed = urlsplit(&url);
    if !matches!(parsed.scheme.as_str(), "http" | "https" | "ftp") || extract_hostname(parsed.netloc).is_none() {
        return Err("capture candidate URL must use http, https, or ftp".to_string());
    }
    let method = value.method.as_deref().unwrap_or("GET").to_uppercase();
    if !matches!(method.as_str(), "GET" | "HEAD") {
        return Err("only GET and HEAD capture requests can be downloaded".to_string());
    }
    let headers: BTreeMap<String, String> = value.headers.iter().filter_map(|(k, v)| {
        let low = k.to_lowercase();
        (!SECRET_HEADERS.contains(&low.as_str()) && SAFE_HEADERS.contains(&low.as_str()))
            .then(|| (k.clone(), v.chars().take(4096).collect()))
    }).collect();
    let filename = non_empty(value.filename.as_deref())
        .or_else(|| non_empty(value.display_name.as_deref()))
        .or_else(|| filename_from_url(&url));
    let mime = non_empty(value.mime.as_deref())
        .or_else(|| non_empty(value.mime_type.as_deref()))
        .or_else(|| filename.as_deref().and_then(guess_mime).map(str::to_string));
    let safe_url = redacted_url(&url);
    let page_url = non_empty(value.page_url.as_deref()).or_else(|| {
        value.page_context.as_ref()?.get("page_url")?.as_str().filter(|s| !s.is_empty()).map(str::to_string)
    });
    Ok(CaptureCandidate {
        canonical_source: canonical_source(&safe_url), source_fingerprint: source_fingerprint(&safe_url),
        url: safe_url, method, headers,
        referrer: non_empty(value.referrer.as_deref()).or_else(|| non_empty(value.referer.as_deref())),
        credential_ref: value.credential_ref.clone(), mime, filename, size: value.size,
        confidence: value.confidence.unwrap_or(0.0).clamp(0.0, 1.0), source: source.to_string(),
        request_id: value.request_id.clone(), page_url,
        page_origin: value.page_origin.clone(), session_ref: value.session_ref.clone(),
    })
}

/// Normalize, deduplicate, and rank captured requests for user inspection.
pub fn rank_candidates(values: &[RawCaptureCandidate], page_url: Option<&str>, limit: usize) -> Result<Vec<CaptureCandidate>, String> {
    let page_host = page_url.and_then(|u| extract_hostname(urlsplit(u).netloc)).unwrap_or_default();
    let mut dedup: BTreeMap<(String, String), CaptureCandidate> = BTreeMap::new();
    for raw in values {
        let mut cand = normalize_candidate(raw, "browser")?;
        let mut score = cand.confidence + if cand.method == "GET" { 0.10 } else { 0.0 };
        if cand.mime.as_deref().is_some_and(|m| m.starts_with("video/") || m.starts_with("audio/") || m.starts_with("image/") || m == "application/octet-stream") {
            score += 0.30;
        }
        if cand.filename.as_deref().is_some_and(|f| !f.is_empty() && f != "download") { score += 0.15; }
        if !page_host.is_empty() && extract_hostname(urlsplit(&cand.url).netloc).as_deref() == Some(page_host.as_str()) {
            score += 0.05;
        }
        cand.confidence = score.clamp(0.0, 1.0);
        let key = (cand.method.clone(), cand.canonical_source.clone());
        if dedup.get(&key).is_none_or(|prev| cand.confidence > prev.confidence) {
            dedup.insert(key, cand);
        }
    }
    let mut ranked: Vec<CaptureCandidate> = dedup.into_values().collect();
    ranked.sort_by(|a, b| b.confidence.total_cmp(&a.confidence).then_with(|| a.url.cmp(&b.url)));
    ranked.truncate(limit.max(1));
    Ok(ranked)
}

fn host_matches(host: &str, domains: &[&str]) -> bool {
    !host.is_empty() && domains.iter().any(|d| host == *d || host.ends_with(&format!(".{d}")))
}

/// Why a captured request is not a download, or `None` when it may be one.
pub fn noise_reason(url: &str) -> Option<&'static str> {
    let host = extract_hostname(urlsplit(url).netloc).unwrap_or_default();
    if host_matches(&host, INFRASTRUCTURE_HOSTS) { return Some("site infrastructure"); }
    if url.contains("/recaptcha/") || url.contains("/cdn-cgi/challenge-platform/") { return Some("bot challenge"); }
    if host_matches(&host, AD_DOMAINS) { return Some("ad network"); }
    None
}
