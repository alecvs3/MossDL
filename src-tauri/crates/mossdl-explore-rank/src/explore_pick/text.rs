//! Reads systems, chips, versions and names out of link text, file names and requests.
//! The picker's models were trained on exactly these rules, so changing one means retraining.

use std::collections::HashSet;
use std::sync::LazyLock;

use regex::Regex;

pub type Version = Vec<u64>;

pub(super) fn re(pattern: &str) -> Regex {
    Regex::new(pattern).expect("built-in explore_pick pattern")
}

/// A named set of patterns. `not_after` rejects a hit followed by the given pattern.
pub struct Table(Vec<(&'static str, Regex, Option<Regex>)>);

impl Table {
    fn new(rows: &[(&'static str, &str, Option<&str>)]) -> Self {
        Table(rows.iter().map(|(k, p, n)| (*k, re(&format!("(?i){p}")), n.map(re))).collect())
    }

    pub fn hits(&self, text: &str) -> HashSet<&'static str> {
        self.0
            .iter()
            .filter(|(_, p, not_after)| match not_after {
                None => p.is_match(text),
                Some(n) => p.find_iter(text).any(|m| !n.is_match(&text[m.end()..])),
            })
            .map(|(k, _, _)| *k)
            .collect()
    }
}

pub static SYSTEM: LazyLock<Table> = LazyLock::new(|| {
    Table::new(&[
        ("windows", r"\bwin(?:dows|32|64)?\b|\.exe\b|\.msi\b", None),
        ("mac", r"\bmac(?:os)?\b|\bosx\b|\.dmg\b|\.pkg\b", None),
        ("linux", r"\blinux\b|appimage|\.deb\b|\.rpm\b|flatpak|\.run\b|snap\b", None),
        ("android", r"\bandroid\b|\.apks?\b", None),
        ("ios", r"\bios\b", Some(r"^ ?\d")),
    ])
});
/// Same name twice: a second pattern for a chip whose first one needs `not_after`.
pub static CHIP: LazyLock<Table> = LazyLock::new(|| {
    Table::new(&[
        ("arm64", r"arm64|aarch64|armv8|\barm\b|apple silicon|\bm[1-4]\b", None),
        ("arm32", r"armeabi|armv7|\barm32\b|armhf", None),
        ("x64", r"x64|x86[_-]64|amd64|(?:win|linux|setup)[-_]?64|64[- ]?bit|\bintel\b", None),
        ("x86", r"\bx86\b", Some(r"^[_-]64")),
        ("x86", r"32[- ]?bit|\bi[36]86\b|win32|setup32", None),
    ])
});
pub static KIND: LazyLock<Table> = LazyLock::new(|| {
    Table::new(&[
        ("source", r"\bsource\b|\bsrc\b", None),
        ("beta", r"\b(?:beta|alpha|nightly|preview|insider|canary|early access|dev|rc\d*)\b", None),
        ("patch", r"\bpatch\b", None),
        ("legacy", r"\blegacy\b|old(?:er)? versions?|win(?:dows)?[ -]?(?:7|9x|xp|95)\b|\bqt5\b", None),
        ("server", r"\bserver\b|\bsrv", None),
        ("cli", r"\bcli\b", None),
        ("paid", r"\bpro(?:fessional)?\b|\bultimate\b|\bunlimited\b|prodemo|\bbuy\b|\btry\b", None),
        ("sum", r"md5|sha\d+|\.sig\b|\.asc\b|checksum|provenance|signature", None),
    ])
});
pub static FORM: LazyLock<Table> = LazyLock::new(|| {
    Table::new(&[
        ("portable", r"portable|no[- ]installer|standalone", None),
        ("installer", r"install", Some(r"^(?i:ation guide)")),
        ("installer", r"setup|\.msi\b|\.exe\b", None),
        ("zip", r"\bzip\b", None),
        ("7z", r"\b7z\b", None),
        ("msi", r"\bmsi\b", None),
        ("dmg", r"\bdmg\b", None),
        ("iso", r"\biso\b", None),
        ("appimage", r"appimage", None),
        ("deb", r"\bdeb\b", None),
        ("rpm", r"\brpm\b", None),
        ("apk", r"\bapk\b", None),
    ])
});

const STOP_WORDS: &str = "a an and android apk archive bit by current dmg download edition exe file files for free from full get here image installer iso its latest linux macos mod msi new newest not now of official or page plugin portable published release setup stable the using version windows with zip";
pub static STOP: LazyLock<HashSet<&'static str>> = LazyLock::new(|| STOP_WORDS.split(' ').collect());

/// Fewer words are ignored after "not": in "not the zip", "zip" is the whole point.
const NOT_STOP_WORDS: &str = "the a an for of from by with and or not its latest newest version windows macos linux android file files download full mod plugin installer image free current published edition";
static NOT_STOP: LazyLock<HashSet<&'static str>> = LazyLock::new(|| NOT_STOP_WORDS.split(' ').collect());

static FILE: LazyLock<Regex> = LazyLock::new(|| {
    re(r"(?i)\.(zip|exe|msi|7z|rar|dmg|iso|apk|jar|deb|rpm|pkg|appimage|xz|gz|bz2|tgz|mrpack|xpi|crx|ttf|flatpak|run|snap|whl|tar|zst|pk3|wad|otf|vsix)$")
});
static CAMEL: LazyLock<Regex> = LazyLock::new(|| re(r"([a-z])([A-Z])"));
static WORD: LazyLock<Regex> = LazyLock::new(|| re(r"[a-z]+|\d+"));
static DIGITS: LazyLock<Regex> = LazyLock::new(|| re(r"\d+"));
static SIZE: LazyLock<Regex> = LazyLock::new(|| re(r"\d+(?:[.,]\d+)?\s?[KMGT]i?B?\b"));
static DATE_DAY: LazyLock<Regex> = LazyLock::new(|| re(r"^(?:19|20)\d\d[-_.]\d\d[-_.]\d\d"));
static DATE_MONTH: LazyLock<Regex> = LazyLock::new(|| re(r"^(?:19|20)\d\d[-_.](?:0\d|1[0-2])\.\d\d"));
static NAME_THEN_VERSION: LazyLock<Regex> = LazyLock::new(|| re(r"([A-Za-z]{3,})(\d+\.\d)"));
static NOT_PART: LazyLock<Regex> = LazyLock::new(|| re(r"\(not\b|, not\b|\bnot the\b"));
static NUMBERED_NAME: LazyLock<Regex> =
    LazyLock::new(|| re(r"(?i)(^|\W)(\d+)-((?:exe|msi|zip|dmg|pkg|deb|rpm|appimage|apk|tar|7z|iso|jar)\b)"));
static NOT_WORDS: LazyLock<Regex> = LazyLock::new(|| re(r"\bnot ([^),]+)"));

pub fn is_file_path(path: &str) -> bool {
    FILE.is_match(path)
}

pub fn is_number(word: &str) -> bool {
    word.chars().all(|c| c.is_numeric())
}

/// Lower-case words and numbers; single letters are dropped, single digits kept.
pub fn words(text: &str) -> Vec<String> {
    let low = CAMEL.replace_all(text, "$1 $2").to_lowercase();
    WORD.find_iter(&low)
        .map(|m| m.as_str())
        .filter(|w| w.chars().count() > 1 || is_number(w))
        .map(str::to_string)
        .collect()
}

/// "7-Zip" as one word, so that its second half is not read as asking for a .zip file.
pub fn join_numbered_names(goal: &str) -> String {
    NUMBERED_NAME.replace_all(goal, "$1$2$3").into_owned()
}

/// The part of a request before any "not ..." clause.
pub fn wanted_part(goal: &str) -> &str {
    NOT_PART.find(goal).map_or(goal, |m| &goal[..m.start()])
}

/// Words the request rules out.
pub fn unwanted_words(goal: &str) -> HashSet<String> {
    let joined: Vec<&str> = NOT_WORDS.captures_iter(goal).filter_map(|c| c.get(1)).map(|m| m.as_str()).collect();
    words(&joined.join(" ")).into_iter().filter(|w| !NOT_STOP.contains(w.as_str())).collect()
}

/// Words that name the wanted thing, in order, without repeats.
pub fn wanted_words(goal: &str) -> Vec<String> {
    let mut seen = HashSet::new();
    words(wanted_part(goal))
        .into_iter()
        .filter(|w| !STOP.contains(w.as_str()) && seen.insert(w.clone()))
        .collect()
}

fn word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

fn previous(text: &str, at: usize) -> Option<char> {
    text[..at].chars().next_back()
}

fn blank_sizes(text: &str) -> String {
    let (mut out, mut copied, mut from) = (String::with_capacity(text.len()), 0, 0);
    while let Some(m) = SIZE.find_at(text, from) {
        if previous(text, m.start()).is_some_and(|c| word_char(c) || c == '.') {
            from = m.start() + text[m.start()..].chars().next().map_or(1, char::len_utf8);
            continue;
        }
        out.push_str(&text[copied..m.start()]);
        out.push(' ');
        copied = m.end();
        from = m.end();
    }
    out.push_str(&text[copied..]);
    out
}

fn blank_dates(text: &str) -> String {
    let (mut out, mut at) = (String::with_capacity(text.len()), 0);
    while let Some(c) = text[at..].chars().next() {
        let rest = &text[at..];
        if (c == '1' || c == '2') && !previous(text, at).is_some_and(char::is_numeric) {
            let day = DATE_DAY.find(rest).filter(|m| !rest[m.end()..].starts_with(char::is_numeric));
            if let Some(m) = day.or_else(|| DATE_MONTH.find(rest)) {
                out.push(' ');
                at += m.end();
                continue;
            }
        }
        out.push(c);
        at += c.len_utf8();
    }
    out
}

/// Longest dotted number starting exactly at `at`, or None. Returns its end.
fn version_end(text: &str, at: usize) -> Option<usize> {
    let run = |from: usize| text[from..].find(|c: char| !c.is_numeric()).map_or(text.len(), |n| from + n);
    let mut end = run(at);
    if end == at {
        return None;
    }
    let mut ends = Vec::new();
    while text[end..].starts_with(['.', '_']) {
        let next = run(end + 1);
        if next == end + 1 {
            break;
        }
        ends.push(next);
        end = next;
    }
    for end in ends.into_iter().rev() {
        let mut tail = text[end..].chars();
        let (first, second) = (tail.next(), tail.next());
        if first.is_some_and(|c| c.is_ascii_alphabetic()) && !second.is_some_and(word_char) {
            return Some(end + 1);
        }
        if !first.is_some_and(word_char) {
            return Some(end);
        }
    }
    None
}

/// Every version number in the text, leaving out file sizes and dates.
pub fn versions(text: &str) -> HashSet<Version> {
    let clean = blank_dates(&blank_sizes(text));
    let clean = NAME_THEN_VERSION.replace_all(&clean, "$1 $2");
    let (mut found, mut at) = (HashSet::new(), 0);
    while let Some(c) = clean[at..].chars().next() {
        let blocked = previous(&clean, at).is_some_and(|p| word_char(p) || p == '.');
        let start = if matches!(c, 'v' | 'V') { at + 1 } else { at };
        if !blocked {
            if let Some(end) = version_end(&clean, start) {
                found.insert(DIGITS.find_iter(&clean[start..end]).map(|m| m.as_str().parse().unwrap_or(u64::MAX)).collect());
                at = end;
                continue;
            }
        }
        at += c.len_utf8();
    }
    found
}

/// The most detailed version; the higher one when two are equally detailed.
pub fn main_version(text: &str) -> Option<Version> {
    versions(text).into_iter().max_by(|a, b| a.len().cmp(&b.len()).then_with(|| a.cmp(b)))
}

/// The pieces of an address the clues need, split without changing any character.
pub struct Address<'a> {
    pub host: String,
    pub path: &'a str,
    pub has_fragment: bool,
}

pub fn split_address(url: &str) -> Address<'_> {
    let rest = match url.find(':') {
        Some(i) if i > 0 && url[..i].chars().all(|c| c.is_ascii_alphanumeric() || "+-.".contains(c)) => &url[i + 1..],
        _ => url,
    };
    let (netloc, rest) = match rest.strip_prefix("//") {
        Some(r) => r.split_at(r.find(['/', '?', '#']).unwrap_or(r.len())),
        None => ("", rest),
    };
    let (rest, fragment) = rest.split_once('#').unwrap_or((rest, ""));
    let path = rest.split_once('?').map_or(rest, |(p, _)| p);
    let name = netloc.rsplit_once('@').map_or(netloc, |(_, h)| h);
    let host = match name.strip_prefix('[') {
        Some(v6) => v6.split(']').next().unwrap_or(""),
        None => name.split(':').next().unwrap_or(""),
    };
    Address { host: host.to_lowercase(), path, has_fragment: !fragment.is_empty() }
}

pub fn site_of(url: &str) -> String {
    let host = split_address(url).host;
    let parts: Vec<&str> = host.split('.').collect();
    parts[parts.len().saturating_sub(2)..].join(".")
}

/// Host and path only: two links with the same key open the same page.
pub fn page_key(url: &str) -> String {
    let a = split_address(url);
    format!("{}{}", a.host.strip_prefix("www.").unwrap_or(&a.host), a.path.trim_end_matches('/'))
}

pub fn unquote(text: &str) -> String {
    let (raw, mut out, mut i) = (text.as_bytes(), Vec::with_capacity(text.len()), 0);
    let hex = |b: Option<&u8>| b.and_then(|b| (*b as char).to_digit(16));
    while i < raw.len() {
        if let (b'%', Some(hi), Some(lo)) = (raw[i], hex(raw.get(i + 1)), hex(raw.get(i + 2))) {
            out.push((hi * 16 + lo) as u8);
            i += 3;
        } else {
            out.push(raw[i]);
            i += 1;
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

pub fn first_chars(text: &str, n: usize) -> &str {
    text.char_indices().nth(n).map_or(text, |(i, _)| &text[..i])
}
