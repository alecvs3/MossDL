//! What a pasted link is, for the Add window: `engine/intake_analysis.py` in Rust. A page is never crawled here.
//! Only yt-dlp knows which addresses of its less common sites are videos, so those still go to the engine.

use super::media_hosts::{self, Media};
use super::plugin_intake::{taker, Taker};
use super::router::{RouteDecision, RustControlPlane};
use super::store::RustTaskStore;
use crate::archive::ranges::{Looked, NoAnswer, Web};
use crate::wave1::content_disposition::filename_from_disposition;
use crate::wave1::url_cleanup::strip_tracking_params;
use base64::Engine as _;
use mossdl_explore::shortlink::decode::{is_catalogued, reads_like_page};
use regex::bytes::Regex;
use serde_json::{json, Value};
use std::sync::LazyLock;
use std::time::Duration;
use url::Url;

const LIMIT: Duration = Duration::from_secs(12);
/// Enough of a page to reach its title.
const START: usize = 64 << 10;

static FEED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?is-u)^\s*(?:<\?xml[^>]*\?>\s*)?(?:<!--.*?-->\s*)*<(?:rss|feed|rdf:RDF|urlset|sitemapindex)\b").unwrap());
static BUCKET: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i-u)<\s*ListBucketResult\b").unwrap());
static LISTING: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i-u)<(?:title|h1)[^>]*>\s*(?:Index of|Directory listing for)\s+([^<]+)").unwrap());
static TITLE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?is-u)<title[^>]*>(.*?)</title").unwrap());

/// The link as it is asked for: with a scheme, out of its wrapping, without trackers.
fn clean(typed: &str) -> Result<String, String> {
    let mut url = typed.trim().to_owned();
    let start: String = url.chars().take(20).collect::<String>().to_lowercase();
    if start.starts_with("magnet:") {
        return Ok(url);
    }
    if ["thunder://", "flashget://", "qqdl://"].iter().any(|scheme| start.starts_with(scheme)) {
        url = unwrapped(&url).ok_or("invalid or disallowed wrapped download URL")?;
    }
    if url.starts_with("//") {
        url = format!("https:{url}");
    } else if !url.contains("://") {
        url = format!("https://{url}");
    }
    let parsed = Url::parse(&url).ok().filter(|u| matches!(u.scheme(), "http" | "https" | "ftp") && u.host_str().is_some_and(|h| !h.is_empty()))
        .ok_or("download URL must include a valid HTTP, HTTPS, or FTP host")?;
    if !parsed.username().is_empty() || parsed.password().is_some_and(|p| !p.is_empty()) {
        return Err("URL credentials must use a credential reference".into());
    }
    Ok(strip_tracking_params(&url))
}

/// The address in a link of Thunder, FlashGet or QQ.
fn unwrapped(link: &str) -> Option<String> {
    let (scheme, packed) = link.split_once("://")?;
    let scheme = scheme.to_lowercase();
    let packed = if scheme == "flashget" { packed.split('&').next()? } else { packed };
    let packed: String = packed.chars().filter(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '/')).collect();
    let bytes = base64::engine::general_purpose::STANDARD_NO_PAD.decode(packed).ok()?;
    let text = String::from_utf8_lossy(&bytes).replace('\u{fffd}', "");
    let inside = |start: &str, end: &str| text.strip_prefix(start).and_then(|t| t.strip_suffix(end)).map(str::to_owned);
    let inner = match scheme.as_str() {
        "thunder" => inside("AA", "ZZ"),
        "flashget" => inside("[FLASHGET]", "[FLASHGET]"),
        _ => None,
    }.unwrap_or_else(|| text.clone());
    let inner = inner.trim();
    let scheme = inner.split_once(':')?.0.to_lowercase();
    (matches!(scheme.as_str(), "http" | "https" | "ftp" | "magnet") && !inner.chars().any(|c| (c as u32) < 32)).then(|| inner.to_owned())
}

/// The part of the address after the last slash.
fn leaf(url: &str) -> String {
    let path = Url::parse(url).map(|u| u.path().to_owned()).unwrap_or_default();
    let bytes: Vec<u8> = percent_bytes(&path);
    String::from_utf8_lossy(&bytes).rsplit('/').next().unwrap_or_default().to_owned()
}

fn percent_bytes(text: &str) -> Vec<u8> {
    let (raw, mut out, mut at) = (text.as_bytes(), Vec::new(), 0);
    while at < raw.len() {
        let hex = (raw[at] == b'%').then(|| text.get(at + 1..at + 3).and_then(|pair| u8::from_str_radix(pair, 16).ok())).flatten();
        out.push(hex.unwrap_or(raw[at]));
        at += if hex.is_some() { 3 } else { 1 };
    }
    out
}

fn host(url: &str) -> Option<String> {
    Url::parse(url).ok()?.host_str().map(String::from)
}

struct Seen {
    status: u16,
    url: String,
    mime: String,
    size: Option<u64>,
    name: Option<String>,
    is_page: bool,
    title: String,
    /// A listing that can be opened as a folder: its provider and name.
    folder: Option<(&'static str, &'static str)>,
}

fn mime_of(seen: &Looked) -> String {
    seen.header("content-type").split(';').next().unwrap_or_default().trim().to_lowercase()
}

fn is_page(seen: &Looked) -> bool {
    matches!(mime_of(seen).as_str(), "text/html" | "application/xhtml+xml") && !seen.header("content-disposition").to_lowercase().contains("attachment")
}

fn wants_start(seen: &Looked) -> bool {
    is_page(seen) || matches!(mime_of(seen).as_str(), "application/rss+xml" | "application/atom+xml" | "application/xml" | "text/xml" | "application/rdf+xml")
}

fn title_of(seen: &Looked) -> String {
    let Some(raw) = TITLE.captures(&seen.start).map(|found| found[1].to_vec()) else { return String::new() };
    let charset = seen.header("content-type").to_lowercase().split_once("charset=").map(|(_, rest)| rest.split(';').next().unwrap_or_default().trim_matches([' ', '"', '\'']).to_owned());
    let encoding = charset.and_then(|name| encoding_rs::Encoding::for_label(name.as_bytes())).unwrap_or(encoding_rs::UTF_8);
    let text = mossdl_explore_rank::dom_tools::title_text(&encoding.decode(&raw).0);
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn look(web: &Web, url: &str) -> Result<Seen, String> {
    let told = |why: NoAnswer| match why {
        NoAnswer::Net(e) if e.is_timeout() => "the site took too long to respond".into(),
        NoAnswer::Net(e) if e.is_connect() && format!("{:?}", e).contains("dns error") => "the site's address couldn't be found".into(),
        why => why.told(),
    };
    let first = web.look(url, LIMIT, true, |seen| seen.status != 206 && wants_start(seen), START).map_err(told)?;
    let range = first.header("content-range").rsplit_once('/').and_then(|(_, total)| total.parse().ok());
    let size = range.or_else(|| first.header("content-length").parse().ok().filter(|_| first.status != 206));
    let name = filename_from_disposition(first.raw_header("content-disposition").as_deref())
        .or_else(|| Some(leaf(first.url.trim_end_matches('/'))).filter(|leaf| leaf.contains('.')));
    let page = is_page(&first);
    // A server that sent one byte is asked again for the start of the page. Without it the site's name stands in.
    let again = (first.status == 206 && wants_start(&first)).then(|| web.look(&first.url, LIMIT, false, |_| true, START).ok()).flatten();
    let shown = again.as_ref().unwrap_or(&first);
    let head = |most: usize| &shown.start[..shown.start.len().min(most)];
    let folder = if BUCKET.is_match(head(4096)) {
        Some(("s3", "S3 Bucket"))
    } else if !matches!(mime_of(&first).as_str(), "text/html" | "application/xhtml+xml") && FEED.is_match(head(4096)) {
        Some(("feed", "RSS / Podcast Feed"))
    } else if page && LISTING.is_match(head(8192)) {
        Some(("opendir", "Open Directory"))
    } else {
        None
    };
    let title = if page { title_of(shown) } else { String::new() };
    Ok(Seen { status: first.status, mime: mime_of(&first), size, name, is_page: page, title, folder, url: first.url.clone() })
}

/// What the page is saved as.
fn page_file(title: &str, url: &str) -> String {
    let mut name = String::new();
    for c in title.chars() {
        let bad = matches!(c, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*') || (c as u32) < 32;
        if !bad {
            name.push(c);
        } else if !name.ends_with('\u{0}') {
            name.push('\u{0}'); // one space for several of them
        }
    }
    let name = name.replace('\u{0}', " ");
    let name = name.trim_matches([' ', '.']);
    let name = if name.is_empty() { host(url).unwrap_or_else(|| "page".into()) } else { name.to_owned() };
    format!("{}.html", name.chars().take(120).collect::<String>().trim_end_matches([' ', '.']))
}

fn with(mut base: Value, more: Value) -> Value {
    if let (Some(base), Value::Object(more)) = (base.as_object_mut(), more) {
        base.extend(more);
    }
    base
}

fn of_plugin(url: &str, taker: &Taker) -> Value {
    json!({ "url": url, "provider_id": taker.id, "provider_name": taker.name, "kind": if taker.is_folder { "folder" } else { "hoster" } })
}

fn of_media(url: &str, media: &Media) -> Option<Value> {
    let (id, name, kind) = match media {
        Media::Gallery => return Some(json!({ "url": url, "provider_id": "gallery", "provider_name": "Gallery", "kind": "folder" })),
        Media::Audio => ("media", "Audio", "audio"),
        Media::Video => ("media", "Video", "video"),
        Media::AskYtDlp | Media::None => return None,
    };
    Some(json!({ "url": url, "provider_id": id, "provider_name": name, "media_kind": kind, "kind": "hoster" }))
}

/// Who takes a link by its address alone, to compare both sides on every site there is.
#[cfg(test)]
pub(super) fn owner(url: &str) -> Value {
    match taker(url) {
        Err(reason) => json!(reason),
        Ok(Some(taker)) => of_plugin(url, &taker),
        Ok(None) => match media_hosts::lookup(url) {
            Media::AskYtDlp => json!("only_yt_dlp_knows"),
            media => of_media(url, &media).unwrap_or_else(|| json!(is_catalogued(url) && !reads_like_page(url))),
        },
    }
}

type Answer = Result<Result<Value, &'static str>, String>;

impl RustControlPlane {
    pub(super) fn analyze_link(&self, store: &RustTaskStore, params: &Value) -> Result<RouteDecision, String> {
        let typed = params["url"].as_str().unwrap_or_default().trim();
        if typed.is_empty() {
            return Err("Paste a link to check".into());
        }
        Ok(match self.what_is(store, &clean(typed)?, params, 0)? {
            Ok(answer) => RouteDecision::Handled(answer),
            Err(reason) => RouteDecision::ForwardToPython { reason },
        })
    }

    /// The plugin for a link; none when the person turned it off.
    fn taker_of(&self, store: &RustTaskStore, url: &str) -> Result<Result<Option<Taker>, &'static str>, String> {
        let taker = match taker(url) {
            Ok(Some(taker)) => taker,
            other => return Ok(other),
        };
        let health = store.rows("SELECT enabled,quarantined FROM plugin_health WHERE plugin_id=?1", &taker.id)?.pop().unwrap_or_default();
        Ok(if health["enabled"] == 0 {
            Err("plugin_turned_off") // Another plugin may take it then.
        } else if health["quarantined"].as_i64().unwrap_or(0) != 0 {
            Err("plugin_is_paused")
        } else {
            Ok(Some(taker))
        })
    }

    fn what_is(&self, store: &RustTaskStore, url: &str, params: &Value, depth: u8) -> Answer {
        let unsupported = |message: &str| Ok(Ok(json!({ "url": url, "kind": "unsupported", "message": message })));
        let scheme = url.split(':').next().unwrap_or_default().to_lowercase();
        if scheme == "magnet" {
            return unsupported("Magnet and torrent links aren't supported. Paste a direct or file-host link instead.");
        }
        if !matches!(scheme.as_str(), "http" | "https") {
            return unsupported("Only http and https links can be downloaded.");
        }
        // Its plugin, or a plain look at a file, also knows the name and size.
        let mut asked = params.clone();
        asked["url"] = json!(url);
        if let RouteDecision::Handled(answer) = self.direct.intake(store, "intake_analyze", &asked)? {
            return Ok(Ok(answer));
        }
        match self.taker_of(store, url)? {
            Err(reason) => return Ok(Err(reason)),
            Ok(Some(taker)) => return Ok(Ok(of_plugin(url, &taker))),
            Ok(None) => {}
        }
        match media_hosts::lookup(url) {
            Media::AskYtDlp => return Ok(Err("only_yt_dlp_knows")),
            media => if let Some(answer) = of_media(url, &media) {
                return Ok(Ok(answer));
            },
        }
        let base = json!({ "url": url, "provider_id": "generic", "provider_name": "Direct links" });
        if depth == 0 && is_catalogued(url) && !reads_like_page(url) {
            return self.behind_short_link(store, url, params, base);
        }
        let way = match self.direct.way_for(store, params["route_profile_id"].as_str())? {
            Ok(way) => way,
            Err(reason) => return Ok(Err(reason)),
        };
        let seen = match look(&Web::new(way)?, url) {
            Ok(seen) => seen,
            Err(why) => return Ok(Ok(with(base, json!({ "kind": "unknown", "message": format!("Couldn't reach this link: {why}") })))),
        };
        self.of_answer(store, url, base, seen)
    }

    fn behind_short_link(&self, store: &RustTaskStore, url: &str, params: &Value, base: Value) -> Answer {
        let told = match self.try_handle_explore("shortlink_resolve", &json!({ "url": url }))? {
            Some(RouteDecision::Handled(told)) => told,
            _ => return Ok(Err("short_link_needs_engine")),
        };
        let target = told["final_url"].as_str().unwrap_or_default();
        if target.is_empty() || target == url {
            return Ok(Ok(with(base, json!({ "kind": "shortlink",
                "message": "This shortlink didn't lead anywhere yet. It will be unwrapped when the download starts." }))));
        }
        let hops = told["hops"].as_array().map_or(0, Vec::len);
        Ok(self.what_is(store, &strip_tracking_params(target), params, 1)?.map(|answer| with(answer, json!({ "via_shortlink": { "url": url, "hops": hops } }))))
    }

    fn of_answer(&self, store: &RustTaskStore, url: &str, base: Value, seen: Seen) -> Answer {
        let landed = strip_tracking_params(&seen.url);
        // `url` writes some addresses differently; that is no redirect.
        let moved = Url::parse(url).map(|u| u.to_string()).unwrap_or_default() != landed;
        let landed = if moved { landed } else { url.to_owned() };
        let from = |answer: Value| if moved { with(answer, json!({ "redirected_from": url })) } else { answer };
        if moved {
            match self.taker_of(store, &landed)? {
                Err(reason) => return Ok(Err(reason)),
                Ok(Some(taker)) => return Ok(Ok(from(of_plugin(&landed, &taker)))),
                Ok(None) => {}
            }
        }
        if let Some((id, name)) = seen.folder {
            return Ok(Ok(from(with(base, json!({ "url": landed, "provider_id": id, "provider_name": name, "kind": "folder" })))));
        }
        let names_a_file = mossdl_file_types::is_file_link(url);
        if matches!(seen.status, 404 | 410) && seen.is_page && names_a_file {
            return Ok(Ok(with(base, json!({ "kind": "file", "file": { "name": leaf(url), "size": null, "mime": null } }))));
        }
        if !seen.is_page && !(seen.status >= 400 && !leaf(&landed).contains('.')) {
            let mime = Some(seen.mime).filter(|mime| !mime.is_empty());
            return Ok(Ok(with(base, json!({ "kind": "file", "file": { "name": seen.name, "size": seen.size, "mime": mime } }))));
        }
        if moved {
            match media_hosts::lookup(&landed) {
                Media::AskYtDlp => return Ok(Err("only_yt_dlp_knows")),
                Media::Gallery => {}
                media => if let Some(answer) = of_media(&landed, &media) {
                    return Ok(Ok(from(answer)));
                },
            }
        }
        let save_as = if seen.status >= 400 && names_a_file { leaf(url) } else { page_file(&seen.title, &landed) };
        let title = if seen.title.is_empty() { host(&landed).unwrap_or_else(|| landed.clone()) } else { seen.title };
        Ok(Ok(with(base, json!({ "kind": "page", "page": { "url": landed, "title": title, "elements": [], "total_elements": 0, "save_as": save_as } }))))
    }
}
