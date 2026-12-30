//! Texts a user may send us: the report about a crash and the one from the logs.
//!
//! Both pass through [`scrub`], so they never hold links, cookies, passwords or keys.

use std::sync::LazyLock;

use jiff::Timestamp;
use mossdl_engine_host::{redact_string, redact_value};
use regex::Regex;
use serde_json::Value;

const VERSION: &str = env!("CARGO_PKG_VERSION");
/// The newest errors written out in full.
const ERRORS_SHOWN: usize = 15;

static LINK: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"(?i)\b(?:[a-z][a-z0-9+.\-]*://|magnet:\?|www\.)[^\s"'<>]+"#).expect("a fixed pattern"));
/// `password=x`, `"api_key": "x"` and the like in the middle of a message.
static SECRET: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"(?i)\b([a-z_\-]*(?:password|passwd|passphrase|token|secret|cookie|api[_\-]?key|private[_\-]?key|credential|session)[a-z_\-]*["']?\s*[=:]\s*)("[^"]*"|'[^']*'|[^\s,;&}\]]+)"#)
        .expect("a fixed pattern")
});

/// A cookie header holds several values, so the rest of its line goes.
static COOKIE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"(?i)\bcookies?["']?\s*[:=][^\r\n]*"#).expect("a fixed pattern"));

/// The text without links, secrets and the name of this user's folder.
pub fn scrub(text: &str) -> String {
    let home = std::env::var("USERPROFILE").or_else(|_| std::env::var("HOME")).unwrap_or_default();
    scrub_for(text, &home)
}

fn scrub_for(text: &str, home: &str) -> String {
    let text = redact_string(&COOKIE.replace_all(text, "cookie: [REDACTED]"));
    let text = LINK.replace_all(&text, "[link]");
    let mut text = SECRET.replace_all(&text, "${1}[REDACTED]").into_owned();
    if home.len() > 3 {
        for form in [home.to_string(), home.replace('\\', "\\\\"), home.replace('\\', "/")] {
            text = text.replace(&form, "~");
        }
    }
    text
}

fn system() -> String {
    match mossdl_platform_shell::win_dwm::windows_build_number() {
        0 => std::env::consts::OS.into(),
        build => format!("Windows build {build}"),
    }
}

fn head(title: &str) -> String {
    format!("# {title}\nGenerated: {}\nVersion: {VERSION}\nSystem: {}\n", Timestamp::now(), system())
}

/// What the program knows while it dies. `trace` can be long; the start is what matters. An installed MossDL
/// has no names for most of its lines, and those say nothing.
pub fn crash_report(message: &str, place: &str, thread: &str, trace: &str) -> String {
    const LINES: usize = 120;
    let trace: Vec<&str> = trace.lines().filter(|line| !line.ends_with("<unknown>")).take(LINES).collect();
    scrub(&format!("{}Thread: {thread}\nWhere: {place}\nMessage: {message}\n\n## Backtrace\n{}\n", head("MossDL crash report"), trace.join("\n")))
}

pub(crate) fn is_error(event: &Value) -> bool {
    matches!(level(event).as_str(), "ERROR" | "CRITICAL")
}

pub(crate) fn is_warning(event: &Value) -> bool {
    matches!(level(event).as_str(), "WARN" | "WARNING")
}

pub(crate) fn level(event: &Value) -> String {
    event["level"].as_str().unwrap_or("INFO").to_uppercase()
}

/// The report for a bug: the same parts as "Report" in `DevLogConsole.tsx`.
pub fn log_report<'a>(events: impl Iterator<Item = &'a Value> + Clone) -> String {
    let errors: Vec<&Value> = events.clone().filter(|e| is_error(e)).collect();
    let warnings = events.clone().filter(|e| is_warning(e)).count();
    let mut text = head("MossDL Diagnostics Report");
    text += &format!("Total Log Events: {}\nErrors: {} | Warnings: {warnings}\n\n## Recent Errors & Exceptions\n", events.count(), errors.len());
    if errors.is_empty() {
        text += "No errors logged.\n";
    }
    for (at, event) in errors.iter().skip(errors.len().saturating_sub(ERRORS_SHOWN)).enumerate() {
        let part = |name: &str| event[name].as_str().unwrap_or_default();
        text += &format!("### [{}] [{}] {} ({})\nMessage: {}\n", at + 1, level(event), part("subsystem"), part("timestamp"), part("message"));
        if let Some(ms) = event["duration_ms"].as_f64() {
            text += &format!("Duration: {ms}ms\n");
        }
        if event["context"].as_object().is_some_and(|context| !context.is_empty()) {
            text += &format!("```json\n{:#}\n```\n", redact_value(&event["context"]));
        }
        if event["error"].is_object() {
            let error = redact_value(&event["error"]);
            let part = |name: &str| error[name].as_str().unwrap_or_default().to_string();
            text += &format!("```\n{}: {}\n{}\n```\n", part("type"), part("message"), part("traceback"));
        }
        text.push('\n');
    }
    scrub(&text)
}

#[cfg(test)]
mod tests {
    use super::{log_report, scrub_for};
    use serde_json::json;

    #[test]
    fn nothing_private_is_left() {
        let text = r#"GET https://user:pw@host.test/f/abc123?sig=zz failed; magnet:?xt=urn:btih:99 Authorization: Bearer tok99; password=hunter2 "api_key": "k-55", C:\Users\sam\Downloads\a.zip and C:/Users/sam/x
Set-Cookie: sid=77; sid2=88"#;
        let clean = scrub_for(text, r"C:\Users\sam");
        for private in ["host.test", "abc123", "btih", "77", "88", "tok99", "hunter2", "k-55", "sam", "zz"] {
            assert!(!clean.contains(private), "{private} in {clean}");
        }
        assert!(clean.contains("[link] failed") && clean.contains(r"~\Downloads\a.zip"), "{clean}");
    }

    #[test]
    fn the_report_counts_and_shows_the_last_errors() {
        let mut events: Vec<_> = (0..20).map(|n| json!({ "level": "ERROR", "subsystem": "engine:x", "message": format!("fault {n}."), "timestamp": "t" })).collect();
        events.push(json!({ "level": "WARNING", "message": "careful" }));
        events.push(json!({ "level": "CRITICAL", "message": "last", "context": { "token": "abc", "url": "https://h.test/secret-path" }, "error": { "type": "E", "message": "m", "traceback": "line" } }));
        let text = log_report(events.iter());
        assert!(text.contains("Total Log Events: 22\nErrors: 21 | Warnings: 1"), "{text}");
        assert!(!text.contains("fault 5.") && text.contains("fault 6."), "{text}");
        assert!(!text.contains("abc") && !text.contains("secret-path") && text.contains("E: m\nline"), "{text}");
        assert!(log_report([].iter()).contains("No errors logged."));
    }
}
