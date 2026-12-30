//! Wave 7 Rust extractors (`grabber_expand_url`, `enumerate`: OpenDir, S3 XML, RSS/Atom/Sitemap,
//! GitHub Releases, HuggingFace, plus `mossdl-plugins` dispatch and explicit Python fallback).

use std::sync::OnceLock;

use regex::Regex;
use scraper::{Html, Selector};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use url::Url;

use crate::host_deps::{ExploreOutcome, ExploreRoute};
use crate::http::HttpRequest;
use crate::ExploreRuntime;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GrabbedAsset {
    pub name: String,
    pub relative_path: String,
    pub url: String,
    pub size: Option<u64>,
    pub sha256: Option<String>,
}

fn is_safe_rel_path(raw: &str) -> bool {
    if raw.is_empty() || raw.contains('\0') {
        return false;
    }
    let norm = raw.replace('\\', "/");
    if norm.starts_with('/') || norm.contains(':') {
        return false;
    }
    norm.split('/').filter(|p| *p != ".").all(|p| !p.is_empty() && p != "..")
}

pub fn parse_github_release_url(url: &str) -> Option<(String, String, String)> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(r"(?i)^https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/releases/(?:tag/([^/?#]+)|(latest))/?$").unwrap()
    });
    let cap = re.captures(url.trim())?;
    let owner = cap[1].to_string();
    let repo = cap[2].to_string();
    let tag = cap.get(3).map(|m| m.as_str()).or_else(|| cap.get(4).map(|m| m.as_str())).unwrap_or("latest");
    Some((owner, repo, tag.to_string()))
}

pub fn parse_huggingface_url(url: &str) -> Option<(String, String, String, String, String)> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(r"(?i)^https?://(?:www\.)?huggingface\.co/(?:(datasets)/)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/tree/([^/?#]+)(?:/(.+?))?)?/?$").unwrap()
    });
    let cap = re.captures(url.trim())?;
    let kind = if cap.get(1).is_some() { "datasets" } else { "models" }.to_string();
    let owner = cap[2].to_string();
    let repo = cap[3].to_string();
    let rev = cap.get(4).map(|m| m.as_str()).unwrap_or("main").to_string();
    let subpath = cap.get(5).map(|m| m.as_str().trim_matches('/')).unwrap_or("").to_string();
    Some((kind, owner, repo, rev, subpath))
}

pub fn assets_from_github_release_json(payload: &Value) -> (Vec<GrabbedAsset>, usize) {
    let mut out = Vec::new();
    let mut skipped = 0usize;
    let Some(assets) = payload.get("assets").and_then(Value::as_array) else {
        return (out, skipped);
    };
    for asset in assets {
        let name = asset.get("name").and_then(Value::as_str).unwrap_or("").trim();
        let dl_url = asset.get("browser_download_url").and_then(Value::as_str).unwrap_or("").trim();
        if name.is_empty() || !(dl_url.starts_with("https://") || dl_url.starts_with("http://")) || !is_safe_rel_path(name) {
            skipped += 1;
            continue;
        }
        let size = asset.get("size").and_then(Value::as_u64);
        let digest_raw = asset.get("digest").and_then(Value::as_str).unwrap_or("").trim().to_ascii_lowercase();
        let sha256 = if let Some(rest) = digest_raw.strip_prefix("sha256:") {
            if rest.len() == 64 && rest.bytes().all(|b| b.is_ascii_hexdigit()) {
                Some(rest.to_string())
            } else {
                None
            }
        } else {
            None
        };
        out.push(GrabbedAsset {
            name: name.to_string(),
            relative_path: name.to_string(),
            url: dl_url.to_string(),
            size,
            sha256,
        });
    }
    (out, skipped)
}

pub async fn grabber_expand_url(runtime: &ExploreRuntime, url: &str) -> ExploreOutcome {
    let route = runtime.deps.resolve_route();
    let proxy_url = match route {
        ExploreRoute::FallbackToPython { reason } => return ExploreOutcome::fallback(format!("grabber_route:{reason}")),
        ExploreRoute::Blocked { reason } => return ExploreOutcome::Handled(json!({ "error": format!("route blocked: {reason}") })),
        ExploreRoute::Direct => None,
        ExploreRoute::Proxy { proxy_url, .. } => Some(proxy_url),
    };

    if let Some((owner, repo, tag)) = parse_github_release_url(url) {
        let api_url = if tag.eq_ignore_ascii_case("latest") {
            format!("https://api.github.com/repos/{owner}/{repo}/releases/latest")
        } else {
            format!("https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}")
        };
        let mut req = HttpRequest::get(&api_url);
        req.proxy_url = proxy_url;
        req.headers.insert("Accept".to_string(), "application/vnd.github+json".to_string());
        let resp = match runtime.http.send(req).await {
            Ok(r) if r.status == 200 => r,
            Ok(r) => return ExploreOutcome::Handled(json!({ "source": "github_release", "url": url, "error": format!("HTTP {}", r.status), "assets": [], "skipped": 0 })),
            Err(e) => return ExploreOutcome::Handled(json!({ "source": "github_release", "url": url, "error": e, "assets": [], "skipped": 0 })),
        };
        let payload: Value = serde_json::from_slice(&resp.body).unwrap_or(Value::Null);
        let (assets, skipped) = assets_from_github_release_json(&payload);
        return ExploreOutcome::Handled(json!({
            "source": "github_release",
            "url": url,
            "skipped": skipped,
            "assets": assets,
        }));
    }

    if let Some((kind, owner, repo, rev, subpath)) = parse_huggingface_url(url) {
        return ExploreOutcome::Handled(json!({
            "source": "huggingface",
            "kind": kind,
            "owner": owner,
            "repo": repo,
            "revision": rev,
            "subpath": subpath,
            "assets": [],
        }));
    }

    ExploreOutcome::Handled(json!({ "error": "URL is not a supported GitHub release or Hugging Face repository" }))
}

/// Extract items from an Apache/Nginx/Caddy OpenDir HTML listing.
pub fn parse_opendir_html(base_url: &str, html_body: &str) -> Vec<Value> {
    let lower = html_body.to_ascii_lowercase();
    if !(lower.contains("index of ") || lower.contains("<pre>") && lower.contains("parent directory")) {
        return Vec::new();
    }
    let Ok(base) = Url::parse(base_url) else { return Vec::new() };
    let doc = Html::parse_document(html_body);
    let Ok(sel) = Selector::parse("a[href]") else { return Vec::new() };
    let mut items = Vec::new();
    for a in doc.select(&sel) {
        let Some(href) = a.value().attr("href") else { continue };
        let h = href.trim();
        if h.is_empty() || h == "../" || h == "./" || h.starts_with('?') || h.starts_with('#') || h.starts_with('/') {
            continue;
        }
        let Ok(joined) = base.join(h) else { continue };
        if joined.as_str().ends_with('/') {
            continue;
        }
        let name = joined.path_segments().and_then(|s| s.last()).unwrap_or(h).to_string();
        if name.is_empty() {
            continue;
        }
        items.push(json!({
            "provider": "opendir",
            "source_url": joined.as_str(),
            "display_name": name,
            "filename": name,
            "size": null,
            "metadata": { "type": "file" },
        }));
    }
    items
}

/// Extract items from S3 `ListBucketResult` XML or RSS/Atom/Sitemap XML.
pub fn parse_xml_feed_or_s3(base_url: &str, body: &str) -> Vec<Value> {
    static KEY_RE: OnceLock<Regex> = OnceLock::new();
    static LOC_RE: OnceLock<Regex> = OnceLock::new();
    static ENCL_RE: OnceLock<Regex> = OnceLock::new();

    let Ok(base) = Url::parse(base_url) else { return Vec::new() };
    let mut items = Vec::new();

    if body.contains("<ListBucketResult") {
        let re = KEY_RE.get_or_init(|| Regex::new(r"(?s)<Contents>.*?<Key>([^<]+)</Key>(?:.*?<Size>(\d+)</Size>)?.*?</Contents>").unwrap());
        for cap in re.captures_iter(body) {
            let key = cap[1].trim();
            if key.ends_with('/') || key.is_empty() {
                continue;
            }
            let size = cap.get(2).and_then(|m| m.as_str().parse::<u64>().ok());
            if let Ok(u) = base.join(key) {
                let name = key.rsplit('/').next().unwrap_or(key);
                items.push(json!({
                    "provider": "s3_xml",
                    "source_url": u.as_str(),
                    "display_name": name,
                    "filename": name,
                    "size": size,
                    "metadata": { "type": "file" },
                }));
            }
        }
        return items;
    }

    if body.contains("<enclosure") {
        let re = ENCL_RE.get_or_init(|| Regex::new(r#"(?i)<enclosure[^>]+url=["'](https?://[^"']+)["']"#).unwrap());
        for cap in re.captures_iter(body) {
            let u = &cap[1];
            let name = Url::parse(u).ok().and_then(|p| p.path_segments().and_then(|s| s.last().map(str::to_string))).unwrap_or_default();
            items.push(json!({
                "provider": "rss_enclosure",
                "source_url": u,
                "display_name": name,
                "filename": name,
                "size": null,
                "metadata": { "type": "file" },
            }));
        }
        return items;
    }

    if body.contains("<urlset") || body.contains("<sitemapindex") {
        let re = LOC_RE.get_or_init(|| Regex::new(r"<loc>\s*(https?://[^<\s]+)\s*</loc>").unwrap());
        for cap in re.captures_iter(body) {
            let u = &cap[1];
            let name = Url::parse(u).ok().and_then(|p| p.path_segments().and_then(|s| s.last().map(str::to_string))).unwrap_or_default();
            items.push(json!({
                "provider": "sitemap",
                "source_url": u,
                "display_name": name,
                "filename": name,
                "size": null,
                "metadata": { "type": "link" },
            }));
        }
    }
    items
}

/// Wave 7 `enumerate` RPC: native OpenDir/S3/RSS/GitHub/Rust-plugins, explicit Python fallback
/// for any of the 49 Python-only `enumerate` plugins (zero silent drops).
pub async fn enumerate(runtime: &ExploreRuntime, url: &str) -> ExploreOutcome {
    let route = runtime.deps.resolve_route();
    let proxy_url = match route {
        ExploreRoute::FallbackToPython { reason } => return ExploreOutcome::fallback(format!("enumerate_route:{reason}")),
        ExploreRoute::Blocked { reason } => return ExploreOutcome::Handled(json!({ "error": format!("route blocked: {reason}") })),
        ExploreRoute::Direct => None,
        ExploreRoute::Proxy { proxy_url, .. } => Some(proxy_url),
    };

    // Dedicated plugin boundary: if a dedicated plugin owns this URL and is not natively enumerated in Rust,
    // escalate explicitly to Python (preserves all 49 Python folder plugins).
    if let Some(plugin_id) = runtime.deps.match_dedicated_plugin(url) {
        return ExploreOutcome::fallback(format!("plugin_enumerate_python:{plugin_id}"));
    }

    if parse_github_release_url(url).is_some() {
        if let ExploreOutcome::Handled(v) = grabber_expand_url(runtime, url).await {
            if let Some(assets) = v.get("assets").and_then(Value::as_array) {
                let items: Vec<Value> = assets
                    .iter()
                    .map(|a| json!({
                        "provider": "github_release",
                        "source_url": a["url"],
                        "display_name": a["name"],
                        "filename": a["name"],
                        "size": a["size"],
                        "metadata": { "type": "file", "sha256": a["sha256"] },
                    }))
                    .collect();
                return ExploreOutcome::Handled(Value::Array(items));
            }
        }
    }

    let mut req = HttpRequest::get(url);
    req.proxy_url = proxy_url;
    req.max_bytes = 2 * 1024 * 1024;
    let resp = match runtime.http.send(req).await {
        Ok(r) if r.status == 200 => r,
        Ok(r) => return ExploreOutcome::fallback(format!("enumerate_http_status:{}", r.status)),
        Err(e) => return ExploreOutcome::fallback(format!("enumerate_http_error:{e}")),
    };
    let body = resp.text_lossy();
    let xml_items = parse_xml_feed_or_s3(&resp.final_url, &body);
    if !xml_items.is_empty() {
        return ExploreOutcome::Handled(Value::Array(xml_items));
    }
    let dir_items = parse_opendir_html(&resp.final_url, &body);
    if !dir_items.is_empty() {
        return ExploreOutcome::Handled(Value::Array(dir_items));
    }
    ExploreOutcome::fallback("enumerate_no_native_listing")
}
