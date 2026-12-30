//! Cross-language differential parity tests for Wave 1 utilities.
//! Verifies Rust (`mossdl_control_plane::wave1`) produces 100% identical outputs
//! to Python (`engine/`) on every case in `tests/cases/wave1_parity_cases.json`.

use mossdl_control_plane::wave1::{
    content_disposition::filename_from_disposition,
    download_key::download_key,
    failure_reasons::failure_reason,
    file_sniff::suffix_from_head,
    host_refusal::refusal,
    protocols::resolve_protocol,
    url_cleanup::strip_tracking_params,
};
use serde_json::Value;

const CASES_JSON: &str = include_str!("../cases/wave1_parity_cases.json");

fn decode_hex(s: &str) -> Vec<u8> {
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap())
        .collect()
}

#[test]
fn wave1_matches_shared_python_parity_cases() {
    let doc: Value = serde_json::from_str(CASES_JSON).expect("valid parity json");

    for case in doc["url_cleanup"].as_array().unwrap() {
        let inp = case["input"].as_str().unwrap();
        let exp = case["expected"].as_str().unwrap();
        assert_eq!(strip_tracking_params(inp), exp, "url_cleanup: {inp}");
    }

    for case in doc["content_disposition"].as_array().unwrap() {
        let inp = case["input"].as_str().unwrap();
        let exp = case["expected"].as_str().map(str::to_string);
        assert_eq!(filename_from_disposition(Some(inp)), exp, "content_disposition: {inp}");
    }

    for case in doc["file_sniff"].as_array().unwrap() {
        let head = decode_hex(case["hex"].as_str().unwrap());
        let exp = case["expected"].as_str().unwrap();
        assert_eq!(suffix_from_head(&head), exp, "file_sniff: {}", case["hex"]);
    }

    for pair in doc["download_key_same_pairs"].as_array().unwrap() {
        let a = pair[0].as_str().unwrap();
        let b = pair[1].as_str().unwrap();
        assert_eq!(download_key(a), download_key(b), "expected identical download_key: {a} vs {b}");
    }

    for pair in doc["download_key_diff_pairs"].as_array().unwrap() {
        let a = pair[0].as_str().unwrap();
        let b = pair[1].as_str().unwrap();
        assert_ne!(download_key(a), download_key(b), "expected distinct download_key: {a} vs {b}");
    }

    for case in doc["failure_reasons"].as_array().unwrap() {
        let err = case["error"].as_str().unwrap();
        let status = case["status"].as_u64().map(|v| v as u16);
        let exp = case["expected"].as_str().unwrap();
        assert_eq!(failure_reason(err, status), exp, "failure_reason: {err} ({status:?})");
    }

    for case in doc["host_refusal"].as_array().unwrap() {
        let inp = case["input"].as_str().unwrap();
        let exp = case["expected"].as_str().map(str::to_string);
        assert_eq!(refusal(inp), exp, "host_refusal: {inp}");
    }

    for case in doc["protocols"].as_array().unwrap() {
        let url = case["url"].as_str().unwrap();
        let items = resolve_protocol(url, None).expect("protocol resolve");
        assert_eq!(items.len(), 1);
        assert_eq!(items[0].provider, case["expected_provider"].as_str().unwrap());
        assert_eq!(items[0].direct_url.as_deref(), case["expected_direct"].as_str());
    }

    // Embedded credentials must be rejected
    assert!(resolve_protocol("https://user:pass@example.com/file.bin", None).is_err());
    assert!(resolve_protocol("ftp://example.com/file.bin", None).is_err());
}
