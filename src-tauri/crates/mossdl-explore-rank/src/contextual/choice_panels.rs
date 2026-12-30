//! Tabbed/disclosure choice panels (`aria-controls`, `data-*`, `<details>`).
//! Exact port of `engine/choice_panels.py` + `engine/download_sidebar.py`.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use scraper::{ElementRef, Html, Selector};
use url::Url;

use super::intent::on_code_host;
use super::mirror_links::{
    join_mirrors, labelled_host, names_only_a_host, squash, why_not_a_file, OTHER_SITES,
};
use super::plugin_terms::{all_plugin_hosts, host_terms, on_host};
use crate::dom_tools::{
    extract_host, find_size_hint, is_storage_host, resolve_url, CleanedElementDto, MatrixElementDto,
};

const MAX_DEPTH: usize = 3;
const MAX_CONTROLS: usize = 400;
const MAX_LINKS: usize = 120;

#[derive(Debug, Clone)]
pub struct Choice {
    pub path: Vec<String>,
    pub order: usize,
    pub url: String,
    pub text: String,
    pub host: String,
    pub size: String,
    pub set_apart: bool,
}

fn is_file_host(host: &str) -> bool {
    (is_storage_host(host) || host_terms(host).is_some())
        && !on_code_host(host)
        && !on_host(host, OTHER_SITES)
}

fn named_host(label: &str) -> String {
    let mut host = labelled_host(label);
    let sq = squash(label);
    if host.is_empty() && (3..=30).contains(&sq.len()) {
        if let Some(found) = all_plugin_hosts()
            .into_iter()
            .filter(|h| h.split('.').next() == Some(sq.as_str()) && is_file_host(h))
            .min()
        {
            host = found.to_string();
        }
    }
    if !host.is_empty() && is_file_host(&host) {
        host
    } else {
        String::new()
    }
}

fn not_a_choice(name: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)premium|\bvip\b|donat|donador|donaci|spende|booster|supporter|patreon|\bbuy\b|purchase|compra|kaufen|achet|\bpay|pagar|\bcart\b|checkout|subscri|suscri|abonn|sign.?(?:in|up)\b|log.?in\b|iniciar sesi|regist|\baccounts?\b|\bcuenta\b|\bkonto\b|\bcompte\b|\bconta\b").unwrap()
    })
    .is_match(name)
}

fn words_of(el: ElementRef<'_>) -> Vec<String> {
    el.text()
        .map(|s| s.split_whitespace().collect::<Vec<_>>().join(" "))
        .filter(|t| !t.is_empty() && t.chars().any(|c| c.is_alphanumeric()))
        .collect()
}

fn name_of(el: ElementRef<'_>) -> String {
    let words = words_of(el);
    let named = words.iter().find(|w| !named_host(w).is_empty());
    let picked = named
        .or_else(|| words.first())
        .map(String::as_str)
        .or_else(|| el.value().attr("aria-label"))
        .or_else(|| el.value().attr("title"))
        .unwrap_or("");
    picked.chars().take(60).collect::<String>().trim().to_string()
}

fn is_control(el: ElementRef<'_>) -> bool {
    let tag = el.value().name();
    if matches!(tag, "summary" | "button")
        || matches!(el.value().attr("role"), Some("button" | "tab" | "menuitem"))
        || el.value().attr("aria-controls").is_some()
    {
        return true;
    }
    if tag == "a" {
        let href = el.value().attr("href").unwrap_or("#").trim().to_ascii_lowercase();
        return href.starts_with('#') || href.starts_with("javascript:");
    }
    false
}

fn is_in_frame(el: ElementRef<'_>) -> bool {
    el.ancestors()
        .filter_map(ElementRef::wrap)
        .any(|p| matches!(p.value().name(), "nav" | "header" | "footer"))
}

fn is_off(el: ElementRef<'_>) -> bool {
    el.value().attr("disabled").is_some() || el.value().attr("aria-disabled") == Some("true")
}

pub fn find_choices(html: &str, url: &str, raw: &[CleanedElementDto]) -> Vec<Choice> {
    static HINT_RE: OnceLock<Regex> = OnceLock::new();
    let hint = HINT_RE.get_or_init(|| {
        Regex::new(r"(?i)aria-controls|data-[\w-]*(?:target|tab|pane|panel|toggle|dropdown)|\b(?:x|v|ng)-(?:show|if)\b|<details\b|tabpanel").unwrap()
    });
    if !hint.is_match(html) {
        return Vec::new();
    }
    let links: HashSet<String> = raw
        .iter()
        .filter(|e| e.tag == "a" && e.target_url.starts_with("http") && !e.is_ad)
        .map(|e| e.target_url.clone())
        .collect();
    if !links.iter().any(|l| is_file_host(&extract_host(l)))
        && !raw
            .iter()
            .any(|e| e.tag == "a" && links.contains(&e.target_url) && !named_host(&e.text).is_empty())
    {
        return Vec::new();
    }

    let doc = Html::parse_document(html);
    let all_sel = Selector::parse("*").unwrap();
    let a_sel = Selector::parse("a[href]").unwrap();

    let mut controls: Vec<ElementRef<'_>> = Vec::new();
    let mut by_id: HashMap<String, ElementRef<'_>> = HashMap::new();
    for el in doc.select(&all_sel) {
        if let Some(id) = el.value().attr("id") {
            if !id.is_empty() {
                by_id.entry(id.to_string()).or_insert(el);
            }
        }
        if is_control(el) && !is_in_frame(el) {
            controls.push(el);
        }
    }
    if controls.len() > MAX_CONTROLS {
        return Vec::new();
    }

    let mut panels: Vec<(ElementRef<'_>, String, String)> = Vec::new();
    for ctrl in &controls {
        let panel_el = if ctrl.value().name() == "summary" {
            ctrl.ancestors()
                .filter_map(ElementRef::wrap)
                .find(|p| p.value().name() == "details")
        } else {
            let mut around: HashSet<ego_tree::NodeId> = ctrl
                .ancestors()
                .filter_map(ElementRef::wrap)
                .map(|p| p.id())
                .collect();
            around.insert(ctrl.id());
            let opens = ctrl.value().name() != "a"
                || ctrl.value().attr("role").is_some()
                || ctrl
                    .value()
                    .attrs()
                    .any(|(k, _)| k.starts_with("aria-") || k.starts_with("data-"));
            let mut found_panel = None;
            for (k, v) in ctrl.value().attrs() {
                let is_tie = k == "aria-controls"
                    || k.starts_with("data-")
                    || (opens && k == "href" && v.starts_with('#'));
                if is_tie {
                    let tie = v.trim_start_matches('#');
                    if let Some(&target) = by_id.get(tie) {
                        if !around.contains(&target.id()) {
                            found_panel = Some(target);
                            break;
                        }
                    }
                }
            }
            found_panel
        };
        let Some(panel) = panel_el else {
            continue;
        };
        if panel.select(&a_sel).next().is_none() {
            continue;
        }
        let name = name_of(*ctrl);
        if is_off(*ctrl) || not_a_choice(&name) || name.is_empty() {
            continue;
        }
        let size = find_size_hint(&words_of(*ctrl).join(" ")).unwrap_or_default();
        panels.push((panel, name, size));
    }

    let mut opened: HashMap<ego_tree::NodeId, (String, String, usize)> = HashMap::new();
    for (order, (panel, name, size)) in panels.iter().enumerate().rev() {
        opened.insert(panel.id(), (name.clone(), size.clone(), order));
    }

    let mut found: HashMap<String, Choice> = HashMap::new();
    let mut refused: HashMap<String, (Choice, String)> = HashMap::new();
    for (panel, _, _) in &panels {
        for link in panel.select(&a_sel) {
            let href = link.value().attr("href").unwrap_or("").trim();
            let address = resolve_url(url, href);
            if found.contains_key(&address) || refused.contains_key(&address) || !links.contains(&address) {
                continue;
            }
            let mut way: Vec<(String, String, usize)> = link
                .ancestors()
                .filter_map(ElementRef::wrap)
                .filter_map(|p| opened.get(&p.id()).cloned())
                .collect();
            way.reverse();
            if way.is_empty() || way.len() > MAX_DEPTH {
                continue;
            }
            let name = name_of(link);
            let own = extract_host(&address);
            let elsewhere = on_host(&own, OTHER_SITES) || on_code_host(&own);
            let host = if is_file_host(&own) {
                own.clone()
            } else if elsewhere {
                String::new()
            } else {
                named_host(&name)
            };
            let size = way
                .iter()
                .rev()
                .find(|(_, s, _)| !s.is_empty())
                .map(|(_, s, _)| s.clone())
                .unwrap_or_default();
            let set_apart = link
                .ancestors()
                .filter_map(ElementRef::wrap)
                .any(|p| p.value().attr("role") == Some("alert"));
            let path: Vec<String> = way.iter().map(|(n, _, _)| n.clone()).collect();
            let order = way[0].2;
            let choice = Choice {
                path,
                order,
                url: address.clone(),
                text: name.clone(),
                host: host.clone(),
                size,
                set_apart,
            };
            let bare = host == own
                && Url::parse(&address).ok().is_some_and(|u| {
                    u.path().trim_matches('/').is_empty() && u.query().is_none() && u.fragment().is_none()
                });
            let why = if not_a_choice(&name) {
                "account_or_payment"
            } else if bare {
                "front_page"
            } else if !host.is_empty() {
                ""
            } else {
                let w = why_not_a_file(&address, &own, &name);
                if w.is_empty() { "unknown_host" } else { w }
            };
            if why == "unknown_host" && names_only_a_host(&way.last().unwrap().0, &own) {
                refused.insert(address, (choice, own));
            } else if !why.is_empty() {
                refused.insert(address, (choice, String::new()));
            } else {
                found.insert(address, choice);
            }
        }
    }
    if !found.is_empty() {
        for (address, (mut choice, own)) in refused {
            if !own.is_empty() {
                choice.host = own;
                found.insert(address, choice);
            }
        }
    }
    if found.len() < 2 || found.len() > MAX_LINKS {
        return Vec::new();
    }
    let mut out: Vec<Choice> = found.into_values().collect();
    out.sort_by_key(|c| c.order);
    out
}

pub fn release_from_sidebar(raw: &mut [CleanedElementDto], choices: &[Choice]) {
    if choices.is_empty() {
        return;
    }
    let urls: HashSet<&str> = choices.iter().map(|c| c.url.as_str()).collect();
    let in_aside = raw
        .iter()
        .any(|e| e.dom_region == "aside" && urls.contains(e.target_url.as_str()));
    if !in_aside {
        return;
    }
    for el in raw.iter_mut() {
        if el.dom_region == "aside" && urls.contains(el.target_url.as_str()) {
            el.dom_region = "main".to_string();
        }
    }
}

fn same_site(host: &str, page_host: &str) -> bool {
    let tail = |h: &str| {
        let p: Vec<&str> = h.split('.').collect();
        if p.len() >= 2 {
            p[(p.len() - 2)..].join(".")
        } else {
            h.to_string()
        }
    };
    !host.is_empty() && tail(host) == tail(page_host)
}

pub fn rank_choices(
    choices: &[Choice],
    items: &mut [MatrixElementDto],
    url: &str,
    cooling_hosts: &HashSet<String>,
) -> usize {
    if choices.is_empty() {
        return 0;
    }
    let mut by_url: HashMap<String, Vec<usize>> = HashMap::new();
    for (idx, it) in items.iter().enumerate() {
        by_url.entry(it.target_url.clone()).or_default().push(idx);
    }
    let first = choices.iter().map(|c| c.order).min().unwrap_or(0);
    let mut listed: Vec<(&Choice, usize)> = Vec::new();
    for c in choices {
        if let Some(&idx) = by_url.get(&c.url).and_then(|v| v.first()) {
            if items[idx].is_chrome || (!items[idx].followable && items[idx].filename_hint.is_empty()) {
                continue;
            }
            listed.push((c, idx));
        }
    }
    let mut files: HashMap<String, Vec<(&Choice, usize)>> = HashMap::new();
    for &(c, idx) in &listed {
        if named_host(&c.text).is_empty() && !items[idx].is_multipart && items[idx].mirrors.is_empty() {
            files
                .entry(c.text.to_ascii_lowercase())
                .or_default()
                .push((c, idx));
        }
    }
    let mut done: HashSet<usize> = HashSet::new();
    for (name, group) in files {
        let unique_roots: HashSet<&str> = group.iter().map(|(c, _)| c.path[0].as_str()).collect();
        if group.len() >= 2 && unique_roots.len() == group.len() {
            let top = group.iter().map(|(_, i)| items[*i].score).max().unwrap_or(0);
            items[group[0].1].score = top.max(85);
            let trio: Vec<(usize, String, String)> = group
                .iter()
                .map(|(c, i)| (*i, c.host.clone(), c.host.clone()))
                .collect();
            let gid = format!("choices:{}", name.chars().take(60).collect::<String>());
            if join_mirrors(&trio, items, &gid, cooling_hosts) {
                for (_, i) in group {
                    done.insert(i);
                }
            }
        }
    }
    let page_host = extract_host(url);
    for &(c, idx) in &listed {
        if done.contains(&idx) || !items[idx].mirrors.is_empty() {
            continue;
        }
        let target_sq = squash(&format!("{} {}", c.text, c.host));
        let behind: Vec<&str> = c
            .path
            .iter()
            .map(String::as_str)
            .filter(|part| !target_sq.contains(&squash(part)))
            .collect();
        let head = if c.text.is_empty() {
            c.host.as_str()
        } else {
            c.text.as_str()
        };
        items[idx].text = if !behind.is_empty() {
            format!("{head} - {}", behind.join(" / "))
        } else if !c.text.is_empty() {
            c.text.clone()
        } else {
            items[idx].text.clone()
        };
        let later = ((c.order.saturating_sub(first)).min(3) as i32) * 2;
        let detour = (items[idx].host != c.host && !same_site(&items[idx].host, &page_host)) as i32;
        let worth = 85 - later - 5 * detour - 20 * (c.set_apart as i32);
        items[idx].score = if items[idx].host == c.host && !c.set_apart {
            items[idx].score.max(worth)
        } else {
            worth
        };
        items[idx].category = if items[idx].score >= 70 {
            "high_utility".to_string()
        } else {
            "candidate".to_string()
        };
        items[idx].payload_role = "core_payload".to_string();
        items[idx].mirror_host = c.host.clone();
        if items[idx].size_hint.is_empty() {
            items[idx].size_hint = c.size.clone();
        }
        items[idx].host_terms = host_terms(&c.host);
    }

    let ours: HashSet<usize> = listed.iter().map(|(_, i)| *i).collect();
    let best_idx = listed
        .iter()
        .enumerate()
        .max_by_key(|&(pos, (_, i))| (items[*i].score, std::cmp::Reverse(pos)))
        .map(|(_, (_, i))| *i);
    let max_other = items
        .iter()
        .enumerate()
        .filter(|(i, it)| !ours.contains(i) && !it.is_chrome)
        .map(|(_, it)| it.score)
        .max()
        .unwrap_or(0);
    if let Some(bi) = best_idx {
        if !items.iter().any(|i| i.is_best) && items[bi].score >= max_other {
            items[bi].is_best = true;
        }
    }
    let names: HashSet<String> = listed
        .iter()
        .flat_map(|(c, _)| c.path.iter().map(|p| squash(p)))
        .collect();
    for (idx, item) in items.iter_mut().enumerate() {
        if !ours.contains(&idx)
            && !item.is_chrome
            && item.tag == "button"
            && item.target_url.is_empty()
            && item.score >= 50
            && item
                .text
                .split_whitespace()
                .any(|w| names.contains(&squash(w)))
        {
            item.score = 20;
            item.category = "secondary".to_string();
            item.is_best = false;
        }
    }
    listed.len()
}
