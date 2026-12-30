//! Wave 7 Rust `crawl_page_matrix` Tier 0–3 cascade with crash-isolated helper ranking
//! (`explore_rank_page`), explicit `[EXPLORE_FALLBACK_PYTHON]` boundaries, and shared
//! Clearcote escalation.

use std::collections::BTreeMap;
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use mossdl_stealth_cdp::pool;
use mossdl_stealth_cdp::request::{CancelToken, SolveRequest};
use regex::Regex;
use serde_json::{json, Value};
use url::Url;

use crate::extractors::{parse_opendir_html, parse_xml_feed_or_s3};
use crate::host_deps::{ExploreOutcome, ExploreRoute};
use crate::http::{HttpRequest, DEFAULT_EXPLORE_UA};
use crate::session::{ExploreAuth, HopSession};
use crate::ExploreRuntime;

const MEDIA_EXTRACTOR_HOSTS: &[&str] = &[
    "youtube.com", "youtu.be", "music.youtube.com", "twitch.tv", "clips.twitch.tv",
    "tiktok.com", "vimeo.com", "dailymotion.com", "soundcloud.com", "bandcamp.com",
    "bilibili.com", "nicovideo.jp", "instagram.com", "twitter.com", "x.com",
    "pixiv.net", "deviantart.com", "artstation.com", "flickr.com", "imgur.com",
    "pornhub.com", "xvideos.com", "rumble.com", "odysee.com", "kick.com",
];

#[derive(Debug, Clone)]
pub struct CrawlOptions {
    pub url: String,
    pub force_headless: bool,
    pub auth: Option<Value>,
    pub source_url: String,
    pub request: String,
    pub search_id: String,
    pub allow_headless: bool,
}

impl CrawlOptions {
    pub fn from_value(params: &Value, settings: &Value) -> Result<Self, String> {
        let url = params
            .get("url")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| "Missing 'url' parameter".to_string())?
            .to_string();
        let req_raw = params.get("request").and_then(Value::as_str).unwrap_or("");
        let req_norm: String = req_raw.split_whitespace().collect::<Vec<_>>().join(" ").chars().take(300).collect();
        let req_enabled = settings
            .pointer("/general/exploreRequest")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let request = if !req_norm.is_empty() && req_enabled {
            req_norm
        } else {
            String::new()
        };
        Ok(Self {
            url,
            force_headless: params.get("force_headless").and_then(Value::as_bool).unwrap_or(false),
            auth: params.get("auth").cloned(),
            source_url: params.get("source_url").and_then(Value::as_str).unwrap_or("").to_string(),
            request,
            search_id: params.get("explore_progress_id").and_then(Value::as_str).unwrap_or("").to_string(),
            allow_headless: true,
        })
    }
}

pub fn is_media_extractor_host(url: &str) -> bool {
    let host = Url::parse(url)
        .ok()
        .and_then(|u| u.host_str().map(|s| s.to_ascii_lowercase()))
        .unwrap_or_default();
    let bare = host.trim_start_matches("www.");
    MEDIA_EXTRACTOR_HOSTS
        .iter()
        .any(|m| bare == *m || bare.ends_with(&format!(".{m}")))
}

/// Top-level `crawl_page_matrix` entry point (routes to multi-page `search::find_file` when `request` is non-empty).
pub async fn crawl_page_matrix(runtime: &ExploreRuntime, opts: CrawlOptions) -> ExploreOutcome {
    if !opts.request.is_empty() {
        return crate::search::search_page(runtime, opts).await;
    }
    crawl_single_page(runtime, &opts, false).await
}

pub async fn crawl_single_page(
    runtime: &ExploreRuntime,
    opts: &CrawlOptions,
    side_page: bool,
) -> ExploreOutcome {
    let started = Instant::now();
    let route = runtime.deps.resolve_route();
    let proxy_url = match &route {
        ExploreRoute::FallbackToPython { reason } => {
            return ExploreOutcome::fallback(format!("crawl_route:{reason}"));
        }
        ExploreRoute::Blocked { reason } => {
            return ExploreOutcome::Handled(json!({
                "url": opts.url,
                "final_url": opts.url,
                "title": "",
                "elements": [],
                "total_elements": 0,
                "tier_used": "route_blocked",
                "terminal": true,
                "terminal_reason": format!("route blocked: {reason}"),
                "gated": false,
                "error": format!("route blocked: {reason}"),
            }));
        }
        ExploreRoute::Direct => None,
        ExploreRoute::Proxy { proxy_url, .. } => Some(proxy_url.clone()),
    };

    // Tier 0 boundaries: media extractors (yt-dlp / gallery-dl) and unmigrated dedicated Python plugins.
    if is_media_extractor_host(&opts.url) {
        return ExploreOutcome::fallback(format!("media_extractor_host:{}", opts.url));
    }
    if let Some(plugin_id) = runtime.deps.match_dedicated_plugin(&opts.url) {
        return ExploreOutcome::fallback(format!("plugin_crawl_python:{plugin_id}"));
    }

    let eff_auth = ExploreAuth::resolve(&opts.url, opts.auth.as_ref(), runtime.deps.as_ref());
    let mut cookies = eff_auth.parse_cookies();
    let mut user_agent = DEFAULT_EXPLORE_UA.to_string();
    if let Some(clearance) = runtime.session.get_clearance(&opts.url) {
        for (k, v) in clearance.cookies {
            cookies.entry(k).or_insert(v);
        }
        if !clearance.user_agent.is_empty() {
            user_agent = clearance.user_agent;
        }
    }
    if let Some(visit) = runtime.session.visit_for(&opts.url) {
        for (k, v) in visit.cookies_for(&opts.url) {
            cookies.entry(k).or_insert(v);
        }
    }

    let host_needs_headless = runtime
        .session
        .host_cap(&opts.url)
        .is_some_and(|c| c.requires_headless);

    let mut html_body = String::new();
    let mut final_url = opts.url.clone();
    let mut status_code: u16 = 0;
    let mut tier_used = "static_http".to_string();
    let mut used_headless = false;

    if !(opts.force_headless && !side_page) && !host_needs_headless {
        let mut req = HttpRequest::get(&opts.url);
        req.proxy_url = proxy_url.clone();
        req.timeout_ms = 15_000;
        req.max_bytes = 3 * 1024 * 1024;
        req.headers.insert("User-Agent".to_string(), user_agent.clone());
        if !opts.source_url.is_empty() && opts.source_url != opts.url {
            req.headers.insert("Referer".to_string(), opts.source_url.clone());
        }
        if let Some(basic) = eff_auth.basic_auth_header() {
            req.headers.insert("Authorization".to_string(), basic);
        }
        if !cookies.is_empty() {
            let hdr = cookies.iter().map(|(k, v)| format!("{k}={v}")).collect::<Vec<_>>().join("; ");
            req.headers.insert("Cookie".to_string(), hdr);
        }

        if let Ok(resp) = runtime.http.send(req).await {
            status_code = resp.status;
            final_url = resp.final_url.clone();
            if !resp.set_cookies.is_empty() {
                let mut visit = HopSession::default();
                visit.store_set_cookies(&final_url, &resp.set_cookies);
                runtime.session.keep_visit(&opts.url, &final_url, visit);
            }

            let ctype = resp.header("content-type").to_ascii_lowercase();
            let looks_html = ctype.contains("html")
                || ctype.contains("xhtml")
                || ctype.is_empty() && looks_like_html_prefix(&resp.body);

            // Direct binary file response (not HTML/XML/JSON).
            if (200..300).contains(&resp.status)
                && !looks_html
                && !ctype.contains("xml")
                && !ctype.contains("json")
                && !ctype.contains("text/plain")
            {
                return ExploreOutcome::Handled(direct_file_matrix(&opts.url, &final_url, &resp.headers));
            }

            let body = resp.text_lossy();
            if (200..300).contains(&resp.status) && ctype.contains("xml") {
                let xml_items = parse_xml_feed_or_s3(&final_url, &body);
                if !xml_items.is_empty() {
                    return ExploreOutcome::Handled(listing_items_matrix(&opts.url, &final_url, "xml_listing", xml_items));
                }
            }
            if (200..300).contains(&resp.status) {
                let opendir = parse_opendir_html(&final_url, &body);
                if !opendir.is_empty() {
                    return ExploreOutcome::Handled(listing_items_matrix(&opts.url, &final_url, "opendir", opendir));
                }
            }

            html_body = expand_include_fragments(runtime, &final_url, body, proxy_url.as_deref()).await;
        }
    }

    // Rank static HTML out-of-process inside `transfer-core` (`panic = "abort"` isolation).
    let mut ranked = if !html_body.is_empty() {
        Some(rank_html_isolated(runtime, &html_body, &final_url, false, status_code))
    } else {
        None
    };

    // Tier 2/3 escalation to Clearcote when forced, empty, challenged, or SPA with 0 usable links.
    let needs_escalation = opts.allow_headless
        && (opts.force_headless
            || html_body.is_empty()
            || matches!(status_code, 403 | 429 | 503)
            || ranked.as_ref().is_some_and(|r| {
                let gated = r.get("gated").and_then(Value::as_bool).unwrap_or(false);
                let total = r.get("elements").and_then(Value::as_array).map_or(0, Vec::len);
                gated || total == 0
            }));

    if needs_escalation {
        if let Ok(pool) = pool::shared() {
            let cancel = if opts.search_id.is_empty() {
                CancelToken::default()
            } else {
                runtime.session.register_cancel(&opts.search_id)
            };
            let solve_req = SolveRequest {
                url: opts.url.clone(),
                timeout: Duration::from_secs(25),
                settle: Duration::from_millis(1200),
                solve_turnstile: true,
                cookies: cookies.clone(),
                proxy: proxy_url.clone(),
                cancel,
                ..Default::default()
            };
            if let Ok(sr) = pool.solve(solve_req).await {
                if !sr.html.is_empty() {
                    final_url = if sr.url.is_empty() { final_url } else { sr.url };
                    html_body = sr.html;
                    used_headless = true;
                    tier_used = format!("clearcote:{}", sr.engine);
                    if !sr.cookies.is_empty() {
                        runtime.session.set_clearance(&final_url, sr.cookies, sr.user_agent);
                    }
                    runtime.session.remember_host_cap(&final_url, "clearcote", true);
                    ranked = Some(rank_html_isolated(runtime, &html_body, &final_url, true, sr.server_status.unwrap_or(200)));
                }
            }
        }
    }

    let mut out = ranked.unwrap_or_else(|| {
        json!({
            "url": opts.url,
            "final_url": final_url,
            "title": "",
            "elements": [],
            "total_elements": 0,
            "gated": false,
            "gate_type": null,
            "bot_signals": [],
            "password_hints": [],
        })
    });

    if let Some(obj) = out.as_object_mut() {
        obj.insert("url".to_string(), json!(opts.url));
        obj.insert("final_url".to_string(), json!(final_url));
        obj.insert("tier_used".to_string(), json!(tier_used));
        obj.insert("used_headless".to_string(), json!(used_headless));
        obj.insert("status_code".to_string(), json!(status_code));
        obj.insert("elapsed_ms".to_string(), json!(started.elapsed().as_millis() as u64));
        let total = obj.get("elements").and_then(Value::as_array).map_or(0, Vec::len);
        obj.insert("total_elements".to_string(), json!(total));
    }

    runtime.deps.log(
        "INFO",
        "explore:crawl",
        "[EXPLORE_CRAWL_RUST] completed",
        Some(json!({
            "url": opts.url,
            "tier": tier_used,
            "elements": out.get("total_elements"),
            "gated": out.get("gated"),
            "elapsed_ms": started.elapsed().as_millis() as u64,
        })),
    );
    ExploreOutcome::Handled(out)
}

fn rank_html_isolated(
    runtime: &ExploreRuntime,
    html: &str,
    url: &str,
    _used_headless: bool,
    status_code: u16,
) -> Value {
    let params = json!({
        "html": html,
        "url": url,
        "original_url": url,
        "status": if status_code == 0 { 200 } else { status_code },
    });
    match runtime.deps.call_helper_rpc("explore_rank_page", params.clone(), 15_000) {
        Ok(val) if val.get("elements").is_some() => val,
        Ok(_) | Err(_) => {
            // In-process fallback (used in isolated unit/loopback tests where transfer-core helper isn't spawned).
            mossdl_explore_rank::contextual::handle_explore_rank_page(&params)
                .unwrap_or_else(|_| json!({ "elements": [] }))
        }
    }
}

async fn expand_include_fragments(
    runtime: &ExploreRuntime,
    base_url: &str,
    mut html: String,
    proxy_url: Option<&str>,
) -> String {
    if !html.contains("<include-fragment") {
        return html;
    }
    static FRAG_RE: OnceLock<Regex> = OnceLock::new();
    let re = FRAG_RE.get_or_init(|| {
        Regex::new(r#"(?i)<include-fragment[^>]+src=["']([^"']+)["']"#).unwrap()
    });
    let Ok(base) = Url::parse(base_url) else { return html };
    let srcs: Vec<String> = re
        .captures_iter(&html)
        .take(3)
        .filter_map(|c| base.join(&c[1]).ok().map(|u| u.to_string()))
        .collect();
    for src in srcs {
        let mut req = HttpRequest::get(&src);
        req.proxy_url = proxy_url.map(str::to_string);
        req.timeout_ms = 6_000;
        req.max_bytes = 512 * 1024;
        if let Ok(resp) = runtime.http.send(req).await {
            if resp.status == 200 {
                html.push_str("\n<!-- include-fragment -->\n");
                html.push_str(&resp.text_lossy());
            }
        }
    }
    html
}

fn looks_like_html_prefix(body: &[u8]) -> bool {
    let prefix = String::from_utf8_lossy(&body[..body.len().min(256)]).to_ascii_lowercase();
    let t = prefix.trim_start();
    t.starts_with("<!doctype") || t.starts_with("<html") || t.starts_with("<head") || t.starts_with("<body")
}

fn direct_file_matrix(url: &str, final_url: &str, headers: &BTreeMap<String, String>) -> Value {
    let name = Url::parse(final_url)
        .ok()
        .and_then(|u| u.path_segments().and_then(|s| s.last().map(str::to_string)))
        .unwrap_or_else(|| "download".to_string());
    let size = headers.get("content-length").and_then(|s| s.parse::<u64>().ok());
    let kind = mossdl_file_types::name_category(&name).unwrap_or("other");
    let host = Url::parse(final_url).ok().and_then(|u| u.host_str().map(str::to_string)).unwrap_or_default();
    json!({
        "url": url,
        "final_url": final_url,
        "title": name,
        "tier_used": "direct_file",
        "used_headless": false,
        "gated": false,
        "terminal": false,
        "total_elements": 1,
        "elements": [{
            "id": "direct:0",
            "tag": "a",
            "text": name,
            "target_url": final_url,
            "host": host,
            "score": 100,
            "category": "primary",
            "filename_hint": name,
            "size_hint": size.map(|b| format!("{b} B")),
            "file_kind": kind,
            "followable": false,
            "method": "GET",
            "starred": true,
        }],
    })
}

fn listing_items_matrix(url: &str, final_url: &str, tier: &str, items: Vec<Value>) -> Value {
    let host = Url::parse(final_url).ok().and_then(|u| u.host_str().map(str::to_string)).unwrap_or_default();
    let elements: Vec<Value> = items
        .into_iter()
        .enumerate()
        .map(|(i, it)| {
            let u = it.get("source_url").and_then(Value::as_str).unwrap_or("");
            let name = it.get("display_name").and_then(Value::as_str).unwrap_or("");
            let kind = mossdl_file_types::name_category(name).unwrap_or("other");
            json!({
                "id": format!("{tier}:{i}"),
                "tag": "a",
                "text": name,
                "target_url": u,
                "host": host,
                "score": 85,
                "category": "candidate",
                "filename_hint": name,
                "file_kind": kind,
                "followable": false,
                "method": "GET",
            })
        })
        .collect();
    let total = elements.len();
    json!({
        "url": url,
        "final_url": final_url,
        "title": host,
        "tier_used": tier,
        "used_headless": false,
        "gated": false,
        "terminal": false,
        "total_elements": total,
        "elements": elements,
    })
}
