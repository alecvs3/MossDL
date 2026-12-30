//! Links in a piece of text, as `engine/linkgrabber.py::extract_urls` finds them.

use crate::wave1::url_cleanup::strip_tracking_params;
use regex::Regex;
use std::collections::HashSet;
use std::sync::OnceLock;
use url::Url;

/// Top-level domains that are also file extensions: `setup.zip` is a file, `setup.zip/x` a link.
const EXTENSION_LIKE: &[&str] = &[
    "zip", "mov", "py", "sh", "rs", "md", "pl", "ps", "ai", "cc", "sx", "gz", "tv", "so", "bz", "js", "cs", "ts", "go", "pm",
    "rb", "php", "exe", "app", "dev", "cat", "bat", "cab", "mp", "ms", "gg", "java", "map",
];

fn with_scheme() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"(?i)\b(?:https?|ftp)://[^\s<>"']+"#).expect("link pattern"))
}

const BARE: &str = r#"((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}|xn--[a-z0-9-]+)(:\d{1,5})?([/?#][^\s<>"']*)?"#;

fn bare() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&format!("(?i){BARE}")).expect("bare link pattern"))
}

fn bare_whole() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&format!("(?i)^(?:{BARE})$")).expect("whole bare link pattern"))
}

fn tlds() -> &'static HashSet<&'static str> {
    static TLDS: OnceLock<HashSet<&'static str>> = OnceLock::new();
    TLDS.get_or_init(|| {
        include_str!("../../../../../engine/tlds.txt").lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with('#')).collect()
    })
}

/// `example.com/file` as an https address, or `None` when it is no link.
fn bare_url(token: &str) -> Option<String> {
    let found = bare_whole().captures(token.trim().trim_end_matches(['.', ',', ';', ':', '!', '?', ')']))?;
    let part = |i| found.get(i).map_or("", |m: regex::Match<'_>| m.as_str());
    let (host, port, path) = (part(1).to_lowercase(), part(2), part(3));
    let tld = host.rsplit('.').next().unwrap_or("");
    if !tlds().contains(tld.to_ascii_uppercase().as_str()) && !tlds().contains(tld) {
        return None;
    }
    if EXTENSION_LIKE.contains(&tld) && !(path.starts_with('/') || !port.is_empty() || host.starts_with("www.")) {
        return None;
    }
    Some(format!("https://{host}{port}{path}"))
}

pub fn normalize(raw: &str) -> Option<String> {
    let cleaned = raw.trim().trim_matches(|c| "()[]{}<>,.;\"".contains(c));
    let parsed = Url::parse(cleaned).ok()?;
    let usable = matches!(parsed.scheme(), "http" | "https" | "ftp")
        && parsed.host_str().is_some()
        && parsed.username().is_empty()
        && parsed.password().is_none();
    usable.then(|| strip_tracking_params(cleaned))
}

/// Every link, in order and once.
pub fn extract(text: &str) -> Vec<String> {
    let (mut found, mut covered) = (Vec::new(), Vec::new());
    for link in with_scheme().find_iter(text) {
        covered.push(link.range());
        found.extend(normalize(link.as_str()).map(|url| (link.start(), url)));
    }
    let mut at = 0;
    while let Some(link) = bare().find_at(text, at) {
        let before = text[..link.start()].chars().next_back();
        if before.is_some_and(|c| c.is_alphanumeric() || "_@/.:-".contains(c)) {
            // In the middle of an address or a word.
            at = link.start() + text[link.start()..].chars().next().map_or(1, char::len_utf8);
            continue;
        }
        at = link.end().max(link.start() + 1);
        if !covered.iter().any(|range| range.contains(&link.start())) {
            found.extend(bare_url(link.as_str()).and_then(|url| normalize(&url)).map(|url| (link.start(), url)));
        }
    }
    found.sort();
    let mut seen = HashSet::new();
    found.into_iter().map(|(_, url)| url).filter(|url| seen.insert(url.clone())).collect()
}

#[cfg(test)]
mod tests {
    use serde_json::Value;

    /// The same cases run against Python in `tests/test_rust_link_text.py`.
    #[test]
    fn finds_what_python_finds() {
        let cases: Vec<Value> = serde_json::from_str(include_str!("../../tests/cases/link_text.json")).unwrap();
        for case in cases {
            let text = case["text"].as_str().unwrap();
            assert_eq!(serde_json::json!(super::extract(text)), case["links"], "{text}");
        }
    }
}
