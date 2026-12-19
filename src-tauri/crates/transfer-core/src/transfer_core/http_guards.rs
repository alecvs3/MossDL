//! HTTP protocol, validator, header-digest, domain, and filename guards.
//!
//! Covers edge cases surfaced in real-world CDN/filehost transfers:
//! - Trailing root-dot normalization (`example.com.` -> `example.com`)
//! - Coherent browser `Sec-Fetch-*` header fallback on HTTP 403
//! - Explicit-auth detection so 401 IP-family retries never touch credentialed requests
//! - Server-announced digest parsing (`Repr-Digest`, `Digest`, `Content-MD5`, `x-goog-hash`)
//!   distinguishing user/published hashes (hard fail) from server-announced hints (warn only)
//! - Unexpected `Content-Encoding` detection on binary file downloads
//! - Post-truncation Windows reserved DOS device-name and empty-stem filename guards

use crate::checksum::Algorithm;
use base64::{engine::general_purpose::STANDARD as BASE64, Engine as _};
use reqwest::header::{HeaderMap, HeaderName, HeaderValue, AUTHORIZATION, CONTENT_ENCODING};

/// Source authority of an expected whole-file digest.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DigestOrigin {
    /// Explicitly supplied by the user or hosting page — mismatch fails the download.
    Authoritative,
    /// Advertised in HTTP response headers (`Digest`, `Repr-Digest`, `Content-MD5`,
    /// `x-goog-hash`) — mismatch warns and keeps the file because CDNs sometimes
    /// report pre-encoding or stale stored digests.
    ServerAnnounced,
}

impl DigestOrigin {
    pub fn is_authoritative(self) -> bool {
        matches!(self, Self::Authoritative)
    }
}

/// Parsed digest hint extracted from HTTP headers.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ServerDigest {
    pub algorithm: Algorithm,
    pub hex: String,
    pub origin: DigestOrigin,
    pub header: &'static str,
}

/// Lowercase host and strip trailing DNS root dots (`example.com.` -> `example.com`).
pub fn normalize_domain(host: &str) -> String {
    host.trim().trim_end_matches('.').to_ascii_lowercase()
}

/// Add coherent browser navigation `Sec-Fetch-*` headers without overwriting
/// any header the caller or provider already specified.
/// Returns `true` if at least one header was added.
pub fn apply_sec_fetch_headers(headers: &mut HeaderMap) -> bool {
    const DEFAULTS: [(&str, &str); 4] = [
        ("sec-fetch-site", "cross-site"),
        ("sec-fetch-mode", "navigate"),
        ("sec-fetch-dest", "document"),
        ("sec-fetch-user", "?1"),
    ];
    let mut added = false;
    for (k, v) in DEFAULTS {
        let name = HeaderName::from_static(k);
        if !headers.contains_key(&name) {
            if let Ok(val) = HeaderValue::from_str(v) {
                headers.insert(name, val);
                added = true;
            }
        }
    }
    added
}

/// Returns `true` when the request carries explicit credentials (`Authorization`
/// header or `user:pass@` URL userinfo). Used to gate no-auth 401 IP-family retries
/// so genuine login challenges are never retried behind the user's back.
pub fn has_explicit_auth(url: &str, headers: &HeaderMap) -> bool {
    if headers.contains_key(AUTHORIZATION) {
        return true;
    }
    reqwest::Url::parse(url)
        .map(|u| !u.username().is_empty() || u.password().is_some())
        .unwrap_or(false)
}

/// Detect unexpected compressed `Content-Encoding` on a direct file download
/// (e.g., an S3/CloudFront object stored with `Content-Encoding: gzip`).
pub fn unexpected_content_encoding(headers: &HeaderMap) -> Option<String> {
    let raw = headers.get(CONTENT_ENCODING)?.to_str().ok()?.trim();
    if raw.is_empty() || raw.eq_ignore_ascii_case("identity") {
        return None;
    }
    let lowered = raw.to_ascii_lowercase();
    if ["gzip", "x-gzip", "deflate", "br", "zstd"]
        .iter()
        .any(|enc| lowered.split(',').any(|p| p.trim() == *enc))
    {
        return Some(lowered);
    }
    None
}

/// Parse server-announced whole-file digests from response headers.
pub fn parse_server_digests(headers: &HeaderMap) -> Vec<ServerDigest> {
    let mut out = Vec::new();
    // Content-MD5: base64-encoded 16-byte MD5.
    if let Some(val) = headers.get("content-md5").and_then(|v| v.to_str().ok()) {
        if let Some(hex) = decode_b64_hex(val.trim(), 16) {
            out.push(ServerDigest {
                algorithm: Algorithm::Md5,
                hex,
                origin: DigestOrigin::ServerAnnounced,
                header: "content-md5",
            });
        }
    }
    // RFC 9530 Repr-Digest: e.g. `sha-256=:base64:=, sha-512=:base64:=`
    if let Some(val) = headers.get("repr-digest").and_then(|v| v.to_str().ok()) {
        for part in val.split(',') {
            if let Some((algo_raw, rest)) = part.trim().split_once('=') {
                if let Some(algo) = Algorithm::parse(algo_raw) {
                    let b64 = rest.trim().trim_matches(':');
                    let expected_len = digest_byte_len(algo);
                    if let Some(hex) = decode_b64_hex(b64, expected_len) {
                        out.push(ServerDigest {
                            algorithm: algo,
                            hex,
                            origin: DigestOrigin::ServerAnnounced,
                            header: "repr-digest",
                        });
                    }
                }
            }
        }
    }
    // Legacy RFC 3230 Digest: e.g. `SHA-256=base64`
    if let Some(val) = headers.get("digest").and_then(|v| v.to_str().ok()) {
        for part in val.split(',') {
            if let Some((algo_raw, b64)) = part.trim().split_once('=') {
                if let Some(algo) = Algorithm::parse(algo_raw) {
                    let expected_len = digest_byte_len(algo);
                    if let Some(hex) = decode_b64_hex(b64.trim(), expected_len) {
                        out.push(ServerDigest {
                            algorithm: algo,
                            hex,
                            origin: DigestOrigin::ServerAnnounced,
                            header: "digest",
                        });
                    }
                }
            }
        }
    }
    // Google Cloud Storage `x-goog-hash: crc32c=..., md5=...`
    for header_val in headers.get_all("x-goog-hash") {
        if let Ok(val) = header_val.to_str() {
            for part in val.split(',') {
                if let Some((algo_raw, b64)) = part.trim().split_once('=') {
                    if algo_raw.trim().eq_ignore_ascii_case("md5") {
                        if let Some(hex) = decode_b64_hex(b64.trim(), 16) {
                            out.push(ServerDigest {
                                algorithm: Algorithm::Md5,
                                hex,
                                origin: DigestOrigin::ServerAnnounced,
                                header: "x-goog-hash",
                            });
                        }
                    }
                }
            }
        }
    }
    out
}

fn digest_byte_len(algo: Algorithm) -> usize {
    match algo {
        Algorithm::Sha256 => 32,
        Algorithm::Sha384 => 48,
        Algorithm::Sha512 => 64,
        Algorithm::Sha1 => 20,
        Algorithm::Md5 => 16,
        Algorithm::Crc32 => 4,
    }
}

fn decode_b64_hex(input: &str, expected_len: usize) -> Option<String> {
    let bytes = BASE64.decode(input.as_bytes()).ok()?;
    if bytes.len() != expected_len {
        return None;
    }
    let mut hex = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{b:02x}");
    }
    Some(hex)
}

/// Returns `true` if a filename component's base name (before the first `.`)
/// is a reserved Windows DOS device name.
pub fn is_windows_reserved_name(name: &str) -> bool {
    let base = name
        .split('.')
        .next()
        .unwrap_or("")
        .trim_end_matches(' ')
        .to_ascii_uppercase();
    matches!(
        base.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) || ((base.starts_with("COM") || base.starts_with("LPT"))
        && base.len() == 4
        && matches!(base.as_bytes()[3], b'1'..=b'9'))
}

/// Safely truncate a filename to at most `max_bytes` (UTF-8 char boundary safe),
/// preserving the extension, preventing empty/dot-only stems (`...foo.zip` -> `download.zip`),
/// stripping trailing dots/spaces, and escaping Windows reserved DOS device names
/// *after* truncation (`CON.extra.txt` -> `CON_.extra.txt`).
pub fn sanitize_truncated_filename(name: &str, max_bytes: usize) -> String {
    let cleaned = name.replace(['/', '\\', '\0'], "_");
    let cleaned = cleaned.trim().trim_end_matches(['.', ' ']);
    let (raw_stem, raw_ext) = match cleaned.rfind('.') {
        Some(idx) if idx > 0 && idx + 1 < cleaned.len() && (cleaned.len() - idx) <= 24 => {
            (&cleaned[..idx], &cleaned[idx..])
        }
        _ => (cleaned, ""),
    };
    let stem_clean = raw_stem.trim_end_matches(['.', ' ']);
    let stem_base = if stem_clean.is_empty() || stem_clean.chars().all(|c| c == '.') {
        "download"
    } else {
        stem_clean
    };
    let budget = max_bytes.saturating_sub(raw_ext.len()).max(1);
    let mut stem_end = budget.min(stem_base.len());
    while stem_end > 0 && !stem_base.is_char_boundary(stem_end) {
        stem_end -= 1;
    }
    let truncated_stem = stem_base[..stem_end].trim_end_matches(['.', ' ']);
    let mut candidate = if truncated_stem.is_empty() || truncated_stem.chars().all(|c| c == '.') {
        "download".to_string()
    } else {
        truncated_stem.to_string()
    };
    if is_windows_reserved_name(&candidate) {
        // Win32 checks the prefix BEFORE the first dot (`CON.extra.txt` is reserved).
        match candidate.find('.') {
            Some(dot) => candidate.insert(dot, '_'),
            None => candidate.push('_'),
        }
    }
    format!("{candidate}{raw_ext}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalize_domain_strips_trailing_root_dots() {
        assert_eq!(normalize_domain("Example.COM."), "example.com");
        assert_eq!(normalize_domain("  cdn.host.net...  "), "cdn.host.net");
        assert_eq!(normalize_domain("plain.org"), "plain.org");
    }

    #[test]
    fn sec_fetch_headers_fill_only_missing_entries() {
        let mut h = HeaderMap::new();
        h.insert("sec-fetch-site", "same-origin".parse().unwrap());
        assert!(apply_sec_fetch_headers(&mut h));
        assert_eq!(h.get("sec-fetch-site").unwrap(), "same-origin");
        assert_eq!(h.get("sec-fetch-mode").unwrap(), "navigate");
        assert_eq!(h.get("sec-fetch-dest").unwrap(), "document");
        assert_eq!(h.get("sec-fetch-user").unwrap(), "?1");
        assert!(!apply_sec_fetch_headers(&mut h));
    }

    #[test]
    fn explicit_auth_detects_headers_and_userinfo() {
        let mut h = HeaderMap::new();
        assert!(!has_explicit_auth("https://example.com/file.bin", &h));
        assert!(has_explicit_auth("https://alice:pw@example.com/file.bin", &h));
        assert!(has_explicit_auth("https://alice@example.com/file.bin", &h));
        h.insert(AUTHORIZATION, "Bearer tok".parse().unwrap());
        assert!(has_explicit_auth("https://example.com/file.bin", &h));
    }

    #[test]
    fn server_digests_parse_rfc9530_content_md5_and_goog_hash() {
        let md5_bytes = [0x01u8; 16];
        let sha_bytes = [0xab_u8; 32];
        let mut h = HeaderMap::new();
        h.insert("content-md5", BASE64.encode(md5_bytes).parse().unwrap());
        h.insert(
            "repr-digest",
            format!("sha-256=:{}:", BASE64.encode(sha_bytes)).parse().unwrap(),
        );
        h.insert(
            "x-goog-hash",
            format!("crc32c=AAAAAA==, md5={}", BASE64.encode(md5_bytes)).parse().unwrap(),
        );
        let parsed = parse_server_digests(&h);
        assert_eq!(parsed.len(), 3);
        assert!(parsed.iter().all(|d| !d.origin.is_authoritative()));
        assert!(DigestOrigin::Authoritative.is_authoritative());
        assert_eq!(parsed[0].algorithm, Algorithm::Md5);
        assert_eq!(parsed[0].hex, "01".repeat(16));
        assert_eq!(parsed[1].algorithm, Algorithm::Sha256);
        assert_eq!(parsed[1].hex, "ab".repeat(32));
        assert_eq!(parsed[2].header, "x-goog-hash");
    }

    #[test]
    fn unexpected_content_encoding_flags_compressed_streams() {
        let mut h = HeaderMap::new();
        assert_eq!(unexpected_content_encoding(&h), None);
        h.insert(CONTENT_ENCODING, "identity".parse().unwrap());
        assert_eq!(unexpected_content_encoding(&h), None);
        h.insert(CONTENT_ENCODING, "gzip".parse().unwrap());
        assert_eq!(unexpected_content_encoding(&h).as_deref(), Some("gzip"));
        h.insert(CONTENT_ENCODING, "br".parse().unwrap());
        assert_eq!(unexpected_content_encoding(&h).as_deref(), Some("br"));
    }

    #[test]
    fn sanitize_truncated_filename_guards_reserved_and_dot_stems() {
        assert_eq!(sanitize_truncated_filename("CON.extra.txt", 32), "CON_.extra.txt");
        assert_eq!(sanitize_truncated_filename("NUL", 16), "NUL_");
        assert_eq!(sanitize_truncated_filename("com1.bin", 16), "com1_.bin");
        assert_eq!(sanitize_truncated_filename("....zip", 32), "download.zip");
        // Truncating right into "CON" must still escape it.
        assert_eq!(sanitize_truncated_filename("CONaaaaaaaa.txt", 7), "CON_.txt");
        // UTF-8 safe truncation preserving extension.
        let long_utf8 = format!("{}.mp4", "é".repeat(20));
        let out = sanitize_truncated_filename(&long_utf8, 12);
        assert!(out.ends_with(".mp4"));
        assert!(out.len() <= 12);
    }
}
