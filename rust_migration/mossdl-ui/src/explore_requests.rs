//! The exact requests Explore sends, and what their answers mean. Pure functions only.
//! Same rules as useExploreData.ts and useExploreDownload.ts.

use std::collections::hash_map::RandomState;
use std::hash::{BuildHasher, Hasher};
use std::sync::Arc;

use serde_json::{json, Map, Value};
use url::Url;

use crate::explore_node::*;

/// A new id for a request, unlike any other.
pub fn new_id() -> String {
    let part = || RandomState::new().build_hasher().finish();
    format!("{:016x}{:016x}", part(), part())
}

/// `None` leaves the field out, as the engine expects.
fn put(map: &mut Map<String, Value>, key: &str, value: Option<impl Into<Value>>) {
    if let Some(value) = value {
        map.insert(key.into(), value.into());
    }
}

fn text(value: &str) -> Option<&str> {
    Some(value).filter(|v| !v.is_empty())
}

pub fn crawl_params(crawl: &Crawl, request_id: &str, auth: Option<&Value>) -> Value {
    let mut map = Map::new();
    map.insert("url".into(), json!(crawl.url));
    map.insert("explore_progress_id".into(), json!(request_id));
    map.insert("force_headless".into(), json!(crawl.headless));
    put(&mut map, "source_url", crawl.source_url.as_deref());
    put(&mut map, "auth", auth.cloned());
    put(&mut map, "request", crawl.request.as_deref());
    Value::Object(map)
}

#[derive(Clone, Debug, PartialEq)]
pub struct FollowPlan {
    pub method: &'static str,
    pub params: Value,
    pub via_browser: bool,
    pub target: String,
    /// The page the browser starts on; a button may have no address of its own.
    pub started_on: String,
    pub post: bool,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Follow {
    /// Nothing to open.
    Nowhere,
    /// A plain link: look at the page behind it.
    Explore { url: String, source_url: Option<String> },
    Ask(FollowPlan),
}

fn same_origin(a: &str, b: &str) -> bool {
    matches!((Url::parse(a), Url::parse(b)), (Ok(a), Ok(b)) if a.origin() == b.origin())
}

/// Picks the engine path that fits a row: the resolver for shortlinks and form posts, the browser
/// for buttons, a look-up for plain links.
pub fn plan_follow(n: &Node, crawls: &[Crawl], headless: bool, auth: Option<&Value>, no_adblock: bool, request_id: &str) -> Follow {
    let el = n.element();
    let crawl = match &n.origin {
        Origin::Matrix { crawl, .. } => crawls.iter().find(|c| c.id == *crawl),
        _ => None,
    };
    let button = n.is(NodeType::Button);
    let found_on = el.filter(|_| button).and_then(|e| text(&e.found_on));
    let page_url = found_on.map(str::to_string).or_else(|| crawl.map(|c| c.url.clone()));
    let Some(target) = text(&n.url).map(str::to_string).or_else(|| page_url.clone()) else { return Follow::Nowhere };
    let is_final = n.id.ends_with("/final");
    let el = el.filter(|_| !is_final);
    if let Some(el) = el.filter(|e| (e.is_shortlink || e.method == "POST") && !headless) {
        let mut map = Map::new();
        map.insert("url".into(), json!(el.target_url));
        put(&mut map, "source_url", page_url.clone());
        map.insert("explore_progress_id".into(), json!(request_id));
        map.insert("method".into(), json!(text(&el.method).unwrap_or("GET")));
        map.insert("form_data".into(), el.form_data.clone());
        map.insert("explore".into(), json!(true));
        let post = el.method == "POST";
        return Follow::Ask(FollowPlan { method: "shortlink_resolve", params: Value::Object(map), via_browser: false, started_on: target.clone(), target, post });
    }
    if !headless && !button {
        return Follow::Explore { url: target, source_url: page_url };
    }
    let hint = el.filter(|e| e.multipart_format != "declared_text_link" && page_url.is_some()).map(|e| button_hint(e, n));
    let started_on = page_url.clone().filter(|_| hint.is_some()).unwrap_or_else(|| target.clone());
    // Pressing on the page itself opens it again, coming from wherever it was opened before.
    let came_from = match () {
        _ if Some(&started_on) != page_url.as_ref() => page_url.clone(),
        _ if page_url.as_ref() != crawl.map(|c| &c.url) => crawl.map(|c| c.url.clone()),
        _ => crawl.and_then(|c| c.source_url.clone()),
    };
    let mut map = Map::new();
    map.insert("url".into(), json!(started_on));
    put(&mut map, "source_url", came_from);
    map.insert("explore_progress_id".into(), json!(request_id));
    put(&mut map, "auth", auth.filter(|_| same_origin(&started_on, &target)).cloned());
    put(&mut map, "button_hint", hint);
    put(&mut map, "disable_adblock", no_adblock.then_some(true));
    Follow::Ask(FollowPlan { method: "follow_download", params: Value::Object(map), via_browser: true, target, started_on, post: false })
}

fn button_hint(e: &Element, n: &Node) -> Value {
    let mut hint = Map::new();
    hint.insert("text".into(), json!(text(&e.text).unwrap_or(&n.label)));
    put(&mut hint, "link_key", e.form_data.get("link_key").filter(|v| !v.is_null()).cloned());
    put(&mut hint, "href", text(&e.target_url).filter(|_| e.tag == "a"));
    put(&mut hint, "element_id", text(&e.element_id));
    hint.insert("tag".into(), json!(e.tag));
    put(&mut hint, "classes", (!e.element_classes.is_empty()).then(|| json!(e.element_classes)));
    Value::Object(hint)
}

/// A link that ends where it began has nothing further. A form's answer at its own address is new.
fn ends_where_it_began(end: &str, start: &str, post: bool) -> bool {
    let plain = |u: &str| u.trim().split('#').next().unwrap_or("").trim_end_matches('/').to_string();
    !post && plain(end) == plain(start)
}

#[derive(Clone, Debug, PartialEq)]
pub enum Outcome {
    Captcha,
    Failed(String),
    DeadEnd,
    Found,
}

pub fn outcome(plan: &FollowPlan, result: &Followed) -> Outcome {
    let nothing = result.direct_url.is_empty() && result.filename.is_empty();
    match () {
        _ if result.captcha => Outcome::Captcha,
        _ if nothing && !result.error.is_empty() => Outcome::Failed(result.error.clone()),
        _ if nothing && result.parts.is_empty() && ends_where_it_began(&result.final_url, &plan.target, plan.post) => Outcome::DeadEnd,
        _ => Outcome::Found,
    }
}

/// The page to open under a followed row: where following ended, unless that is a file, a stop,
/// or a page already open. Returns the page and where it was opened from.
pub fn page_after(plan: &FollowPlan, result: &Followed, open: &[&str]) -> Option<(String, String)> {
    let url = &result.final_url;
    let stop = !result.direct_url.is_empty() || !result.filename.is_empty() || result.captcha || !result.error.is_empty() || !result.parts.is_empty();
    if stop || !is_http(url) || ends_where_it_began(url, &plan.target, plan.post) || (plan.via_browser && ends_where_it_began(url, &plan.started_on, false)) {
        return None;
    }
    let exact = |page: &str| page.trim().trim_end_matches('/').to_string();
    if !plan.post && open.iter().any(|page| exact(page) == exact(url)) {
        return None;
    }
    let last = result.hops.last().map(|h| h.input_url.as_str()).filter(|u| !u.is_empty() && !ends_where_it_began(u, url, false));
    let from = if plan.via_browser { last.unwrap_or(&plan.started_on) } else { &plan.target };
    Some((url.clone(), from.to_string()))
}

/// The archive settings every download takes from the app's settings.
#[derive(Clone, Copy, Debug)]
pub struct ArchiveSettings {
    pub extract: bool,
    pub subfolder: bool,
    pub delete_after: bool,
}

/// Where a followed button led, for the download made from it.
#[derive(Clone, Debug, Default)]
pub struct Reached {
    pub url: String,
    pub filename: String,
    pub referrer: String,
}

/// `add_task` for a row, with everything the page said about the file.
pub fn add_params(n: &Node, crawl: Option<&Crawl>, reached: Option<&Reached>, folder: &str, archive: ArchiveSettings, again: bool) -> Value {
    static VOLUME: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| regex::Regex::new(r"(?i)\.(rar|7z|zip|r\d{2}|z\d{2}|\d{3})$").unwrap());
    let el = n.element().map(Arc::as_ref);
    let url = reached.map_or(n.url.as_str(), |r| &r.url);
    let found_name = reached.and_then(|r| text(&r.filename));
    let mut name = Some(found_name.unwrap_or(&n.label).to_string());
    let mut link_name = false;
    let mut map = Map::new();
    if let Some(el) = el {
        let page = text(&el.found_on).or_else(|| crawl.map(Crawl::page_url));
        let referrer = reached.and_then(|r| text(&r.referrer)).or(page);
        put(&mut map, "referrer", referrer);
        put(&mut map, "browser_context", page.map(|page| json!({ "page_url": page })));
        let hints = crawl.and_then(|c| c.page.as_ref()).map(|p| &p.password_hints).filter(|h| !h.is_empty());
        put(&mut map, "password_hints", hints.map(|h| json!(h)));
        let mirrors: Vec<Value> = el.mirrors.iter().filter(|m| !m.url.is_empty() && m.url != url).map(|m| {
            let mut mirror = Map::new();
            mirror.insert("url".into(), json!(m.url));
            put(&mut mirror, "host", text(&m.host));
            put(&mut mirror, "found_on", text(&m.found_on));
            Value::Object(mirror)
        }).collect();
        put(&mut map, "alternate_urls", (!mirrors.is_empty()).then_some(mirrors));
        put(&mut map, "media_options", Some(el.media_options.clone()).filter(|m| !m.is_null()));
        put(&mut map, "selected_item_ids", text(&el.item_id).map(|id| json!([id])));
        let package = text(&el.package_name).or(text(&el.multipart_base));
        let album = el.media_options["trackMetadata"]["album"].as_str().map(str::trim).and_then(text);
        let in_collection = !el.group_path.is_empty() || !el.collection_subtype.is_empty() || !el.media_options["trackMetadata"].is_null();
        if let Some(package) = package.filter(|_| el.is_multipart) {
            let mirror = text(&el.mirror_host).or(text(&el.host)).unwrap_or("").to_lowercase();
            let scope = text(&mirror).or(text(&el.logical_group_id)).unwrap_or("explore");
            map.insert("package_key".into(), json!(format!("{scope}:{}", package.to_lowercase())));
            let shown = if n.host_name.is_empty() || n.release.is_empty() { package } else { &n.release };
            map.insert("package_name".into(), json!(shown));
            put(&mut map, "package_part_number", el.multipart_part);
            put(&mut map, "package_part_count", el.multipart_total);
            map.insert("package_kind".into(), json!("archive"));
            put(&mut map, "mirror_host", text(&mirror));
            let label = name.clone().unwrap_or_default();
            match el.multipart_part.filter(|p| *p > 0) {
                Some(part) if !VOLUME.is_match(&label) && !label.to_lowercase().contains(&package.to_lowercase()) => {
                    name = Some(format!("{package} - Part {part}"));
                }
                _ => link_name = n.link_text && found_name.is_none(),
            }
        } else if in_collection {
            let title = album.or(text(&el.package_name)).or(el.group_path.first().and_then(|g| text(g)));
            if let Some(title) = title {
                map.insert("package_name".into(), json!(title));
                put(&mut map, "package_part_number", el.track_number.or(el.multipart_part.map(i64::from)));
                put(&mut map, "package_part_count", el.multipart_total);
                map.insert("package_kind".into(), json!("collection"));
                let kind = text(&el.collection_subtype).unwrap_or(if album.is_some() { "album" } else { "collection" });
                map.insert("collection_subtype".into(), json!(kind));
            }
        } else {
            link_name = (n.link_text || !n.is(NodeType::File)) && found_name.is_none();
        }
        if reached.is_some() && !el.is_multipart && found_name.is_none() {
            name = None; // A button's text is no file name.
        }
    }
    put(&mut map, "release_name", text(&n.release).filter(|_| n.host_name.is_empty()));
    put(&mut map, "add_anyway", again.then_some(true));
    put(&mut map, "name_source", (link_name && name.is_some()).then_some("link"));
    // Any of the fields above needs Python, which wants a key; a plain link is added natively.
    let keyed = !map.is_empty();
    put(&mut map, "idempotency_key", keyed.then(new_id));
    put(&mut map, "display_name", name);
    map.insert("url".into(), json!(url));
    map.insert("destination".into(), json!(folder));
    map.insert("auto_extract".into(), json!(archive.extract));
    map.insert("package_subfolder".into(), json!(archive.subfolder));
    map.insert("delete_archives_after_extract".into(), json!(archive.delete_after));
    Value::Object(map)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(kind: NodeType, element: Value) -> (Node, Vec<Crawl>) {
        let element: Element = serde_json::from_value(element).unwrap();
        let origin = Origin::Matrix { element: Arc::new(element.clone()), crawl: "x1".into() };
        let node = Node { url: element.target_url.clone(), ..Node::new("m:x1:1", kind, "Label", origin) };
        (node, vec![Crawl { id: "x1".into(), url: "https://site.test/p".into(), source_url: Some("https://site.test/".into()), ..Default::default() }])
    }

    #[test]
    fn each_kind_of_row_takes_its_own_path() {
        let (link, crawls) = row(NodeType::Link, json!({ "tag": "a", "target_url": "https://h.test/a" }));
        let go = |n: &Node, headless| plan_follow(n, &crawls, headless, None, false, "r");
        assert_eq!(go(&link, false), Follow::Explore { url: "https://h.test/a".into(), source_url: Some("https://site.test/p".into()) });
        let Follow::Ask(plan) = go(&link, true) else { panic!() };
        assert_eq!(plan.params, json!({ "url": "https://site.test/p", "source_url": "https://site.test/", "explore_progress_id": "r",
            "button_hint": { "text": "Label", "href": "https://h.test/a", "tag": "a" } }));
        let (short, _) = row(NodeType::Link, json!({ "tag": "a", "target_url": "https://s.test/1", "is_shortlink": true, "method": "GET" }));
        let Follow::Ask(plan) = go(&short, false) else { panic!() };
        assert_eq!((plan.method, &plan.params), ("shortlink_resolve", &json!({ "url": "https://s.test/1", "source_url": "https://site.test/p",
            "explore_progress_id": "r", "method": "GET", "form_data": null, "explore": true })));
        assert_eq!(plan_follow(&Node::default(), &[], false, None, false, "r"), Follow::Nowhere);
    }

    #[test]
    fn an_answer_is_a_file_a_page_or_the_end() {
        let plan = FollowPlan { method: "follow_download", params: json!({}), via_browser: true, target: "https://a.test/1".into(), started_on: "https://a.test/p".into(), post: false };
        let read = |v: Value| serde_json::from_value::<Followed>(v).unwrap();
        assert_eq!(outcome(&plan, &read(json!({ "final_url": "https://a.test/1/", "hops": [] }))), Outcome::DeadEnd);
        assert_eq!(outcome(&plan, &read(json!({ "final_url": "", "error": "gone" }))), Outcome::Failed("gone".into()));
        assert_eq!(outcome(&plan, &read(json!({ "final_url": "x", "captcha": true }))), Outcome::Captcha);
        let page = read(json!({ "final_url": "https://b.test/2" }));
        assert_eq!(outcome(&plan, &page), Outcome::Found);
        assert_eq!(page_after(&plan, &page, &[]), Some(("https://b.test/2".into(), "https://a.test/p".into())));
        assert_eq!(page_after(&plan, &page, &["https://b.test/2/"]), None, "already open");
        assert_eq!(page_after(&plan, &read(json!({ "final_url": "https://b.test/2", "direct_url": "https://b.test/f.zip" })), &[]), None);
    }

    #[test]
    fn a_plain_link_stays_native_and_a_part_keeps_its_package() {
        let archive = ArchiveSettings { extract: true, subfolder: true, delete_after: false };
        let plain = Node { url: "https://h.test/a.zip".into(), ..Node::new("e:1", NodeType::File, "a.zip", Origin::Entry { id: "1".into() }) };
        assert_eq!(add_params(&plain, None, None, "D:/x", archive, false), json!({ "url": "https://h.test/a.zip", "destination": "D:/x",
            "display_name": "a.zip", "auto_extract": true, "package_subfolder": true, "delete_archives_after_extract": false }));
        let (part, crawls) = row(NodeType::File, json!({ "tag": "a", "target_url": "https://h.test/1", "host": "H.test", "is_multipart": true,
            "package_name": "Game", "multipart_part": 2, "multipart_total": 3, "mirrors": [{ "host": "m.test", "url": "https://m.test/1" }] }));
        let sent = add_params(&part, crawls.first(), None, "D:/x", archive, false);
        for (key, value) in [("package_key", json!("h.test:game")), ("package_part_number", json!(2)), ("package_part_count", json!(3)),
            ("display_name", json!("Game - Part 2")), ("referrer", json!("https://site.test/p")), ("browser_context", json!({ "page_url": "https://site.test/p" })),
            ("alternate_urls", json!([{ "url": "https://m.test/1", "host": "m.test" }]))] {
            assert_eq!(sent[key], value, "{key}");
        }
        assert!(sent["idempotency_key"].is_string());
    }
}
