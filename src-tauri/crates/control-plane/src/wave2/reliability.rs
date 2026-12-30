//! Exact Rust port of `engine/reliability.py` (deterministic failure classification & retry policy).

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FailureClass {
    TransientNetwork, RateLimited, ExpiredUrl, ExpiredSession, Authentication,
    Quota, ProviderRejected, InvalidContent, Destination, Unsupported, Unknown,
}

impl FailureClass {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::TransientNetwork => "transient_network", Self::RateLimited => "rate_limited",
            Self::ExpiredUrl => "expired_url", Self::ExpiredSession => "expired_session",
            Self::Authentication => "authentication", Self::Quota => "quota",
            Self::ProviderRejected => "provider_rejected", Self::InvalidContent => "invalid_content",
            Self::Destination => "destination", Self::Unsupported => "unsupported",
            Self::Unknown => "unknown",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RetryPolicy {
    pub max_attempts: usize,
    pub base_delay_seconds: f64,
    pub max_delay_seconds: f64,
    pub jitter_ratio: f64,
    pub refresh_expired_urls: bool,
    pub switch_accounts: bool,
    pub switch_candidates: bool,
}

impl Default for RetryPolicy {
    fn default() -> Self {
        Self {
            max_attempts: 4, base_delay_seconds: 1.0, max_delay_seconds: 60.0, jitter_ratio: 0.2,
            refresh_expired_urls: true, switch_accounts: true, switch_candidates: true,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RetryDecision {
    pub failure: FailureClass,
    pub retry: bool,
    pub refresh_session: bool,
    pub switch_account: bool,
    pub switch_candidate: bool,
    pub delay_seconds: f64,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TransportSignal {
    pub category: String,
    pub retry_after_seconds: Option<f64>,
    pub status_code: Option<u16>,
    pub evidence: String,
}

impl TransportSignal {
    pub fn retryable(&self) -> bool { matches!(self.category.as_str(), "throttle" | "retryable") }

    pub fn failure_class(&self) -> FailureClass {
        match self.category.as_str() {
            "quota" => FailureClass::Quota, "throttle" => FailureClass::RateLimited,
            "retryable" => FailureClass::TransientNetwork, "auth" => FailureClass::Authentication,
            "terminal" => FailureClass::ProviderRejected, _ => FailureClass::Unknown,
        }
    }
}

const THROTTLE_MARKERS: &[&str] = &[
    "too many requests", "rate limit", "ratelimit", "rate-limit", "slow down", "try again later",
    "retry after", "retry-after", "just a moment", "captcha", "challenge", "cloudflare",
    "attention required", "throttl", "bandwidth limit", "download limit", "traffic limit",
    "quota", "too many users", "temporarily blocked",
];
const RETRYABLE_TRANSPORT_MARKERS: &[&str] = &[
    "timed out", "timeout", "connection reset", "connection refused", "connection aborted",
    "temporarily", "network", "unexpected eof", "server error", "bad gateway",
    "service unavailable", "gateway timeout",
];
const QUOTA_MARKERS: &[&str] = &[
    "quota exceeded", "quota reached", "quota exhausted", "quota_exceeded", "traffic exhausted",
    "daily limit", "bandwidth limit exceeded", "free limit reached for your ip",
    "ip limit reached", "too many users have viewed or downloaded",
];
const DISK_SPACE_MARKERS: &[&str] = &[
    "no space", "not enough free space", "not enough space", "disk full",
    "insufficient storage", "os error 112", "os error 28", "enospc",
];

fn any_in(haystack: &str, needles: &[&str]) -> bool { needles.iter().any(|n| haystack.contains(n)) }
/// The local disk is full, which says nothing about the host.
pub fn is_disk_space_error(error: &str) -> bool { any_in(&error.to_lowercase(), DISK_SPACE_MARKERS) }
fn is_account_quota(lower: &str) -> bool { lower.contains("account quota") || lower.contains("account limit") }

pub fn is_provider_quota(text: &str, status_code: Option<u16>, category: Option<&str>) -> bool {
    let cat = category.unwrap_or("").to_ascii_lowercase().replace('-', "_");
    if matches!(cat.as_str(), "quota" | "quota_exceeded") { return true; }
    let lower = text.to_lowercase();
    if status_code == Some(509) || matches!(lower.as_str(), "quota" | "quota_exceeded") { return true; }
    if matches!(status_code, Some(429 | 503)) || matches!(cat.as_str(), "rate_limit" | "rate_limited") { return false; }
    is_account_quota(&lower) || any_in(&lower, QUOTA_MARKERS)
}

fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = y - i64::from(m <= 2);
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let (yoe, mp) = ((y - era * 400) as u64, if m > 2 { m - 3 } else { m + 9 } as u64);
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + (153 * mp + 2) / 5 + u64::from(d) - 1;
    era * 146097 + doe as i64 - 719468
}

fn parse_http_date_unix(token: &str) -> Option<f64> {
    let parts: Vec<&str> = token.split_whitespace().collect();
    let idx = usize::from(parts.first()?.ends_with(','));
    if parts.len() < idx + 4 { return None; }
    let day: u32 = parts[idx].parse().ok()?;
    let month = match parts[idx + 1].to_ascii_lowercase().as_str() {
        "jan" => 1, "feb" => 2, "mar" => 3, "apr" => 4, "may" => 5, "jun" => 6,
        "jul" => 7, "aug" => 8, "sep" => 9, "oct" => 10, "nov" => 11, "dec" => 12, _ => return None,
    };
    let mut year: i64 = parts[idx + 2].parse().ok()?;
    if year < 100 { year += if year < 50 { 2000 } else { 1900 }; }
    let mut hms = parts[idx + 3].split(':');
    let (hour, min, sec): (u32, u32, u32) = (hms.next()?.parse().ok()?, hms.next()?.parse().ok()?, hms.next()?.parse().ok()?);
    let max_day = match month { 4 | 6 | 9 | 11 => 30, 2 => if (year % 4 == 0 && year % 100 != 0) || year % 400 == 0 { 29 } else { 28 }, _ => 31 };
    if hms.next().is_some() || day < 1 || day > max_day || hour > 23 || min > 59 || sec > 60 { return None; }
    let tz_offset: i64 = match parts.get(idx + 4).copied() {
        None | Some("GMT" | "UTC" | "UT" | "Z") => 0,
        Some(tz) if tz.len() == 5 && matches!(tz.as_bytes()[0], b'+' | b'-') => {
            let sign = if tz.starts_with('-') { -1 } else { 1 };
            sign * (tz[1..3].parse::<i64>().ok()? * 3600 + tz[3..5].parse::<i64>().ok()? * 60)
        }
        _ => return None,
    };
    Some((days_from_civil(year, month, day) * 86400 + i64::from(hour) * 3600 + i64::from(min) * 60 + i64::from(sec) - tz_offset) as f64)
}

/// Parse a `Retry-After` header value as delta-seconds or an HTTP-date relative to `now_unix`.
pub fn parse_retry_after_at(value: Option<&str>, now_unix: f64) -> Option<f64> {
    let token = value?.trim();
    if token.is_empty() { return None; }
    if let Ok(secs) = token.parse::<f64>() { return Some(if secs > 0.0 { secs } else { 0.0 }); }
    Some((parse_http_date_unix(token)? - now_unix).max(0.0))
}

pub fn parse_retry_after(value: Option<&str>) -> Option<f64> {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0);
    parse_retry_after_at(value, now)
}

/// Classify one HTTP response / transport error into a stable `TransportSignal`.
pub fn classify_transport_signal(status: Option<u16>, text: &str, headers: &BTreeMap<String, String>) -> TransportSignal {
    let hmap: BTreeMap<String, &str> = headers.iter().map(|(k, v)| (k.to_lowercase(), v.as_str())).collect();
    let lower = text.to_lowercase();
    let content_type = hmap.get("content-type").copied().unwrap_or("").to_lowercase();
    let retry_after = parse_retry_after(hmap.get("retry-after").copied())
        .or_else(|| parse_retry_after(hmap.get("x-retry-after").copied()));
    let marker = THROTTLE_MARKERS.iter().copied().find(|m| lower.contains(m));
    let retry_marker = RETRYABLE_TRANSPORT_MARKERS.iter().copied().find(|m| lower.contains(m));
    let trimmed = lower.trim_start();
    let html_like = content_type.starts_with("text/html")
        || ["<html", "<!doctype html", "<head", "<body"].iter().any(|p| trimmed.starts_with(p));

    let (category, reason) = if is_provider_quota(&lower, status, None) {
        ("quota", if is_account_quota(&lower) { "account quota exceeded" } else { "provider quota exceeded" }.to_string())
    } else if status == Some(429) { ("throttle", "HTTP 429 rate limited".to_string()) }
    else if status == Some(403) && (marker.is_some() || html_like) { ("throttle", "HTTP 403 provider block page".to_string()) }
    else if status == Some(403) && retry_after.is_some() { ("throttle", "HTTP 403 with Retry-After".to_string()) }
    else if matches!(status, Some(401 | 407)) { ("auth", format!("HTTP {} authentication required", status.unwrap())) }
    else if let Some(s) = status.filter(|&s| s >= 500) {
        if retry_after.is_some() { ("throttle", format!("HTTP {s} with Retry-After")) }
        else { ("retryable", format!("HTTP {s} transient server error")) }
    } else if let Some(s) = status.filter(|&s| matches!(s, 408 | 425)) { ("retryable", format!("HTTP {s} transient request error")) }
    else if let Some(s) = status.filter(|&s| (400..500).contains(&s)) { ("terminal", format!("HTTP {s} client error")) }
    else if let Some(rm) = retry_marker { ("retryable", format!("transport error ({rm})")) }
    else { ("terminal", "unclassified transport signal".to_string()) };

    let mut parts = vec![reason.clone()];
    if let Some(ra) = retry_after { parts.push(format!("Retry-After={ra:.3}s")); }
    if let Some(m) = marker { if !reason.contains(m) { parts.push(format!("marker='{m}'")); } }
    if html_like { parts.push("body=html".to_string()); }
    TransportSignal { category: category.to_string(), retry_after_seconds: retry_after, status_code: status, evidence: parts.join("; ").chars().take(300).collect() }
}

/// Extract the first embedded HTTP status (`HTTP 429`, `HTTP/1.1 503`, `HTTP:410:0.000`).
pub fn extract_embedded_http_status(text: &str) -> Option<u16> {
    let (b, is_word) = (text.as_bytes(), |c: u8| c.is_ascii_alphanumeric() || c == b'_');
    for i in 0..b.len().saturating_sub(3) {
        if (i == 0 || !is_word(b[i - 1])) && b[i..i + 4].eq_ignore_ascii_case(b"http") {
            let mut j = i + 4;
            if j + 2 <= b.len() && b[j] == b'/' && b[j + 1].is_ascii_digit() {
                j += 2;
                if j + 2 <= b.len() && b[j] == b'.' && b[j + 1].is_ascii_digit() { j += 2; }
            }
            let sep_ok = if j < b.len() && b[j] == b':' { j += 1; true } else {
                let s = j; while j < b.len() && b[j].is_ascii_whitespace() { j += 1; } j > s
            };
            if sep_ok && j + 3 <= b.len() && b[j..j + 3].iter().all(u8::is_ascii_digit) && (j + 3 == b.len() || !is_word(b[j + 3])) {
                let code: u16 = std::str::from_utf8(&b[j..j + 3]).ok()?.parse().ok()?;
                return (400..=599).contains(&code).then_some(code);
            }
        }
    }
    None
}

pub fn classify_failure(error: &str, status_code: Option<u16>, category: Option<&str>) -> FailureClass {
    let status = status_code.filter(|&s| s != 0).or_else(|| extract_embedded_http_status(error));
    if is_provider_quota(error, status, category) { return FailureClass::Quota; }
    let text = error.to_lowercase();
    if matches!(category, Some("provider_rejected" | "not_found")) || status == Some(404)
        || any_in(&text, &["provider rejected", "not found", "file not found", "file was deleted", "file expired", "no such file", "removed", "dmca", "taken down"]) { return FailureClass::ProviderRejected; }
    if category == Some("transient_network") { return FailureClass::TransientNetwork; }
    if category == Some("authentication") { return FailureClass::Authentication; }
    if matches!(category, Some("rate_limit" | "rate_limited")) || status == Some(429)
        || any_in(&text, &["quota", "bandwidth limit", "traffic exhausted", "too many users", "too many requests", "rate limit", "rate-limit"]) { return FailureClass::RateLimited; }
    if status == Some(401) || any_in(&text, &["unauthorized", "authentication", "login required", "invalid token"]) { return FailureClass::Authentication; }
    if any_in(&text, &["continuation is expired", "continuation expired", "session expired", "browser session", "cookie expired"]) { return FailureClass::ExpiredSession; }
    if matches!(status, Some(403 | 410)) && !any_in(&text, &["private", "premium required", "dmca", "banned", "account suspended"]) { return FailureClass::ExpiredUrl; }
    if any_in(&text, &["url expired", "link expired", "signature", "signed url"]) { return FailureClass::ExpiredUrl; }
    if any_in(&text, &["unsupported", "drm", "encrypted"]) { return FailureClass::Unsupported; }
    if any_in(&text, &["content-type", "html response", "html error page", "checksum", "corrupt", "truncated", "observed size does not match", "size mismatch", "response length mismatch"]) { return FailureClass::InvalidContent; }
    if any_in(&text, DISK_SPACE_MARKERS) || any_in(&text, &["destination", "permission denied", "filename"]) { return FailureClass::Destination; }
    if status.is_some_and(|s| s >= 500) || any_in(&text, &[
        "timed out", "timeout", "connection reset", "temporarily", "network", "error reading a body", "broken pipe",
        "reset by peer", "incomplete read", "unexpected eof", "connection aborted", "exited unexpectedly",
        "stopped before answering", "transfer-core stopped", "retryable:body_read_error", "retryable:size_mismatch",
        "returned no direct link", "error sending request", "connection error", "forcibly closed", "connection closed",
        "connection refused", "os error 10054", "os error 10053", "os error 10060", "dns error", "sendrequest",
    ]) { return FailureClass::TransientNetwork; }
    if any_in(&text, &["provider rejected", "private", "forbidden"]) { return FailureClass::ProviderRejected; }
    FailureClass::Unknown
}

pub fn attempts_for(status: Option<u16>, most: usize, saved_bytes: u64) -> usize {
    if matches!(status, Some(401 | 403 | 410)) && saved_bytes == 0 { 1 } else { most.max(1) }
}

impl RetryPolicy {
    /// Deterministic pure retry decision (matches Python `decide_retry` with `jitter_ratio=0.0`).
    pub fn decide(&self, error: &str, attempt: usize, status_code: Option<u16>, retry_after: Option<f64>) -> RetryDecision {
        self.decide_with_jitter(error, attempt, status_code, retry_after, 0.0)
    }

    pub fn decide_with_jitter(&self, error: &str, attempt: usize, status_code: Option<u16>, retry_after: Option<f64>, jitter_unit: f64) -> RetryDecision {
        let failure = classify_failure(error, status_code, None);
        let retryable = matches!(failure, FailureClass::TransientNetwork | FailureClass::RateLimited
            | FailureClass::ExpiredUrl | FailureClass::ExpiredSession | FailureClass::InvalidContent
            | FailureClass::Authentication | FailureClass::Quota);
        let status = status_code.filter(|&s| s != 0).or_else(|| extract_embedded_http_status(error));
        let effective_max = if failure == FailureClass::RateLimited && status != Some(403) { 20.max(self.max_attempts) } else { 1.max(self.max_attempts) };
        if attempt >= effective_max || !retryable {
            return RetryDecision {
                failure, retry: false, refresh_session: false, switch_account: false, switch_candidate: false,
                delay_seconds: 0.0, reason: "failure is terminal or retry budget is exhausted".to_string(),
            };
        }
        let base = if self.base_delay_seconds > 0.0 && matches!(status, Some(521 | 522 | 523)) { self.base_delay_seconds.max(15.0) } else { self.base_delay_seconds };
        let mut delay = retry_after.unwrap_or_else(|| self.max_delay_seconds.min(base * 2_f64.powi(attempt.min(8) as i32)));
        if retry_after.is_none() && delay > 0.0 && self.jitter_ratio != 0.0 { delay *= 1.0 + jitter_unit * self.jitter_ratio; }
        RetryDecision {
            failure, retry: true,
            refresh_session: matches!(failure, FailureClass::ExpiredUrl | FailureClass::ExpiredSession) && self.refresh_expired_urls,
            switch_account: matches!(failure, FailureClass::Authentication | FailureClass::Quota) && self.switch_accounts,
            switch_candidate: matches!(failure, FailureClass::ExpiredUrl | FailureClass::ProviderRejected) && self.switch_candidates,
            delay_seconds: self.max_delay_seconds.min(delay.max(0.0)).max(0.0),
            reason: "retryable provider/network failure".to_string(),
        }
    }
}
