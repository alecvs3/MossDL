//! Background hero video demotion.
//! Exact port of `engine/background_media.py`.

use std::collections::HashSet;
use std::sync::OnceLock;

use regex::Regex;
use url::Url;

use crate::dom_tools::{percent_decode, resolve_url, MatrixElementDto};

fn background_videos(html: &str, url: &str) -> HashSet<String> {
    static VIDEO_RE: OnceLock<Regex> = OnceLock::new();
    static SRC_RE: OnceLock<Regex> = OnceLock::new();
    static AUTOPLAY: OnceLock<Regex> = OnceLock::new();
    static LOOP_RE: OnceLock<Regex> = OnceLock::new();
    static MUTED: OnceLock<Regex> = OnceLock::new();
    static CONTROLS: OnceLock<Regex> = OnceLock::new();

    let mut found = HashSet::new();
    if !html.to_ascii_lowercase().contains("autoplay") {
        return found;
    }
    let vid = VIDEO_RE.get_or_init(|| Regex::new(r"(?is)<video\b([^>]*)>(.*?)</video\s*>").unwrap());
    let src = SRC_RE.get_or_init(|| Regex::new(r#"(?i)\bsrc\s*=\s*["']([^"']+)["']"#).unwrap());
    let ap = AUTOPLAY.get_or_init(|| Regex::new(r"(?i)(?:^|\s)autoplay(?:[\s=/]|$)").unwrap());
    let lp = LOOP_RE.get_or_init(|| Regex::new(r"(?i)(?:^|\s)loop(?:[\s=/]|$)").unwrap());
    let mt = MUTED.get_or_init(|| Regex::new(r"(?i)(?:^|\s)muted(?:[\s=/]|$)").unwrap());
    let ct = CONTROLS.get_or_init(|| Regex::new(r"(?i)(?:^|\s)controls(?:[\s=/]|$)").unwrap());

    for cap in vid.captures_iter(html) {
        let tag = cap.get(1).map(|m| m.as_str()).unwrap_or("");
        let inner = cap.get(2).map(|m| m.as_str()).unwrap_or("");
        if ap.is_match(tag) && lp.is_match(tag) && mt.is_match(tag) && !ct.is_match(tag) {
            let both = format!(" {tag} {inner}");
            for s in src.captures_iter(&both) {
                let resolved = resolve_url(url, s[1].trim());
                if !resolved.is_empty() {
                    found.insert(resolved);
                }
            }
        }
    }
    found
}

fn words(text: &str) -> HashSet<String> {
    static WORD_RE: OnceLock<Regex> = OnceLock::new();
    let re = WORD_RE.get_or_init(|| Regex::new(r"[A-Za-z0-9]{3,}").unwrap());
    let decoded = percent_decode(text).to_ascii_lowercase();
    re.find_iter(&decoded).map(|m| m.as_str().to_string()).collect()
}

pub fn hold_back_background_video(
    html: &str,
    url: &str,
    title: &str,
    items: &mut [MatrixElementDto],
) -> usize {
    let videos = background_videos(html, url);
    if videos.is_empty() {
        return 0;
    }
    let others: Vec<usize> = items
        .iter()
        .enumerate()
        .filter(|(_, item)| {
            !videos.contains(&item.target_url)
                && !item.is_chrome
                && item.score >= 70
                && item.payload_role != "page_media"
        })
        .map(|(i, _)| i)
        .collect();
    if others.is_empty() {
        return 0;
    }
    let title_words = words(title);
    let mut held = 0usize;
    for item in items.iter_mut() {
        if !videos.contains(&item.target_url) || item.payload_role == "page_media" {
            continue;
        }
        let leaf = Url::parse(&item.target_url)
            .ok()
            .and_then(|u| u.path().rsplit('/').next().map(str::to_string))
            .unwrap_or_default();
        if words(&leaf).intersection(&title_words).next().is_some() {
            continue;
        }
        item.payload_role = "page_media".to_string();
        item.category = "secondary".to_string();
        item.is_best = false;
        item.score = item.score.min(35);
        held += 1;
    }
    if held > 0 && !items.iter().any(|i| i.is_best) {
        if let Some(&best_idx) = others
            .iter()
            .enumerate()
            .max_by_key(|&(pos, &i)| (items[i].score, std::cmp::Reverse(pos)))
            .map(|(_, i)| i)
        {
            items[best_idx].is_best = true;
        }
    }
    held
}
