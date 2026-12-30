//! Exact Rust port of `engine/host_refusal.py::refusal`.

use url::Url;

const REASON_KEYS: &[&str] = &["e", "error", "err", "message", "msg", "reason"];
const LONGEST: usize = 200;

fn is_error_page_path(path: &str) -> bool {
    let trimmed = path.trim_end_matches('/');
    let Some(last) = trimmed.rsplit('/').next() else {
        return false;
    };
    let stem = match last.rfind('.') {
        Some(dot) if (1..=5).contains(&(last.len() - dot - 1))
            && last[dot + 1..].chars().all(|c| c.is_ascii_alphanumeric() || c == '_') =>
        {
            &last[..dot]
        }
        _ => last,
    };
    let lower = stem.to_ascii_lowercase();
    matches!(
        lower.as_str(),
        "error" | "errors" | "denied" | "accessdenied" | "access-denied" | "forbidden" | "blocked"
    )
}

fn looks_like_sentence(text: &str) -> bool {
    // Matches Python `re.search(r"[^\W\d_]{2,}\s+\w", text)`
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        let start = i;
        while i < chars.len() && chars[i].is_alphabetic() {
            i += 1;
        }
        if i - start >= 2 && i < chars.len() && chars[i].is_whitespace() {
            while i < chars.len() && chars[i].is_whitespace() {
                i += 1;
            }
            if i < chars.len() && (chars[i].is_alphanumeric() || chars[i] == '_') {
                return true;
            }
        } else if i == start {
            i += 1;
        }
    }
    false
}

/// Extract a human-readable refusal message when `landed` is a host's error page.
pub fn refusal(landed: &str) -> Option<String> {
    let parsed = Url::parse(landed).ok()?;
    if !matches!(parsed.scheme(), "http" | "https") || !is_error_page_path(parsed.path()) {
        return None;
    }
    let host_raw = parsed.host_str().unwrap_or("").to_ascii_lowercase();
    let host = host_raw.strip_prefix("www.").unwrap_or(&host_raw);
    let pairs: Vec<(String, String)> = parsed.query_pairs().into_owned().collect();

    let mut raw_said = String::new();
    'outer: for &key in REASON_KEYS {
        for (k, v) in &pairs {
            if k == key && looks_like_sentence(v) {
                raw_said = v.clone();
                break 'outer;
            }
        }
    }

    let cleaned: String = raw_said
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect::<String>()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");

    if cleaned.is_empty() {
        return Some(format!("{host} answered with its error page and gave no reason."));
    }
    let shown = if cleaned.chars().count() <= LONGEST {
        cleaned
    } else {
        let prefix: String = cleaned.chars().take(LONGEST - 1).collect();
        format!("{}…", prefix.trim_end())
    };
    Some(format!("{host} refused this link: {shown}"))
}
