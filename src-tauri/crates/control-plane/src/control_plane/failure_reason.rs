//! Failure codes for native downloads, read from the same rules as engine/failure_reasons.py.
use serde::Deserialize;
use std::sync::OnceLock;

#[derive(Deserialize)]
struct Rule {
    code: String,
    status: Vec<u16>,
    text: Vec<String>,
}

#[derive(Deserialize)]
struct Rules {
    rules: Vec<Rule>,
}

fn rules() -> &'static [Rule] {
    static RULES: OnceLock<Vec<Rule>> = OnceLock::new();
    RULES.get_or_init(|| {
        serde_json::from_str::<Rules>(include_str!("../../../../../engine/failure_reasons.json"))
            .expect("engine/failure_reasons.json is valid")
            .rules
    })
}

/// The status in "HTTP 404", "HTTP/1.1 404" or "HTTP:404:0.000", or in "AUTH:401:0.000" as transfer-core writes it.
fn http_status(text: &str) -> Option<u16> {
    let core = ["auth:", "throttled:", "retryable:"].iter().find_map(|start| text.strip_prefix(start));
    if let Some(code) = core.and_then(|rest| rest.split(':').next()?.parse().ok()).filter(|code| (400..600).contains(code)) {
        return Some(code);
    }
    text.match_indices("http").find_map(|(at, _)| {
        let rest = &text[at + 4..];
        let rest = rest.strip_prefix('/').map_or(rest, |v| v.trim_start_matches(|c: char| c.is_ascii_digit() || c == '.'));
        let digits = rest.strip_prefix(':').or_else(|| rest.starts_with(' ').then(|| rest.trim_start()))?;
        let end = digits.find(|c: char| !c.is_ascii_digit()).unwrap_or(digits.len());
        digits[..end].parse().ok().filter(|code| (400..600).contains(code))
    })
}

pub(crate) fn classify(error: &str) -> &'static str {
    let text = error.to_lowercase();
    let by_status = http_status(&text).and_then(|status| rules().iter().find(|rule| rule.status.contains(&status)));
    by_status
        .or_else(|| rules().iter().find(|rule| rule.text.iter().any(|marker| text.contains(marker.as_str()))))
        .map_or("unknown", |rule| rule.code.as_str())
}

#[cfg(test)]
mod tests {
    use super::classify;

    #[test]
    fn agrees_with_the_python_engine() {
        let cases: Vec<(String, String)> =
            serde_json::from_str(include_str!("../../../../../tests/fixtures/failure_reasons.json")).unwrap();
        for (error, code) in cases {
            assert_eq!(classify(&error), code, "{error}");
        }
    }
}
