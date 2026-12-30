//! OS/chip preference, version recency, and host-arch tie-breaking.
//! Exact port of `engine/explore_systems.py`, `engine/explore_versions.py`, and `_host_arch_recency_key`.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use url::Url;

use crate::dom_tools::{percent_decode, MatrixElementDto};

pub const SHOWN_SCORE: i32 = 70;
const NOT_VERSIONED: &[&str] = &["pictures", "checksums", "video", "audio", "music", "subtitles"];

pub fn default_device() -> (&'static str, &'static str) {
    let sys = if cfg!(target_os = "windows") {
        "windows"
    } else if cfg!(target_os = "macos") {
        "macos"
    } else {
        "linux"
    };
    let chip = if cfg!(target_arch = "aarch64") {
        "aarch64"
    } else if cfg!(target_arch = "x86") {
        "x86"
    } else {
        "x86_64"
    };
    (sys, chip)
}

fn by_extension(ext: &str) -> Option<&'static str> {
    match ext {
        "exe" | "msi" | "msix" | "appx" | "msixbundle" => Some("windows"),
        "dmg" | "pkg" => Some("macos"),
        "deb" | "rpm" | "appimage" | "flatpak" | "snap" => Some("linux"),
        "apk" | "xapk" => Some("android"),
        "ipa" => Some("ios"),
        _ => None,
    }
}

fn word_match(hay: &str, pat: &Regex) -> bool {
    for m in pat.find_iter(hay) {
        let before_ok = m.start() == 0
            || !hay[..m.start()]
                .chars()
                .next_back()
                .map(|c| c.is_ascii_alphabetic())
                .unwrap_or(false);
        let after_ok = m.end() == hay.len()
            || !hay[m.end()..]
                .chars()
                .next()
                .map(|c| c.is_ascii_alphabetic())
                .unwrap_or(false);
        if before_ok && after_ok {
            return true;
        }
    }
    false
}

pub fn system_of(url: &str, text: &str) -> &'static str {
    static RE_WIN: OnceLock<Regex> = OnceLock::new();
    static RE_MAC: OnceLock<Regex> = OnceLock::new();
    static RE_LIN: OnceLock<Regex> = OnceLock::new();
    static RE_AND: OnceLock<Regex> = OnceLock::new();
    static RE_IOS: OnceLock<Regex> = OnceLock::new();

    let parts: Vec<String> = Url::parse(url)
        .ok()
        .map(|u| {
            u.path()
                .split('/')
                .filter(|p| !p.is_empty())
                .map(percent_decode)
                .collect()
        })
        .unwrap_or_default();
    let name = parts.last().map(|s| s.to_ascii_lowercase()).unwrap_or_default();
    if let Some((_, ext)) = name.rsplit_once('.') {
        if let Some(sys) = by_extension(ext) {
            return sys;
        }
    }
    let folders = if parts.len() > 1 {
        parts[..parts.len() - 1].join("/")
    } else {
        String::new()
    };
    let rules: [(&'static str, &Regex); 5] = [
        (
            "windows",
            RE_WIN.get_or_init(|| Regex::new(r"(?i)windows|win[-_ ]?(?:32|64|xp|7|8|10|11)|win").unwrap()),
        ),
        (
            "macos",
            RE_MAC.get_or_init(|| Regex::new(r"(?i)mac ?os ?x?|mac|osx|os x|darwin|apple silicon").unwrap()),
        ),
        (
            "linux",
            RE_LIN.get_or_init(|| Regex::new(r"(?i)linux(?:32|64)?|ubuntu|debian|fedora|red ?hat|rhel|opensuse|appimage|flatpak").unwrap()),
        ),
        ("android", RE_AND.get_or_init(|| Regex::new(r"(?i)android").unwrap())),
        ("ios", RE_IOS.get_or_init(|| Regex::new(r"(?i)ios|iphone|ipad").unwrap())),
    ];
    for place in [&name, &folders, &text.to_string()] {
        let spaced = place.replace('_', " ");
        let found: Vec<&'static str> = rules
            .iter()
            .filter(|(_, re)| word_match(&spaced, re))
            .map(|(s, _)| *s)
            .collect();
        if !found.is_empty() {
            return if found.len() == 1 { found[0] } else { "" };
        }
    }
    ""
}

pub fn not_for_here(item: &MatrixElementDto, system: &str) -> bool {
    system_of(&item.target_url, &item.text) != system
}

fn fits_chip(item: &MatrixElementDto, chip: &str) -> i32 {
    static RE_64: OnceLock<Regex> = OnceLock::new();
    static RE_ARM: OnceLock<Regex> = OnceLock::new();
    static RE_32: OnceLock<Regex> = OnceLock::new();
    let place = format!("{} {}", item.target_url, item.text);
    let mut named: HashSet<&str> = HashSet::new();
    if word_match(&place, RE_64.get_or_init(|| Regex::new(r"(?i)x86[-_]64|x64|amd64|win64|64[-_ ]?bit").unwrap())) {
        named.insert("x86_64");
    }
    if word_match(&place, RE_ARM.get_or_init(|| Regex::new(r"(?i)arm64|aarch64").unwrap())) {
        named.insert("aarch64");
    }
    let re32 = RE_32.get_or_init(|| Regex::new(r"(?i)win32|i[36]86|32[-_ ]?bit|x86").unwrap());
    // Avoid matching x86 inside x86_64 / x86-64.
    let no_x86_64 = place
        .replace("x86_64", "      ")
        .replace("x86-64", "      ")
        .replace("X86_64", "      ")
        .replace("X86-64", "      ");
    if word_match(&no_x86_64, re32) {
        named.insert("x86");
    }
    if named.is_empty() {
        0
    } else if named.contains(chip) {
        1
    } else {
        -1
    }
}

pub fn prefer_this_system(items: &mut [MatrixElementDto], system: &str, chip: &str) -> bool {
    let file_indices: Vec<usize> = items
        .iter()
        .enumerate()
        .filter(|(_, item)| {
            !item.is_chrome
                && item.score >= SHOWN_SCORE
                && (item.target_url.starts_with("http")
                    || (item.tag == "button" && item.score >= 70))
                && !item.is_multipart
                && !matches!(item.file_kind.as_str(), "pictures" | "checksums")
        })
        .map(|(i, _)| i)
        .collect();
    let mut ours = Vec::new();
    let mut others = Vec::new();
    for &i in &file_indices {
        let sys = system_of(&items[i].target_url, &items[i].text);
        if sys == system {
            ours.push(i);
        } else if !sys.is_empty() {
            others.push(i);
        }
    }
    let top = ours.iter().map(|&i| items[i].score).max().unwrap_or(0);
    let ahead: Vec<usize> = others
        .into_iter()
        .filter(|&i| items[i].is_best || items[i].score >= top)
        .collect();
    if ours.is_empty() || ahead.is_empty() {
        return false;
    }
    let best_idx = *ours
        .iter()
        .enumerate()
        .max_by_key(|&(pos, &i)| (items[i].score, fits_chip(&items[i], chip), std::cmp::Reverse(pos)))
        .map(|(_, i)| i)
        .unwrap();
    let starred = ahead.iter().any(|&i| items[i].is_best);
    let max_ahead = ahead.iter().map(|&i| items[i].score).max().unwrap_or(0);
    items[best_idx].score = items[best_idx].score.max(max_ahead);
    let best_score = items[best_idx].score;
    for &i in &ahead {
        items[i].score = items[i].score.min(best_score - 1).max(SHOWN_SCORE);
        items[i].is_best = false;
    }
    if starred {
        items[best_idx].is_best = true;
    }
    true
}

pub fn host_arch_recency_key(item: &MatrixElementDto) -> (i32, i32) {
    static X64_RE: OnceLock<Regex> = OnceLock::new();
    static ALT_RE: OnceLock<Regex> = OnceLock::new();
    static DATED_RE: OnceLock<Regex> = OnceLock::new();
    let sig = format!("{} {} {}", item.filename_hint, item.text, item.target_url);
    let arch_pref = if X64_RE
        .get_or_init(|| Regex::new(r"(?i)\b(?:x86_64|x64|win64|amd64|64[-_ ]?bit)\b").unwrap())
        .is_match(&sig)
    {
        1
    } else {
        let cleaned = sig.replace("x86_64", "      ").replace("X86_64", "      ");
        if ALT_RE
            .get_or_init(|| Regex::new(r"(?i)\b(?:win32|x86|i386|i686|32[-_ ]?bit|arm64|aarch64)\b").unwrap())
            .is_match(&cleaned)
        {
            -1
        } else {
            0
        }
    };
    let recency = if sig.to_ascii_lowercase().contains("latest") {
        1
    } else if DATED_RE
        .get_or_init(|| Regex::new(r"(?:^|[-_.])(?:19|20)?\d{6}(?:[-_.]|$)").unwrap())
        .is_match(&sig)
    {
        -1
    } else {
        0
    };
    (arch_pref, recency)
}

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
struct Version {
    latest: bool,
    finished: bool,
    number: Vec<u64>,
}

fn extract_version_numbers(text: &str) -> Vec<Vec<u64>> {
    static VER_RE: OnceLock<Regex> = OnceLock::new();
    let re = VER_RE.get_or_init(|| {
        Regex::new(r"(?i)(?:^|[^a-z0-9.])(?:v(?:er(?:sion)?)?[-_. ]?(\d+(?:\.\d+)+|\d+(?:_\d+)*)|(\d+(?:\.\d+)+|\d+(?:_\d+)+))(?:[a-z]?($|[^a-z0-9])|[-_.]?(?:alpha|beta|rc|pre|dev))").unwrap()
    });
    let mut out: Vec<Vec<u64>> = Vec::new();
    for cap in re.captures_iter(text) {
        let raw = cap.get(1).or_else(|| cap.get(2)).map(|m| m.as_str()).unwrap_or("");
        let nums: Vec<u64> = raw
            .split(['.', '_'])
            .filter_map(|p| p.parse::<u64>().ok())
            .collect();
        if !nums.is_empty() && !out.contains(&nums) {
            out.push(nums);
        }
    }
    out
}

fn read_version_family(url: &str) -> Option<(String, Version)> {
    static ENDING: OnceLock<Regex> = OnceLock::new();
    static MEDIA: OnceLock<Regex> = OnceLock::new();
    static PIECE: OnceLock<Regex> = OnceLock::new();
    static CHIP: OnceLock<Regex> = OnceLock::new();
    static NEEDS: OnceLock<Regex> = OnceLock::new();
    static STAGE: OnceLock<Regex> = OnceLock::new();
    static CURRENT: OnceLock<Regex> = OnceLock::new();
    static LATEST: OnceLock<Regex> = OnceLock::new();
    static WORD_RE: OnceLock<Regex> = OnceLock::new();

    let parsed = Url::parse(url).ok()?;
    let mut parts: Vec<String> = parsed
        .path()
        .split('/')
        .filter(|p| !p.is_empty())
        .map(percent_decode)
        .collect();
    if parts.len() > 1 && parts.last().map(|s| s.eq_ignore_ascii_case("download")).unwrap_or(false) {
        parts.pop();
    }
    let name = parts.pop()?;
    let folders = parts;
    let end_re = ENDING.get_or_init(|| Regex::new(r"(?i)\.(tar\.(?:gz|xz|bz2|zst|lz)|[a-z0-9]{2,8})$").unwrap());
    let end_m = end_re.find(&name)?;
    let ext = end_m.as_str()[1..].to_ascii_lowercase();
    if !ext.chars().any(|c| c.is_ascii_alphabetic()) {
        return None;
    }
    let media_re = MEDIA.get_or_init(|| {
        Regex::new(r"(?i)(?:^|[^a-z0-9])(?:\d{3,4}[pi]|[48]k|[hx]\.?26[45]|hevc|xvid|av1|web-?dl|web-?rip|blu-?ray|b[dr]rip|dvd(?:rip)?|hdtv|s\d{1,2}e\d{1,3}|flac|mp3|\d+kbps)(?:$|[^a-z0-9])").unwrap()
    });
    let piece_re = PIECE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:part|dis[ck]|cd|episode|ep|vol(?:ume)?|chapter|season|track|book|update|patch|hotfix|crackfix|dlc)\b").unwrap()
    });
    if media_re.is_match(&name) || piece_re.is_match(&name.replace('_', " ")) {
        return None;
    }
    let mut stem = name[..end_m.start()].to_string();
    let chip_re = CHIP.get_or_init(|| {
        Regex::new(r"(?i)\b(?:x86[-_.]?64|x86|x64|amd64|i[36]86|arm64|aarch64|armv\d\w*|armhf|universal|(?:32|64)[-_ ]?bits?|(?:win|linux|mac|osx)[-_]?(?:32|64)|(?:win|linux)(?:32|64))\b").unwrap()
    });
    let mut chips: Vec<String> = chip_re
        .find_iter(&stem)
        .map(|m| m.as_str().to_ascii_lowercase().replace(['-', '_', '.', ' '], ""))
        .collect();
    chips.sort();
    chips.dedup();
    stem = chip_re.replace_all(&stem, " ").into_owned();

    let needs_re = NEEDS.get_or_init(|| {
        Regex::new(r"(?i)\b(ubuntu|debian|fedora|centos|rhel|el|opensuse|mac ?os(?: ?x)?|osx|windows|win|android|ios|qt|java|jdk|python|py)[-_ ]?v?(\d+(?:\.\d+)*)\b").unwrap()
    });
    let mut needs: Vec<String> = needs_re
        .captures_iter(&stem)
        .map(|c| format!("{}{}", &c[1], &c[2]).to_ascii_lowercase())
        .collect();
    needs.sort();
    needs.dedup();
    stem = needs_re.replace_all(&stem, " ").into_owned();

    let numbers = extract_version_numbers(&stem);
    if numbers.len() > 1 {
        return None;
    }
    let stage_re = STAGE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:alpha|beta|nightly|preview|canary|testing|snapshot|unstable|development|dev|pre|rc)[-_.]?\d*\b").unwrap()
    });
    let cur_re = CURRENT.get_or_init(|| Regex::new(r"(?i)\b(?:latest|current|stable|release)\b").unwrap());
    let latest_re = LATEST.get_or_init(|| Regex::new(r"(?i)\blatest\b").unwrap());

    let mut rest = stage_re.replace_all(&stem, " ").into_owned();
    rest = cur_re.replace_all(&rest, " ").into_owned();
    for num in &numbers {
        let joined_dot = num.iter().map(|n| n.to_string()).collect::<Vec<_>>().join(".");
        let joined_us = num.iter().map(|n| n.to_string()).collect::<Vec<_>>().join("_");
        rest = rest.replace(&joined_dot, " ").replace(&joined_us, " ");
    }
    let word_re = WORD_RE.get_or_init(|| Regex::new(r"[a-z]+|\d+").unwrap());
    let mut words: Vec<String> = word_re
        .find_iter(&rest.to_ascii_lowercase())
        .map(|m| m.as_str().to_string())
        .filter(|w| w.len() > 1 || w.chars().all(|c| c.is_ascii_digit()))
        .collect();
    words.sort();
    if !words.iter().any(|w| w.chars().all(|c| c.is_ascii_alphabetic())) {
        return None;
    }

    let number = numbers.into_iter().next().unwrap_or_default();
    let is_latest = latest_re.is_match(&name) || folders.iter().any(|f| latest_re.is_match(f));
    let is_finished = !(stage_re.is_match(&stem) || folders.iter().any(|f| stage_re.is_match(f)));
    let sys = system_of(url, "");
    let key = format!(
        "{:?}|{}|{}|{:?}|{:?}",
        words, ext, sys, chips, needs
    );
    Some((
        key,
        Version {
            latest: is_latest,
            finished: is_finished,
            number,
        },
    ))
}

pub fn prefer_current_version(
    items: &mut [MatrixElementDto],
    headings: &HashMap<String, String>,
    title: &str,
    url: &str,
    original_url: &str,
) -> usize {
    static STAGE_RE: OnceLock<Regex> = OnceLock::new();
    static VOUCHED_RE: OnceLock<Regex> = OnceLock::new();
    static OLD_PAGE_RE: OnceLock<Regex> = OnceLock::new();

    let stage_re = STAGE_RE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:alpha|beta|nightly|preview|canary|testing|snapshot|unstable|development|dev|pre|rc)[-_.]?\d*\b").unwrap()
    });
    let vouched_re = VOUCHED_RE
        .get_or_init(|| Regex::new(r"(?i)\b(?:current|latest|stable|recommended)\b").unwrap());
    let old_page_re = OLD_PAGE_RE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:previous|old|older|past|deprecated|legacy)(?: [\w']+)? (?:versions?|releases?|builds?)\b").unwrap()
    });

    let mut families: HashMap<String, Vec<(usize, Version)>> = HashMap::new();
    for (idx, item) in items.iter().enumerate() {
        if item.is_chrome
            || item.is_multipart
            || !item.group_path.is_empty()
            || item.score < SHOWN_SCORE
            || NOT_VERSIONED.contains(&item.file_kind.as_str())
            || !item.target_url.starts_with("http")
        {
            continue;
        }
        if let Some((fam, ver)) = read_version_family(&item.target_url) {
            families.entry(fam).or_default().push((idx, ver));
        }
    }
    let page = format!(
        "{} {} {}",
        title,
        percent_decode(url),
        percent_decode(original_url)
    );
    let page_spaced = page.replace(['-', '_', '/', '+'], " ");
    let mut lowered = 0usize;
    for members in families.values() {
        let newest = members.iter().map(|(_, v)| v).max().unwrap().clone();
        let older: Vec<usize> = members
            .iter()
            .filter(|(_, v)| v != &newest)
            .map(|(i, _)| *i)
            .collect();
        if older.is_empty() {
            continue;
        }
        let current_idx = members
            .iter()
            .filter(|(_, v)| v == &newest)
            .map(|(i, _)| *i)
            .enumerate()
            .max_by_key(|&(pos, i)| (items[i].is_best, items[i].score, std::cmp::Reverse(pos)))
            .map(|(_, i)| i)
            .unwrap();
        let cur_score = items[current_idx].score;
        let ahead: Vec<usize> = older
            .into_iter()
            .filter(|&i| items[i].is_best || items[i].score >= cur_score)
            .collect();
        if ahead.is_empty() {
            continue;
        }
        // Comparable check
        let non_latest_nums: Vec<&Vec<u64>> = members
            .iter()
            .filter(|(_, v)| !v.latest)
            .map(|(_, v)| &v.number)
            .collect();
        let has_empty = non_latest_nums.iter().any(|n| n.is_empty());
        let has_nonempty = non_latest_nums.iter().any(|n| !n.is_empty());
        if has_empty && has_nonempty {
            continue;
        }
        let has_year = non_latest_nums.iter().any(|n| n.first().copied().unwrap_or(0) >= 1000);
        let has_small = non_latest_nums
            .iter()
            .any(|n| !n.is_empty() && n.first().copied().unwrap_or(0) < 1000);
        if has_year && has_small {
            continue;
        }
        if old_page_re.is_match(&page_spaced) {
            continue;
        }
        let unfinished = |idx: usize| -> bool {
            let h = headings
                .get(items[idx].target_url.trim())
                .map(String::as_str)
                .unwrap_or("");
            let t: String = items[idx].text.chars().take(80).collect();
            stage_re.is_match(&format!("{h} {t}"))
        };
        if newest.finished && !newest.latest && unfinished(current_idx) && !ahead.iter().all(|&i| unfinished(i)) {
            continue;
        }
        let vouched_older = members.iter().any(|(i, v)| {
            v != &newest
                && v.finished == newest.finished
                && (items[*i].is_best || items[*i].score >= cur_score)
                && vouched_re.is_match(&items[*i].text.chars().take(80).collect::<String>())
        });
        if vouched_older {
            continue;
        }
        let max_ahead = ahead.iter().map(|&i| items[i].score).max().unwrap_or(0);
        let new_cur = (SHOWN_SCORE + 1).max(cur_score).max(max_ahead);
        let take_star = items[current_idx].is_best || ahead.iter().any(|&i| items[i].is_best);
        items[current_idx].score = new_cur;
        items[current_idx].is_best = take_star;
        for &i in &ahead {
            items[i].score = items[i].score.min(new_cur - 1);
            items[i].is_best = false;
        }
        lowered += ahead.len();
    }
    lowered
}
