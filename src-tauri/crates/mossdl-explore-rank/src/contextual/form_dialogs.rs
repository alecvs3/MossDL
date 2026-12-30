//! Hold back links/buttons that open a form dialog requiring user input or Drive OAuth.
//! Exact port of `engine/explore_form_dialogs.py`.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use scraper::{ElementRef, Html, Selector};
use url::Url;

use crate::dom_tools::{CleanedElementDto, MatrixElementDto};

pub const DRIVE_KEY: &str =
    "The site wants access to your Google Drive before it sends this file. MossDL does not do that for you.";

const TYPED_INPUTS: &[&str] = &["", "text", "password", "email", "tel", "number", "url"];

#[derive(Debug, Clone)]
struct DialogInfo {
    id: String,
    asks: Vec<String>,
    links: Vec<String>,
    labels: HashSet<String>,
}

impl DialogInfo {
    fn wants_drive(&self) -> bool {
        self.links.iter().any(|link| {
            Url::parse(link).ok().is_some_and(|u| {
                u.host_str() == Some("accounts.google.com")
                    && u.query_pairs()
                        .any(|(k, v)| k == "scope" && v.contains("/auth/drive"))
            })
        })
    }
}

fn find_dialogs(html: &str) -> Vec<DialogInfo> {
    static DIALOG_CLASS: OnceLock<Regex> = OnceLock::new();
    let dc = DIALOG_CLASS
        .get_or_init(|| Regex::new(r"(?i)(?:^|\s)(?:\w+-)?(?:modal|dialog|popup)(?:$|\s)").unwrap());
    let doc = Html::parse_document(html);
    let cand_sel = Selector::parse("dialog, [role=dialog], [role=alertdialog], div[id]").unwrap();
    let label_sel = Selector::parse("label[for]").unwrap();
    let input_sel = Selector::parse("input[required]").unwrap();
    let ctrl_sel = Selector::parse("a, button").unwrap();

    let mut out = Vec::new();
    for el in doc.select(&cand_sel) {
        let name = el.value().name();
        let role = el.value().attr("role").unwrap_or("");
        let id = el.value().attr("id").unwrap_or("").to_string();
        let cls = el.value().attr("class").unwrap_or("");
        let is_dialog = name == "dialog"
            || role == "dialog"
            || role == "alertdialog"
            || (name == "div" && !id.is_empty() && dc.is_match(cls));
        if !is_dialog {
            continue;
        }
        // Skip nested dialogs already enclosed by an outer dialog
        if el.ancestors().filter_map(ElementRef::wrap).any(|a| {
            let an = a.value().name();
            let ar = a.value().attr("role").unwrap_or("");
            let aid = a.value().attr("id").unwrap_or("");
            let ac = a.value().attr("class").unwrap_or("");
            an == "dialog"
                || ar == "dialog"
                || ar == "alertdialog"
                || (an == "div" && !aid.is_empty() && dc.is_match(ac))
        }) {
            continue;
        }
        let mut labels_for: HashMap<String, String> = HashMap::new();
        for lbl in el.select(&label_sel) {
            if let Some(f) = lbl.value().attr("for") {
                let txt = lbl
                    .text()
                    .collect::<Vec<_>>()
                    .join(" ")
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ");
                if !txt.is_empty() {
                    labels_for.insert(f.to_string(), txt);
                }
            }
        }
        let mut asks = Vec::new();
        for inp in el.select(&input_sel) {
            let t = inp.value().attr("type").unwrap_or("").to_ascii_lowercase();
            if !TYPED_INPUTS.contains(&t.as_str()) {
                continue;
            }
            let ask = inp
                .value()
                .attr("id")
                .and_then(|i| labels_for.get(i))
                .cloned()
                .or_else(|| inp.value().attr("placeholder").filter(|s| !s.is_empty()).map(str::to_string))
                .or_else(|| inp.value().attr("name").filter(|s| !s.is_empty()).map(str::to_string))
                .unwrap_or_else(|| "a value".to_string());
            asks.push(ask);
        }
        let mut links = Vec::new();
        let mut labels = HashSet::new();
        for c in el.select(&ctrl_sel) {
            if let Some(href) = c.value().attr("href") {
                if !href.is_empty() {
                    links.push(href.to_string());
                }
            }
            let txt = c
                .text()
                .collect::<Vec<_>>()
                .join(" ")
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ");
            if !txt.is_empty() {
                labels.insert(txt);
            }
        }
        out.push(DialogInfo {
            id,
            asks,
            links,
            labels,
        });
    }
    out
}

fn opened_by<'a>(script: &str, dialogs: &'a [DialogInfo], opens_re: &Regex) -> Option<&'a DialogInfo> {
    if !opens_re.is_match(script) {
        return None;
    }
    let called = script
        .split('(')
        .next()
        .unwrap_or("")
        .to_ascii_lowercase()
        .replace('_', "");
    for d in dialogs {
        if !d.id.is_empty() {
            let id_low = d.id.to_ascii_lowercase().replace('_', "");
            let quoted_match = script.contains(&format!("'{}'", d.id))
                || script.contains(&format!("\"{}\"", d.id))
                || script.contains(&format!("#{}", d.id));
            if quoted_match || (!id_low.is_empty() && called.contains(&id_low)) {
                return Some(d);
            }
        }
    }
    if dialogs.len() == 1 {
        Some(&dialogs[0])
    } else {
        None
    }
}

pub fn hold_back_form_dialogs(
    html: &str,
    raw: &[CleanedElementDto],
    items: &mut [MatrixElementDto],
) -> usize {
    static OPENS: OnceLock<Regex> = OnceLock::new();
    let opens_re = OPENS.get_or_init(|| {
        Regex::new(r"(?i)\b(?:open|show|toggle|display|launch)\w*?(?:modal|dialog|popup|pop_?up|form)\w*\s*\(").unwrap()
    });
    let mut openers: HashMap<(String, String), String> = HashMap::new();
    for el in raw {
        if let Some(oc) = el.attributes.get("onclick") {
            if !oc.is_empty() {
                openers.insert((el.target_url.clone(), el.text.clone()), oc.clone());
            }
        }
    }
    if !openers.values().any(|s| opens_re.is_match(s)) {
        return 0;
    }
    let dialogs = find_dialogs(html);
    let mut held = 0usize;
    let mut used: Vec<DialogInfo> = Vec::new();
    for item in items.iter_mut() {
        let Some(script) = openers.get(&(item.target_url.clone(), item.text.clone())) else {
            continue;
        };
        let Some(dialog) = opened_by(script, &dialogs, opens_re) else {
            continue;
        };
        if dialog.asks.is_empty() {
            continue;
        }
        let reason = if dialog.wants_drive() {
            DRIVE_KEY.to_string()
        } else {
            let ask: String = dialog.asks[0].chars().take(40).collect();
            format!("The site asks for “{ask}” before it sends this file. Open the page in your browser.")
        };
        item.unfollowable_reason = Some(reason);
        item.tag = "button".to_string();
        item.target_url.clear();
        item.file_kind = "other".to_string();
        item.payload_role = "other".to_string();
        item.followable = false;
        item.is_best = false;
        item.score = item.score.min(50);
        item.category = "candidate".to_string();
        used.push(dialog.clone());
        held += 1;
    }
    if !used.is_empty() {
        for item in items.iter_mut() {
            if item.followable && used.iter().any(|d| d.labels.contains(&item.text)) {
                item.score = 0;
                item.category = "secondary".to_string();
                item.is_best = false;
            }
        }
    }
    held
}
