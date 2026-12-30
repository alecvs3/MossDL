//! Access/login/CAPTCHA/bot gate detection and visible-text password hint extraction.
//! Exact port of `engine/explore_login.py`, `engine/password_hints.py`, and gate detectors in `explore_orchestrator.py`.

use std::collections::HashSet;
use std::sync::OnceLock;

use regex::Regex;
use scraper::{Html, Node};
use url::Url;

use super::intent::on_code_host;
use super::locked::has_known_section;
use crate::dom_tools::{
    is_captcha_form_data, is_storage_host, CleanedElementDto, DomCleanResponse, MatrixElementDto,
};

const MAX_PASSWORD_HINTS: usize = 5;
const MAX_PASSWORD_LEN: usize = 128;

const PW_PLACEHOLDERS: &[&str] = &[
    "none", "no", "no password", "n/a", "na", "free", "yes", "here", "click", "click here",
    "login", "log in", "register", "sign up", "required", "protected", "encrypted", "unknown",
    "hidden", "see below", "below", "above", "link", "not required", "without password",
    "no pass", "nil", "null", "-", "—",
];

pub fn extract_password_hints(html: &str) -> Vec<String> {
    static HIDDEN_STYLE: OnceLock<Regex> = OnceLock::new();
    static HINT_RE: OnceLock<Regex> = OnceLock::new();
    static TRAILING_RE: OnceLock<Regex> = OnceLock::new();

    if html.is_empty() {
        return Vec::new();
    }
    let hidden_re = HIDDEN_STYLE.get_or_init(|| {
        Regex::new(r"(?i)(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?:\s*!important)?\s*(?:;|$))").unwrap()
    });
    let doc = Html::parse_document(html);
    let mut chunks = String::new();
    fn walk(node: ego_tree::NodeRef<'_, Node>, hidden_re: &Regex, out: &mut String) {
        match node.value() {
            Node::Element(el) => {
                let tag = el.name().to_ascii_lowercase();
                if matches!(tag.as_str(), "script" | "style" | "noscript" | "template" | "svg" | "head") {
                    return;
                }
                if el.attr("hidden").is_some()
                    || el.attr("inert").is_some()
                    || el.attr("aria-hidden").is_some_and(|v| v.trim().eq_ignore_ascii_case("true"))
                    || el.attr("style").is_some_and(|s| hidden_re.is_match(s))
                {
                    return;
                }
                let block = matches!(
                    tag.as_str(),
                    "p" | "div" | "li" | "br" | "tr" | "td" | "th" | "h1" | "h2" | "h3" | "h4"
                        | "h5" | "h6" | "section" | "article" | "header" | "footer" | "blockquote"
                        | "pre"
                );
                if block {
                    out.push('\n');
                }
                for child in node.children() {
                    walk(child, hidden_re, out);
                }
                if block {
                    out.push('\n');
                }
            }
            Node::Text(t) => out.push_str(&t.text),
            _ => {
                for child in node.children() {
                    walk(child, hidden_re, out);
                }
            }
        }
    }
    walk(doc.tree.root(), hidden_re, &mut chunks);

    let hint_re = HINT_RE.get_or_init(|| {
        Regex::new(r"(?i)(?:^|[^\w])(?:archive\s+password|unzip\s+password|rar\s+password|extract\s+password|password|passwort|kennwort|mot\s+de\s+passe|contrase(?:ñ|n)a|clave|senha|wachtwoord|has(?:ł|l)o|(?:ş|s)ifre|parola|пароль|解压密码|解壓密碼|密码|密碼|解凍パス|パスワード|비밀번호|암호|pwd|pass|pw|mdp)\s*(?:[:=：]|[-—–]|\bis\b)\s*([^\r\n]{1,160})").unwrap()
    });
    let trailing_re = TRAILING_RE.get_or_init(|| {
        Regex::new(r"(?i)\s+(?:link|mirror|download|size|file|version|notes?|source|updated|status|how|please|note)\b.*$").unwrap()
    });

    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for cap in hint_re.captures_iter(&chunks) {
        let mut cand = cap[1].trim().to_string();
        cand = trailing_re.replace(&cand, "").trim().to_string();
        cand = cand
            .trim_matches(['"', '\'', '`', '(', ')', '[', ']', '{', '}', ',', ';', ' '])
            .to_string();
        if cand.is_empty()
            || cand.len() > MAX_PASSWORD_LEN
            || cand.chars().any(|c| c.is_control())
            || PW_PLACEHOLDERS.contains(&cand.to_ascii_lowercase().as_str())
        {
            continue;
        }
        if seen.insert(cand.clone()) {
            out.push(cand);
            if out.len() >= MAX_PASSWORD_HINTS {
                break;
            }
        }
    }
    out
}

pub fn login_evidence(html: &str, url: &str, title: &str) -> &'static str {
    static QUICK: OnceLock<Regex> = OnceLock::new();
    static SIGN_IN_TITLE: OnceLock<Regex> = OnceLock::new();
    static SITE_SIGN_IN_TITLE: OnceLock<Regex> = OnceLock::new();
    static TITLE_PARTS: OnceLock<Regex> = OnceLock::new();
    static SIGN_IN_PATH: OnceLock<Regex> = OnceLock::new();
    static NOTICE_RE: OnceLock<Regex> = OnceLock::new();
    static NOT_ALLOWED: OnceLock<Regex> = OnceLock::new();
    static CONTENT_PURPOSE: OnceLock<Regex> = OnceLock::new();
    static EXTRAS: OnceLock<Regex> = OnceLock::new();
    static OTHER_ACTION: OnceLock<Regex> = OnceLock::new();
    static NEGATED: OnceLock<Regex> = OnceLock::new();
    static CONTEXT: OnceLock<Regex> = OnceLock::new();
    static OTHER_FORM: OnceLock<Regex> = OnceLock::new();

    let quick = QUICK.get_or_init(|| {
        Regex::new(r"(?i)<input\b|(?:sign|log)(?:ged|ed)?[ -]?in|regist|authentication|not allowed|permission").unwrap()
    });
    if !quick.is_match(html) {
        return "";
    }

    let doc = Html::parse_document(html);
    let title_parts = TITLE_PARTS.get_or_init(|| Regex::new(r"\s+[-–—|·•»«:/]+\s+|[|»«]").unwrap());
    let si_title = SIGN_IN_TITLE.get_or_init(|| {
        Regex::new(r"(?i)^\s*(?:(?:please|user|member|account|customer|client)\s+)?(?:(?:sign|log)[ -]?in|two.factor\b.*|verify your identity|enter (?:your )?code)(?:\s+(?:page|form|required|(?:to|or)\b.*))?\s*$").unwrap()
    });
    let site_si_title = SITE_SIGN_IN_TITLE
        .get_or_init(|| Regex::new(r"(?i)^\s*(?:[\w.&'-]+\s+){1,2}(?:sign|log)[ -]?in\s*$").unwrap());
    let si_path = SIGN_IN_PATH.get_or_init(|| {
        Regex::new(r"(?i)/(?:(?:wp-|user-?|member-?)?(?:log|sign)[-_]?in|two[-_]factor|verify[-_](?:identity|code))(?:\.\w{2,5})?(?:/|$)").unwrap()
    });
    let notice_re = NOTICE_RE.get_or_init(|| {
        Regex::new(r"(?i)(?:\b(?:(?:sign|log)[ -]?in|register)(?: or (?:register|sign ?up|log ?in|sign ?in|create an? (?:free )?account))?(?: first)?(?: in order)? to\b|\byou (?:must|need to|have to) (?:first )?(?:be )?(?:(?:sign|log)(?:ged|ed)?[ -]?in|register(?:ed)?)(?: (?:and|or) (?:(?:sign|log)(?:ged|ed)?[ -]?in|register(?:ed)?))?(?: first)?(?: in order)?(?: to| for)?\b|\baccount authentication is required\b)([^.!?]{0,60})").unwrap()
    });
    let not_allowed = NOT_ALLOWED.get_or_init(|| {
        Regex::new(r"(?i)\byou (?:are not allowed|do not have (?:the )?(?:required )?permissions?) to (?:view|see|access|download)\b[^.!?]{0,20}\b(?:hidden|files?|links?|attachments?|downloads?)\b").unwrap()
    });
    let content_purpose = CONTENT_PURPOSE.get_or_init(|| {
        Regex::new(r"(?i)^\s*(?:your account (?:to|and) )?(?:(?:continue|proceed)\s*$|(?:download|unlock)\b|(?:access|view|see|get|reveal|show)\b.{0,30}\b(?:downloads?|links?|files?|content|attachments?|page|mirrors?)\b)").unwrap()
    });
    let extras = EXTRAS.get_or_init(|| {
        Regex::new(r"(?i)\b(?:faster|unlimited|without|premium|ad-?free|(?:high|full|max\w*) speed)\b").unwrap()
    });
    let other_act = OTHER_ACTION.get_or_init(|| {
        Regex::new(r"(?i)\b(?:comments?|reply|replies|posts?|vote|rate|reviews?|like|favou?rites?|bookmark|wishlist|follow|report|upload|edit|add|create|submit|send|write|leave|join|participate|chat|ask|save|share|manage|track|subscribe|message|buy|order)\b").unwrap()
    });
    let negated = NEGATED.get_or_init(|| {
        Regex::new(r"(?i)\b(?:not|no need|never|without|don.t|doesn.t|unless|whether)\b[^.!?]{0,40}$").unwrap()
    });
    let context_re = CONTEXT.get_or_init(|| {
        Regex::new(r"(?i)\b(?:(?:sign|log)(?:ged|ed)?[ -]?in|two.factor|verify your identity|enter (?:your )?code)\b").unwrap()
    });
    let other_form_re = OTHER_FORM.get_or_init(|| {
        Regex::new(r"(?i)search|newsletter|subscri|mailing|mailchimp|mc4wp|comment|contact|feedback|regist|sign-?_?up").unwrap()
    });

    let mut page_text_len = 0usize;
    let mut page_notice = false;
    let mut page_mention = false;
    let mut page_context = context_re.is_match(title);
    let mut has_signin_form = false;

    let form_sel = scraper::Selector::parse("form").unwrap();
    let input_sel = scraper::Selector::parse("input").unwrap();
    for form in doc.select(&form_sel) {
        let f_sig = format!(
            "{} {} {} {}",
            form.value().attr("id").unwrap_or(""),
            form.value().attr("class").unwrap_or(""),
            form.value().attr("action").unwrap_or(""),
            form.value().attr("name").unwrap_or("")
        );
        let is_other = other_form_re.is_match(&f_sig);
        let mut fields: HashSet<String> = HashSet::new();
        for inp in form.select(&input_sel) {
            if inp.value().attr("disabled").is_some()
                || inp.value().attr("hidden").is_some()
                || inp.value().attr("type").is_some_and(|t| t.eq_ignore_ascii_case("hidden"))
            {
                continue;
            }
            if let Some(t) = inp.value().attr("type") {
                fields.insert(t.to_ascii_lowercase());
            }
            if let Some(ac) = inp.value().attr("autocomplete") {
                for w in ac.split_whitespace() {
                    fields.insert(w.to_ascii_lowercase());
                }
            }
        }
        let signs_in = if fields.contains("new-password") && !fields.contains("current-password") {
            false
        } else if fields.contains("password")
            || fields.contains("current-password")
            || fields.contains("one-time-code")
        {
            true
        } else {
            !is_other && (fields.contains("username") || fields.contains("email"))
        };
        if signs_in {
            has_signin_form = true;
        }
    }

    let mut blocks: Vec<String> = Vec::new();
    let text_sel = scraper::Selector::parse("h1, h2, p, div, span, li").unwrap();
    for el in doc.select(&text_sel) {
        if el
            .ancestors()
            .filter_map(scraper::ElementRef::wrap)
            .any(|p| matches!(p.value().name(), "nav" | "footer" | "aside" | "script" | "style" | "noscript"))
        {
            continue;
        }
        let t = el
            .text()
            .collect::<Vec<_>>()
            .join(" ")
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ");
        if t.is_empty() {
            continue;
        }
        if matches!(el.value().name(), "h1" | "h2") && context_re.is_match(&t) {
            page_context = true;
        }
        blocks.push(t);
    }
    if let Some(body) = doc.select(&scraper::Selector::parse("body").unwrap()).next() {
        page_text_len = body
            .text()
            .collect::<Vec<_>>()
            .join(" ")
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .len();
    }
    for block in &blocks {
        if not_allowed.is_match(block) && block.len() <= 220 {
            page_notice = true;
        }
        for cap in notice_re.captures_iter(block) {
            let m = cap.get(0).unwrap();
            let purpose = &cap[1];
            if extras.is_match(purpose) || negated.is_match(&block[..m.start()]) {
                continue;
            }
            if content_purpose.is_match(purpose) {
                if block.len() <= 220 {
                    page_notice = true;
                }
                page_mention = true;
            } else if !other_act.is_match(purpose) {
                let low = m.as_str().to_ascii_lowercase();
                if !["sign", "log", "register"].iter().any(|v| low.starts_with(v)) {
                    page_mention = true;
                }
            }
        }
    }

    let url_path = Url::parse(url).ok().map(|u| u.path().to_string()).unwrap_or_default();
    let titled = title_parts
        .split(title)
        .any(|p| si_title.is_match(p) || site_si_title.is_match(p))
        || si_path.is_match(&url_path);

    if page_notice || (page_mention && page_text_len < 600) {
        return "notice";
    }
    if (titled || (page_context && page_text_len < 1500)) && has_signin_form {
        return "form";
    }
    ""
}

pub fn detect_access_gate(
    title: &str,
    html: &str,
    final_url: &str,
    element_count: usize,
) -> (Option<&'static str>, Option<&'static str>) {
    static GATE_TITLE: OnceLock<Regex> = OnceLock::new();
    static TURNSTILE: OnceLock<Regex> = OnceLock::new();
    static CAPTCHA_RE: OnceLock<Regex> = OnceLock::new();
    static JUST_MOMENT: OnceLock<Regex> = OnceLock::new();

    let title_str = title.trim();
    let gate_title = GATE_TITLE.get_or_init(|| {
        Regex::new(r"(?i)just a moment|checking your browser|attention required|access denied|ddos-guard|verify you are human|security check|sign in|log in").unwrap()
    });
    if !login_evidence(html, final_url, title_str).is_empty() {
        return (Some("login_gate"), Some("Sign in on the site, then retry this page."));
    }
    if element_count >= 3 && !gate_title.is_match(title_str) {
        return (None, None);
    }
    let sample_html: String = html.chars().take(40_000).collect();
    let sample = format!("{title_str}\n{sample_html}");
    let ts = TURNSTILE.get_or_init(|| {
        Regex::new(r"(?i)cf-turnstile|challenges\.cloudflare\.com/turnstile|cdn-cgi/challenge-platform").unwrap()
    });
    let cap = CAPTCHA_RE.get_or_init(|| {
        Regex::new(r"(?i)h-captcha|g-recaptcha|verify you are human|complete the captcha|human verification").unwrap()
    });
    if ts.is_match(&sample) || cap.is_match(&sample) {
        return (
            Some("captcha_gate"),
            Some("Complete human verification in your browser, then retry this page."),
        );
    }
    let jm = JUST_MOMENT.get_or_init(|| Regex::new(r"(?i)^just a moment(?:\.{3}|…)?$").unwrap());
    if jm.is_match(title_str) {
        return (
            Some("verification_gate"),
            Some("The browser check has not finished. Open the site to check its status."),
        );
    }
    (None, None)
}

pub fn detect_bot_protection(
    status: u16,
    html: &str,
    cleaner: &DomCleanResponse,
) -> Vec<String> {
    let mut signals: Vec<String> = Vec::new();
    let low: String = html.chars().take(32_768).collect::<String>().to_ascii_lowercase();
    let title_low = cleaner.page_title.to_ascii_lowercase();

    if status == 403 || status == 503 {
        signals.push(format!("http_{status}"));
    }
    if low.contains("cf-turnstile")
        || low.contains("challenges.cloudflare.com/turnstile")
        || low.contains("cdn-cgi/challenge-platform")
        || title_low.contains("just a moment")
    {
        signals.push("cloudflare_challenge".to_string());
    }
    if low.contains("ddos-guard") || low.contains("checking your browser") {
        signals.push("ddos_guard".to_string());
    }
    if low.contains("h-captcha") || low.contains("g-recaptcha") {
        signals.push("captcha_gate".to_string());
    }
    signals.sort();
    signals.dedup();
    signals
}

fn offers_download(item: &MatrixElementDto) -> bool {
    static LOGIN_LBL: OnceLock<Regex> = OnceLock::new();
    if item.is_chrome
        || item.payload_role == "page_media"
        || matches!(item.file_kind.as_str(), "pictures" | "checksums")
    {
        return false;
    }
    if item.tag == "form" && item.payload_role != "core_payload" {
        return false;
    }
    let login_lbl = LOGIN_LBL.get_or_init(|| {
        Regex::new(r"(?i)\b(?:log ?(?:me )?in|sign ?in|log ?out|sign ?up|register)\b").unwrap()
    });
    if login_lbl.is_match(&item.text) {
        return false;
    }
    let hosted = item.followable && is_storage_host(&item.host) && !on_code_host(&item.host);
    item.score >= 70 || (hosted && item.score >= 55)
}

fn has_verification_gate_form(raw: &[CleanedElementDto]) -> bool {
    raw.iter().any(|el| {
        !el.target_url.to_ascii_lowercase().contains("/search")
            && is_captcha_form_data(&el.tag, &el.method, &el.form_inputs, &el.text)
    })
}

pub fn evaluate_page_gate(
    cleaner: &DomCleanResponse,
    ranked: &[MatrixElementDto],
    html: &str,
    final_url: &str,
    status: u16,
) -> (Option<String>, Option<String>, Vec<String>) {
    let non_form = cleaner.elements.iter().filter(|e| e.tag != "form").count();
    let (mut gate_type, mut gate_reason) =
        detect_access_gate(&cleaner.page_title, html, final_url, non_form);
    if gate_type == Some("captcha_gate") && has_known_section(html) {
        gate_type = None;
        gate_reason = None;
    }
    if gate_type == Some("login_gate") {
        if ranked.iter().any(offers_download) {
            gate_type = None;
            gate_reason = None;
        } else {
            gate_reason = Some("Sign in on the source page to unlock the download.");
        }
    }
    let signals = detect_bot_protection(status, html, cleaner);
    if gate_type.is_none()
        && (signals.iter().any(|s| matches!(s.as_str(), "captcha_gate" | "pow_gate"))
            || has_verification_gate_form(&cleaner.elements))
    {
        let has_real = ranked.iter().any(|item| {
            !item.is_chrome
                && item.payload_role != "page_media"
                && !matches!(item.file_kind.as_str(), "pictures" | "checksums")
                && !is_captcha_form_data(
                    &item.tag,
                    &item.method,
                    item.form_data.as_ref().unwrap_or(&Default::default()),
                    &item.text,
                )
                && item.score >= 70
        });
        if !has_real {
            gate_type = Some("captcha_gate");
            gate_reason = Some("Complete human verification in your browser, then retry this page.");
        }
    }
    (
        gate_type.map(str::to_string),
        gate_reason.map(str::to_string),
        signals,
    )
}
