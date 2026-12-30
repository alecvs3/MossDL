//! Exact Rust port of `engine/failure_reasons.py` backed by the single
//! canonical `engine/failure_reasons.json` table (zero duplicated rules!).

use serde::Deserialize;
use std::sync::OnceLock;

const FAILURE_REASONS_JSON: &str = include_str!("../../../../../engine/failure_reasons.json");

#[derive(Debug, Deserialize)]
struct RulesFile {
    rules: Vec<FailureRule>,
}

#[derive(Debug, Deserialize)]
struct FailureRule {
    code: String,
    status: Vec<u16>,
    text: Vec<String>,
}

fn rules() -> &'static [FailureRule] {
    static RULES: OnceLock<Vec<FailureRule>> = OnceLock::new();
    RULES.get_or_init(|| {
        let parsed: RulesFile =
            serde_json::from_str(FAILURE_REASONS_JSON).expect("valid engine/failure_reasons.json");
        parsed.rules
    })
}

/// Classify a failure message and optional HTTP status code into a stable UI code.
pub fn failure_reason(error_text: &str, status: Option<u16>) -> &'static str {
    let all = rules();
    if let Some(code) = status {
        for rule in all {
            if rule.status.contains(&code) {
                return &rule.code;
            }
        }
    }
    let lower = error_text.to_ascii_lowercase();
    for rule in all {
        if rule.text.iter().any(|m| lower.contains(m.as_str())) {
            return &rule.code;
        }
    }
    "unknown"
}
