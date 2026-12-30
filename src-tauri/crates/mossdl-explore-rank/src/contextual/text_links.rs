//! Extract publisher-declared obfuscated text links ("Replace * with .").
//! Exact port of `engine/explore_text_links.py`.

use std::collections::{BTreeMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use scraper::{Html, Node};

use crate::dom_tools::{is_ad_domain, score_single_element, CleanedElementDto, MatrixElementDto};

fn visible_lines(html: &str) -> Vec<String> {
    let doc = Html::parse_document(html);
    let mut lines = Vec::new();
    fn walk(node: ego_tree::NodeRef<'_, Node>, lines: &mut Vec<String>) {
        match node.value() {
            Node::Element(el) => {
                let tag = el.name().to_ascii_lowercase();
                if matches!(tag.as_str(), "script" | "style" | "template" | "noscript") {
                    return;
                }
                for child in node.children() {
                    walk(child, lines);
                }
            }
            Node::Text(t) => {
                for line in t.text.lines() {
                    let s = line.trim();
                    if !s.is_empty() {
                        lines.push(s.to_string());
                    }
                }
            }
            _ => {
                for child in node.children() {
                    walk(child, lines);
                }
            }
        }
    }
    walk(doc.tree.root(), &mut lines);
    lines
}

pub fn declared_text_links(html: &str, source: &str) -> Vec<MatrixElementDto> {
    static INSTR_RE: OnceLock<Regex> = OnceLock::new();
    static LINE_RE: OnceLock<Regex> = OnceLock::new();
    static DOT_RE: OnceLock<Regex> = OnceLock::new();

    let instr = INSTR_RE.get_or_init(|| {
        Regex::new(r"(?i)(?:replace\s+(?:\*|\[\*\]|\[\.\]|\(dot\))\s*(?:\(stars?\))?\s+with\s+\.|hxxps?://)").unwrap()
    });
    if !instr.is_match(html) {
        return Vec::new();
    }
    let lines = visible_lines(html);
    if !lines.iter().any(|l| instr.is_match(l)) {
        return Vec::new();
    }
    let line_re = LINE_RE.get_or_init(|| {
        Regex::new(r"(?i)^(?:part\s*)?(EXE|[1-9]\d{0,2})\s*[:\-]\s*(h(?:tt|xx)ps?://([a-z\d-]+(?:(?:\*|\[\.\]|\(dot\))[a-z\d-]+)+)(/[^\s<>]+))$").unwrap()
    });
    let dot_re = DOT_RE.get_or_init(|| Regex::new(r"(?i)\*|\[\.\]|\(dot\)").unwrap());

    let mut rows = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    for (i, line) in lines.iter().enumerate() {
        let low = line.trim_end_matches(':').to_ascii_lowercase();
        if i == 0 || !matches!(low.as_str(), "download link" | "download links") {
            continue;
        }
        let label: String = lines[i - 1].chars().take(140).collect();
        let mut section_indices: Vec<(Option<u32>, usize)> = Vec::new();
        let end = (i + 513).min(lines.len());
        for cand in &lines[(i + 1)..end] {
            let Some(cap) = line_re.captures(cand) else {
                break;
            };
            let name = &cap[1];
            let original = &cap[2];
            let host = &cap[3];
            let fixed_host = dot_re.replace_all(host, ".");
            let mut url = original.replacen(host, &fixed_host, 1);
            if url.to_ascii_lowercase().starts_with("hxxp") {
                url = format!("http{}", &url[4..]);
            }
            if !seen.insert(url.clone()) || is_ad_domain(&url) {
                continue;
            }
            let text = if name.chars().all(|c| c.is_ascii_alphabetic()) {
                name.to_string()
            } else {
                format!("Part {name}")
            };
            let raw = CleanedElementDto {
                tag: "a".to_string(),
                text,
                target_url: url,
                method: "GET".to_string(),
                form_inputs: BTreeMap::new(),
                element_id: String::new(),
                element_classes: Vec::new(),
                attributes: BTreeMap::new(),
                is_ad: false,
                filter_reason: String::new(),
                context_hint: String::new(),
                dom_region: String::new(),
                section_heading: String::new(),
                spoiler_depth: 0,
                is_image: false,
            };
            let mut item = score_single_element(&raw, source);
            item.group_path = vec![label.clone()];
            item.multipart_format = "declared_text_link".to_string();
            item.file_kind = "other".to_string();
            item.filename_hint.clear();
            item.score = item.score.max(88);
            item.category = "high_utility".to_string();
            item.payload_role = "core_payload".to_string();
            item.followable = true;
            let part_num = name.parse::<u32>().ok();
            section_indices.push((part_num, rows.len()));
            rows.push(item);
        }
        let numbered: Vec<u32> = section_indices.iter().filter_map(|(n, _)| *n).collect();
        if numbered.len() >= 2 {
            let total = *numbered.iter().max().unwrap();
            for (part_num, idx) in section_indices {
                if let Some(n) = part_num {
                    let item = &mut rows[idx];
                    item.is_multipart = true;
                    item.multipart_part = n;
                    item.multipart_total = total;
                    item.multipart_base = label.clone();
                    item.package_name = label.clone();
                    item.logical_group_id = format!("text:{label}");
                }
            }
        }
    }
    rows
}
