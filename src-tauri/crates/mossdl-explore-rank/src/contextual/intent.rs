//! Narrow intent helpers and hard utility/navigation classifiers.
//! Exact ports of `engine/explore_intent.py`, `is_cloudflare_utility_url`, and `is_locker_navigation`.

use std::collections::BTreeMap;
use std::sync::OnceLock;

use regex::Regex;
use url::Url;

use crate::dom_tools::extract_host;

pub const CODE_HOSTS: &[&str] = &["github.com", "gitlab.com", "codeberg.org"];

pub fn on_code_host(host: &str) -> bool {
    let h = host.to_ascii_lowercase();
    CODE_HOSTS
        .iter()
        .any(|c| h == *c || h.ends_with(&format!(".{c}")))
}

pub fn is_cloudflare_utility_url(url: &str) -> bool {
    if url.is_empty() {
        return false;
    }
    let Ok(parsed) = Url::parse(url) else {
        return false;
    };
    let host = parsed
        .host_str()
        .unwrap_or("")
        .to_ascii_lowercase();
    let host = host.trim_end_matches('.');
    if host == "dash.cloudflare.com" || host.ends_with(".dash.cloudflare.com") {
        return true;
    }
    if parsed.path().to_ascii_lowercase().starts_with("/cdn-cgi/") {
        return true;
    }
    for (k, v) in parsed.query_pairs() {
        if k.eq_ignore_ascii_case("utm_source") && v.eq_ignore_ascii_case("email_protection") {
            return true;
        }
    }
    false
}

pub fn is_locker_navigation(url: &str) -> bool {
    static NAV_PATH: OnceLock<Regex> = OnceLock::new();
    if url.is_empty() {
        return false;
    }
    let Ok(parsed) = Url::parse(url) else {
        return false;
    };
    let host = extract_host(url);
    if !crate::dom_tools::is_storage_host(&host) {
        return false;
    }
    let path = parsed.path().to_ascii_lowercase();
    let re = NAV_PATH.get_or_init(|| {
        Regex::new(r"^/(?:$|index\.html?$|premium|upgrade|pricing|login|signin|register|signup|contact|dmca|terms|privacy|abuse|faq|help|affiliate|earn|money|upload|my-?files|dashboard|account)(?:/|$)")
            .expect("locker nav regex")
    });
    re.is_match(&path) && parsed.query().is_none() && parsed.fragment().is_none()
}

pub fn free_download_button(tag: &str, text: &str, classes: &[String]) -> bool {
    static FREE_RE: OnceLock<Regex> = OnceLock::new();
    if !tag.eq_ignore_ascii_case("button") {
        return false;
    }
    if classes.iter().any(|c| {
        let low = c.to_ascii_lowercase();
        matches!(low.as_str(), "locked" | "disabled" | "premium")
    }) {
        return false;
    }
    if !classes
        .iter()
        .any(|c| c.to_ascii_lowercase().contains("download"))
    {
        return false;
    }
    let re = FREE_RE.get_or_init(|| {
        Regex::new(r"(?i)^\s*free\s+downloads?(?:\s+(?:standard|normal|slow)\s+speed)?\s*$")
            .expect("free dl regex")
    });
    re.is_match(text)
}

pub fn creator_post(url: &str, label: &str) -> bool {
    static PATH_RE: OnceLock<Regex> = OnceLock::new();
    static LABEL_RE: OnceLock<Regex> = OnceLock::new();
    if extract_host(url) != "patreon.com" {
        return false;
    }
    let Ok(parsed) = Url::parse(url) else {
        return false;
    };
    let p_re = PATH_RE.get_or_init(|| Regex::new(r"^/posts/[\w-]*\d+/?$").unwrap());
    let l_re = LABEL_RE
        .get_or_init(|| Regex::new(r"(?i)^download\s*[-–:]\s*free$|^free download$").unwrap());
    p_re.is_match(parsed.path()) && l_re.is_match(label.trim())
}

pub fn release_child(source_url: &str, target_url: &str, label: &str) -> bool {
    static VER_RE: OnceLock<Regex> = OnceLock::new();
    static SKIP_RE: OnceLock<Regex> = OnceLock::new();
    let ver = VER_RE.get_or_init(|| Regex::new(r"\b\d+\.\d+(?:\.\d+)*\b").unwrap());
    let skip = SKIP_RE.get_or_init(|| Regex::new(r"(?i)\b(?:comments?|reviews?|screenshots?)\b").unwrap());
    if !ver.is_match(label) || skip.is_match(label) {
        return false;
    }
    let (Ok(src), Ok(dst)) = (Url::parse(source_url), Url::parse(target_url)) else {
        return false;
    };
    let parent = src.path().trim_end_matches('/');
    let parent_low = parent.to_ascii_lowercase();
    if !(parent_low.ends_with("/downloads") || parent_low.ends_with("/releases")) {
        return false;
    }
    if src.host_str() != dst.host_str() || !matches!(dst.scheme(), "http" | "https") {
        return false;
    }
    let dst_path = dst.path().trim_end_matches('/');
    let dst_parent = dst_path.rsplit_once('/').map(|(p, _)| p).unwrap_or("");
    dst_parent == parent
}

pub fn post_attachment(
    source: &str,
    target: &str,
    attrs: &BTreeMap<String, String>,
    label: &str,
) -> bool {
    static EXT_RE: OnceLock<Regex> = OnceLock::new();
    if attrs.get("data-tag").map(String::as_str) != Some("post-attachment-link") {
        return false;
    }
    let ext = EXT_RE.get_or_init(|| Regex::new(r"\.\w{2,10}$").unwrap());
    if !ext.is_match(label) {
        return false;
    }
    let (Ok(src), Ok(dst)) = (Url::parse(source), Url::parse(target)) else {
        return false;
    };
    matches!(dst.scheme(), "http" | "https")
        && src.host_str() == dst.host_str()
        && dst.path() == "/file"
}

pub fn creator_shop(url: &str) -> bool {
    if extract_host(url) != "ko-fi.com" {
        return false;
    }
    Url::parse(url)
        .ok()
        .map(|u| u.path().trim_end_matches('/').ends_with("/shop"))
        .unwrap_or(false)
}
