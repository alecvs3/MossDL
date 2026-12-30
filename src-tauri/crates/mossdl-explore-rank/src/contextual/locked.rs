//! Locked sections (Passster / post-password-form) row synthesis.
//! Exact port of `engine/locked_section.py` + `engine/explore_locked.py`.

use std::collections::HashMap;
use std::sync::OnceLock;

use regex::Regex;
use scraper::{ElementRef, Html, Selector};

use crate::dom_tools::{extract_host, sha256_prefix16, urldefrag, MatrixElementDto};

pub const NEEDS_PASSWORD: &str =
    "This section needs a password, which the page does not give. Open the page in your browser to enter it.";

#[derive(Debug, Clone)]
pub struct LockedSection {
    pub key: String,
    pub heading: String,
    pub password: bool,
    pub known: bool,
}

fn words(el: ElementRef<'_>) -> String {
    el.text().collect::<Vec<_>>().join(" ").split_whitespace().collect::<Vec<_>>().join(" ")
}

fn percent_encode_fragment(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for b in input.bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'~') {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{:02X}", b));
        }
    }
    out
}

pub fn locked_sections(html: &str) -> Vec<LockedSection> {
    static WORTH: OnceLock<Regex> = OnceLock::new();
    static CONTENT: OnceLock<Regex> = OnceLock::new();
    static LOCKED: OnceLock<Regex> = OnceLock::new();
    static LOCK_PLUGIN: OnceLock<Regex> = OnceLock::new();
    static OTHER_FIELD: OnceLock<Regex> = OnceLock::new();
    static OTHER_FORM: OnceLock<Regex> = OnceLock::new();

    let worth = WORTH.get_or_init(|| {
        Regex::new(r#"(?i)data-sitekey|cf-turnstile|g-recaptcha|h-captcha|type=["']?password"#).unwrap()
    });
    if !worth.is_match(html) {
        return Vec::new();
    }
    let content_re = CONTENT.get_or_init(|| {
        Regex::new(r"(?i)\b(?:links?|downloads?|content|files?|mirrors?|section|post)\b").unwrap()
    });
    let locked_re = LOCKED
        .get_or_init(|| Regex::new(r"(?i)\b(?:unlock|locked|hidden|protected|reveal)\b").unwrap());
    let plugin_re = LOCK_PLUGIN
        .get_or_init(|| Regex::new(r"(?i)\b(?:passster|post-password-form)\b").unwrap());
    let other_field_re = OTHER_FIELD.get_or_init(|| {
        Regex::new(r"(?i)mail|user|login|\blog\b|name|phone|comment|message|subject|search|\bs\b|\bq\b").unwrap()
    });
    let other_form_re = OTHER_FORM.get_or_init(|| {
        Regex::new(r"(?i)\b(?:newsletter|subscribe|log ?in|sign ?(?:in|up)|register|comment|contact|forgot)\b").unwrap()
    });

    let doc = Html::parse_document(html);
    let form_sel = Selector::parse("form").unwrap();
    let input_sel = Selector::parse("input").unwrap();
    let check_sel = Selector::parse("[data-sitekey], .cf-turnstile, .g-recaptcha, .h-captcha, [name=cf-turnstile-response], [name=g-recaptcha-response], [name=h-captcha-response]").unwrap();
    let other_el_sel = Selector::parse("textarea, select, input[type=email], input[type=search], input[type=file]").unwrap();
    let title_sel = Selector::parse("h1, h2, h3, h4, h5, h6, legend, p, label").unwrap();

    let mut found: Vec<LockedSection> = Vec::new();
    let mut heading_counts: HashMap<String, usize> = HashMap::new();

    for form in doc.select(&form_sel) {
        let form_words = words(form);
        if form_words.len() > 600 {
            continue;
        }
        let password = form.select(&input_sel).any(|i| {
            i.value()
                .attr("type")
                .unwrap_or("text")
                .eq_ignore_ascii_case("password")
        });
        let has_check = form.select(&check_sel).next().is_some();
        if !(password || has_check) || !(locked_re.is_match(&form_words) && content_re.is_match(&form_words)) {
            continue;
        }
        let is_other_el = form.select(&other_el_sel).any(|el| {
            if el.value().name().eq_ignore_ascii_case("textarea") {
                !el.value().attr("name").unwrap_or("").ends_with("-response")
            } else {
                true
            }
        });
        if is_other_el {
            continue;
        }
        let bad_field = form.select(&input_sel).any(|i| {
            let t = i.value().attr("type").unwrap_or("text").to_ascii_lowercase();
            if matches!(t.as_str(), "hidden" | "submit" | "button" | "password") {
                return false;
            }
            let sig = format!(
                "{} {}",
                i.value().attr("name").unwrap_or(""),
                i.value().attr("id").unwrap_or("")
            );
            other_field_re.is_match(&sig)
        });
        let form_sig = format!(
            "{} {} {}",
            form.value().attr("id").unwrap_or(""),
            form.value().attr("class").unwrap_or(""),
            form.value().attr("action").unwrap_or("")
        )
        .replace('-', " ")
        .replace("wp login.php", "");
        if bad_field || other_form_re.is_match(&form_sig) {
            continue;
        }

        let parent_classes = form
            .parent()
            .and_then(ElementRef::wrap)
            .filter(|p| {
                !matches!(p.value().name(), "body" | "html" | "main" | "article")
                    && words(*p) == form_words
            })
            .and_then(|p| p.value().attr("class"))
            .unwrap_or("");
        let classes_all = format!("{parent_classes} {}", form.value().attr("class").unwrap_or(""));
        let known = plugin_re.is_match(&classes_all);

        let title: String = form
            .select(&title_sel)
            .map(words)
            .find(|t| !t.is_empty())
            .unwrap_or_default()
            .chars()
            .take(100)
            .collect();
        let count = heading_counts.entry(title.clone()).or_insert(0);
        *count += 1;
        let key = format!("{}:{title}", *count);
        found.push(LockedSection {
            key,
            heading: title,
            password,
            known,
        });
    }
    found
}

pub fn has_known_section(html: &str) -> bool {
    locked_sections(html).iter().any(|s| s.known)
}

pub fn locked_rows(html: &str, page_url: &str) -> Vec<MatrixElementDto> {
    let base = urldefrag(page_url);
    let host = extract_host(page_url);
    locked_sections(html)
        .into_iter()
        .map(|s| {
            let address = format!("{base}#locked={}", percent_encode_fragment(&s.key));
            MatrixElementDto {
                id: sha256_prefix16(&address),
                tag: "a".to_string(),
                text: format!(
                    "{} ({})",
                    s.heading,
                    if s.password {
                        "locked, needs a password"
                    } else {
                        "locked, opens after a check"
                    }
                ),
                target_url: address,
                host: host.clone(),
                score: if s.known { 70 } else { 60 },
                category: "high_utility".to_string(),
                is_shortlink: false,
                method: "GET".to_string(),
                form_data: None,
                filename_hint: String::new(),
                size_hint: String::new(),
                favicon: String::new(),
                page_title: String::new(),
                is_multipart: false,
                multipart_base: String::new(),
                multipart_part: 0,
                multipart_total: 0,
                multipart_format: String::new(),
                package_name: String::new(),
                file_kind: "other".to_string(),
                followable: !s.password,
                unfollowable_reason: if s.password {
                    Some(NEEDS_PASSWORD.to_string())
                } else {
                    None
                },
                format_id: None,
                media_extractor: None,
                payload_role: String::new(),
                logical_group_id: String::new(),
                mirror_host: String::new(),
                is_best: false,
                dom_region: "main".to_string(),
                is_chrome: false,
                element_id: String::new(),
                element_classes: Vec::new(),
                dom_order: -1,
                group_path: Vec::new(),
                mirrors: Vec::new(),
                host_terms: None,
            }
        })
        .collect()
}
