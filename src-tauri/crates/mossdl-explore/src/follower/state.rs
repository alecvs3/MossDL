//! Pure deterministic state machine, `button_hint` targeting, candidate ranking,
//! and `followed_parts::with_parts` multi-part archive grouping for `follow_download`.

use std::collections::HashSet;

use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::sync::OnceLock;
use url::Url;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DomCandidate {
    pub id: String,
    pub tag: String,
    pub text: String,
    pub href: String,
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    #[serde(default)]
    pub visible: bool,
    #[serde(default)]
    pub disabled: bool,
    #[serde(default)]
    pub in_shadow: bool,
    #[serde(default)]
    pub form_action: String,
}

impl DomCandidate {
    pub fn fingerprint(&self) -> String {
        format!(
            "{}|{}|{}|{:.0}x{:.0}",
            self.tag.to_ascii_lowercase(),
            self.text.trim().to_ascii_lowercase(),
            self.href.trim(),
            self.x,
            self.y
        )
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FollowStep {
    pub from_url: String,
    pub to_url: String,
    pub strategy: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub label: Option<String>,
}

/// Pure, side-effect-free button-following state machine (`visited_states`, backtrack, popunder retry).
#[derive(Debug, Default)]
pub struct FollowState {
    pub visited_states: HashSet<String>,
    pub clicked: HashSet<String>,
    pub backtrack_stack: Vec<String>,
    pub hops: Vec<FollowStep>,
    pub step: usize,
    pub popunder_retries: u32,
}

impl FollowState {
    pub fn page_signature(url: &str, candidates: &[DomCandidate]) -> String {
        let base = url.split('#').next().unwrap_or(url);
        let top_labels: Vec<&str> = candidates.iter().take(6).map(|c| c.text.trim()).collect();
        format!("{base}|{}|{}", candidates.len(), top_labels.join(","))
    }

    pub fn record_visit(&mut self, url: &str, candidates: &[DomCandidate]) -> bool {
        let sig = Self::page_signature(url, candidates);
        let fresh = self.visited_states.insert(sig);
        if fresh {
            self.backtrack_stack.push(url.to_string());
        }
        fresh
    }

    pub fn mark_clicked(&mut self, cand: &DomCandidate) {
        self.clicked.insert(cand.fingerprint());
    }

    pub fn was_clicked(&self, cand: &DomCandidate) -> bool {
        self.clicked.contains(&cand.fingerprint())
    }
}

/// Step-0 `button_hint` matcher: locates the exact control the user clicked on the start page.
/// Returns `None` if the page drifted or the hinted button disappeared (drift guard).
pub fn match_button_hint<'a>(hint: &Value, candidates: &'a [DomCandidate]) -> Option<&'a DomCandidate> {
    let want_text = hint.get("text").and_then(Value::as_str).unwrap_or("").trim().to_ascii_lowercase();
    let want_href = hint.get("target_url").or_else(|| hint.get("href")).and_then(Value::as_str).unwrap_or("").trim();
    let want_tag = hint.get("tag").and_then(Value::as_str).unwrap_or("").trim().to_ascii_lowercase();

    if !want_href.is_empty() {
        if let Some(c) = candidates.iter().find(|c| c.visible && !c.disabled && c.href == want_href) {
            return Some(c);
        }
    }
    if !want_text.is_empty() {
        if let Some(c) = candidates.iter().find(|c| {
            c.visible
                && !c.disabled
                && c.text.trim().to_ascii_lowercase() == want_text
                && (want_tag.is_empty() || c.tag.eq_ignore_ascii_case(&want_tag))
        }) {
            return Some(c);
        }
        if let Some(c) = candidates.iter().find(|c| {
            c.visible && !c.disabled && c.text.trim().to_ascii_lowercase().contains(&want_text)
        }) {
            return Some(c);
        }
    }
    None
}

/// Score interactive DOM candidates for button-following (download CTAs first, ads/login/buy vetoed).
pub fn score_candidate(cand: &DomCandidate, page_url: &str) -> i32 {
    if !cand.visible || cand.disabled || cand.width < 8.0 || cand.height < 8.0 {
        return -1000;
    }
    let text = cand.text.trim().to_ascii_lowercase();
    let href = cand.href.trim().to_ascii_lowercase();
    if text.is_empty() && href.is_empty() {
        return -500;
    }
    static VETO_RE: OnceLock<Regex> = OnceLock::new();
    let veto = VETO_RE.get_or_init(|| {
        Regex::new(r"\b(sign ?in|log ?in|register|subscribe|buy now|purchase|premium|upgrade|donate|checkout|vpn|antivirus|opera gx|install app|manager|accelerator|sponsor|advert)\b").unwrap()
    });
    if veto.is_match(&text) {
        return -400;
    }

    let mut score = 0i32;
    if text.contains("direct download") || text.contains("start download") || text.contains("download now") || text.contains("free download") {
        score += 90;
    } else if text.contains("download") || text.contains("get link") || text.contains("get file") || text.contains("continue") || text.contains("proceed") {
        score += 65;
    } else if text.contains("click here") || text.contains("generate") || text.contains("create download") || text.contains("unlock") {
        score += 55;
    }

    if !href.is_empty() && href.starts_with("http") {
        if mossdl_file_types::is_file_link(&href) {
            score += 80;
        }
        let page_host = Url::parse(page_url).ok().and_then(|u| u.host_str().map(str::to_ascii_lowercase)).unwrap_or_default();
        let cand_host = Url::parse(&href).ok().and_then(|u| u.host_str().map(str::to_ascii_lowercase)).unwrap_or_default();
        if !page_host.is_empty() && cand_host == page_host {
            score += 10;
        }
    }
    if matches!(cand.tag.as_str(), "button" | "input") || !cand.form_action.is_empty() {
        score += 15;
    }
    if cand.width >= 80.0 && cand.height >= 26.0 && cand.width <= 460.0 {
        score += 10;
    }
    score
}

pub fn pick_best_candidate<'a>(
    candidates: &'a [DomCandidate],
    state: &FollowState,
    page_url: &str,
) -> Option<&'a DomCandidate> {
    candidates
        .iter()
        .enumerate()
        .filter(|(_, c)| !state.was_clicked(c))
        .map(|(idx, c)| (score_candidate(c, page_url), idx, c))
        .filter(|(sc, _, _)| *sc > 20)
        .max_by_key(|(sc, idx, _)| (*sc, std::cmp::Reverse(*idx)))
        .map(|(_, _, c)| c)
}

/// Port of `engine/followed_parts.py::with_parts`: groups multi-part archives behind one followed button.
pub fn attach_followed_parts(mut result: Value) -> Value {
    let has_direct = result.get("direct_url").and_then(Value::as_str).is_some_and(|s| !s.is_empty());
    let has_captcha = result.get("captcha").and_then(Value::as_bool).unwrap_or(false);
    if has_direct || has_captcha {
        return result;
    }
    let Some(links) = result.get("links").and_then(Value::as_array) else {
        return result;
    };
    let mut urls: Vec<String> = links
        .iter()
        .filter_map(Value::as_str)
        .filter(|s| s.starts_with("http"))
        .map(str::to_string)
        .collect();
    if urls.len() < 2 {
        return result;
    }
    let chosen = result.get("final_url").and_then(Value::as_str).unwrap_or("").to_string();
    if !chosen.is_empty() && !urls.contains(&chosen) {
        urls.insert(0, chosen.clone());
    }

    static PART_RE: OnceLock<Regex> = OnceLock::new();
    let part_re = PART_RE.get_or_init(|| {
        Regex::new(r"(?i)^(.+?)(?:\.part0*(\d+)\.(rar|zip|7z)|\.(?:7z|zip)\.0*(\d+)|\.r(\d{2})|\.z(\d{2}))$").unwrap()
    });

    let mut parsed: Vec<(String, String, Option<(String, u32)>)> = Vec::new();
    for u in &urls {
        let leaf = Url::parse(u)
            .ok()
            .and_then(|p| p.path_segments().and_then(|s| s.last().map(str::to_string)))
            .unwrap_or_default();
        let clean_leaf = leaf.strip_suffix(".html").or_else(|| leaf.strip_suffix(".htm")).unwrap_or(&leaf).to_string();
        let mp = part_re.captures(&clean_leaf).and_then(|c| {
            let base = c[1].to_string();
            let num = c.get(2).or_else(|| c.get(4)).or_else(|| c.get(5)).or_else(|| c.get(6))
                .and_then(|m| m.as_str().parse::<u32>().ok())?;
            Some((base, num))
        });
        parsed.push((u.clone(), clean_leaf, mp));
    }

    let host = Url::parse(&chosen)
        .ok()
        .and_then(|u| u.host_str().map(|s| s.to_ascii_lowercase()))
        .unwrap_or_default()
        .trim_start_matches("www.")
        .to_string();

    let first_base = parsed.iter().find_map(|(_, _, mp)| mp.as_ref().map(|(b, _)| b.to_ascii_lowercase()));
    let all_same_archive = first_base.as_ref().is_some_and(|fb| {
        let mut nums: Vec<u32> = Vec::new();
        for (_, _, mp) in &parsed {
            match mp {
                Some((b, n)) if b.to_ascii_lowercase() == *fb => nums.push(*n),
                _ => return false,
            }
        }
        nums.sort_unstable();
        let expected: Vec<u32> = (1..=(parsed.len() as u32)).collect();
        nums == expected
    });

    let mut parts_json: Vec<Value> = Vec::new();
    let mut base_name = String::new();
    if all_same_archive {
        base_name = parsed.iter().find_map(|(_, _, mp)| mp.as_ref().map(|(b, _)| b.clone())).unwrap_or_default();
    }
    for (idx, (u, name, mp)) in parsed.iter().enumerate() {
        let kind = if all_same_archive {
            "archives"
        } else {
            mossdl_file_types::name_category(name).unwrap_or("other")
        };
        let mut row = json!({
            "id": format!("part:{}", idx + 1),
            "tag": "a",
            "text": name,
            "target_url": u,
            "host": host,
            "score": 0,
            "category": "candidate",
            "filename_hint": name,
            "size_hint": null,
            "file_kind": kind,
            "is_multipart": all_same_archive,
        });
        if all_same_archive {
            if let Some((_, num)) = mp {
                row["multipart_base"] = json!(base_name);
                row["multipart_part"] = json!(num);
                row["package_name"] = json!(base_name);
                row["mirror_host"] = json!(host);
            }
        }
        parts_json.push(row);
    }
    if all_same_archive {
        parts_json.sort_by_key(|v| v.get("multipart_part").and_then(Value::as_u64).unwrap_or(0));
    }
    if let Some(obj) = result.as_object_mut() {
        obj.insert("parts".to_string(), Value::Array(parts_json));
    }
    result
}
