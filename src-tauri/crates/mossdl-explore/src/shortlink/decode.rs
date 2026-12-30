//! Pure offline shortlink decoding (Tier 0 `DeepParamDecoder`), SSRF guards,
//! embedded shortlink catalog queries, and static HTML target extraction.

use std::collections::HashSet;
use std::net::IpAddr;
use std::sync::OnceLock;

use base64::Engine as _;
use regex::Regex;
use scraper::{Html, Selector};
use serde_json::Value;
use url::Url;

const CATALOG_JSON: &str = include_str!("../../../../../plugins/shortlink/catalog.json");

const KNOWN_PARAM_KEYS: &[&str] = &[
    "url", "dest", "destination", "target", "redirect", "redirect_url", "r", "u", "link",
    "go", "to", "v", "href", "out", "file", "download", "token", "payload",
];

const PROVIDER_HOSTS: &[&str] = &[
    "gofile.io", "api.gofile.io", "mega.nz", "transfer.it", "g.api.mega.co.nz",
];

const AD_RESOURCE_HOSTS: &[&str] = &[
    "adnxs.com", "doubleclick.net", "googlesyndication.com", "adtrafficquality.google",
    "imasdk.googleapis.com", "google-analytics.com", "googletagmanager.com", "prebid",
    "criteo.com", "rubiconproject.com", "pubmatic.com", "openx.net", "outbrain.com",
    "taboola.com", "adroll.com", "advertising.com",
];

const CDN_RESOURCE_HOSTS: &[&str] = &[
    "unpkg.com", "cdnjs.cloudflare.com", "cdn.jsdelivr.net", "fonts.googleapis.com",
    "fonts.gstatic.com",
];

pub struct ShortlinkCatalog {
    pub raw: Value,
    pub hosts: HashSet<String>,
    pub hosts_with_defs: HashSet<String>,
}

pub fn catalog() -> &'static ShortlinkCatalog {
    static CAT: OnceLock<ShortlinkCatalog> = OnceLock::new();
    CAT.get_or_init(|| {
        let raw: Value = serde_json::from_str(CATALOG_JSON)
            .unwrap_or_else(|_| serde_json::json!({ "version": 1, "entries": [] }));
        let mut hosts = HashSet::new();
        let mut hosts_with_defs = HashSet::new();
        if let Some(entries) = raw.get("entries").and_then(Value::as_array) {
            for e in entries {
                if let Some(h) = e.get("host").and_then(Value::as_str) {
                    let norm = normalize_host(h);
                    if !norm.is_empty() {
                        if e.get("definitions").and_then(Value::as_array).is_some_and(|d| !d.is_empty()) {
                            hosts_with_defs.insert(norm.clone());
                        }
                        hosts.insert(norm);
                    }
                }
            }
        }
        ShortlinkCatalog { raw, hosts, hosts_with_defs }
    })
}

pub fn normalize_host(host: &str) -> String {
    host.trim().to_ascii_lowercase().trim_start_matches("www.").to_string()
}

pub fn is_path_scoped_shortlink(url: &str) -> bool {
    let Ok(parsed) = Url::parse(url) else { return false };
    let host = normalize_host(parsed.host_str().unwrap_or(""));
    let path = parsed.path().to_ascii_lowercase();
    if host == "network-loop.com" && path == "/.safe/redirect.html" && parsed.query().unwrap_or("").contains("u=") {
        return true;
    }
    match host.as_str() {
        "youtube.com" => path == "/redirect" || path.starts_with("/redirect/"),
        "steamcommunity.com" => path == "/linkfilter" || path.starts_with("/linkfilter/"),
        _ => false,
    }
}

pub fn is_catalogued(url: &str) -> bool {
    let Ok(parsed) = Url::parse(url) else { return false };
    let host = normalize_host(parsed.host_str().unwrap_or(""));
    if PROVIDER_HOSTS.contains(&host.as_str()) {
        return false;
    }
    if matches!(host.as_str(), "youtube.com" | "steamcommunity.com") {
        return is_path_scoped_shortlink(url);
    }
    if is_path_scoped_shortlink(url) {
        return true;
    }
    catalog().hosts.contains(&host)
}

pub fn reads_like_page(url: &str) -> bool {
    let Ok(parsed) = Url::parse(url) else { return false };
    if parsed.query().is_some() || parsed.fragment().is_some() {
        return false;
    }
    let segments: Vec<&str> = parsed.path().split('/').filter(|s| !s.is_empty()).collect();
    if segments.is_empty() {
        return true;
    }
    let host = normalize_host(parsed.host_str().unwrap_or(""));
    if catalog().hosts_with_defs.contains(&host) {
        return false;
    }
    segments.last().is_some_and(|last| last.split('-').filter(|w| !w.is_empty()).count() >= 4)
}

fn is_loopback_host(host: Option<&str>) -> bool {
    let h = host.unwrap_or("").trim().to_ascii_lowercase();
    let h = h.trim_matches(|c| c == '[' || c == ']');
    if h == "localhost" {
        return true;
    }
    h.parse::<IpAddr>().is_ok_and(|ip| ip.is_loopback())
}

fn is_private_or_reserved(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => v4.is_private() || v4.is_link_local() || v4.is_unspecified() || v4.is_broadcast() || v4.is_documentation(),
        IpAddr::V6(v6) => v6.is_unspecified() || v6.is_multicast() || ((v6.segments()[0] & 0xfe00) == 0xfc00) || ((v6.segments()[0] & 0xffc0) == 0xfe80),
    }
}

/// Reject non-HTTP schemes, embedded credentials, Cloudflare utility endpoints, and SSRF private IPs.
/// Loopback -> loopback is allowed for local test harnesses; external -> loopback is blocked.
pub fn safe_url(raw: &str, source_url: &str) -> Option<String> {
    let mut val = raw.trim().trim_matches(|c| c == '\'' || c == '"').replace("&amp;", "&");
    if val.starts_with("//") {
        let scheme = Url::parse(source_url).ok().map(|u| u.scheme().to_string()).unwrap_or_else(|| "https".into());
        val = format!("{scheme}:{val}");
    }
    if !(val.starts_with("http://") || val.starts_with("https://")) {
        return None;
    }
    let parsed = Url::parse(&val).ok()?;
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return None;
    }
    let host = parsed.host_str()?;
    let path_lower = parsed.path().to_ascii_lowercase();
    if path_lower.starts_with("/cdn-cgi/") {
        return None;
    }
    let bare = host.trim_matches(|c| c == '[' || c == ']');
    if let Ok(ip) = bare.parse::<IpAddr>() {
        if ip.is_loopback() {
            let src_host = Url::parse(source_url).ok().and_then(|u| u.host_str().map(str::to_string));
            if !is_loopback_host(src_host.as_deref()) {
                return None;
            }
        } else if is_private_or_reserved(ip) {
            return None;
        }
    } else if bare.eq_ignore_ascii_case("localhost") {
        let src_host = Url::parse(source_url).ok().and_then(|u| u.host_str().map(str::to_string));
        if !is_loopback_host(src_host.as_deref()) {
            return None;
        }
    }
    Some(parsed.to_string())
}

pub fn is_resource_candidate(url: &str, source_url: &str) -> bool {
    let Ok(parsed) = Url::parse(url) else { return true };
    let path = parsed.path().to_ascii_lowercase();
    for ext in [".css", ".js", ".mjs", ".map", ".woff", ".woff2", ".ttf", ".ico"] {
        if path.ends_with(ext) {
            return true;
        }
    }
    let host = normalize_host(parsed.host_str().unwrap_or(""));
    if AD_RESOURCE_HOSTS.iter().any(|ad| host.contains(ad)) {
        return true;
    }
    let src_host = Url::parse(source_url).ok().and_then(|u| u.host_str().map(normalize_host)).unwrap_or_default();
    CDN_RESOURCE_HOSTS.contains(&host.as_str()) && host != src_host
}

fn rot13(s: &str) -> String {
    s.chars()
        .map(|c| match c {
            'a'..='m' | 'A'..='M' => ((c as u8) + 13) as char,
            'n'..='z' | 'N'..='Z' => ((c as u8) - 13) as char,
            _ => c,
        })
        .collect()
}

fn extract_json_url(decoded: &str) -> Option<String> {
    if !(decoded.starts_with('{') && decoded.ends_with('}')) {
        return None;
    }
    let v: Value = serde_json::from_str(decoded).ok()?;
    let obj = v.as_object()?;
    for k in ["url", "dest", "destination", "target", "link", "download"] {
        if let Some(s) = obj.get(k).and_then(Value::as_str) {
            if s.starts_with("http://") || s.starts_with("https://") {
                return Some(s.to_string());
            }
        }
    }
    None
}

fn try_b64_decode(token: &str) -> Option<String> {
    let pad = (4 - (token.len() % 4)) % 4;
    let padded = format!("{token}{}", "=".repeat(pad));
    let bytes = base64::engine::general_purpose::URL_SAFE
        .decode(&padded)
        .or_else(|_| base64::engine::general_purpose::STANDARD.decode(&padded))
        .ok()?;
    let s = String::from_utf8(bytes).ok()?;
    let t = s.trim();
    if t.starts_with("http://") || t.starts_with("https://") {
        return Some(t.to_string());
    }
    extract_json_url(t)
}

pub fn try_decode_token(token: &str) -> Option<String> {
    let tok = token.trim();
    if tok.is_empty() {
        return None;
    }
    let clean = tok.replace("&amp;", "&");
    if clean.starts_with("http://") || clean.starts_with("https://") {
        return Some(clean);
    }
    if let Some(u) = try_b64_decode(tok) {
        return Some(u);
    }
    let rev: String = tok.chars().rev().collect();
    if let Some(u) = try_b64_decode(&rev) {
        return Some(u);
    }
    if tok.len() > 14 && tok.len() % 2 == 0 && tok.bytes().all(|b| b.is_ascii_hexdigit()) {
        let mut bytes = Vec::with_capacity(tok.len() / 2);
        for chunk in tok.as_bytes().chunks(2) {
            if let Ok(b) = u8::from_str_radix(std::str::from_utf8(chunk).unwrap_or(""), 16) {
                bytes.push(b);
            }
        }
        if let Ok(s) = String::from_utf8(bytes) {
            let t = s.trim();
            if t.starts_with("http://") || t.starts_with("https://") {
                return Some(t.to_string());
            }
        }
    }
    let r13 = rot13(tok);
    if r13.starts_with("http://") || r13.starts_with("https://") {
        return Some(r13);
    }
    None
}

/// Tier 0: Offline high-speed query/path/encoding parameter unpacker.
pub fn deep_param_decode(url: &str) -> Option<String> {
    let clean = url.trim();
    let parsed = Url::parse(clean).ok()?;
    let frag = parsed.fragment().map(str::to_string);
    let attach_frag = |mut u: String| -> String {
        if let Some(f) = &frag {
            if !u.contains('#') {
                u.push('#');
                u.push_str(f);
            }
        }
        u
    };

    for (k, v) in parsed.query_pairs() {
        let kl = k.to_ascii_lowercase();
        if KNOWN_PARAM_KEYS.contains(&kl.as_str()) {
            if let Some(unpacked) = try_decode_token(&v) {
                let with_frag = attach_frag(unpacked);
                if with_frag != clean {
                    if let Some(safe) = safe_url(&with_frag, clean) {
                        return Some(safe);
                    }
                }
            }
        }
    }

    let path = parsed.path();
    let path_lower = path.to_ascii_lowercase();
    for prefix in ["/go/", "/link/", "/out/", "/jump/", "/external/", "/redirect/"] {
        if let Some(idx) = path_lower.find(prefix) {
            let candidate = path[idx + prefix.len()..].trim();
            if candidate.starts_with("http://") || candidate.starts_with("https://") {
                if let Some(safe) = safe_url(&attach_frag(candidate.to_string()), clean) {
                    return Some(safe);
                }
            }
            if let Some(unpacked) = try_decode_token(candidate) {
                let with_frag = attach_frag(unpacked);
                if with_frag != clean {
                    if let Some(safe) = safe_url(&with_frag, clean) {
                        return Some(safe);
                    }
                }
            }
        }
    }
    None
}

/// Tier 1 offline URL rewrites (Network-Loop -> AdShrink, Ouo -> xreallcygo).
pub fn specialized_rewrite(url: &str) -> Option<String> {
    static SHRINK_RE: OnceLock<Regex> = OnceLock::new();
    static OUO_RE: OnceLock<Regex> = OnceLock::new();
    let shrink_re = SHRINK_RE.get_or_init(|| Regex::new(r"shrink-service\.it/btn/([A-Za-z0-9_-]+)").unwrap());
    if let Some(cap) = shrink_re.captures(url) {
        return Some(format!("https://adshnk.com/{}", &cap[1]));
    }
    let ouo_re = OUO_RE.get_or_init(|| Regex::new(r"ouo\.(?:io|press)/([A-Za-z0-9_-]+)").unwrap());
    if !url.starts_with("https://ouo.io/xreallcygo") {
        if let Some(cap) = ouo_re.captures(url) {
            let slug = &cap[1];
            if !matches!(slug, "go" | "fbc" | "qs") {
                return Some(format!("https://ouo.io/xreallcygo/{slug}"));
            }
        }
    }
    None
}

/// Extract static redirect/link targets from HTML (meta refresh, anchors, forms, data-url, scripts).
pub fn extract_static_targets(source_url: &str, html_body: &str, limit: usize) -> Vec<String> {
    static META_URL_RE: OnceLock<Regex> = OnceLock::new();
    static SCRIPT_URL_RE: OnceLock<Regex> = OnceLock::new();
    let meta_re = META_URL_RE.get_or_init(|| Regex::new(r"(?i)url\s*=\s*(.+)$").unwrap());
    let script_re = SCRIPT_URL_RE.get_or_init(|| {
        Regex::new(r#"(?i)(?:url|target|dest(?:ination)?|redirect(?:_url)?|download(?:Url|_url)?|link)\s*[:=]\s*['"]([^'"]+)['"]"#).unwrap()
    });

    let base = Url::parse(source_url).ok();
    let doc = Html::parse_document(html_body);
    let mut raw_values: Vec<String> = Vec::new();

    if let Ok(sel) = Selector::parse("meta[http-equiv]") {
        for el in doc.select(&sel) {
            if el.value().attr("http-equiv").is_some_and(|v| v.eq_ignore_ascii_case("refresh")) {
                if let Some(content) = el.value().attr("content") {
                    if let Some(cap) = meta_re.captures(content) {
                        raw_values.push(cap[1].trim().trim_matches(|c| c == '\'' || c == '"').to_string());
                    }
                }
            }
        }
    }
    if let Ok(sel) = Selector::parse("a[href], area[href], form[action], [data-url], [data-link], [data-target], [data-redirect], [data-download-url]") {
        for el in doc.select(&sel) {
            for attr in ["href", "action", "data-url", "data-link", "data-target", "data-redirect", "data-download-url"] {
                if let Some(v) = el.value().attr(attr) {
                    if !v.trim().is_empty() {
                        raw_values.push(v.trim().to_string());
                    }
                }
            }
        }
    }
    if let Ok(sel) = Selector::parse("script") {
        for el in doc.select(&sel) {
            let txt: String = el.text().collect();
            for cap in script_re.captures_iter(&txt) {
                raw_values.push(cap[1].to_string());
            }
        }
    }

    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for val in raw_values {
        let resolved = if val.starts_with("http://") || val.starts_with("https://") || val.starts_with("//") {
            val.clone()
        } else if let Some(b) = &base {
            b.join(&val).map(|u| u.to_string()).unwrap_or_else(|_| val.clone())
        } else {
            val.clone()
        };
        let mut cands = vec![resolved];
        if let Some(dec) = try_decode_token(&val) {
            cands.push(dec);
        }
        for c in cands {
            if let Some(safe) = safe_url(&c, source_url) {
                if safe != source_url && !is_resource_candidate(&safe, source_url) && seen.insert(safe.clone()) {
                    out.push(safe);
                    if out.len() >= limit {
                        return out;
                    }
                }
            }
        }
    }
    out
}

/// BlueMediaFiles half-split stride token decoder (from `shortlink_rules.py`).
pub fn decode_bluemediafiles(html_body: &str, page_url: &str) -> Option<String> {
    if html_body.is_empty() {
        return None;
    }
    let host = Url::parse(page_url).ok().and_then(|u| u.host_str().map(str::to_ascii_lowercase)).unwrap_or_default();
    if !(host.contains("bluemediafile") || html_body.contains("get-url.php") || html_body.contains("Goroi_n_Create_Button")) {
        return None;
    }
    static GOROI_RE: OnceLock<Regex> = OnceLock::new();
    static LONG_TOK_RE: OnceLock<Regex> = OnceLock::new();
    let goroi_re = GOROI_RE.get_or_init(|| Regex::new(r#"Goroi_n_Create_Button\(['"]([A-Za-z0-9+/=_-]{40,})['"]\)"#).unwrap());
    let long_re = LONG_TOK_RE.get_or_init(|| Regex::new(r#"['"]([A-Za-z0-9+/=_-]{80,})['"]"#).unwrap());

    let mut tokens: Vec<String> = Vec::new();
    if let Some(c) = goroi_re.captures(html_body) {
        tokens.push(c[1].to_string());
    }
    for c in long_re.captures_iter(html_body) {
        let t = c[1].to_string();
        if !tokens.contains(&t) {
            tokens.push(t);
        }
    }
    let base = Url::parse(page_url).ok()?;
    for tok in tokens {
        let bytes = tok.as_bytes();
        let half = bytes.len() / 2;
        if half < 5 {
            continue;
        }
        let mut out = String::new();
        let mut idx = (half - 5) as isize;
        while idx >= 0 {
            out.push(bytes[idx as usize] as char);
            idx -= 2;
        }
        let mut j = half + 4;
        while j < bytes.len() {
            out.push(bytes[j] as char);
            j += 2;
        }
        if let Ok(raw) = base64::engine::general_purpose::STANDARD.decode(&out) {
            let s = String::from_utf8_lossy(&raw);
            if s.contains("get-url.php") || s.starts_with("http") {
                if let Ok(joined) = base.join(s.trim()) {
                    if let Some(safe) = safe_url(joined.as_str(), page_url) {
                        return Some(safe);
                    }
                }
            }
        }
    }
    None
}
