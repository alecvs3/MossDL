//! Exact Rust port of `engine/download_key.py::download_key`.

use mossdl_file_types::is_file_link;
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::net::IpAddr;
use url::Url;

use super::url_cleanup::strip_tracking_params;

fn sha256_hex(input: &str) -> String {
    let mut h = Sha256::new();
    h.update(input.as_bytes());
    let out = h.finalize();
    out.iter().map(|b| format!("{b:02x}")).collect()
}

fn default_port(scheme: &str) -> Option<u16> {
    match scheme {
        "http" => Some(80),
        "https" => Some(443),
        "ftp" => Some(21),
        _ => None,
    }
}

fn is_word_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_'
}

fn is_hex_lower(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn is_base36_lower(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'z'))
}

fn file_id(url: &str) -> Option<String> {
    let parsed = Url::parse(url).ok()?;
    let scheme = parsed.scheme().to_ascii_lowercase();
    if scheme != "http" && scheme != "https" {
        return None;
    }
    if !matches!(parsed.port(), None | Some(80) | Some(443)) {
        return None;
    }
    let host_raw = parsed.host_str()?.to_ascii_lowercase();
    let host = host_raw.strip_prefix("www.").unwrap_or(&host_raw);
    let fields: HashMap<String, String> = parsed.query_pairs().into_owned().collect();
    if fields.contains_key("list") {
        return None;
    }
    let path = parsed.path();
    let trimmed = path.trim_end_matches('/');

    // Path-based file IDs
    if host == "pixeldrain.com" {
        if let Some(id) = trimmed.strip_prefix("/u/").or_else(|| trimmed.strip_prefix("/api/file/")) {
            if !id.is_empty() && !id.contains('/') && id.chars().all(is_word_char) {
                return Some(format!("pixeldrain:{id}"));
            }
        }
    } else if matches!(host, "rapidgator.net" | "rg.to") {
        if let Some(rest) = path.strip_prefix("/file/") {
            let mut segs = rest.split('/');
            if let (Some(id), seg2, None) = (segs.next(), segs.next(), segs.next()) {
                let valid_tail = seg2.is_none() || seg2.is_some();
                if valid_tail && ((id.len() == 32 && is_hex_lower(id)) || (!id.is_empty() && id.bytes().all(|b| b.is_ascii_digit()))) {
                    return Some(format!("rapidgator:{id}"));
                }
            }
        }
    } else if matches!(host, "nitroflare.com" | "nitro.download") {
        if let Some(rest) = path.strip_prefix("/view/") {
            let mut segs = rest.split('/');
            if let (Some(id), _, None) = (segs.next(), segs.next(), segs.next()) {
                if !id.is_empty() && id.chars().all(is_word_char) {
                    return Some(format!("nitroflare:{id}"));
                }
            }
        }
    } else if matches!(host, "ddownload.com" | "ddl.to") {
        if let Some(rest) = path.strip_prefix('/') {
            let mut segs = rest.split('/');
            if let (Some(id), _, None) = (segs.next(), segs.next(), segs.next()) {
                if id.len() == 12 && is_base36_lower(id) {
                    return Some(format!("ddownload:{id}"));
                }
            }
        }
    } else if host == "mediafire.com" {
        if let Some(rest) = path.strip_prefix("/file/") {
            let segs: Vec<&str> = rest.split('/').collect();
            if (1..=3).contains(&segs.len()) && !segs[0].is_empty() && segs[0].chars().all(is_word_char) {
                return Some(format!("mediafire:{}", segs[0]));
            }
        }
    } else if host == "drive.google.com" {
        if let Some(rest) = trimmed.strip_prefix("/file/d/") {
            let segs: Vec<&str> = rest.split('/').collect();
            let valid_id = !segs[0].is_empty() && segs[0].chars().all(|c| is_word_char(c) || c == '-');
            let valid_tail = segs.len() == 1 || (segs.len() == 2 && matches!(segs[1], "view" | "preview" | "edit"));
            if valid_id && valid_tail {
                return Some(format!("google-drive:{}", segs[0]));
            }
        }
    } else if matches!(host, "youtube.com" | "m.youtube.com" | "music.youtube.com") {
        for prefix in ["/shorts/", "/live/", "/embed/"] {
            if let Some(id) = trimmed.strip_prefix(prefix) {
                if id.len() == 11 && id.chars().all(|c| is_word_char(c) || c == '-') {
                    return Some(format!("youtube:{id}"));
                }
            }
        }
    } else if host == "youtu.be" {
        if let Some(id) = trimmed.strip_prefix('/') {
            if id.len() == 11 && id.chars().all(|c| is_word_char(c) || c == '-') {
                return Some(format!("youtube:{id}"));
            }
        }
    }

    // Query-based file IDs
    if matches!(host, "youtube.com" | "m.youtube.com" | "music.youtube.com") && path == "/watch" {
        if let Some(v) = fields.get("v").filter(|s| !s.is_empty()) {
            return Some(format!("youtube:{v}"));
        }
    }
    if host == "drive.google.com" && matches!(path, "/uc" | "/open") {
        if let Some(id) = fields.get("id").filter(|s| !s.is_empty()) {
            return Some(format!("google-drive:{id}"));
        }
    }
    if host == "drive.usercontent.google.com" && path == "/download" {
        if let Some(id) = fields.get("id").filter(|s| !s.is_empty()) {
            return Some(format!("google-drive:{id}"));
        }
    }
    None
}

fn is_public_name(host: &str) -> bool {
    let stripped = host.trim_matches(|c| c == '[' || c == ']');
    if stripped.parse::<IpAddr>().is_ok() {
        return false;
    }
    host.contains('.')
}

fn lasting_query(query: &str) -> String {
    if query.is_empty() {
        return String::new();
    }
    let fields: Vec<&str> = query.split('&').collect();
    let names: Vec<String> = fields
        .iter()
        .map(|f| f.split_once('=').map_or(*f, |(k, _)| k).to_ascii_lowercase())
        .collect();

    let kept: Vec<&str> = if names.iter().any(|n| n == "x-amz-signature") {
        fields.iter().zip(&names).filter(|(_, n)| !n.starts_with("x-amz-")).map(|(f, _)| *f).collect()
    } else if names.iter().any(|n| n == "x-goog-signature") {
        fields.iter().zip(&names).filter(|(_, n)| !n.starts_with("x-goog-")).map(|(f, _)| *f).collect()
    } else if names.iter().any(|n| n == "expires")
        && names.iter().any(|n| n == "signature")
        && names.iter().any(|n| n == "key-pair-id")
    {
        fields
            .iter()
            .zip(&names)
            .filter(|(_, n)| !matches!(n.as_str(), "expires" | "signature" | "key-pair-id"))
            .map(|(f, _)| *f)
            .collect()
    } else {
        fields
    };
    kept.join("&")
}

fn only_a_place_in_the_page(url: &str, fragment: &str) -> bool {
    if fragment.is_empty() {
        return true;
    }
    let base = url.split_once('#').map_or(url, |(b, _)| b);
    if is_file_link(base) {
        return true;
    }
    (1..=15).contains(&fragment.len()) && fragment.bytes().all(|b| b.is_ascii_alphabetic())
}

fn canonical_address(raw: &str) -> String {
    let cleaned = strip_tracking_params(raw.trim());
    let Ok(parsed) = Url::parse(&cleaned) else {
        return cleaned;
    };
    let mut scheme = parsed.scheme().to_ascii_lowercase();
    let mut host = parsed.host_str().unwrap_or("").to_ascii_lowercase();
    let mut port = parsed.port();
    if port == default_port(&scheme) {
        port = None;
    }
    if is_public_name(&host) {
        host = host.strip_prefix("www.").unwrap_or(&host).to_string();
        if scheme == "http" && port.is_none() {
            scheme = "https".to_string();
        }
    }
    let raw_path = parsed.path();
    let path = raw_path.strip_suffix('/').unwrap_or(raw_path);
    let query = lasting_query(parsed.query().unwrap_or(""));
    let frag = parsed.fragment().unwrap_or("");
    let frag_str = if only_a_place_in_the_page(&cleaned, frag) {
        String::new()
    } else {
        format!("#{frag}")
    };
    let port_str = port.map_or_else(String::new, |p| format!(":{p}"));
    format!("{scheme}://{host}{port_str}{path}?{query}{frag_str}")
}

/// Deterministic SHA-256 download identity key matching `engine/download_key.py`.
pub fn download_key(url: &str) -> String {
    let canonical = file_id(url).unwrap_or_else(|| canonical_address(url));
    sha256_hex(&canonical)
}
