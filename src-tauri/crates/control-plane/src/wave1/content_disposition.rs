//! Exact Rust port of `engine/content_disposition.py::filename_from_disposition`
//! (RFC 6266 / RFC 8187).

use std::collections::HashMap;

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn percent_decode_bytes(s: &str) -> Vec<u8> {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(hi), Some(lo)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                out.push((hi << 4) | lo);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    out
}

fn has_percent_escape(s: &str) -> bool {
    let b = s.as_bytes();
    b.windows(3)
        .any(|w| w[0] == b'%' && hex_val(w[1]).is_some() && hex_val(w[2]).is_some())
}

fn unquote(raw: &str) -> String {
    let value = raw.trim();
    if value.len() >= 2 && value.starts_with('"') && value.ends_with('"') {
        let inner = &value[1..value.len() - 1];
        let mut out = String::with_capacity(inner.len());
        let mut chars = inner.chars().peekable();
        while let Some(c) = chars.next() {
            if c == '\\' {
                if let Some(&next) = chars.peek() {
                    if next == '"' || next == '\\' {
                        out.push(next);
                        chars.next();
                        continue;
                    }
                }
            }
            out.push(c);
        }
        out
    } else {
        value.trim_matches(|c| c == '"' || c == '\'').to_string()
    }
}

fn parse_params(header: &str) -> HashMap<String, String> {
    let mut params = HashMap::new();
    let bytes = header.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        // Skip delimiters and whitespace
        while i < bytes.len() && (bytes[i] == b';' || bytes[i].is_ascii_whitespace()) {
            i += 1;
        }
        let key_start = i;
        while i < bytes.len() && bytes[i] != b'=' && bytes[i] != b';' {
            i += 1;
        }
        let key = header[key_start..i].trim().to_ascii_lowercase();
        if i >= bytes.len() || bytes[i] != b'=' {
            continue;
        }
        i += 1; // skip '='
        while i < bytes.len() && bytes[i].is_ascii_whitespace() {
            i += 1;
        }
        let val_start = i;
        if i < bytes.len() && bytes[i] == b'"' {
            i += 1;
            while i < bytes.len() {
                if bytes[i] == b'\\' && i + 1 < bytes.len() {
                    i += 2;
                    continue;
                }
                if bytes[i] == b'"' {
                    i += 1;
                    break;
                }
                i += 1;
            }
        } else {
            while i < bytes.len() && bytes[i] != b';' {
                i += 1;
            }
        }
        if !key.is_empty() {
            params.insert(key, unquote(&header[val_start..i]));
        }
    }
    params
}

fn decode_latin1(bytes: &[u8]) -> String {
    bytes.iter().map(|&b| char::from(b)).collect()
}

fn decode_extended(value: &str) -> String {
    let parts: Vec<&str> = value.splitn(3, '\'').collect();
    if parts.len() != 3 {
        let raw = percent_decode_bytes(value);
        return String::from_utf8_lossy(&raw).into_owned();
    }
    let charset = parts[0].trim().to_ascii_lowercase();
    let cleaned = unquote(parts[2]);
    let raw = percent_decode_bytes(&cleaned);
    if charset.is_empty() || charset == "utf-8" || charset == "utf8" {
        if let Ok(s) = String::from_utf8(raw.clone()) {
            return s;
        }
        return decode_latin1(&raw);
    }
    if matches!(charset.as_str(), "latin-1" | "latin1" | "iso-8859-1" | "iso8859-1") {
        return decode_latin1(&raw);
    }
    String::from_utf8(raw.clone()).unwrap_or_else(|_| decode_latin1(&raw))
}

fn decode_plain(value: &str) -> String {
    // Re-decode Latin-1-wrapped UTF-8 when all codepoints are <= 0xFF
    let mut s = value.to_string();
    if s.chars().all(|c| (c as u32) <= 0xFF) {
        let bytes: Vec<u8> = s.chars().map(|c| c as u8).collect();
        if let Ok(utf8) = String::from_utf8(bytes) {
            s = utf8;
        }
    }
    if has_percent_escape(&s) {
        let raw = percent_decode_bytes(&s);
        String::from_utf8_lossy(&raw).into_owned()
    } else {
        s
    }
}

/// Extract filename from a `Content-Disposition` header (`filename*` wins over
/// `filename`; any directory component is stripped).
pub fn filename_from_disposition(header: Option<&str>) -> Option<String> {
    let header = header?;
    let params = parse_params(header);
    for (key, is_ext) in [("filename*", true), ("filename", false)] {
        if let Some(val) = params.get(key) {
            if val.is_empty() {
                continue;
            }
            let decoded = if is_ext { decode_extended(val) } else { decode_plain(val) };
            let leaf = decoded.rsplit(['/', '\\']).next().unwrap_or("").trim();
            if !leaf.is_empty() && leaf != "." && leaf != ".." {
                return Some(leaf.to_string());
            }
        }
    }
    None
}
