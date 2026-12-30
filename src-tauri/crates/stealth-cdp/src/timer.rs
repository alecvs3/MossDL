//! Countdown detection in a page's HTML. Ports the ranked patterns of `engine/timer_detector.py`; the live DOM is
//! read by `page_state.js` first, and this covers what a script or a component attribute holds.

use std::sync::OnceLock;

use regex::Regex;

const MAX_SECONDS: u64 = 3600;

#[derive(Debug, Clone, PartialEq)]
pub struct Timer {
    pub seconds: u64,
    pub source: &'static str,
    /// Seen by the visitor or declared by the page's markup, as opposed to a number in a script.
    pub strong: bool,
}

struct Pattern {
    regex: Regex,
    source: &'static str,
    confidence: u8,
    strong: bool,
}

fn patterns() -> &'static [Pattern] {
    static PATTERNS: OnceLock<Vec<Pattern>> = OnceLock::new();
    PATTERNS.get_or_init(|| {
        [
            (r#"(?i)(?:dl[-_]?token|wait[-_]?token|timer[-_]?token|data-token)["']?(?:\s*[:=]\s*["']?|\s+[^>]{0,80}?value\s*=\s*["'])\d{10}\.(\d{1,4})\.[a-f0-9]{16,}"#, "signed_token", 96, true),
            (r#"(?i)<[\w-]+[^>]*:(?:countdown|timer|wait|seconds)=["'](\d+)["']"#, "vue_prop", 85, true),
            (r#"(?i)<download-countdown[^>]*countdown=["'](\d+)["']"#, "vue_prop", 85, true),
            (r#"(?i)data-(?:timer|countdown|wait|seconds)=["'](\d+)["']"#, "data_attribute", 80, true),
            (r#"(?i)<(?:span|div|p|b|strong|small)[^>]*(?:id|class)=["'][^"']*(?:countdown|timer|dl_countdown|wait_timer)[^"']*["'][^>]*>\s*(\d+)\s*(?:s|sec|seconds)?\s*<"#, "html_tag", 70, true),
            (r"(?i)(?:countdown|wait_time|wait_seconds)\s*:\s*(\d+)", "js_variable", 66, false),
            (r"(?i)(?:var|let|const)\s+(?:countdown|timer|seconds|sec|wait_time|wait_seconds|count)\s*=\s*(\d+)\s*;", "js_variable", 62, false),
            (r"(?i)(?:download_timer|start_timer|count_down|countdown)\s*\(\s*(\d+)\s*\)", "js_variable", 58, false),
        ]
        .into_iter()
        .map(|(p, source, confidence, strong)| Pattern { regex: Regex::new(p).expect("timer pattern"), source, confidence, strong })
        .collect()
    })
}

/// The most credible countdown in the markup.
pub fn from_html(html: &str) -> Option<Timer> {
    let mut best: Option<(u8, Timer)> = None;
    for p in patterns() {
        let found = p.regex.captures_iter(html).filter_map(|c| c[1].parse::<u64>().ok()).find(|s| (1..=MAX_SECONDS).contains(s));
        if let Some(seconds) = found {
            if best.as_ref().is_none_or(|(c, _)| p.confidence > *c) {
                best = Some((p.confidence, Timer { seconds, source: p.source, strong: p.strong }));
            }
        }
    }
    best.map(|(_, t)| t)
}

/// A button that says "16 minutes 17 seconds" and nothing else is no button but a wait.
pub fn from_label(label: &str) -> Option<Timer> {
    static ONLY_TIME: OnceLock<Regex> = OnceLock::new();
    let only_time = ONLY_TIME.get_or_init(|| Regex::new(r"(?i)^\W*(?:\d{1,5}\s*(?:hours?|minutes?|mins?|seconds?|secs?)\W*)+$").expect("label pattern"));
    only_time.is_match(label).then(|| from_visible_text(&format!("wait {}", label.trim()))).flatten()
}

/// "Please wait 45 seconds", "try again in 2 hours" in the text a visitor reads. Not capped: a long wait is an answer too.
pub fn from_visible_text(text: &str) -> Option<Timer> {
    static WAIT: OnceLock<Regex> = OnceLock::new();
    static CLOCK: OnceLock<Regex> = OnceLock::new();
    let clock = CLOCK.get_or_init(|| Regex::new(r"(?i)\b(?:wait|again\s+(?:in|after))\s+(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\b").expect("clock pattern"));
    if let Some(c) = clock.captures(text) {
        let part = |i: usize| c.get(i).and_then(|m| m.as_str().parse::<u64>().ok()).unwrap_or(0);
        let seconds = part(1) * 3600 + part(2) * 60 + part(3);
        return (seconds > 0).then_some(Timer { seconds, source: "text_wait", strong: true });
    }
    let wait = WAIT.get_or_init(|| {
        Regex::new(concat!(
            r"(?i)\b(?:(?:please\s+|must\s+)?wait(?:ing)?(?:\s+time)?(?:\s+(?:for|another|at\s+least))?\s*[:\-]?",
            r"|again\s+(?:in|after)|(?:ready|available|retry|resumes?|reload)\s+in)\s+",
            r"((?:\d{1,5}\s*(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b(?:\s*,?\s*(?:and\s+)?)?)+)",
        ))
        .expect("wait pattern")
    });
    static PART: OnceLock<Regex> = OnceLock::new();
    let part = PART.get_or_init(|| Regex::new(r"(?i)(\d{1,5})\s*([hms])").expect("part pattern"));
    // "0 hours, 9 minutes, 54 seconds" is one time in three parts.
    let seconds = part
        .captures_iter(&wait.captures(text)?[1])
        .filter_map(|c| {
            let unit = match c[2].to_ascii_lowercase().as_str() {
                "h" => 3600,
                "m" => 60,
                _ => 1,
            };
            Some(c[1].parse::<u64>().ok()? * unit)
        })
        .sum();
    (seconds > 0).then_some(Timer { seconds, source: "text_wait", strong: true })
}
