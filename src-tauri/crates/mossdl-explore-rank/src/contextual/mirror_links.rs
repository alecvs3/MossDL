//! Cross-host mirror grouping for single-file links and host-named button rows.
//! Exact port of `engine/explore_mirror_links.py`.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use base64::Engine as _;
use regex::Regex;
use serde_json::json;
use url::Url;

use super::intent::on_code_host;
use super::plugin_terms::{effort, host_terms, on_host, recognised};
use crate::dom_tools::{
    detect_brand_domain, extract_host, is_share_link, is_storage_host, CleanedElementDto,
    MatrixElementDto,
};

pub const OTHER_SITES: &[&str] = &[
    "youtube.com", "youtu.be", "discord.gg", "discord.com", "patreon.com", "ko-fi.com", "t.me",
    "telegram.me", "facebook.com", "twitter.com", "x.com", "instagram.com", "tiktok.com",
    "reddit.com", "pinterest.com", "vk.com", "steampowered.com", "steamcommunity.com",
    "epicgames.com", "gog.com", "wikipedia.org", "imdb.com", "paypal.com", "virustotal.com",
];

pub fn squash(text: &str) -> String {
    text.to_ascii_lowercase()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .collect()
}

fn read_carried_address(token: &str) -> Option<String> {
    if token.starts_with("http://") || token.starts_with("https://") {
        return Some(token.to_string());
    }
    let padded = match token.len() % 4 {
        2 => format!("{token}=="),
        3 => format!("{token}="),
        _ => token.to_string(),
    };
    for engine in [
        base64::engine::general_purpose::STANDARD,
        base64::engine::general_purpose::URL_SAFE,
    ] {
        if let Ok(bytes) = engine.decode(padded.as_bytes()) {
            if let Ok(s) = String::from_utf8(bytes) {
                let t = s.trim();
                if t.starts_with("http://") || t.starts_with("https://") {
                    return Some(t.to_string());
                }
            }
        }
    }
    None
}

pub fn carried_host(url: &str) -> String {
    let Ok(parts) = Url::parse(url) else {
        return String::new();
    };
    let mut tokens: Vec<String> = parts
        .path()
        .split('/')
        .rev()
        .map(str::to_string)
        .collect();
    for (_, v) in parts.query_pairs() {
        tokens.push(v.into_owned());
    }
    for tok in tokens {
        if tok.len() >= 12 {
            if let Some(addr) = read_carried_address(&tok) {
                let h = extract_host(&addr);
                if !h.is_empty() {
                    return h;
                }
            }
        }
    }
    String::new()
}

pub fn opens_one_file(url: &str) -> bool {
    static WORDS_RE: OnceLock<Regex> = OnceLock::new();
    let Ok(parsed) = Url::parse(url) else {
        return false;
    };
    let words_re = WORDS_RE.get_or_init(|| {
        Regex::new(r"(?i)^(?:(?:[a-z]+|\d+)(?:[-_](?:[a-z]+|\d+))+|[a-z]{4,}\d{1,4})$").unwrap()
    });
    for part in parsed.path().split('/') {
        let name = part.rsplit_once('.').map(|(s, _)| s).unwrap_or(part);
        let valid_chars = name
            .trim_end_matches('=')
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-');
        let core = name.trim_end_matches('=');
        let has_alpha = core.chars().any(|c| c.is_ascii_alphabetic());
        let has_digit_or_camel = core.chars().any(|c| c.is_ascii_digit())
            || core
                .as_bytes()
                .windows(2)
                .any(|w| w[0].is_ascii_lowercase() && w[1].is_ascii_uppercase());
        if valid_chars && core.len() >= 6 && has_alpha && has_digit_or_camel && !words_re.is_match(name) {
            return true;
        }
    }
    false
}

pub fn names_only_a_host(label: &str, host: &str) -> bool {
    let words: Vec<String> = label.split_whitespace().map(squash).collect();
    let joined: String = words.concat();
    let host_sq = squash(host);
    (joined.len() >= 3 && words.iter().all(|w| host_sq.contains(w.as_str())))
        || detect_brand_domain(&label.trim().to_ascii_lowercase()).is_some()
}

pub fn labelled_host(label: &str) -> String {
    static HOST_IN_LABEL: OnceLock<Regex> = OnceLock::new();
    let host_re = HOST_IN_LABEL
        .get_or_init(|| Regex::new(r"(?i)\b((?:[a-z0-9-]+\.)+[a-z]{2,12})\b").unwrap());
    let mut host = String::new();
    if let Some(cap) = host_re.captures(label) {
        let cand = cap[1].to_ascii_lowercase();
        if mossdl_file_types::is_domain_like(&cand) || mossdl_file_types::name_category(&cand).is_none() {
            host = cand;
        }
    }
    if host.is_empty() {
        if let Some(brand) = detect_brand_domain(&label.trim().to_ascii_lowercase()) {
            host = brand.to_string();
        }
    }
    if host.is_empty() {
        let sq = squash(label);
        if !sq.is_empty() {
            if let Some(known) = super::plugin_terms::all_plugin_hosts()
                .into_iter()
                .filter(|h| h.split('.').next() == Some(sq.as_str()) && is_storage_host(h))
                .min()
            {
                host = known.to_string();
            }
        }
    }
    if !host.is_empty()
        && names_only_a_host(label, &host)
        && !on_host(&host, OTHER_SITES)
        && !on_code_host(&host)
    {
        host
    } else {
        String::new()
    }
}

pub fn why_not_a_file(url: &str, host: &str, label: &str) -> &'static str {
    static PREM_RE: OnceLock<Regex> = OnceLock::new();
    static NOT_HOST: OnceLock<Regex> = OnceLock::new();
    static REF_RE: OnceLock<Regex> = OnceLock::new();
    if on_host(host, OTHER_SITES) || on_code_host(host) || is_share_link(url) {
        return "another_kind_of_site";
    }
    let prem = PREM_RE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:buy|get|go|upgrade\s+to|unlock)\s+(?:premium|pro|vip)\b|\b(?:premium|vip)\s+(?:account|access|download|speed|membership|plan)\b").unwrap()
    });
    let nh = NOT_HOST.get_or_init(|| {
        Regex::new(r"(?i)\b(?:premium|\w*vpn|buy|donate|support us|sponsor\w*|advert\w*|ads?|trailer|official|store|discord|telegram|join|follow|sign up)\b").unwrap()
    });
    let rf = REF_RE.get_or_init(|| {
        Regex::new(r"(?i)(?:^|&)(?:aff\w*|ref|referr\w*|partner|promo|coupon|utm_\w+)=").unwrap()
    });
    let query = Url::parse(url)
        .ok()
        .and_then(|u| u.query().map(str::to_string))
        .unwrap_or_default();
    if prem.is_match(label) || nh.is_match(&format!("{label} {host}")) || rf.is_match(&query) {
        return "offer";
    }
    if !opens_one_file(url) {
        return "no_file_in_address";
    }
    ""
}

fn host_and_name(item: &MatrixElementDto, el: &CleanedElementDto, here: &str) -> (String, String) {
    static SAID_HOST: OnceLock<Regex> = OnceLock::new();
    let re = SAID_HOST.get_or_init(|| {
        Regex::new(r"(?i)^\s*(?:download|get(?: it)?)(?: now)? (?:from|via|on|at) ([\w][\w .-]{1,30}?)\s*$|^\s*([\w][\w.-]{1,30}) mirror\s*$").unwrap()
    });
    let mut name = String::new();
    for key in ["aria-label", "title"] {
        if let Some(val) = el.attributes.get(key) {
            if let Some(cap) = re.captures(val) {
                name = cap
                    .get(1)
                    .or_else(|| cap.get(2))
                    .map(|m| m.as_str().trim().to_string())
                    .unwrap_or_default();
                break;
            }
        }
    }
    let ch = carried_host(&item.target_url);
    let host = if !ch.is_empty() {
        ch
    } else if item.host != here {
        item.host.clone()
    } else {
        String::new()
    };
    let final_host = if !host.is_empty() && host != here {
        host.clone()
    } else {
        name.to_ascii_lowercase()
    };
    let final_name = if !name.is_empty() { name } else { host };
    (final_host, final_name)
}

fn without_host(mut label: String, host: &str, name: &str) -> String {
    let mut words: Vec<String> = vec![
        name.to_ascii_lowercase(),
        host.to_string(),
        host.split('.').next().unwrap_or("").to_string(),
    ];
    words.retain(|w| !w.is_empty());
    words.sort_by_key(|w| std::cmp::Reverse(w.len()));
    words.dedup();
    for w in words {
        label = label.replace(&w, " ");
    }
    let cleaned: String = label
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || c == '.' || c == '_' {
                c
            } else {
                ' '
            }
        })
        .collect();
    cleaned.split_whitespace().collect::<Vec<_>>().join(" ")
}

pub fn join_mirrors(
    links: &[(usize, String, String)],
    items: &mut [MatrixElementDto],
    group: &str,
    cooling_hosts: &HashSet<String>,
) -> bool {
    let hosts: HashSet<&str> = links.iter().map(|(_, h, _)| h.as_str()).collect();
    if hosts.len() < links.len() {
        return false;
    }
    let level = links.iter().map(|(i, _, _)| items[*i].score).max().unwrap_or(0);
    let mut ordered = links.to_vec();
    ordered.sort_by_key(|(_, h, _)| effort(h, cooling_hosts));
    let known = recognised(&ordered[0].1);
    let snap_urls: Vec<(usize, String, String)> = ordered
        .iter()
        .map(|(i, h, _)| (*i, h.clone(), items[*i].target_url.clone()))
        .collect();
    let any_starred = ordered.iter().any(|(i, _, _)| items[*i].is_best);

    for (idx, host, name) in &ordered {
        let label = items[*idx]
            .text
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ");
        items[*idx].mirror_host = host.clone();
        items[*idx].logical_group_id = format!("mirrors:{group}");
        items[*idx].score = if recognised(host) || !known {
            level
        } else {
            level - 5
        };
        if level >= 70 {
            items[*idx].category = "high_utility".to_string();
        }
        items[*idx].mirrors = snap_urls
            .iter()
            .filter(|(other_i, _, _)| other_i != idx)
            .map(|(_, other_h, other_url)| {
                json!({
                    "host": other_h,
                    "url": other_url,
                    "terms": host_terms(other_h),
                })
            })
            .collect();
        if items[*idx].tag == "a"
            && !label.to_ascii_lowercase().contains(&name.to_ascii_lowercase())
            && !squash(host).contains(&squash(&label))
        {
            items[*idx].text = format!("{label} - {name}");
        }
    }
    let top_non_chrome = items
        .iter()
        .filter(|i| !i.is_chrome)
        .map(|i| i.score)
        .max()
        .unwrap_or(0);
    if any_starred || (!items.iter().any(|i| i.is_best) && level >= top_non_chrome) {
        let lead = ordered[0].0;
        for (idx, _, _) in &ordered {
            items[*idx].is_best = *idx == lead;
        }
    }
    true
}

fn group_buttons(
    raw: &[CleanedElementDto],
    items: &mut [MatrixElementDto],
    cooling_hosts: &HashSet<String>,
) -> usize {
    static CALL_RE: OnceLock<Regex> = OnceLock::new();
    static USENET_RE: OnceLock<Regex> = OnceLock::new();
    static PREM_RE: OnceLock<Regex> = OnceLock::new();
    static NOT_HOST: OnceLock<Regex> = OnceLock::new();

    let call_re = CALL_RE.get_or_init(|| Regex::new(r"^\s*(?:return\s+)?([\w.$]+)\(([^()]*)\)").unwrap());
    let usenet_re = USENET_RE.get_or_init(|| Regex::new(r"(?i)\b(?:nzb|usenet)\b").unwrap());
    let prem_re = PREM_RE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:buy|get|go|upgrade\s+to|unlock)\s+(?:premium|pro|vip)\b|\b(?:premium|vip)\s+(?:account|access|download|speed|membership|plan)\b").unwrap()
    });
    let not_host = NOT_HOST.get_or_init(|| {
        Regex::new(r"(?i)\b(?:premium|\w*vpn|buy|donate|support us|sponsor\w*|advert\w*|ads?|trailer|official|store|discord|telegram|join|follow|sign up)\b").unwrap()
    });

    let mut by_text: HashMap<String, usize> = HashMap::new();
    for (idx, it) in items.iter().enumerate() {
        if it.tag == "button" && it.target_url.is_empty() && !it.is_chrome {
            by_text.insert(it.text.clone(), idx);
        }
    }
    if by_text.is_empty() {
        return 0;
    }

    let mut kinds_order: Vec<String> = Vec::new();
    let mut kinds: HashMap<String, (String, Vec<usize>)> = HashMap::new();
    for (r_idx, el) in raw.iter().enumerate() {
        if el.tag != "button" || !by_text.contains_key(&el.text) {
            continue;
        }
        let Some(oc) = el.attributes.get("onclick") else { continue };
        let Some(cap) = call_re.captures(oc) else { continue };
        let fn_name = &cap[1];
        let args: Vec<&str> = cap[2].split(',').map(str::trim).collect();
        for at in 0..args.len() {
            let mut key = format!("{}|{}|{at}|", el.section_heading, fn_name);
            for (j, a) in args.iter().enumerate() {
                if j == at {
                    key.push_str("<VAR>,");
                } else {
                    key.push_str(a);
                    key.push(',');
                }
            }
            if !kinds.contains_key(&key) {
                kinds_order.push(key.clone());
            }
            kinds
                .entry(key)
                .or_insert_with(|| (el.section_heading.clone(), Vec::new()))
                .1
                .push(r_idx);
        }
    }

    let host_of_btn = |text: &str, items_ref: &[MatrixElementDto]| -> String {
        if let Some(&idx) = by_text.get(text) {
            let it = &items_ref[idx];
            if it.payload_role == "core_payload"
                && !it.mirror_host.is_empty()
                && is_storage_host(&it.mirror_host)
            {
                return it.mirror_host.clone();
            }
        }
        if prem_re.is_match(text) || not_host.is_match(text) {
            String::new()
        } else {
            labelled_host(text)
        }
    };

    let mut taken: HashSet<String> = HashSet::new();
    let mut grouped = 0usize;
    for key in kinds_order {
        let Some((heading, r_indices)) = kinds.get(&key) else { continue };
        let els: Vec<&CleanedElementDto> = r_indices
            .iter()
            .map(|&ri| &raw[ri])
            .filter(|el| !taken.contains(&el.text))
            .collect();
        let mut usenet: Vec<usize> = Vec::new();
        let mut row: Vec<(usize, String, String)> = Vec::new();
        for el in &els {
            let Some(&idx) = by_text.get(&el.text) else { continue };
            if usenet_re.is_match(&el.text) {
                usenet.push(idx);
            } else {
                let h = host_of_btn(&el.text, items);
                if !h.is_empty() {
                    row.push((idx, h.clone(), h));
                }
            }
        }
        if row.len() + usenet.len() < 2 || !row.iter().any(|(_, h, _)| is_storage_host(h)) {
            continue;
        }
        let off: Vec<usize> = raw
            .iter()
            .filter(|el| {
                el.tag == "button"
                    && el.section_heading == *heading
                    && el.attributes.contains_key("disabled")
                    && !el.attributes.get("onclick").is_some_and(|s| !s.is_empty())
                    && !host_of_btn(&el.text, items).is_empty()
            })
            .filter_map(|el| by_text.get(&el.text).copied())
            .collect();
        for el in &els {
            taken.insert(el.text.clone());
        }
        let rec_cnt = row.iter().filter(|(_, h, _)| recognised(h)).count();
        let lift = if rec_cnt >= 2 { 85 } else { 75 };
        items[row[0].0].score = items[row[0].0].score.max(lift);
        let gid = format!("buttons:{}", items[row[0].0].id);
        if !join_mirrors(&row, items, &gid, cooling_hosts) {
            continue;
        }
        let max_row_score = row.iter().map(|(i, _, _)| items[*i].score).max().unwrap_or(85);
        let row_gid = items[row[0].0].logical_group_id.clone();
        let row_mirrors: Vec<serde_json::Value> = row
            .iter()
            .map(|(_, h, _)| json!({"host": h, "url": "", "terms": host_terms(h)}))
            .collect();
        for idx in &usenet {
            let it = &mut items[*idx];
            it.score = max_row_score - 10;
            it.category = "high_utility".to_string();
            it.payload_role = "core_payload".to_string();
            it.is_best = false;
            it.mirror_host = "Usenet".to_string();
            it.logical_group_id = row_gid.clone();
            it.mirrors = row_mirrors.clone();
        }
        for idx in off {
            let it = &mut items[idx];
            it.score = 0;
            it.category = "secondary".to_string();
            it.is_best = false;
            it.followable = false;
            it.unfollowable_reason = Some("The page has switched this button off".to_string());
        }
        grouped += row.len() + usenet.len();
    }
    grouped
}

pub fn group_mirror_links(
    raw: &[CleanedElementDto],
    items: &mut [MatrixElementDto],
    evidence: &HashMap<(String, String), usize>,
    url: &str,
    cooling_hosts: &HashSet<String>,
) -> usize {
    static SAYS_MIRRORS: OnceLock<Regex> = OnceLock::new();
    static PLAIN_RE: OnceLock<Regex> = OnceLock::new();

    let here = extract_host(url);
    let mut grouped = group_buttons(raw, items, cooling_hosts);

    // 1. Runs of neighboring bare host links
    let mut item_by_key: HashMap<(String, String), usize> = HashMap::new();
    for (idx, it) in items.iter().enumerate() {
        item_by_key.insert((it.target_url.clone(), it.text.clone()), idx);
    }
    let shape = |el: &CleanedElementDto| -> Option<(String, String, String, Vec<String>)> {
        if el.tag != "a" || el.is_ad || el.is_image || !el.target_url.starts_with("http") {
            return None;
        }
        if extract_host(&el.target_url) == here
            && !( !labelled_host(&el.text).is_empty() && opens_one_file(&el.target_url) )
        {
            return None;
        }
        let lh = labelled_host(&el.text);
        let own = lh
            .split('.')
            .next()
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .unwrap_or_else(|| squash(&el.text));
        let classes = el
            .element_classes
            .iter()
            .filter(|c| own.is_empty() || !squash(c).contains(&own))
            .cloned()
            .collect();
        Some((
            el.dom_region.clone(),
            el.section_heading.clone(),
            squash(&el.context_hint),
            classes,
        ))
    };

    let plain_re = PLAIN_RE.get_or_init(|| {
        Regex::new(r"(?i)^(?:(?:direct|download|downloads|mirror|alternative|backup|main|link|server|fast|free|here|now|file|#?\d{1,2})\W*)+$").unwrap()
    });
    let mut i = 0;
    while i < raw.len() {
        let Some(k) = shape(&raw[i]) else {
            i += 1;
            continue;
        };
        let mut run_indices: Vec<usize> = Vec::new();
        let mut seen_idx: HashSet<usize> = HashSet::new();
        while i < raw.len() && shape(&raw[i]).as_ref() == Some(&k) {
            if let Some(&idx) = item_by_key.get(&(raw[i].target_url.clone(), raw[i].text.clone())) {
                if seen_idx.insert(idx) {
                    run_indices.push(idx);
                }
            }
            i += 1;
        }
        let links: Vec<usize> = run_indices
            .into_iter()
            .filter(|&idx| {
                !items[idx].is_chrome
                    && items[idx].followable
                    && !matches!(items[idx].file_kind.as_str(), "pictures" | "checksums")
            })
            .collect();
        if links.len() < 2 || links.iter().any(|&idx| items[idx].is_multipart) {
            continue;
        }
        let mut host_map: HashMap<usize, String> = HashMap::new();
        for &idx in &links {
            let lh = labelled_host(&items[idx].text);
            let h = if items[idx].host == here
                || items[idx].target_url.to_ascii_lowercase().contains("filecrypt.")
                || items[idx].target_url.to_ascii_lowercase().contains("keeplinks.")
            {
                lh
            } else {
                items[idx].host.clone()
            };
            host_map.insert(idx, h);
        }
        let known: Vec<usize> = links
            .iter()
            .copied()
            .filter(|&idx| {
                let h = &host_map[&idx];
                is_storage_host(h)
                    && !on_code_host(&items[idx].host)
                    && opens_one_file(&items[idx].target_url)
                    && (items[idx].payload_role == "core_payload" || items[idx].host == here)
            })
            .collect();
        if known.is_empty() {
            continue;
        }
        let known_set: HashSet<usize> = known.iter().copied().collect();
        let known_hosts: HashSet<&str> = known.iter().map(|idx| host_map[idx].as_str()).collect();
        let min_known = known.iter().map(|&idx| items[idx].score).min().unwrap_or(70);
        let mut row: Vec<(usize, String, String)> = Vec::new();
        for &idx in &links {
            let h = host_map[&idx].clone();
            if !known_set.contains(&idx) {
                let named = !h.is_empty() && names_only_a_host(&items[idx].text, &h);
                if !why_not_a_file(&items[idx].target_url, &items[idx].host, &items[idx].text).is_empty()
                    || !(named || (known_hosts.len() >= 2 && !h.is_empty() && items[idx].text.len() <= 40))
                {
                    continue;
                }
                items[idx].payload_role = "core_payload".to_string();
                let lifted = if min_known < 70 {
                    min_known - 5
                } else {
                    (min_known - 5).max(70)
                };
                items[idx].score = items[idx].score.max(lifted);
                items[idx].category = if items[idx].score >= 70 {
                    "high_utility".to_string()
                } else {
                    "candidate".to_string()
                };
            }
            items[idx].mirror_host = h.clone();
            row.push((idx, h.clone(), h));
        }
        let named_flags: Vec<bool> = row
            .iter()
            .map(|(idx, h, _)| names_only_a_host(&items[*idx].text, h))
            .collect();
        if row.len() >= 2
            && named_flags.iter().any(|&b| b)
            && named_flags
                .iter()
                .zip(row.iter())
                .all(|(&n, (idx, _, _))| n || plain_re.is_match(items[*idx].text.trim()))
        {
            let rec_cnt = row.iter().filter(|(_, h, _)| recognised(h)).count();
            let lift = if rec_cnt >= 2 { 85 } else { 75 };
            items[row[0].0].score = items[row[0].0].score.max(lift);
            let gid = format!("row:{}", items[row[0].0].id);
            if join_mirrors(&row, items, &gid, cooling_hosts) {
                grouped += row.len();
            }
        }
    }

    // 2. Named mirrors under mirror headings or matching sizes
    let says_re = SAYS_MIRRORS
        .get_or_init(|| Regex::new(r"(?i)\b(?:mirrors?|alternative (?:links?|downloads?|hosts?))\b").unwrap());
    let mut groups: HashMap<(String, String), Vec<(usize, String, String, bool)>> = HashMap::new();
    for (idx, item) in items.iter().enumerate() {
        let Some(&raw_idx) = evidence.get(&(item.target_url.clone(), item.text.clone())) else {
            continue;
        };
        if item.tag != "a"
            || item.is_chrome
            || item.is_multipart
            || !item.mirrors.is_empty()
            || !item.followable
            || !item.method.eq_ignore_ascii_case("GET")
            || item.category != "high_utility"
            || matches!(item.file_kind.as_str(), "pictures" | "checksums")
        {
            continue;
        }
        let el = &raw[raw_idx];
        let (host, name) = host_and_name(item, el, &here);
        if !host.is_empty() {
            let same_size = !item.size_hint.is_empty() && item.text.contains(&item.size_hint);
            let hkey = if el.section_heading.is_empty() {
                String::new()
            } else {
                without_host(el.section_heading.to_ascii_lowercase(), &host, &name)
            };
            let lkey = without_host(item.text.to_ascii_lowercase(), &host, &name);
            groups
                .entry((hkey, lkey))
                .or_default()
                .push((idx, host, name, same_size));
        }
    }
    for ((heading, label), links) in groups {
        if links.len() >= 2 && (says_re.is_match(&heading) || links.iter().all(|l| l.3)) {
            let trio: Vec<(usize, String, String)> = links
                .into_iter()
                .map(|(idx, h, n, _)| (idx, h, n))
                .collect();
            let gid = format!("{heading}:{label}");
            if join_mirrors(&trio, items, &gid, cooling_hosts) {
                grouped += trio.len();
            }
        }
    }
    for item in items.iter_mut() {
        if !item.is_chrome && item.file_kind != "pictures" {
            let h = if item.mirror_host.is_empty() {
                &item.host
            } else {
                &item.mirror_host
            };
            item.host_terms = host_terms(h);
        }
    }
    grouped
}
