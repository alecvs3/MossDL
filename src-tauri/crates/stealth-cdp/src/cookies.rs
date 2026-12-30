//! Which of a cookie jar's cookies go to an address. A jar also holds those of adverts and checks, and handing all of
//! them to one host mixes up equal names and gives away others' sessions.

use std::collections::BTreeMap;
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::Value;
use url::Url;

fn domain_matches(cookie_domain: &str, host: &str) -> bool {
    match cookie_domain.strip_prefix('.') {
        Some(domain) => crate::links::host_is(host, &domain.to_ascii_lowercase()),
        None => host == cookie_domain.to_ascii_lowercase(),
    }
}

fn path_matches(cookie_path: &str, path: &str) -> bool {
    path == cookie_path || path.strip_prefix(cookie_path).is_some_and(|rest| cookie_path.ends_with('/') || rest.starts_with('/'))
}

pub fn for_url(jar: &[Value], url: &str) -> BTreeMap<String, String> {
    let Ok(url) = Url::parse(url) else { return BTreeMap::new() };
    let host = url.host_str().unwrap_or_default().to_ascii_lowercase();
    let mut fitting: Vec<_> = jar
        .iter()
        .filter_map(|c| Some((c["name"].as_str()?, c["value"].as_str()?, c["domain"].as_str()?, c["path"].as_str().unwrap_or("/"), c["secure"] == true)))
        .filter(|(_, _, domain, path, secure)| domain_matches(domain, &host) && path_matches(path, url.path()) && (!secure || url.scheme() == "https"))
        .collect();
    // Of equal names the one for the longer path wins, as it is sent first.
    fitting.sort_by_key(|(_, _, _, path, _)| path.len());
    fitting.into_iter().map(|(name, value, ..)| (name.to_owned(), value.to_owned())).collect()
}

pub fn clearance_ttl(jar: &[Value], host: &str) -> Option<u64> {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs_f64();
    jar.iter()
        .filter(|c| c["name"] == "cf_clearance" && c["domain"].as_str().is_some_and(|d| domain_matches(d, host)))
        .filter_map(|c| c["expires"].as_f64())
        .map(|until| (until - now).max(0.0) as u64)
        .max()
}
