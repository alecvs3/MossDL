//! What the log panel shows: one line per event of the engine and the shell, and the rules that pick them.

use std::rc::Rc;

use regex::{Regex, RegexBuilder};
use serde_json::Value;

use crate::report::level;

/// As many as the current app keeps in the window; the engine's own log files hold more.
pub(crate) const KEPT: usize = 5000;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Level {
    Error,
    Warn,
    Info,
    Debug,
}

impl Level {
    pub const ALL: [Self; 4] = [Self::Error, Self::Warn, Self::Info, Self::Debug];

    /// The levels are the same words in every language, as in the current app.
    pub fn name(self) -> &'static str {
        match self {
            Self::Error => "ERROR",
            Self::Warn => "WARN",
            Self::Info => "INFO",
            Self::Debug => "DEBUG",
        }
    }

    fn of(event: &Value) -> Self {
        match level(event).as_str() {
            "ERROR" | "CRITICAL" => Self::Error,
            "WARN" | "WARNING" => Self::Warn,
            "DEBUG" => Self::Debug,
            _ => Self::Info,
        }
    }
}

/// (id, text key, the beginnings of its subsystems), as `PROCESS_CATEGORIES` in `DevLogConsole.tsx`.
pub(crate) const CATEGORIES: &[(&str, &str, &[&str])] = &[
    ("all", "exploreExt.devLogCatAll", &[]),
    (
        "downloads",
        "exploreExt.devLogCatDownloads",
        &[
            "engine:download", "engine:transfer", "engine:lifecycle", "engine:resolve", "engine:task", "engine:scheduler", "engine:captcha", "engine:limits",
            "provider:", "engine:browser_solver", "engine:concurrency", "direct:", "archive:", "transfer_core:",
        ],
    ),
    (
        "transfers",
        "exploreExt.devLogCatTransfers",
        &["engine:transfer", "engine:download", "engine:scheduler", "engine:limits", "engine:storage", "engine:concurrency", "direct:", "transfer_core:"],
    ),
    ("crawler", "exploreExt.devLogCatDomCrawler", &["engine:crawler", "engine:dom_cleaner", "engine:matrix", "engine:grabber"]),
    ("shortlinks", "exploreExt.devLogCatShortlinks", &["provider:shortlink", "engine:shortlink", "engine:bypass", "engine:resolver"]),
    (
        "captchas",
        "exploreExt.devLogCatBrowserCaptcha",
        &["engine:captcha", "engine:flaresolverr", "engine:playwright", "browser:capture", "engine:browser_solver", "native_host:"],
    ),
    ("routes", "exploreExt.devLogCatVpnRoutes", &["engine:routes", "engine:proxy", "engine:socks5", "engine:vpn"]),
    ("shell", "native.logCatShell", &["shell:", "cp:", "ui:", "livewire:", "env:", "engine:stderr", "native_host:"]),
];

pub(crate) struct Line {
    /// Ids count per source, so both together name an event.
    pub key: String,
    pub level: Level,
    /// The word in the log, which can be CRITICAL.
    pub word: String,
    pub time: String,
    pub tier: String,
    pub subsystem: String,
    pub message: String,
    pub event: Value,
    order: (u64, u64),
    /// Everything the search looks at, in lower case.
    text: String,
}

impl Line {
    pub fn new(event: Value) -> Self {
        let text = |name: &str| event[name].as_str().unwrap_or_default().to_string();
        let (id, at) = (event["id"].as_u64().unwrap_or(0), event["epoch_ms"].as_u64().unwrap_or(0));
        let source = event["source"].as_str().or(event["tier"].as_str()).unwrap_or("log");
        let mut searched = format!("{}\n{}", text("message"), text("subsystem"));
        for part in ["error", "context"] {
            if !event[part].is_null() {
                searched += &format!("\n{}", event[part]);
            }
        }
        Self {
            key: format!("{source}:{id}:{at}"),
            level: Level::of(&event),
            word: level(&event),
            time: clock(at),
            tier: text("tier"),
            subsystem: text("subsystem"),
            message: text("message"),
            order: (at, id),
            text: searched.to_lowercase(),
            event,
        }
    }

    pub fn duration(&self) -> Option<f64> {
        self.event["duration_ms"].as_f64()
    }

    /// The line as "Copy filtered" writes it.
    pub fn copied(&self) -> String {
        let mut line = format!("[{}] [{}] [{}] {}", self.time, self.word, self.subsystem, self.message);
        if let Some(ms) = self.duration() {
            line += &format!(" ({ms}ms)");
        }
        let error = &self.event["error"];
        if error.is_object() {
            line += &format!(" | ERROR: {}: {}", error["type"].as_str().unwrap_or_default(), error["message"].as_str().unwrap_or_default());
        }
        if self.event["context"].as_object().is_some_and(|context| !context.is_empty()) {
            line += &format!(" | CONTEXT: {}", self.event["context"]);
        }
        line
    }
}

/// The time of day on this computer.
fn clock(epoch_ms: u64) -> String {
    let at = i64::try_from(epoch_ms).ok().and_then(|ms| jiff::Timestamp::from_millisecond(ms).ok());
    at.map_or_else(String::new, |at| at.to_zoned(jiff::tz::TimeZone::system()).strftime("%H:%M:%S%.3f").to_string())
}

/// Adds what is new, in order of time. Returns whether anything was.
pub(crate) fn add_lines(lines: &mut Vec<Rc<Line>>, events: Vec<Value>) -> bool {
    let known: std::collections::HashSet<String> = lines.iter().map(|line| line.key.clone()).collect();
    let before = lines.len();
    lines.extend(events.into_iter().map(Line::new).filter(|line| !known.contains(&line.key)).map(Rc::new));
    if lines.len() == before {
        return false;
    }
    lines.sort_by_key(|line| line.order);
    lines.drain(..lines.len().saturating_sub(KEPT));
    true
}

#[derive(Clone, Default)]
pub(crate) struct Filter {
    pub level: Option<Level>,
    /// An index in [`CATEGORIES`].
    pub category: usize,
    pub subsystem: Option<String>,
    query: String,
    pattern: Option<Regex>,
}

impl Filter {
    /// `/words/` is a regular expression; one that is not valid is looked for as it stands.
    pub fn search(&mut self, typed: &str) {
        self.query = typed.trim().to_lowercase();
        let inside = self.query.strip_prefix('/').and_then(|rest| rest.strip_suffix('/')).filter(|inside| !inside.is_empty());
        self.pattern = inside.and_then(|inside| RegexBuilder::new(inside).case_insensitive(true).multi_line(true).build().ok());
    }

    pub fn takes(&self, line: &Line) -> bool {
        let begins = CATEGORIES[self.category].2;
        let subsystem = line.subsystem.to_lowercase();
        self.level.is_none_or(|level| level == line.level)
            && (begins.is_empty() || begins.iter().any(|begin| subsystem.starts_with(begin)))
            && self.subsystem.as_ref().is_none_or(|wanted| *wanted == line.subsystem)
            && match &self.pattern {
                Some(pattern) => pattern.is_match(&line.text),
                None => line.text.contains(&self.query),
            }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn line(level: &str, subsystem: &str, message: &str) -> Line {
        Line::new(json!({ "id": 1, "epoch_ms": 5, "level": level, "subsystem": subsystem, "message": message, "context": { "host": "Mirror-7" } }))
    }

    #[test]
    fn filters_work_together() {
        let line = line("CRITICAL", "engine:vpn", "Tunnel closed");
        let mut filter = Filter { level: Some(Level::Error), category: 6, ..Default::default() };
        for (typed, found) in [("", true), ("TUNNEL", true), ("mirror-7", true), ("/tun+el c/", true), ("/^engine/", true), ("/x{/", false), ("other", false)] {
            filter.search(typed);
            assert_eq!(filter.takes(&line), found, "{typed}");
        }
        filter.search("");
        assert!(!Filter { level: Some(Level::Warn), ..filter.clone() }.takes(&line));
        assert!(!Filter { category: 3, ..filter.clone() }.takes(&line));
        assert!(!Filter { subsystem: Some("engine:other".into()), ..filter }.takes(&line));
    }

    #[test]
    fn events_are_kept_once_and_in_order() {
        let event = |id: u64, at: u64, source: &str| json!({ "id": id, "epoch_ms": at, "source": source, "message": "m" });
        let mut lines = Vec::new();
        assert!(add_lines(&mut lines, vec![event(1, 30, "engine"), event(1, 10, "shell")]));
        assert!(!add_lines(&mut lines, vec![event(1, 30, "engine")]));
        assert!(add_lines(&mut lines, vec![event(2, 20, "shell")]));
        assert_eq!(lines.iter().map(|line| line.order.0).collect::<Vec<_>>(), [10, 20, 30]);
        add_lines(&mut lines, (0..KEPT as u64).map(|n| event(n, 100 + n, "engine")).collect());
        assert_eq!((lines.len(), lines[0].order.0), (KEPT, 100));
    }
}
