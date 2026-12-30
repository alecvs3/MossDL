//! Format/quality-only download links ("FLAC", "MP3 320 kbps", "WEB-DL 1080p").
//! Exact port of `engine/explore_format_links.py`.

use std::collections::HashMap;
use std::sync::OnceLock;

use regex::Regex;
use url::Url;

use super::intent::on_code_host;
use crate::dom_tools::{extract_host, is_shortlink_host, is_storage_host, MatrixElementDto};

const KINDS: &[&str] = &[
    "music",
    "video",
    "archives",
    "applications",
    "disk_images",
    "documents",
    "ebooks",
];
const PROGRAM_KINDS: &[&str] = &["applications", "disk_images", "archives"];
const DESTINATION_KEYS: &[&str] = &[
    "url",
    "u",
    "link",
    "hash",
    "target",
    "to",
    "go",
    "encryptedurl",
    "id",
    "file",
    "dest",
    "destination",
];
const FILE_SERVER_LABELS: &[&str] = &[
    "dl", "dl1", "dl2", "dl3", "download", "downloads", "files", "file", "cdn", "cdn1", "cdn2",
    "mirror", "mirror1", "mirror2", "get", "s1", "s2", "s3", "storage", "static", "assets",
];

pub fn is_mirror_word(text: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)\bmirror\b|#\s*\d").unwrap())
        .is_match(text)
}

pub fn is_format_label(text: &str) -> bool {
    static QUALITY: OnceLock<Regex> = OnceLock::new();
    static FILLER: OnceLock<Regex> = OnceLock::new();
    static SPLIT: OnceLock<Regex> = OnceLock::new();

    if text.len() > 60 {
        return false;
    }
    let norm = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let q = QUALITY.get_or_init(|| {
        Regex::new(r"(?i)\b(?:\d{2,4}\s?(?:kbps|kbit/s|k)|\d{3,4}[pi]|[248]k|\d{2}[- ]?bits?|\d{2,3}(?:\.\d)?\s?khz|v0|vbr|cbr|kbps|uhd|fhd|hdr(?:10)?|remux|hevc|av1|[xh]\.?26[45]|web[- ]?(?:dl|rip)|blu-?ray|(?:bd|br|dvd|hd|cd|vinyl)[- ]?rip|hdtv|cd|lossless|hi-?res)\b").unwrap()
    });
    let filler = FILLER.get_or_init(|| {
        Regex::new(r"(?i)^(?:\d+(?:[.,]\d+)?|[kmg]i?b|web|hd|sd|audio|video|image|tracks?|format|quality|version|file|in|as|or|and|stereo|download|mirror|link)$").unwrap()
    });
    let split = SPLIT.get_or_init(|| Regex::new(r"[\s,/|+&()\[\]:#]+").unwrap());

    let mut strong = q.is_match(&norm);
    let cleaned = q.replace_all(&norm, " ");
    for word in split.split(&cleaned) {
        if word.is_empty() {
            continue;
        }
        if mossdl_file_types::extension_category(&word.to_ascii_lowercase())
            .is_some_and(|k| KINDS.contains(&k))
        {
            strong = true;
        } else if !filler.is_match(word) {
            return false;
        }
    }
    strong
}

pub fn is_media_format(text: &str) -> bool {
    static SPLIT: OnceLock<Regex> = OnceLock::new();
    if !is_format_label(text) {
        return false;
    }
    let split = SPLIT.get_or_init(|| Regex::new(r"[\s,/|+&()\[\]:#]+").unwrap());
    !split.split(text).any(|w| {
        mossdl_file_types::extension_category(&w.to_ascii_lowercase())
            .is_some_and(|k| PROGRAM_KINDS.contains(&k))
    })
}

pub fn is_gateway(url: &str, page_url: &str) -> bool {
    static FILTER_PATH: OnceLock<Regex> = OnceLock::new();
    static REDIR_PATH: OnceLock<Regex> = OnceLock::new();
    let Ok(parts) = Url::parse(url) else {
        return false;
    };
    if !matches!(parts.scheme(), "http" | "https") {
        return false;
    }
    let host = extract_host(url);
    let here = extract_host(page_url);
    if host.is_empty() || on_code_host(&host) {
        return false;
    }
    let fp = FILTER_PATH.get_or_init(|| {
        Regex::new(r"(?i)/(?:tags?|category|categories|genres?|formats?|quality|search|xfsearch|filter|label|artist)(?:/|$)").unwrap()
    });
    if fp.is_match(parts.path()) {
        return false;
    }
    if host != here && (is_storage_host(&host) || is_shortlink_host(&host)) {
        return true;
    }
    let query: HashMap<String, String> = parts
        .query_pairs()
        .map(|(k, v)| (k.to_ascii_lowercase(), v.into_owned()))
        .collect();
    let carries = query
        .iter()
        .any(|(k, v)| DESTINATION_KEYS.contains(&k.as_str()) && v.len() >= 16);
    let here_bare = here.strip_prefix("www.").unwrap_or(&here);
    let own_server = host != here
        && host
            .split_once('.')
            .map(|(sub, rest)| FILE_SERVER_LABELS.contains(&sub) && rest == here_bare)
            .unwrap_or(false);
    if own_server && (!query.is_empty() || !parts.path().trim_matches('/').is_empty()) {
        return true;
    }
    let rp = REDIR_PATH.get_or_init(|| {
        Regex::new(r"(?i)(?:^|/)(?:go|out|away|redirect|redir|dl|download|get|link|leech)(?:\.php)?/?$").unwrap()
    });
    let do_val = query.get("do").map(|s| s.to_ascii_lowercase()).unwrap_or_default();
    carries && (rp.is_match(parts.path()) || matches!(do_val.as_str(), "go" | "out" | "redirect"))
}

pub fn format_link_label(label: &str, title_attr: &str, url: &str, page_url: &str) -> String {
    let named = [label, title_attr]
        .into_iter()
        .find(|t| is_format_label(t))
        .unwrap_or("");
    if !named.is_empty() && is_gateway(url, page_url) {
        named.to_string()
    } else {
        String::new()
    }
}

pub fn star_best_format(format_indices: &[usize], items: &mut [MatrixElementDto]) {
    static LOSSLESS: OnceLock<Regex> = OnceLock::new();
    if format_indices.is_empty() {
        return;
    }
    if !format_indices.iter().all(|&i| is_media_format(&items[i].text)) {
        return;
    }
    let mut counts: HashMap<String, usize> = HashMap::new();
    for &i in format_indices {
        let key = items[i]
            .text
            .to_ascii_lowercase()
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ");
        *counts.entry(key).or_insert(0) += 1;
    }
    if counts.values().copied().max().unwrap_or(0) >= 3 {
        return;
    }
    let max_all = items
        .iter()
        .filter(|i| !i.is_chrome)
        .map(|i| i.score)
        .max()
        .unwrap_or(0);
    let max_fmt = format_indices.iter().map(|&i| items[i].score).max().unwrap_or(0);
    if max_all > max_fmt {
        return;
    }
    let lossless = LOSSLESS.get_or_init(|| {
        Regex::new(r"(?i)\b(?:flac|alac|ape|wav|aiff?|wavpack|wv|dsd|dsf|dff|lossless|hi-?res)\b").unwrap()
    });
    if let Some(&best_idx) = format_indices
        .iter()
        .min_by_key(|&&i| (is_mirror_word(&items[i].text), !lossless.is_match(&items[i].text)))
    {
        for (idx, item) in items.iter_mut().enumerate() {
            item.is_best = idx == best_idx;
        }
    }
}
