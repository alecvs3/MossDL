//! Exact Python-parity contextual ranking pipeline (`rank_page_links` + gate evaluation).
//!
//! Exposed via `handle_explore_rank_page` so `transfer-core` runs untrusted HTML
//! parsing and ranking out-of-process (crash-isolated under `panic = "abort"`).

pub mod background_media;
pub mod choice_panels;
pub mod form_dialogs;
pub mod format_links;
pub mod gates;
pub mod intent;
pub mod invariants;
pub mod likely_pass;
pub mod listing;
pub mod locked;
pub mod mirror_links;
pub mod mirror_rows;
pub mod other_product;
pub mod plugin_terms;
pub mod row_names;
pub mod structured_media;
pub mod text_links;
pub mod versions_systems;

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::dom_tools::{
    clean_dom, extract_host, find_size_hint, is_captcha_form_data, is_mirror_cta_label,
    resolve_url, score_dom, CleanedElementDto, DomCleanResponse, DomScoreRequest, MatrixElementDto,
};

#[derive(Debug, Clone, Deserialize)]
pub struct RecordedCandidateDto {
    #[serde(default)]
    pub tag: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub raw_href: Value,
    #[serde(default)]
    pub element_classes: Vec<String>,
    #[serde(default)]
    pub dom_region: String,
    #[serde(default)]
    pub heading: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ExploreRankPageRequest {
    pub url: String,
    #[serde(default)]
    pub html: String,
    #[serde(default)]
    pub original_url: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub recorded_cands: Option<Vec<RecordedCandidateDto>>,
    #[serde(default)]
    pub system: String,
    #[serde(default)]
    pub chip: String,
    #[serde(default = "default_true")]
    pub contextual: bool,
    #[serde(default)]
    pub likely_files_only: bool,
    #[serde(default)]
    pub cooling_hosts: Vec<String>,
    #[serde(default = "default_status")]
    pub status: u16,
}

fn default_true() -> bool {
    true
}

fn default_status() -> u16 {
    200
}

#[derive(Debug, Clone, Serialize)]
pub struct ExploreRankPageResponse {
    pub url: String,
    pub page_title: String,
    pub favicon_url: String,
    pub ads_stripped: usize,
    pub has_countdown_timer: bool,
    pub mirror_rows: usize,
    pub gate_type: Option<String>,
    pub gate_reason: Option<String>,
    pub bot_signals: Vec<String>,
    pub password_hints: Vec<String>,
    pub invariant_observations: Vec<invariants::InvariantObservation>,
    pub elements: Vec<MatrixElementDto>,
}

pub fn handle_explore_rank_page(params: &Value) -> Result<Value, String> {
    let req: ExploreRankPageRequest =
        serde_json::from_value(params.clone()).map_err(|e| format!("invalid explore_rank_page params: {e}"))?;
    let resp = rank_page(&req);
    serde_json::to_value(resp).map_err(|e| e.to_string())
}

fn apply_post_rank_hygiene(items: &mut [MatrixElementDto]) {
    let has_strong = items.iter().any(|i| {
        !i.is_chrome
            && i.score >= 70
            && i.payload_role != "page_media"
            && !matches!(i.file_kind.as_str(), "pictures" | "checksums")
    });
    if has_strong {
        for item in items.iter_mut() {
            if item.payload_role == "page_media" || item.file_kind == "pictures" {
                item.score = item.score.min(35);
                item.category = "secondary".to_string();
                item.is_best = false;
            }
        }
    }
}

pub fn rank_page(req: &ExploreRankPageRequest) -> ExploreRankPageResponse {
    static SIZED_DL_RE: OnceLock<Regex> = OnceLock::new();

    let (def_sys, def_chip) = versions_systems::default_device();
    let system = if req.system.is_empty() { def_sys } else { req.system.as_str() };
    let chip = if req.chip.is_empty() { def_chip } else { req.chip.as_str() };
    let cooling: HashSet<String> = req
        .cooling_hosts
        .iter()
        .map(|h| h.to_ascii_lowercase())
        .collect();

    let has_html = req.recorded_cands.is_none();
    let mut cleaner = if let Some(cands) = &req.recorded_cands {
        let elements = cands
            .iter()
            .map(|c| {
                let raw_href = match &c.raw_href {
                    Value::String(s) => s.as_str(),
                    Value::Object(m) => m.get("baseVal").and_then(Value::as_str).unwrap_or(""),
                    _ => "",
                };
                let target_url = if raw_href.is_empty() {
                    String::new()
                } else {
                    resolve_url(&req.url, raw_href)
                };
                CleanedElementDto {
                    tag: if c.tag.is_empty() { "a".to_string() } else { c.tag.clone() },
                    text: c.text.clone(),
                    target_url,
                    method: "GET".to_string(),
                    form_inputs: BTreeMap::new(),
                    element_id: String::new(),
                    element_classes: c.element_classes.clone(),
                    attributes: BTreeMap::new(),
                    is_ad: false,
                    filter_reason: String::new(),
                    context_hint: String::new(),
                    dom_region: c.dom_region.clone(),
                    section_heading: c.heading.clone(),
                    spoiler_depth: 0,
                    is_image: false,
                }
            })
            .collect();
        DomCleanResponse {
            mirror_rows: Vec::new(),
            page_title: req.title.clone(),
            favicon_url: String::new(),
            elements,
            stripped_ads: Vec::new(),
            has_countdown_timer: false,
            countdown_seconds: None,
            countdown_source: String::new(),
            countdown_parse_miss: false,
        }
    } else {
        let mut c = clean_dom(&req.html, &req.url);
        c.page_title = structured_media::extract_best_page_title(&req.html, &req.url, &c.page_title);
        let mut existing: HashSet<String> = c
            .elements
            .iter()
            .filter(|e| !e.target_url.is_empty())
            .map(|e| e.target_url.clone())
            .collect();
        for elem in structured_media::extract_structured_media(&req.html, &req.url) {
            if existing.insert(elem.target_url.clone()) {
                c.elements.push(elem);
            }
        }
        c
    };

    let title = cleaner.page_title.clone();
    let choices = if req.contextual && has_html {
        choice_panels::find_choices(&req.html, &req.url, &cleaner.elements)
    } else {
        Vec::new()
    };
    choice_panels::release_from_sidebar(&mut cleaner.elements, &choices);

    let hosts: Vec<String> = cleaner
        .elements
        .iter()
        .map(|e| extract_host(&e.target_url))
        .filter(|h| !h.is_empty())
        .collect();
    let host_quality = plugin_terms::host_quality(&hosts, &cooling);

    let scored = score_dom(&DomScoreRequest {
        elements: cleaner.elements.clone(),
        source_url: req.url.clone(),
        page_title: title.clone(),
        goal_title: String::new(),
        target_os: system.to_string(),
        target_arch: chip.to_string(),
        apply_structural_ranking: true,
        host_quality,
    });
    let mut items = scored.elements;

    let mut pos: HashMap<String, i32> = HashMap::new();
    for (idx, el) in cleaner.elements.iter().enumerate() {
        pos.entry(el.target_url.trim().to_string()).or_insert(idx as i32);
    }
    let empty_fd: BTreeMap<String, String> = BTreeMap::new();
    for item in items.iter_mut() {
        item.dom_order = *pos.get(item.target_url.trim()).unwrap_or(&-1);
        if intent::is_cloudflare_utility_url(&item.target_url) {
            item.score = 0;
            item.category = "secondary".to_string();
            item.payload_role = "other".to_string();
            item.is_chrome = true;
            item.is_best = false;
            item.followable = false;
            item.unfollowable_reason = Some("Cloudflare utility link".to_string());
        } else if is_captcha_form_data(
            &item.tag,
            &item.method,
            item.form_data.as_ref().unwrap_or(&empty_fd),
            &item.text,
        ) {
            item.score = 0;
            item.category = "secondary".to_string();
            item.payload_role = "other".to_string();
            item.is_best = false;
        }
    }

    let mut mirror_rows_count = 0usize;
    if req.contextual {
        mirror_rows::rank_download_controls(
            &cleaner.elements,
            &mut items,
            &title,
            &req.url,
            &req.original_url,
            &cooling,
        );
        let src_host = extract_host(&req.url);
        let sized_dl_re = SIZED_DL_RE.get_or_init(|| {
            Regex::new(r"(?i)^(?:(?:free|direct|fast|slow|regular)\s+)?(?:download|telecharger|télécharger|descargar|herunterladen|baixar|scarica|pobierz|indir|скачать|下载)(?:\s+[\w .+-]{1,28})?[\s(\[]*\d+(?:[.,]\d+)?\s*[KMGT]i?B[)\]]*$").unwrap()
        });
        let mut promoted_sized = false;
        for item in items.iter_mut() {
            let reg = item.dom_region.to_ascii_lowercase();
            let in_main = matches!(reg.as_str(), "main" | "article");
            if item.tag == "a"
                && item.followable
                && !item.is_chrome
                && !item.target_url.is_empty()
                && !matches!(item.file_kind.as_str(), "pictures" | "checksums")
                && item.payload_role != "page_media"
                && in_main
                && item.score >= 25
            {
                let lbl = item.text.split_whitespace().collect::<Vec<_>>().join(" ");
                if lbl.len() <= 80 && sized_dl_re.is_match(&lbl) {
                    if item.size_hint.is_empty() {
                        if let Some(sz) = find_size_hint(&lbl) {
                            item.size_hint = sz;
                        }
                    }
                    item.score = item.score.max(80);
                    item.category = "high_utility".to_string();
                    promoted_sized = true;
                }
            } else if !item.is_chrome
                && !matches!(item.file_kind.as_str(), "pictures" | "checksums")
                && item.payload_role != "page_media"
                && in_main
                && item.score < 50
                && ((item.tag != "a" && item.target_url.is_empty())
                    || (item.tag == "a" && !item.target_url.is_empty() && item.host != src_host))
                && is_mirror_cta_label(&item.text)
            {
                item.score = 50;
                item.category = "candidate".to_string();
            }
        }
        if promoted_sized {
            for item in items.iter_mut() {
                if item.payload_role == "page_media" || item.file_kind == "pictures" {
                    item.score = item.score.min(35);
                    item.category = "secondary".to_string();
                    item.is_best = false;
                }
            }
        }

        let listing_settled = if has_html {
            listing::rank_listing(&req.html, &req.url, &mut items, system)
        } else {
            false
        };
        mirror_rows_count = mirror_rows::rank_mirror_rows(&title, &mut items, &cleaner.mirror_rows);

        if has_html {
            let existing: HashSet<String> = items.iter().map(|i| i.target_url.clone()).collect();
            let text_links: Vec<MatrixElementDto> = text_links::declared_text_links(&req.html, &req.url)
                .into_iter()
                .filter(|i| !existing.contains(&i.target_url))
                .collect();
            if !text_links.is_empty() {
                for item in items.iter_mut() {
                    if item.payload_role == "page_media" || item.file_kind == "pictures" {
                        item.score = item.score.min(35);
                        item.category = "secondary".to_string();
                        item.is_best = false;
                    }
                }
                items.extend(text_links);
            }
        }

        other_product::hold_back_helpers(&mut items, &title);
        if has_html {
            form_dialogs::hold_back_form_dialogs(&req.html, &cleaner.elements, &mut items);
        }
        choice_panels::rank_choices(&choices, &mut items, &req.url, &cooling);
        if has_html {
            background_media::hold_back_background_video(&req.html, &req.url, &title, &mut items);
        }
        apply_post_rank_hygiene(&mut items);

        let max_starred = items
            .iter()
            .filter(|i| i.is_best)
            .map(|i| i.score)
            .max();
        let top_non_starred = items
            .iter()
            .filter(|i| !i.is_chrome && !i.is_best)
            .map(|i| i.score)
            .max()
            .unwrap_or(0);
        if let Some(ms) = max_starred {
            if ms < top_non_starred {
                for item in items.iter_mut() {
                    item.is_best = false;
                }
            }
        }

        let top_single = items
            .iter()
            .filter(|i| !i.is_chrome && !i.is_multipart)
            .map(|i| i.score)
            .max()
            .unwrap_or(0);
        if top_single >= 85 {
            let tied: Vec<usize> = items
                .iter()
                .enumerate()
                .filter(|(_, i)| !i.is_chrome && !i.is_multipart && i.score == top_single)
                .map(|(idx, _)| idx)
                .collect();
            if tied.len() >= 2 && tied.iter().any(|&i| items[i].is_best) {
                if let Some(&winner) = tied
                    .iter()
                    .enumerate()
                    .max_by_key(|&(pos, &i)| (versions_systems::host_arch_recency_key(&items[i]), std::cmp::Reverse(pos)))
                    .map(|(_, i)| i)
                {
                    if versions_systems::host_arch_recency_key(&items[winner]) > (0, 0) {
                        for &i in &tied {
                            items[i].is_best = i == winner;
                        }
                    }
                }
            }
        }

        let headings: HashMap<String, String> = cleaner
            .elements
            .iter()
            .map(|e| (e.target_url.trim().to_string(), e.section_heading.clone()))
            .collect();
        versions_systems::prefer_current_version(&mut items, &headings, &title, &req.url, &req.original_url);
        versions_systems::prefer_this_system(&mut items, system, chip);
        likely_pass::star_likely(
            &mut items,
            &req.url,
            system,
            chip,
            listing_settled,
            req.likely_files_only,
        );
        if has_html {
            row_names::name_rows_by_section(&req.html, &req.url, &mut items, &cleaner.elements);
            items.extend(locked::locked_rows(&req.html, &req.url));
        }

        let mut trouble_map: HashMap<String, (bool, usize, u8, bool)> = HashMap::new();
        for item in &items {
            let h = if item.mirror_host.is_empty() {
                &item.host
            } else {
                &item.mirror_host
            };
            trouble_map
                .entry(h.clone())
                .or_insert_with(|| plugin_terms::host_trouble(h, &cooling));
        }
        items.sort_by_key(|item| {
            let h = if item.mirror_host.is_empty() {
                &item.host
            } else {
                &item.mirror_host
            };
            let tr = trouble_map.get(h).copied().unwrap_or((false, 2, 1, false));
            let arch = versions_systems::host_arch_recency_key(item);
            (
                !item.is_best,
                item.is_chrome,
                -item.score,
                versions_systems::not_for_here(item, system),
                tr,
                -arch.0,
                -arch.1,
                item.multipart_part,
            )
        });
    }

    let (gate_type, gate_reason, bot_signals) = if has_html {
        gates::evaluate_page_gate(&cleaner, &items, &req.html, &req.url, req.status)
    } else {
        (None, None, Vec::new())
    };
    let password_hints = if has_html {
        gates::extract_password_hints(&req.html)
    } else {
        Vec::new()
    };
    let invariant_observations = invariants::observe_invariants(&items);

    ExploreRankPageResponse {
        url: req.url.clone(),
        page_title: title,
        favicon_url: cleaner.favicon_url,
        ads_stripped: cleaner.stripped_ads.len(),
        has_countdown_timer: cleaner.has_countdown_timer,
        mirror_rows: mirror_rows_count,
        gate_type,
        gate_reason,
        bot_signals,
        password_hints,
        invariant_observations,
        elements: items,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rank_page_handles_persian_utf8_and_password_hints_without_panic() {
        let html = r#"<!doctype html><html><head><title>دانلود نرم‌افزار نسخه 2.4.1 فارسی</title></head>
            <body><main>
              <p>Archive password: <code>mossdl2026</code></p>
              <a href="https://files.example.org/app-2.4.1-نصب-win64.exe">دانلود نسخه 2.4.1 نصب ویندوز</a>
              <a href="https://files.example.org/cdn-cgi/l/email-protection#deadbeef">Email</a>
            </main></body></html>"#;
        let resp = rank_page(&ExploreRankPageRequest {
            url: "https://files.example.org/app".to_string(),
            html: html.to_string(),
            contextual: true,
            status: 200,
            ..Default::default()
        });
        assert_eq!(resp.password_hints, vec!["mossdl2026".to_string()]);
        assert!(resp.gate_type.is_none());
        let cf = resp.elements.iter().find(|e| e.target_url.contains("/cdn-cgi/"));
        assert!(cf.is_none() || cf.is_some_and(|e| e.score == 0 && e.is_chrome && !e.followable));
    }

    #[test]
    fn rank_page_detects_login_and_captcha_gates() {
        let login_html = r#"<html><head><title>Sign in</title></head><body><main>
            <p>You must sign in to download this file.</p>
            <form method="post"><input type="text" name="user"><input type="password" name="pass"><button>Log in</button></form>
            </main></body></html>"#;
        let resp = rank_page(&ExploreRankPageRequest {
            url: "https://members.example.org/files".to_string(),
            html: login_html.to_string(),
            contextual: true,
            status: 200,
            ..Default::default()
        });
        assert_eq!(resp.gate_type.as_deref(), Some("login_gate"));

        let cap_html = r#"<html><head><title>Just a moment...</title></head><body>
            <div class="cf-turnstile" data-sitekey="0x4AAA"></div></body></html>"#;
        let cap_resp = rank_page(&ExploreRankPageRequest {
            url: "https://protected.example.org/dl".to_string(),
            html: cap_html.to_string(),
            contextual: true,
            status: 200,
            ..Default::default()
        });
        assert_eq!(cap_resp.gate_type.as_deref(), Some("captcha_gate"));
    }
}
