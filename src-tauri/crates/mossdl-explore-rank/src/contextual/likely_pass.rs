//! Likely-link starring pass calling in-process `crate::explore_pick::likely`.
//! Exact port of `engine/explore_likely.py`.

use std::collections::HashMap;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::json;

use super::format_links::is_media_format;
use super::intent::on_code_host;
use super::other_product::is_help_page;
use crate::dom_tools::{extract_host, is_storage_host, urldefrag, MatrixElementDto};
use crate::explore_pick;

const SHOWN_SCORE: i32 = 70;
const SURE_SCORE: i32 = 85;
const RULED_OUT: i32 = 15;
const NOT_PROGRAMS: &[&str] = &["pictures", "checksums", "video", "audio", "music", "subtitles"];

fn is_link(item: &MatrixElementDto) -> bool {
    item.method.eq_ignore_ascii_case("GET") && item.target_url.starts_with("http")
}

fn sells_a_plan(item: &MatrixElementDto) -> bool {
    static PREMIUM_RE: OnceLock<Regex> = OnceLock::new();
    static PLAN_RE: OnceLock<Regex> = OnceLock::new();
    let text = item.text.split_whitespace().collect::<Vec<_>>().join(" ");
    let prem = PREMIUM_RE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:buy|get|go|upgrade\s+to|unlock)\s+(?:premium|pro|vip)\b|\b(?:premium|vip)\s+(?:account|access|download|speed|membership|plan)\b").unwrap()
    });
    let plan = PLAN_RE.get_or_init(|| {
        Regex::new(r"(?i)^(?:get|go|try|buy|unlock|upgrade(?: now)?(?: to)?) (?:pro|plus|premium|vip|unlimited)(?: (?:now|today|free|plan|account|version|access))*\W*$").unwrap()
    });
    prem.is_match(&text) || plan.is_match(&text)
}

fn same_site(a: &str, b: &str) -> bool {
    let a = a.strip_prefix("www.").unwrap_or(a);
    let b = b.strip_prefix("www.").unwrap_or(b);
    a == b || a.ends_with(&format!(".{b}")) || b.ends_with(&format!(".{a}"))
}

fn why_not(items: &[MatrixElementDto], here: &str) -> Option<&'static str> {
    if items.iter().any(|i| i.is_multipart) {
        return Some("parts");
    }
    if items.iter().any(|i| !i.group_path.is_empty()) {
        return Some("listing");
    }
    if items.iter().any(|i| i.target_url.starts_with("magnet:")) {
        return Some("magnet_links");
    }
    if items.iter().any(|i| i.is_best && is_media_format(&i.text)) {
        return Some("format_links");
    }
    if items.iter().any(|i| !i.mirrors.is_empty()) {
        return Some("mirrors");
    }
    if items.iter().any(|i| {
        !i.is_chrome
            && is_storage_host(&i.host)
            && !same_site(&i.host, here)
            && !on_code_host(&i.host)
    }) {
        return Some("mirrors");
    }
    if let Some(top) = items.iter().filter(|i| !i.is_chrome).max_by_key(|i| i.score) {
        if top.score >= SHOWN_SCORE && !is_link(top) {
            return Some("button_first");
        }
    }
    None
}

pub fn star_likely(
    items: &mut [MatrixElementDto],
    url: &str,
    system: &str,
    chip: &str,
    listing: bool,
    files_only: bool,
) -> bool {
    static ABOUT: OnceLock<Regex> = OnceLock::new();
    static SUBMIT: OnceLock<Regex> = OnceLock::new();
    static SECTION: OnceLock<Regex> = OnceLock::new();
    static AUTH_LABEL: OnceLock<Regex> = OnceLock::new();
    static AUTH_PATH: OnceLock<Regex> = OnceLock::new();
    static SOURCE_ARC: OnceLock<Regex> = OnceLock::new();
    static OLD_VER: OnceLock<Regex> = OnceLock::new();

    let mut usable: Vec<usize> = items
        .iter()
        .enumerate()
        .filter(|(_, i)| is_link(i) && !sells_a_plan(i))
        .map(|(idx, _)| idx)
        .collect();
    usable.sort_by_key(|&i| {
        if items[i].dom_order >= 0 {
            items[i].dom_order
        } else {
            i32::MAX
        }
    });

    let mut order: Vec<String> = Vec::new();
    let mut links: HashMap<String, usize> = HashMap::new();
    for &idx in &usable {
        let key = urldefrag(&items[idx].target_url).to_string();
        if let Some(&prev) = links.get(&key) {
            if items[idx].text.len() > items[prev].text.len() {
                links.insert(key, idx);
            }
        } else {
            order.push(key.clone());
            links.insert(key, idx);
        }
    }
    if links.len() < 2 {
        return false;
    }
    if listing || why_not(items, &extract_host(url)).is_some() {
        return false;
    }
    let chosen: Vec<usize> = order.iter().map(|k| links[k]).collect();
    let req_links: Vec<serde_json::Value> = chosen
        .iter()
        .map(|&i| {
            json!({
                "url": items[i].target_url,
                "text": items[i].text.split_whitespace().collect::<Vec<_>>().join(" "),
            })
        })
        .collect();
    let Ok(answer) = explore_pick::likely::handle_request(&json!({
        "here": url,
        "links": req_links,
        "system": system,
        "chip": chip,
    })) else {
        return false;
    };
    if answer.get("clear").and_then(|v| v.as_bool()) != Some(true) {
        return false;
    }
    let Some(first_pos) = answer.get("first").and_then(|v| v.as_u64()).map(|n| n as usize) else {
        return false;
    };
    if first_pos >= chosen.len() {
        return false;
    }
    let address = urldefrag(&items[chosen[first_pos]].target_url).to_string();
    let Some(winner_idx) = usable
        .iter()
        .copied()
        .filter(|&i| urldefrag(&items[i].target_url) == address)
        .enumerate()
        .max_by_key(|&(pos, i)| (items[i].score, std::cmp::Reverse(pos)))
        .map(|(_, i)| i)
    else {
        return false;
    };
    let page = answer.get("is_file").and_then(|v| v.as_bool()) != Some(true);
    let download_word = answer.get("download_word").and_then(|v| v.as_bool()) == Some(true);
    let best = items
        .iter()
        .filter(|i| !i.is_chrome)
        .map(|i| i.score)
        .max()
        .unwrap_or(0);
    let winner = &items[winner_idx];
    let w_text = winner.text.split_whitespace().collect::<Vec<_>>().join(" ");

    let about = ABOUT.get_or_init(|| {
        Regex::new(r"(?i)\b(?:release|patch) notes?\b|\b(?:version|release) history\b|\bchange ?log\b|\barchives?\b|\bget (?:involved|in touch|help|support)\b|\bwhat.s new\b").unwrap()
    });
    let submit = SUBMIT.get_or_init(|| {
        Regex::new(r"(?i)^\W*(?:send|submit|upload|share|suggest|add|request)(?: us)?(?: (?:a|an|the|your|new|my))* (?:release|album|music|track|demo|file|mod|app|game|link|torrent|program|software)s?\W*$").unwrap()
    });
    let section = SECTION.get_or_init(|| {
        Regex::new(r"(?i)^(?:(?:new|upcoming|top|popular) releases?|releases? \w.*)$").unwrap()
    });
    let auth_label = AUTH_LABEL.get_or_init(|| {
        Regex::new(r"(?i)\b(?:log ?(?:me )?in|sign ?in|log ?out|sign ?out|sign ?up|register|create account|forgot password)\b").unwrap()
    });
    let auth_path = AUTH_PATH.get_or_init(|| {
        Regex::new(r"(?i)/(?:log ?in|sign ?in|log ?out|sign ?out|sign ?up|register|auth|account|wp-login)(?:[/.?#]|$)").unwrap()
    });
    let src_arc = SOURCE_ARC.get_or_init(|| {
        Regex::new(r"(?i)\b(?:download\s+)?source(?:\s+code)?\b|/archive/(?:main|master|refs/heads)/").unwrap()
    });
    let old_ver = OLD_VER.get_or_init(|| {
        Regex::new(r"(?i)\b(?:old|legacy|previous|archived)\s+version\b").unwrap()
    });

    if page && files_only {
        return false;
    }
    if page {
        let sec_bad = section.is_match(&w_text)
            && !Regex::new(r"(?i)^releases? (?:pages?\b|downloads?\b|for\b|v?\d)")
                .unwrap()
                .is_match(&w_text);
        if !download_word || about.is_match(&winner.text) || submit.is_match(&winner.text) || sec_bad {
            return false;
        }
        if best >= SURE_SCORE && winner.score < best {
            return false;
        }
        if auth_label.is_match(&w_text) || auth_path.is_match(&winner.target_url) {
            return false;
        }
        if winner.score <= RULED_OUT {
            return false;
        }
        if is_help_page(winner) && (best >= SHOWN_SCORE || items.iter().any(|i| i.is_best)) {
            return false;
        }
    }
    if NOT_PROGRAMS.contains(&winner.file_kind.as_str()) {
        return false;
    }
    if old_ver.is_match(&winner.text)
        && best >= SURE_SCORE
        && items
            .iter()
            .any(|i| !i.is_chrome && i.score >= SURE_SCORE && !old_ver.is_match(&i.text))
    {
        return false;
    }
    if (src_arc.is_match(&winner.text) || src_arc.is_match(&winner.target_url))
        && items.iter().any(|i| {
            !i.is_chrome
                && i.score >= SHOWN_SCORE
                && i.payload_role == "core_payload"
                && !src_arc.is_match(&i.text)
                && !src_arc.is_match(&i.target_url)
        })
    {
        return false;
    }

    let max_score = items
        .iter()
        .enumerate()
        .filter(|(idx, i)| !i.is_chrome || *idx == winner_idx)
        .map(|(_, i)| i.score)
        .max()
        .unwrap_or(SHOWN_SCORE)
        .max(SHOWN_SCORE);
    items[winner_idx].score = max_score;
    items[winner_idx].category = "high_utility".to_string();
    items[winner_idx].is_chrome = false;
    for (idx, item) in items.iter_mut().enumerate() {
        item.is_best = idx == winner_idx;
    }
    true
}
