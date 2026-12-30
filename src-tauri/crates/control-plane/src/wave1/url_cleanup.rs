//! Exact Rust port of `engine/url_cleanup.py::strip_tracking_params`.

use url::Url;

const TRACKERS: &[&str] = &[
    "utm_source", "utm_medium", "utm_campaign", "utm_id", "utm_term", "utm_content",
    "utm_source_platform", "utm_creative_format", "utm_marketing_tactic",
    "fbclid", "gclid", "dclid", "yclid", "msclkid", "ttclid", "twclid",
    "gbraid", "wbraid", "mc_cid", "mc_eid", "_hsenc", "_hsmi",
];

const ACCESS_KEYS: &[&str] = &[
    "sig", "signature", "token", "auth", "authorization", "access_token",
    "expires", "expiry", "policy", "key-pair-id", "hmac", "hash", "jwt",
    "hdnea", "hdnts", "awsaccesskeyid", "googleaccessid",
];

fn unquote_plus_lossy(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'+' => {
                out.push(b' ');
                i += 1;
            }
            b'%' if i + 2 < bytes.len() => {
                if let (Some(hi), Some(lo)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                    out.push((hi << 4) | lo);
                    i += 3;
                    continue;
                }
                out.push(b'%');
                i += 1;
            }
            b => {
                out.push(b);
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

/// Remove recognized attribution fields from incoming HTTP links while
/// preserving signed URLs untouched.
pub fn strip_tracking_params(url: &str) -> String {
    let (before_fragment, fragment_with_sep) = match url.find('#') {
        Some(idx) => (&url[..idx], &url[idx..]),
        None => (url, ""),
    };
    let (base, query) = match before_fragment.find('?') {
        Some(idx) => (&before_fragment[..idx], &before_fragment[idx + 1..]),
        None => return url.to_string(),
    };
    if query.is_empty() {
        return url.to_string();
    }
    let lower_base = base.to_ascii_lowercase();
    if !lower_base.starts_with("http://") && !lower_base.starts_with("https://") {
        return url.to_string();
    }
    let Ok(parsed) = Url::parse(base) else {
        return url.to_string();
    };
    let Some(host) = parsed.host_str().map(str::to_ascii_lowercase) else {
        return url.to_string();
    };

    let fields: Vec<&str> = query.split('&').collect();
    let names: Vec<String> = fields
        .iter()
        .map(|f| {
            let key = f.split_once('=').map_or(*f, |(k, _)| k);
            unquote_plus_lossy(key).to_lowercase()
        })
        .collect();

    if names.iter().any(|n| {
        ACCESS_KEYS.contains(&n.as_str())
            || n.starts_with("x-amz-")
            || n.starts_with("x-goog-")
            || n.starts_with("__cf_chl_")
    }) {
        return url.to_string();
    }

    let is_yt = matches!(
        host.as_str(),
        "www.youtube.com" | "youtube.com" | "m.youtube.com" | "music.youtube.com" | "youtu.be"
    );
    let is_ig = matches!(host.as_str(), "instagram.com" | "www.instagram.com");

    let retained: Vec<&str> = fields
        .iter()
        .zip(names.iter())
        .filter(|(_, name)| {
            let s = name.as_str();
            if TRACKERS.contains(&s) {
                return false;
            }
            if is_yt && s == "si" {
                return false;
            }
            if is_ig && matches!(s, "igshid" | "igsh") {
                return false;
            }
            true
        })
        .map(|(f, _)| *f)
        .collect();

    if retained.len() == fields.len() {
        return url.to_string();
    }
    if retained.is_empty() {
        format!("{base}{fragment_with_sep}")
    } else {
        format!("{base}?{}{fragment_with_sep}", retained.join("&"))
    }
}
