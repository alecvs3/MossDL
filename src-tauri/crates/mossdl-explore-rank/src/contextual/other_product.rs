//! Other-product helpers, site files, help pages, and own-hosted-file prioritization.
//! Exact port of `engine/explore_other_product.py`.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use url::Url;

use super::intent::on_code_host;
use crate::dom_tools::{extract_host, is_storage_host, percent_decode, CleanedElementDto, MatrixElementDto};

pub const HELD_SCORE: i32 = 45;
pub const OWN_FILE_SCORE: i32 = 95;
const OWN_SHARE: f64 = 0.75;

const GENERIC_WORDS: &[&str] = &[
    "app", "apps", "software", "program", "tool", "tools", "utility", "client", "desktop",
    "mobile", "edition", "version", "release", "latest", "free", "full", "portable", "installer",
    "install", "setup", "download", "downloader", "downloads", "file", "files", "package",
    "windows", "win", "mac", "macos", "linux", "android", "bit", "the", "and", "for", "with",
    "from", "new", "pro", "plus", "lite", "home", "page", "site",
];

const RELEASE_WORDS: &[&str] = &[
    "web", "flac", "mp3", "wav", "aac", "alac", "lossless", "vinyl", "single", "album", "remux",
    "bluray", "webrip", "bdrip", "dvdrip", "hdtv", "hevc", "repack", "multi", "part", "rar",
    "zip", "iso", "html", "htm",
];

fn names(text: &str) -> HashSet<String> {
    static WORD_RE: OnceLock<Regex> = OnceLock::new();
    let re = WORD_RE.get_or_init(|| Regex::new(r"[a-z]+").unwrap());
    let decoded = percent_decode(text).to_ascii_lowercase();
    re.find_iter(&decoded)
        .map(|m| m.as_str())
        .filter(|w| w.len() >= 3 && !GENERIC_WORDS.contains(w))
        .map(str::to_string)
        .collect()
}

pub fn squash_alpha(text: &str) -> String {
    percent_decode(text)
        .to_ascii_lowercase()
        .chars()
        .filter(|c| c.is_ascii_alphabetic())
        .collect()
}

pub fn is_other_program_article(label: &str, title: &str) -> bool {
    static VER_RE: OnceLock<Regex> = OnceLock::new();
    let own = names(label);
    let about = names(title);
    if own.is_empty()
        || about.is_empty()
        || !VER_RE
            .get_or_init(|| Regex::new(r"(?i)\bv?\d+\.\d+").unwrap())
            .is_match(label)
    {
        return false;
    }
    let sq_label = squash_alpha(label);
    let sq_title = squash_alpha(title);
    !about.iter().any(|w| sq_label.contains(w)) && !own.iter().any(|w| sq_title.contains(w))
}

pub fn marks_main_content(raw: &[CleanedElementDto]) -> bool {
    raw.iter()
        .any(|el| matches!(el.dom_region.as_str(), "article" | "main"))
}

fn is_helper_name(text: &str) -> bool {
    static HELPER_RE: OnceLock<Regex> = OnceLock::new();
    let re = HELPER_RE.get_or_init(|| {
        Regex::new(r"(?i)(?:^|[^a-z])(?:microsoft[ ._-]?edge|msedge|edge[ ._-]?(?:setup|webview2?)|webview2|google[ ._-]?chrome|chrome[ ._-]?(?:setup|standalone)|firefox[ ._-]?(?:setup|installer)|opera[ ._-]?setup|vc[ ._-]?redist|vcredist|directx|dxwebsetup|dotnet[ ._-]?(?:fx|runtime)|ndp\d+|winrar|7[ _-]?zip|7z\d{3,4})(?:$|[^a-z])").unwrap()
    });
    re.is_match(text)
}

pub fn hold_back_helpers(items: &mut [MatrixElementDto], title: &str) -> usize {
    let about = names(title);
    if about.is_empty() || is_helper_name(title) {
        return 0;
    }
    let files: Vec<(usize, String)> = items
        .iter()
        .enumerate()
        .filter(|(_, item)| {
            item.payload_role == "core_payload"
                && !item.is_chrome
                && !item.is_multipart
                && item.target_url.starts_with("http")
        })
        .map(|(i, item)| {
            let path = Url::parse(&item.target_url)
                .ok()
                .map(|u| percent_decode(u.path()))
                .unwrap_or_default();
            (i, path)
        })
        .collect();
    let helpers: HashSet<usize> = files
        .iter()
        .filter(|(i, path)| {
            let leaf = path.rsplit('/').next().unwrap_or("");
            is_helper_name(leaf) && items[*i].score > HELD_SCORE
        })
        .map(|(i, _)| *i)
        .collect();
    if helpers.is_empty() {
        return 0;
    }
    let has_own = files.iter().any(|(i, path)| {
        if helpers.contains(i) {
            return false;
        }
        let sq = squash_alpha(path);
        about.iter().any(|w| sq.contains(w))
    });
    if !has_own {
        return 0;
    }
    for &idx in &helpers {
        items[idx].score = HELD_SCORE;
        items[idx].category = "candidate".to_string();
        items[idx].is_best = false;
    }
    helpers.len()
}

fn title_words(text: &str) -> Vec<String> {
    let decoded = percent_decode(text).to_lowercase();
    decoded
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| {
            let min_len = if w.is_ascii() { 3 } else { 2 };
            w.chars().count() >= min_len
                && !w.chars().any(|c| c.is_ascii_digit())
                && !GENERIC_WORDS.contains(w)
                && !RELEASE_WORDS.contains(w)
        })
        .map(str::to_string)
        .collect()
}

fn named_after(name: &str, title: &str) -> Option<bool> {
    let words = title_words(name);
    if words.is_empty() {
        return None;
    }
    let title_ws = title_words(title);
    let about: HashSet<&str> = title_ws.iter().map(String::as_str).collect();
    let joined = title_ws.join("");
    let found = words
        .iter()
        .filter(|w| about.contains(w.as_str()) || (w.len() >= 6 && joined.contains(w.as_str())))
        .count();
    let ok = (found as f64 / words.len() as f64) >= OWN_SHARE
        && (words.len() > 1 || words[0].len() >= 4);
    Some(ok)
}

fn hosted_name(item: &MatrixElementDto) -> String {
    static GROUP_TAG: OnceLock<Regex> = OnceLock::new();
    let leaf = Url::parse(&item.target_url)
        .ok()
        .map(|u| percent_decode(u.path()))
        .unwrap_or_default();
    let leaf = leaf.trim_end_matches('/').rsplit('/').next().unwrap_or("");
    let stripped_leaf = leaf
        .strip_suffix(".html")
        .or_else(|| leaf.strip_suffix(".htm"))
        .or_else(|| leaf.strip_suffix(".HTML"))
        .unwrap_or(leaf);
    let group_re = GROUP_TAG.get_or_init(|| Regex::new(r"-[A-Z0-9]{2,10}$").unwrap());
    for cand in [item.text.trim(), stripped_leaf] {
        if let Some((stem, ext)) = cand.rsplit_once('.') {
            if !stem.is_empty() && mossdl_file_types::extension_category(ext).is_some() {
                return group_re.replace(stem, "").into_owned();
            }
        }
    }
    String::new()
}

pub fn is_site_file(url: &str, page_url: &str, title: &str) -> bool {
    static SITE_FILE: OnceLock<Regex> = OnceLock::new();
    static SITE_TOPIC: OnceLock<Regex> = OnceLock::new();
    let host = extract_host(url);
    let here = extract_host(page_url);
    if host != here || on_code_host(&host) {
        return false;
    }
    let path = Url::parse(url)
        .ok()
        .map(|u| u.path().to_string())
        .unwrap_or_default();
    let sf = SITE_FILE.get_or_init(|| {
        Regex::new(r"(?i)/(?:(?:rss|atom|feeds?|sitemap|opensearch|osd|manifest|site|browserconfig|robots|wlwmanifest)[\w-]*\.(?:xml|json|webmanifest|txt|rss|atom)(?:\.gz)?|[^/]+\.(?:webmanifest|rss|atom))$").unwrap()
    });
    let st = SITE_TOPIC.get_or_init(|| {
        Regex::new(r"(?i)\b(?:rss|atom|feeds?|sitemaps?|opensearch|manifests?|robots)\b").unwrap()
    });
    sf.is_match(&path) && !st.is_match(title)
}

pub fn is_help_page(item: &MatrixElementDto) -> bool {
    static ABOUT_DL: OnceLock<Regex> = OnceLock::new();
    static HELP_LABEL: OnceLock<Regex> = OnceLock::new();
    static HELP_PATH: OnceLock<Regex> = OnceLock::new();
    static DL_WORD: OnceLock<Regex> = OnceLock::new();

    if item.tag != "a" || item.file_kind != "other" || !item.method.eq_ignore_ascii_case("GET") {
        return false;
    }
    let path = Url::parse(&item.target_url)
        .ok()
        .map(|u| u.path().to_string())
        .unwrap_or_default();
    let text_norm = item.text.split_whitespace().collect::<Vec<_>>().join(" ");
    let about_re = ABOUT_DL.get_or_init(|| {
        Regex::new(r"(?i)\bhow[- ]to\b|\bdownload(?:ing)? (?:tutorial|help|faqs?|instructions?)\b|^\W*(?:watch|read|see|view)\b.*\b(?:tutorial|guide|help|instructions?)\b").unwrap()
    });
    if about_re.is_match(&text_norm) && !item.is_shortlink && !is_storage_host(&item.host) {
        return true;
    }
    let dl = DL_WORD.get_or_init(|| Regex::new(r"(?i)\bdownload").unwrap());
    let hl = HELP_LABEL.get_or_init(|| {
        Regex::new(r"(?i)\b(?:help|how[- ]to|guides?|instructions?|tutorials?|faqs?|troubleshoot\w*)\b").unwrap()
    });
    let hp = HELP_PATH.get_or_init(|| {
        Regex::new(r"(?i)/(?:help|faqs?|guides?|tutorials?|troubleshooting|knowledge-?base|how-?to)(?:[/.]|$)|/how-to-").unwrap()
    });
    !dl.is_match(&item.text)
        && !path.to_ascii_lowercase().contains("download")
        && (hl.is_match(&item.text) || hp.is_match(&path))
}

pub fn hold_back_help(items: &mut [MatrixElementDto]) {
    let has_dl = items
        .iter()
        .any(|i| i.category == "high_utility" && !i.is_chrome && !is_help_page(i));
    if !has_dl {
        return;
    }
    for item in items.iter_mut() {
        if item.score > 35 && is_help_page(item) {
            item.score = 35;
            item.category = "secondary".to_string();
            item.is_best = false;
        }
    }
}

fn page_shape(url: &str) -> Vec<String> {
    let path = Url::parse(url)
        .ok()
        .map(|u| u.path().to_ascii_lowercase())
        .unwrap_or_default();
    let parts: Vec<&str> = path.split('/').filter(|p| !p.is_empty()).collect();
    let at = parts.iter().position(|p| {
        let mut chars = p.chars();
        matches!(chars.next(), Some(c) if c.is_ascii_digit())
            && p.chars().take_while(|c| c.is_ascii_digit()).count() > 0
            && p.chars()
                .skip_while(|c| c.is_ascii_digit())
                .next()
                .map(|c| !c.is_alphanumeric())
                .unwrap_or(true)
    });
    let Some(at) = at else {
        return Vec::new();
    };
    let mut out: Vec<String> = parts[..at].iter().map(|s| s.to_string()).collect();
    out.push("#".to_string());
    for _ in (at + 1)..parts.len() {
        out.push("*".to_string());
    }
    out
}

pub fn prefer_own_hosted_files(items: &mut [MatrixElementDto], title: &str, url: &str) -> usize {
    static ACTION_RE: OnceLock<Regex> = OnceLock::new();
    let action_re = ACTION_RE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:download|mirror|continue|proceed|click|get|server|direct)\b").unwrap()
    });
    let here = extract_host(url);
    let url_base = crate::dom_tools::urldefrag(url);
    let mut own = Vec::new();
    let mut unnamed = Vec::new();
    for (idx, item) in items.iter().enumerate() {
        if item.is_chrome
            || !item.method.eq_ignore_ascii_case("GET")
            || !item.target_url.starts_with("http")
        {
            continue;
        }
        if item.host != here
            && item.payload_role == "core_payload"
            && !matches!(item.file_kind.as_str(), "pictures" | "checksums")
            && is_storage_host(&item.host)
            && !on_code_host(&item.host)
        {
            match named_after(&hosted_name(item), title) {
                Some(true) => own.push(idx),
                None if !item.is_multipart => unnamed.push(idx),
                _ => {}
            }
        }
    }
    if own.is_empty() && unnamed.is_empty() {
        return 0;
    }
    let shape = page_shape(url);
    let mut others = Vec::new();
    let mut siblings = Vec::new();
    for (idx, item) in items.iter().enumerate() {
        if item.is_chrome
            || !item.method.eq_ignore_ascii_case("GET")
            || !item.target_url.starts_with("http")
            || item.host != here
            || item.tag != "a"
            || item.file_kind != "other"
            || crate::dom_tools::urldefrag(&item.target_url) == url_base
        {
            continue;
        }
        let leaf = Url::parse(&item.target_url)
            .ok()
            .map(|u| {
                u.path()
                    .trim_end_matches('/')
                    .rsplit('/')
                    .next()
                    .unwrap_or("")
                    .to_string()
            })
            .unwrap_or_default();
        let label = if !title_words(&item.text).is_empty() {
            item.text.as_str()
        } else {
            leaf.as_str()
        };
        if named_after(label, title) != Some(false) || action_re.is_match(&item.text) {
            continue;
        }
        if !shape.is_empty() && page_shape(&item.target_url) == shape {
            siblings.push(idx);
        } else if title_words(label).len() >= 2 {
            others.push(idx);
        }
    }
    let mut per_host: HashMap<&str, usize> = HashMap::new();
    for &i in &unnamed {
        *per_host.entry(items[i].host.as_str()).or_insert(0) += 1;
    }
    let max_per_host = per_host.values().copied().max().unwrap_or(0);
    let unique_sibs: HashSet<&str> = siblings.iter().map(|&i| items[i].target_url.as_str()).collect();
    if own.is_empty() && max_per_host >= unique_sibs.len().max(2) {
        return 0;
    }
    let hold_pool: Vec<usize> = if own.is_empty() {
        siblings
    } else {
        siblings.into_iter().chain(others).collect()
    };
    let mut held_count = 0usize;
    for i in hold_pool {
        if items[i].score > HELD_SCORE {
            items[i].score = HELD_SCORE;
            items[i].category = "secondary".to_string();
            items[i].is_best = false;
            held_count += 1;
        }
    }
    let single: Vec<usize> = own
        .into_iter()
        .filter(|&i| !items[i].is_multipart)
        .collect();
    let lead = single
        .iter()
        .copied()
        .enumerate()
        .max_by_key(|&(pos, i)| (items[i].is_best, items[i].score, std::cmp::Reverse(pos)))
        .map(|(_, i)| i);
    let level = single
        .iter()
        .map(|&i| items[i].score)
        .max()
        .unwrap_or(OWN_FILE_SCORE)
        .max(OWN_FILE_SCORE);
    for &i in &single {
        items[i].score = level;
        items[i].category = "high_utility".to_string();
    }
    let top = items
        .iter()
        .filter(|i| !i.is_chrome)
        .map(|i| i.score)
        .max()
        .unwrap_or(0);
    if let Some(lead_idx) = lead {
        if items[lead_idx].score >= top && !items.iter().any(|i| i.is_best) {
            items[lead_idx].is_best = true;
        }
    }
    held_count + single.len()
}
