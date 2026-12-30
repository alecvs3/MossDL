//! Pure-Rust static non-link download menu extractor (Buckets #1-#4).
//!
//! Extracts hidden-in-DOM panels, `data-*`/Base64 button URLs, Alpine `x-data` /
//! inline JSON mirror blobs, and `<form method="POST">` hidden-nonce actions in
//! <2 ms and 0 MB browser RAM, strictly filtering static asset URL noise.

use std::collections::{BTreeMap, HashSet};
use std::sync::OnceLock;

use base64::Engine as _;
use regex::Regex;
use scraper::{Html, Selector};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use url::Url;

#[derive(Debug, Deserialize)]
pub struct DomExtractMenusRequest {
    pub html: String,
    #[serde(default)]
    pub base_url: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ExtractedMenuLink {
    pub bucket: String, // "hidden_panel" | "data_attr" | "alpine_json" | "form_post"
    pub label: String,
    pub group: String,
    pub url: String,
    pub method: String,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub form_inputs: BTreeMap<String, String>,
}

#[derive(Debug, Serialize)]
pub struct DomExtractMenusResponse {
    pub items: Vec<ExtractedMenuLink>,
    pub elapsed_us: u64,
}

pub fn handle_dom_extract_menus(params: &Value) -> Result<Value, String> {
    let req: DomExtractMenusRequest =
        serde_json::from_value(params.clone()).map_err(|e| format!("invalid dom_extract_menus params: {e}"))?;
    let t0 = std::time::Instant::now();
    let items = extract_static_menus(&req.html, &req.base_url);
    serde_json::to_value(DomExtractMenusResponse {
        items,
        elapsed_us: t0.elapsed().as_micros() as u64,
    })
    .map_err(|e| e.to_string())
}

pub fn extract_static_menus(html: &str, base_url: &str) -> Vec<ExtractedMenuLink> {
    let base = Url::parse(base_url).ok();
    let doc = Html::parse_document(html);
    let mut items = Vec::new();
    let mut seen: HashSet<(String, String)> = HashSet::new();

    let mut push = |bucket: &str, label: String, group: String, raw_url: &str, method: &str, form_inputs: BTreeMap<String, String>| {
        let Some(url) = resolve_download_candidate(base.as_ref(), raw_url) else {
            return;
        };
        if seen.insert((method.to_owned(), url.clone())) {
            items.push(ExtractedMenuLink {
                bucket: bucket.to_owned(),
                label: clean_label(&label, &url),
                group: group.trim().to_owned(),
                url,
                method: method.to_owned(),
                form_inputs,
            });
        }
    };

    // --- Bucket #1: Hidden-in-DOM panels (<details>, data-bs-target, aria-controls) ---
    let details_sel = Selector::parse("details").unwrap();
    let summary_sel = Selector::parse("summary").unwrap();
    let a_sel = Selector::parse("a[href]").unwrap();
    for det in doc.select(&details_sel) {
        let group = det
            .select(&summary_sel)
            .next()
            .map(|s| s.text().collect::<String>())
            .unwrap_or_default();
        for a in det.select(&a_sel) {
            if let Some(href) = a.value().attr("href") {
                push("hidden_panel", a.text().collect::<String>(), group.clone(), href, "GET", BTreeMap::new());
            }
        }
    }

    let trigger_sel = Selector::parse("[data-bs-target], [data-target], [aria-controls]").unwrap();
    for trig in doc.select(&trigger_sel) {
        let target_raw = trig
            .value()
            .attr("data-bs-target")
            .or_else(|| trig.value().attr("data-target"))
            .or_else(|| trig.value().attr("aria-controls"))
            .unwrap_or("")
            .trim();
        let target_id = target_raw.trim_start_matches('#');
        if target_id.is_empty() || !target_id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_') {
            continue;
        }
        let group = trig.text().collect::<String>();
        if let Ok(panel_sel) = Selector::parse(&format!("#{target_id} a[href]")) {
            for a in doc.select(&panel_sel) {
                if let Some(href) = a.value().attr("href") {
                    push("hidden_panel", a.text().collect::<String>(), group.clone(), href, "GET", BTreeMap::new());
                }
            }
        }
    }

    // --- Bucket #2: data-* / Base64 / inline onclick attribute buttons ---
    const DATA_ATTRS: &[&str] = &["data-url", "data-href", "data-link", "data-download", "data-file", "data-mirror"];
    let attr_sel = Selector::parse("[data-url], [data-href], [data-link], [data-download], [data-file], [data-mirror], [onclick]").unwrap();
    for el in doc.select(&attr_sel) {
        let label = el.text().collect::<String>();
        for &attr in DATA_ATTRS {
            if let Some(val) = el.value().attr(attr) {
                if let Some(decoded) = try_decode_b64_url(val) {
                    push("data_attr", label.clone(), String::new(), &decoded, "GET", BTreeMap::new());
                } else {
                    push("data_attr", label.clone(), String::new(), val, "GET", BTreeMap::new());
                }
            }
        }
        if let Some(onclick) = el.value().attr("onclick") {
            for u in extract_urls_from_js(onclick) {
                push("data_attr", label.clone(), String::new(), &u, "GET", BTreeMap::new());
            }
        }
    }

    // --- Bucket #3: Alpine x-data & inline JSON / script mirror blobs ---
    let xdata_sel = Selector::parse("[x-data]").unwrap();
    for el in doc.select(&xdata_sel) {
        if let Some(xdata) = el.value().attr("x-data") {
            for u in extract_urls_from_js(xdata) {
                push("alpine_json", String::new(), "alpine".to_owned(), &u, "GET", BTreeMap::new());
            }
        }
    }

    let script_sel = Selector::parse("script").unwrap();
    for sc in doc.select(&script_sel) {
        if sc.value().attr("src").is_some() {
            continue;
        }
        let body = sc.text().collect::<String>();
        if body.len() > 200_000 || body.trim().is_empty() {
            continue;
        }
        let low = body.to_ascii_lowercase();
        let looks_like_mirror_blob = low.contains("mirror")
            || low.contains("download")
            || low.contains("__next_data__")
            || low.contains("filekeeper")
            || low.contains("vikingfile")
            || low.contains("datanodes")
            || low.contains("gofile")
            || low.contains("voidfiles")
            || low.contains("mediafire")
            || low.contains("pixeldrain")
            || low.contains("atob(");
        if looks_like_mirror_blob {
            for u in extract_urls_from_js(&body) {
                push("alpine_json", String::new(), "script_data".to_owned(), &u, "GET", BTreeMap::new());
            }
        }
    }

    // --- Bucket #4: HTML <form method="POST"> with hidden nonce inputs ---
    let form_sel = Selector::parse("form").unwrap();
    let input_sel = Selector::parse("input[name]").unwrap();
    let btn_sel = Selector::parse("button, input[type='submit']").unwrap();
    for form in doc.select(&form_sel) {
        let method = form.value().attr("method").unwrap_or("GET").trim().to_ascii_uppercase();
        if method != "POST" {
            continue;
        }
        let action = form.value().attr("action").unwrap_or(base_url).trim();
        let mut inputs = BTreeMap::new();
        for inp in form.select(&input_sel) {
            let itype = inp.value().attr("type").unwrap_or("text").to_ascii_lowercase();
            if itype == "hidden" || itype == "submit" {
                if let Some(name) = inp.value().attr("name") {
                    inputs.insert(name.to_owned(), inp.value().attr("value").unwrap_or("").to_owned());
                }
            }
        }
        let label = form
            .select(&btn_sel)
            .next()
            .map(|b| {
                let txt = b.text().collect::<String>();
                if txt.trim().is_empty() {
                    b.value().attr("value").unwrap_or("Download").to_owned()
                } else {
                    txt
                }
            })
            .unwrap_or_else(|| "Submit".to_owned());
        let label_low = label.to_ascii_lowercase();
        let action_low = action.to_ascii_lowercase();
        if label_low.contains("download")
            || label_low.contains("continue")
            || label_low.contains("get link")
            || action_low.contains("download")
            || action_low.contains("/go")
        {
            push("form_post", label, String::new(), action, "POST", inputs);
        }
    }

    items
}

fn extract_urls_from_js(src: &str) -> Vec<String> {
    static URL_RE: OnceLock<Regex> = OnceLock::new();
    static ATOB_RE: OnceLock<Regex> = OnceLock::new();
    let url_re = URL_RE.get_or_init(|| Regex::new(r#"https?:\\?/\\?/[^\s"'<>\\)\]}]+"#).unwrap());
    let atob_re = ATOB_RE.get_or_init(|| Regex::new(r#"atob\(\s*["']([A-Za-z0-9+/=]{12,512})["']\s*\)"#).unwrap());

    let mut out = Vec::new();
    for m in url_re.find_iter(src) {
        out.push(m.as_str().replace(r"\/", "/"));
    }
    for cap in atob_re.captures_iter(src) {
        if let Some(decoded) = try_decode_b64_url(&cap[1]) {
            out.push(decoded);
        }
    }
    out
}

fn try_decode_b64_url(raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    if trimmed.len() < 12 || trimmed.contains(' ') || trimmed.starts_with("http") {
        return None;
    }
    let bytes = base64::engine::general_purpose::STANDARD.decode(trimmed).ok()?;
    let decoded = String::from_utf8(bytes).ok()?;
    let trimmed_dec = decoded.trim();
    if trimmed_dec.starts_with("http://") || trimmed_dec.starts_with("https://") {
        Some(trimmed_dec.to_owned())
    } else {
        None
    }
}

pub fn is_static_asset_noise(url: &str) -> bool {
    let low = url.to_ascii_lowercase();
    let path_part = low.split('?').next().unwrap_or(&low).split('#').next().unwrap_or(&low);
    const NOISE_EXTS: &[&str] = &[
        ".webp", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".bmp",
        ".css", ".js", ".mjs", ".woff", ".woff2", ".ttf", ".eot", ".map",
    ];
    if NOISE_EXTS.iter().any(|ext| path_part.ends_with(ext)) {
        return true;
    }
    const NOISE_SUBSTRS: &[&str] = &[
        "w3.org/2000/svg",
        "w3.org/1999/",
        "schema.org",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "/avatars/",
        "/screenshots/",
        "/wp-content/plugins/",
        "/wp-content/themes/",
    ];
    NOISE_SUBSTRS.iter().any(|s| low.contains(s))
}

fn resolve_download_candidate(base: Option<&Url>, raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    if trimmed.is_empty()
        || trimmed.starts_with('#')
        || trimmed.starts_with("javascript:")
        || trimmed.starts_with("mailto:")
        || trimmed.starts_with("data:")
    {
        return None;
    }
    let resolved = if let Ok(u) = Url::parse(trimmed) {
        u
    } else {
        base?.join(trimmed).ok()?
    };
    if resolved.scheme() != "http" && resolved.scheme() != "https" {
        return None;
    }
    let s = resolved.to_string();
    if is_static_asset_noise(&s) {
        return None;
    }
    Some(s)
}

fn clean_label(raw: &str, url: &str) -> String {
    let collapsed = raw.split_whitespace().collect::<Vec<_>>().join(" ");
    if !collapsed.is_empty() {
        return collapsed.chars().take(80).collect();
    }
    Url::parse(url)
        .ok()
        .and_then(|u| u.host_str().map(str::to_owned))
        .unwrap_or_else(|| url.chars().take(60).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extracts_all_four_buckets_and_filters_asset_noise() {
        let html = r##"
            <html><body>
              <!-- Bucket 1: hidden panel -->
              <button data-bs-target="#v19i-panel">Version v19i</button>
              <div id="v19i-panel" style="display:none">
                <a href="https://filekeeper.net/zo8bs4/Among_Us.rar">Filekeeper</a>
              </div>
              <!-- Bucket 2: data-href base64 -->
              <button data-href="aHR0cHM6Ly92aWtpbmdmaWxlLmNvbS9mL2FiYzEyMw==">VikingFile</button>
              <!-- Bucket 3: Alpine x-data mirrors + noise -->
              <div x-data="{ mirrors: { voidfiles: 'https://voidfiles.org/dl/1', datanodes: 'https://datanodes.to/dl/2', img: 'https://site.test/avatars/u1.webp', svg: 'http://www.w3.org/2000/svg' } }">
                <button @click="selectMirror('voidfiles')">VoidFiles</button>
              </div>
              <!-- Bucket 4: POST form with hidden CSRF token -->
              <form method="POST" action="/download">
                <input type="hidden" name="_token" value="csrf123">
                <button type="submit">Download Now</button>
              </form>
            </body></html>
        "##;

        let items = extract_static_menus(html, "https://cracked-games.org/among-us-free-download");
        let urls: Vec<&str> = items.iter().map(|i| i.url.as_str()).collect();
        assert!(urls.contains(&"https://filekeeper.net/zo8bs4/Among_Us.rar"));
        assert!(urls.contains(&"https://vikingfile.com/f/abc123"));
        assert!(urls.contains(&"https://voidfiles.org/dl/1"));
        assert!(urls.contains(&"https://datanodes.to/dl/2"));
        assert!(urls.contains(&"https://cracked-games.org/download"));
        // Static asset noise must be excluded
        assert!(!urls.iter().any(|u| u.contains(".webp") || u.contains("w3.org/2000/svg")));
        let form = items.iter().find(|i| i.bucket == "form_post").unwrap();
        assert_eq!(form.method, "POST");
        assert_eq!(form.form_inputs.get("_token").map(String::as_str), Some("csrf123"));
    }
}
