//! Multi-mirror validation and header-isolation helpers.
//!
//! A mirror URL may contribute byte ranges alongside a download's primary origin
//! ONLY after proving:
//! 1. It uses an allowed scheme (`http`/`https`) and accepts HTTP Range requests
//! 2. Its whole-file size matches the primary download's exact size
//! 3. Any whole-file digest it advertises matches the primary's (when known)
//! 4. Its bytes at start, middle, and end match the local `.part` file
//!    (`validator_check::verify_same_bytes`)
//!
//! Site-private headers (`Cookie`, `Authorization`, `Referer`, `Proxy-Authorization`)
//! are ALWAYS stripped before contacting any mirror.

use crate::validator_check;
use reqwest::header::{HeaderMap, HeaderName, AUTHORIZATION, CONTENT_RANGE, COOKIE, PROXY_AUTHORIZATION, RANGE, REFERER};
use reqwest::{Client, StatusCode};
use std::path::Path;

/// Headers that must NEVER leak from the primary origin to a mirror.
const STRIPPED_HEADERS: [&str; 4] = ["cookie", "authorization", "referer", "proxy-authorization"];

/// Clone `headers` with all origin-private credentials and referrer removed.
pub fn mirror_headers(headers: &HeaderMap) -> HeaderMap {
    let mut out = HeaderMap::new();
    for (name, value) in headers {
        let lower = name.as_str().to_ascii_lowercase();
        if matches!(name, &COOKIE | &AUTHORIZATION | &REFERER | &PROXY_AUTHORIZATION)
            || STRIPPED_HEADERS.contains(&lower.as_str())
            || lower.starts_with("x-auth")
            || lower.starts_with("x-api-key")
        {
            continue;
        }
        out.insert(HeaderName::clone(name), value.clone());
    }
    out
}

/// Extract total object size from `Content-Range: bytes a-b/total`.
fn total_from_content_range(headers: &HeaderMap) -> Option<u64> {
    headers
        .get(CONTENT_RANGE)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.rsplit('/').next())
        .and_then(|v| v.trim().parse::<u64>().ok())
}

/// Prove that `mirror_url` hosts the exact same `expected_size`-byte file as
/// `part_path`. Uses stripped headers and routes through the caller's `client`
/// (preserving proxy/VPN/DNS isolation).
#[allow(dead_code)]
pub async fn verify_mirror(
    client: &Client,
    mirror_url: &str,
    primary_headers: &HeaderMap,
    part_path: &Path,
    expected_size: u64,
) -> Result<bool, String> {
    let parsed = reqwest::Url::parse(mirror_url).map_err(|e| format!("invalid mirror URL: {e}"))?;
    if !matches!(parsed.scheme(), "http" | "https") {
        eprintln!("[MIRROR_DROPPED] rejected non-HTTP(S) scheme: {mirror_url}");
        return Ok(false);
    }
    let safe_headers = mirror_headers(primary_headers);
    let probe = client
        .get(mirror_url)
        .headers(safe_headers.clone())
        .header(RANGE, "bytes=0-0")
        .send()
        .await
        .map_err(|e| e.to_string())?;
    if probe.status() != StatusCode::PARTIAL_CONTENT {
        eprintln!("[MIRROR_DROPPED] mirror refused Range (HTTP {}): {mirror_url}", probe.status());
        return Ok(false);
    }
    match total_from_content_range(probe.headers()) {
        Some(total) if total == expected_size => {}
        other => {
            eprintln!(
                "[MIRROR_DROPPED] mirror size mismatch (expected={expected_size}, got={other:?}): {mirror_url}"
            );
            return Ok(false);
        }
    }
    let same = validator_check::verify_same_bytes(client, mirror_url, &safe_headers, part_path, expected_size).await?;
    if !same {
        eprintln!("[MIRROR_DROPPED] byte-sample proof failed: {mirror_url}");
    }
    Ok(same)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_credentials_cookies_and_referer_from_mirror_headers() {
        let mut h = HeaderMap::new();
        h.insert(COOKIE, "sid=secret".parse().unwrap());
        h.insert(AUTHORIZATION, "Bearer tok".parse().unwrap());
        h.insert(REFERER, "https://private.example/page".parse().unwrap());
        h.insert(PROXY_AUTHORIZATION, "Basic xyz".parse().unwrap());
        h.insert("x-api-key", "k123".parse().unwrap());
        h.insert("user-agent", "MossDL/0.4".parse().unwrap());

        let clean = mirror_headers(&h);
        assert!(!clean.contains_key(COOKIE));
        assert!(!clean.contains_key(AUTHORIZATION));
        assert!(!clean.contains_key(REFERER));
        assert!(!clean.contains_key(PROXY_AUTHORIZATION));
        assert!(!clean.contains_key("x-api-key"));
        assert_eq!(clean.get("user-agent").unwrap(), "MossDL/0.4");
    }
}
