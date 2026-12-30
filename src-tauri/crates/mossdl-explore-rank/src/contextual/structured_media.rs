//! OpenGraph & JSON-LD structured media extraction and detail-page title upgrade.
//! Port of `extract_best_page_title` & `extract_structured_media` in `engine/live_dom_extractor.py`.

use std::collections::{BTreeMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use scraper::{Html, Selector};
use serde_json::Value;
use url::Url;

use crate::dom_tools::{is_ad_domain, percent_decode, resolve_url, CleanedElementDto};

const JSONLD_ENTITY_TYPES: &[&str] = &[
    "videogame", "softwareapplication", "mobileapplication", "webapplication", "movie",
    "tvseries", "tvepisode", "musicalbum", "musicrecording", "book", "product", "article",
    "newsarticle", "blogposting", "creativework", "mediaobject", "videoobject",
];

fn norm_brand(s: &str) -> String {
    s.to_ascii_lowercase()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .collect()
}

fn site_brand_tokens(base_url: &str) -> HashSet<String> {
    let mut out = HashSet::new();
    if let Ok(u) = Url::parse(base_url) {
        if let Some(h) = u.host_str() {
            let clean = h.to_ascii_lowercase();
            let clean = clean.strip_prefix("www.").unwrap_or(&clean);
            out.insert(norm_brand(clean));
            if let Some(first) = clean.split('.').next() {
                if !first.is_empty() {
                    out.insert(norm_brand(first));
                }
            }
        }
    }
    out
}

fn is_informative_title(val: &str, brand_tokens: &HashSet<String>) -> bool {
    let norm = norm_brand(val);
    !norm.is_empty() && !brand_tokens.contains(&norm)
}

pub fn extract_best_page_title(html: &str, base_url: &str, current_title: &str) -> String {
    let cur = current_title.split_whitespace().collect::<Vec<_>>().join(" ");
    let brand_tokens = site_brand_tokens(base_url);
    let is_empty = cur.is_empty();
    if !is_empty && !brand_tokens.contains(&norm_brand(&cur)) {
        return cur;
    }
    if html.is_empty() {
        return cur;
    }
    let path = Url::parse(base_url)
        .ok()
        .map(|u| u.path().trim_matches('/').to_string())
        .unwrap_or_default();
    if !is_empty && path.is_empty() {
        return cur;
    }

    let doc = Html::parse_document(html);
    let ld_sel = Selector::parse(r#"script[type="application/ld+json"]"#).unwrap();
    for s in doc.select(&ld_sel) {
        let raw = s.text().collect::<String>();
        let trimmed = raw.trim();
        if trimmed.is_empty() || trimmed.len() > 250_000 {
            continue;
        }
        let Ok(data) = serde_json::from_str::<Value>(trimmed) else {
            continue;
        };
        let nodes: Vec<&Value> = match &data {
            Value::Array(arr) => arr.iter().collect(),
            Value::Object(map) => {
                if let Some(Value::Array(g)) = map.get("@graph") {
                    g.iter().collect()
                } else {
                    vec![&data]
                }
            }
            _ => continue,
        };
        for node in nodes {
            let Some(obj) = node.as_object() else { continue };
            let matches_type = match obj.get("@type") {
                Some(Value::String(t)) => JSONLD_ENTITY_TYPES.contains(&t.to_ascii_lowercase().as_str()),
                Some(Value::Array(arr)) => arr.iter().any(|v| {
                    v.as_str()
                        .is_some_and(|t| JSONLD_ENTITY_TYPES.contains(&t.to_ascii_lowercase().as_str()))
                }),
                _ => false,
            };
            if !matches_type {
                continue;
            }
            for key in ["name", "headline"] {
                if let Some(val) = obj.get(key).and_then(Value::as_str) {
                    if is_informative_title(val, &brand_tokens) {
                        return val
                            .split_whitespace()
                            .collect::<Vec<_>>()
                            .join(" ")
                            .chars()
                            .take(160)
                            .collect();
                    }
                }
            }
        }
    }
    if !is_empty {
        return cur;
    }

    let meta_sel = Selector::parse("meta[property], meta[name]").unwrap();
    for m in doc.select(&meta_sel) {
        let key = m
            .value()
            .attr("property")
            .or_else(|| m.value().attr("name"))
            .unwrap_or("")
            .to_ascii_lowercase();
        if matches!(key.as_str(), "og:title" | "twitter:title") {
            if let Some(val) = m.value().attr("content") {
                if is_informative_title(val, &brand_tokens) {
                    return val
                        .split_whitespace()
                        .collect::<Vec<_>>()
                        .join(" ")
                        .chars()
                        .take(160)
                        .collect();
                }
            }
        }
    }

    let h1_sel = Selector::parse("h1").unwrap();
    for h1 in doc.select(&h1_sel) {
        let val = h1.text().collect::<Vec<_>>().join(" ");
        if is_informative_title(&val, &brand_tokens) {
            return val
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ")
                .chars()
                .take(160)
                .collect();
        }
    }
    cur
}

fn leaf_label(url: &str, fallback: &str) -> String {
    let leaf = Url::parse(url)
        .ok()
        .and_then(|u| u.path().rsplit('/').next().map(percent_decode))
        .unwrap_or_default();
    let trimmed = leaf.trim();
    if !trimmed.is_empty() && trimmed.contains('.') && trimmed.len() <= 120 {
        trimmed.to_string()
    } else {
        fallback.to_string()
    }
}

fn walk_jsonld_media(val: &Value, out: &mut Vec<(String, String)>) {
    match val {
        Value::Array(arr) => {
            for item in arr {
                walk_jsonld_media(item, out);
            }
        }
        Value::Object(map) => {
            let caption = map
                .get("name")
                .or_else(|| map.get("caption"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            for key in ["contentUrl", "embedUrl", "downloadUrl"] {
                if let Some(s) = map.get(key).and_then(Value::as_str) {
                    if s.starts_with("http://") || s.starts_with("https://") {
                        out.push((s.to_string(), caption.clone()));
                    }
                }
            }
            for (k, v) in map {
                if k == "image" {
                    if let Some(s) = v.as_str() {
                        if s.starts_with("http://") || s.starts_with("https://") {
                            out.push((s.to_string(), caption.clone()));
                        }
                    } else {
                        walk_jsonld_media(v, out);
                    }
                } else if matches!(v, Value::Object(_) | Value::Array(_)) {
                    walk_jsonld_media(v, out);
                }
            }
        }
        _ => {}
    }
}

pub fn extract_structured_media(html: &str, base_url: &str) -> Vec<CleanedElementDto> {
    static SKIP_RE: OnceLock<Regex> = OnceLock::new();
    if html.is_empty() {
        return Vec::new();
    }
    let skip_re = SKIP_RE.get_or_init(|| {
        Regex::new(r"(?i)(?:favicon|apple-touch-icon|sprite|logo[-_.]|avatar|badge|pixel\.gif|1x1\.|blank\.gif|\.svg(?:$|\?))").unwrap()
    });
    let doc = Html::parse_document(html);
    let mut seen: HashSet<String> = HashSet::new();
    let mut out: Vec<CleanedElementDto> = Vec::new();

    let mut add = |raw_url: &str, label: &str, fallback: &str| {
        let cleaned = raw_url.trim();
        let resolved = if base_url.is_empty() {
            cleaned.to_string()
        } else {
            resolve_url(base_url, cleaned)
        };
        let Ok(parsed) = Url::parse(&resolved) else {
            return;
        };
        if !matches!(parsed.scheme(), "http" | "https") || parsed.host_str().is_none() {
            return;
        }
        if !seen.insert(resolved.clone()) || is_ad_domain(&resolved) || skip_re.is_match(&resolved) {
            return;
        }
        let mut attrs = BTreeMap::new();
        attrs.insert("data-source".to_string(), "structured_meta".to_string());
        out.push(CleanedElementDto {
            tag: "a".to_string(),
            text: if !label.is_empty() {
                label.to_string()
            } else {
                leaf_label(&resolved, fallback)
            },
            target_url: resolved,
            method: "GET".to_string(),
            form_inputs: BTreeMap::new(),
            element_id: String::new(),
            element_classes: vec!["structured-media".to_string()],
            attributes: attrs,
            is_ad: false,
            filter_reason: String::new(),
            context_hint: String::new(),
            dom_region: String::new(),
            section_heading: String::new(),
            spoiler_depth: 0,
            is_image: false,
        });
    };

    let meta_sel = Selector::parse("meta[property], meta[name]").unwrap();
    for m in doc.select(&meta_sel) {
        let prop = m
            .value()
            .attr("property")
            .or_else(|| m.value().attr("name"))
            .unwrap_or("")
            .to_ascii_lowercase();
        if matches!(
            prop.as_str(),
            "og:image" | "og:image:url" | "og:image:secure_url" | "twitter:image"
                | "og:video" | "og:video:url" | "og:video:secure_url" | "og:audio"
        ) {
            if let Some(val) = m.value().attr("content") {
                let fb = if prop.contains("video") {
                    "Embedded video"
                } else {
                    "Embedded image"
                };
                add(val, "", fb);
            }
        }
    }

    let ld_sel = Selector::parse(r#"script[type="application/ld+json"]"#).unwrap();
    for s in doc.select(&ld_sel) {
        let raw = s.text().collect::<String>();
        let trimmed = raw.trim();
        if trimmed.is_empty() || trimmed.len() > 250_000 {
            continue;
        }
        if let Ok(data) = serde_json::from_str::<Value>(trimmed) {
            let mut found = Vec::new();
            walk_jsonld_media(&data, &mut found);
            for (u, cap) in found {
                add(&u, &cap, "Media asset");
            }
        }
    }
    out
}
