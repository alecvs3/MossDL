//! Name ambiguous "Download" / size-only rows after their enclosing page block.
//! Exact port of `engine/explore_row_names.py`.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use scraper::{ElementRef, Html, Selector};
use url::Url;

use crate::dom_tools::{find_size_hint, resolve_url, CleanedElementDto, MatrixElementDto};

const MAX_BLOCK: usize = 2500;
const MAX_NAME: usize = 160;

fn label_norm(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn is_size_only(label: &str) -> bool {
    find_size_hint(label)
        .map(|s| s.eq_ignore_ascii_case(label.trim()))
        .unwrap_or(false)
}

pub fn declared_name(url: &str) -> String {
    if !url.to_ascii_lowercase().contains("content-disposition=") {
        return String::new();
    }
    let Ok(parsed) = Url::parse(url) else {
        return String::new();
    };
    for (k, v) in parsed.query_pairs() {
        if k.eq_ignore_ascii_case("response-content-disposition") {
            for part in v.split(';') {
                let p = part.trim();
                if let Some(rest) = p
                    .strip_prefix("filename=")
                    .or_else(|| p.strip_prefix("FILENAME="))
                {
                    let cleaned = rest.trim_matches(['"', '\'', ' ']);
                    if !cleaned.is_empty() {
                        return cleaned.to_string();
                    }
                }
            }
        }
    }
    String::new()
}

fn shorten_names(names: &[String]) -> Vec<String> {
    static TOK_RE: OnceLock<Regex> = OnceLock::new();
    static TRIM_RE: OnceLock<Regex> = OnceLock::new();
    let tok_re = TOK_RE.get_or_init(|| Regex::new(r"\d+(?:\.\d+)+|[A-Za-z0-9]+|[^A-Za-z0-9]+").unwrap());
    let trim_re = TRIM_RE.get_or_init(|| Regex::new(r"^[^\w(\[]+|[^\w)\]]+$").unwrap());

    let stems: Vec<String> = names
        .iter()
        .map(|n| {
            if mossdl_file_types::name_category(n).is_some() {
                n.rsplit_once('.').map(|(s, _)| s.to_string()).unwrap_or_else(|| n.clone())
            } else {
                n.clone()
            }
        })
        .collect();
    let split: Vec<Vec<&str>> = stems
        .iter()
        .map(|s| tok_re.find_iter(s).map(|m| m.as_str()).collect())
        .collect();
    let min_len = split.iter().map(Vec::len).min().unwrap_or(0);
    let mut start = 0usize;
    while start < min_len && split.iter().all(|p| p[start] == split[0][start]) {
        start += 1;
    }
    let mut end = 0usize;
    while start + end < min_len
        && split
            .iter()
            .all(|p| p[p.len() - 1 - end] == split[0][split[0].len() - 1 - end])
    {
        end += 1;
    }
    let mut short: Vec<String> = split
        .iter()
        .map(|p| {
            let slice = if start <= p.len().saturating_sub(end) {
                p[start..(p.len() - end)].concat()
            } else {
                String::new()
            };
            trim_re.replace_all(&slice, "").into_owned()
        })
        .collect();
    let unique: HashSet<&String> = names.iter().collect();
    let all_ok = short
        .iter()
        .all(|t| t.chars().filter(|c| c.is_alphanumeric()).count() >= 2);
    if unique.len() < 2 || !all_ok {
        short = stems;
    }
    short
        .into_iter()
        .map(|t| t.replace('_', " "))
        .collect()
}

pub fn name_rows_by_section(
    html: &str,
    url: &str,
    items: &mut [MatrixElementDto],
    raw: &[CleanedElementDto],
) -> usize {
    static DL_RE: OnceLock<Regex> = OnceLock::new();
    static QUAL_RE: OnceLock<Regex> = OnceLock::new();
    static FILE_PAT: OnceLock<Regex> = OnceLock::new();

    for item in items.iter_mut() {
        let dn = declared_name(&item.target_url);
        if !dn.is_empty() {
            item.filename_hint = dn;
        }
    }
    let dl_re = DL_RE.get_or_init(|| Regex::new(r"(?i)\b(?:download|get|mirror|server|link)\b").unwrap());
    let mut kinds: HashMap<String, Vec<usize>> = HashMap::new();
    for (idx, item) in items.iter().enumerate() {
        let lbl = label_norm(&item.text);
        if item.tag == "a"
            && item.method.eq_ignore_ascii_case("GET")
            && item.target_url.starts_with("http")
            && !item.is_chrome
            && !item.is_multipart
            && item.mirrors.is_empty()
            && !mossdl_file_types::is_file_link(&item.target_url)
            && (is_size_only(&lbl) || dl_re.is_match(&lbl))
        {
            let key = if is_size_only(&lbl) {
                "size".to_string()
            } else {
                lbl.to_ascii_lowercase()
            };
            kinds.entry(key).or_default().push(idx);
        }
    }
    let groups: Vec<Vec<usize>> = kinds
        .into_values()
        .filter(|g| {
            let uniq: HashSet<&str> = g.iter().map(|&i| items[i].target_url.as_str()).collect();
            uniq.len() > 1
        })
        .collect();
    if groups.is_empty() || html.is_empty() {
        return 0;
    }

    let doc = Html::parse_document(html);
    let a_sel = Selector::parse("a[href]").unwrap();
    let mut anchors: HashMap<String, Vec<ElementRef<'_>>> = HashMap::new();
    for a in doc.select(&a_sel) {
        if let Some(href) = a.value().attr("href") {
            let abs = resolve_url(url, href.trim());
            anchors.entry(abs).or_default().push(a);
        }
    }
    let headings: HashMap<String, String> = raw
        .iter()
        .filter(|e| !e.section_heading.is_empty())
        .map(|e| (e.target_url.clone(), label_norm(&e.section_heading)))
        .collect();

    let qual_re = QUAL_RE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:\d{3,4}p|[48]k|uhd|x26[45]|h\.?26[45]|hevc|flac|(?:128|192|256|320) ?kbps)\b").unwrap()
    });
    let file_pat = FILE_PAT.get_or_init(|| Regex::new(r"\w{2}.*[._ -].*\.\w+$").unwrap());

    let mut renamed = 0usize;
    for group in groups {
        let kind_ids: HashSet<ego_tree::NodeId> = group
            .iter()
            .flat_map(|&i| {
                anchors
                    .get(&items[i].target_url)
                    .into_iter()
                    .flatten()
                    .map(|a| a.id())
            })
            .collect();
        let mut found: Vec<(usize, String)> = Vec::new();
        for &idx in &group {
            let Some(own) = anchors.get(&items[idx].target_url) else {
                continue;
            };
            if own.len() != 1 {
                continue;
            }
            let anchor = own[0];
            let mut block = anchor;
            for parent in anchor.ancestors().filter_map(ElementRef::wrap) {
                if matches!(parent.value().name(), "body" | "html") {
                    break;
                }
                if parent
                    .select(&a_sel)
                    .any(|a| a.id() != anchor.id() && kind_ids.contains(&a.id()))
                {
                    break;
                }
                block = parent;
            }
            let words: Vec<String> = block
                .text()
                .map(label_norm)
                .filter(|w| !w.is_empty())
                .collect();
            let total_chars: usize = words.iter().map(String::len).sum();
            let (name, quality, size) = if total_chars > MAX_BLOCK {
                (String::new(), String::new(), String::new())
            } else {
                let said = label_norm(&anchor.text().collect::<Vec<_>>().join(" "));
                let mut fnames: HashSet<String> = HashSet::new();
                let mut qual = String::new();
                let mut sizes: HashSet<String> = HashSet::new();
                for w in &words {
                    if w.len() <= MAX_NAME && *w != said {
                        if mossdl_file_types::name_category(w).is_some() && file_pat.is_match(w) {
                            fnames.insert(w.clone());
                        }
                        if qual.is_empty() && qual_re.is_match(w) {
                            qual = w.clone();
                        }
                    }
                    if let Some(sz) = find_size_hint(w) {
                        sizes.insert(label_norm(&sz));
                    }
                }
                let n = if fnames.len() == 1 {
                    fnames.into_iter().next().unwrap()
                } else {
                    String::new()
                };
                let s = if sizes.len() == 1 {
                    sizes.into_iter().next().unwrap()
                } else {
                    String::new()
                };
                (n, qual, s)
            };
            if !size.is_empty() && items[idx].size_hint.is_empty() {
                items[idx].size_hint = size;
            }
            let heading = headings
                .get(&items[idx].target_url)
                .cloned()
                .unwrap_or_default();
            let text = if !name.is_empty() {
                name
            } else if !quality.is_empty() {
                quality
            } else if qual_re.is_match(&heading) {
                heading
            } else {
                String::new()
            };
            if !text.is_empty() {
                found.push((idx, text));
            }
        }
        let uniq: HashSet<&str> = found.iter().map(|(_, t)| t.as_str()).collect();
        if uniq.len() < 2 {
            continue;
        }
        let raw_names: Vec<String> = found.iter().map(|(_, t)| t.clone()).collect();
        let shorts = shorten_names(&raw_names);
        for ((idx, _), short) in found.into_iter().zip(shorts) {
            let lbl = label_norm(&items[idx].text);
            if is_size_only(&lbl) {
                if items[idx].size_hint.is_empty() {
                    items[idx].size_hint = lbl.clone();
                }
                items[idx].text = short;
            } else {
                items[idx].text = format!("{lbl} - {short}");
            }
            renamed += 1;
        }
    }
    renamed
}
