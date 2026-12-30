use super::*;
use std::path::PathBuf;

fn repo_index_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../plugins/plugins_index.json")
}

#[test]
fn loads_real_plugins_index_and_matches_known_hosters() {
    let matcher = PluginIndexMatcher::from_index_file(&repo_index_path()).expect("load index");
    assert!(matcher.plugin_count() >= 70);
    for (url, expected) in [
        ("https://www.mediafire.com/file/abc123/test.zip/file", "mediafire"),
        ("https://mega.nz/file/AbCdEf#key123", "mega"),
        ("https://gofile.io/d/XyZ789", "gofile"),
        ("https://pixeldrain.com/u/abcd1234", "pixeldrain"),
        ("https://huggingface.co/org/repo/resolve/main/model.bin", "huggingface"),
        ("https://tenant.sharepoint.com/sites/team/file.zip", "onedrive"),
    ] {
        match matcher.match_url(url) {
            UrlMatchOutcome::MatchedPlugin { plugin_id, .. } => assert_eq!(plugin_id, expected, "{url}"),
            other => panic!("expected MatchedPlugin({expected}) for {url}, got {other:?}"),
        }
    }
}

#[test]
fn classifies_direct_urls_and_unsupported_schemes() {
    let matcher = PluginIndexMatcher::from_index_file(&repo_index_path()).expect("load index");
    assert!(matches!(matcher.match_url("https://cdn.example.org/releases/app-v1.0.zip"), UrlMatchOutcome::GenericDirectCandidate { .. }));
    assert!(matches!(matcher.match_url("https://mega.nz/about"), UrlMatchOutcome::GenericDirectCandidate { .. }));
    assert_eq!(matcher.match_url("ftp://files.example.org/pub/archive.tar.gz"), UrlMatchOutcome::UnsupportedScheme { scheme: "ftp".into() });
}

#[test]
fn untranslated_path_regex_is_never_read_literally() {
    assert!(path_matches("^/a.b", "/axb"));
    assert!(!path_matches("^/a.b", "/anything"));
    assert!(path_matches("^/x$", "/x"));
    assert!(!path_matches("^/x$", "/xx"));
    assert!(path_matches("^/x{2}", "/xx"));
    assert!(path_matches("^/(new)/", "/new/item"));
    // Invalid regex still fails safe to true so Python decides.
    assert!(path_matches("^/[unclosed", "/anything"));
}

#[derive(Deserialize)]
struct ParityCase {
    url: String,
    python: String,
    /// Present only where Rust is meant to answer differently (see the Python test).
    rust: Option<String>,
}

#[test]
fn matches_shared_python_parity_cases() {
    let matcher = PluginIndexMatcher::from_index_file(&repo_index_path()).expect("load index");
    let cases: Vec<ParityCase> = serde_json::from_str(include_str!(
        "../../../../../tests/fixtures/plugin_matcher_cases.json"
    ))
    .expect("parse parity cases");
    let mut differences = Vec::new();
    for case in &cases {
        let got = match matcher.match_url(&case.url) {
            UrlMatchOutcome::MatchedPlugin { plugin_id, .. } => plugin_id,
            UrlMatchOutcome::GenericDirectCandidate { .. } => "generic".into(),
            UrlMatchOutcome::UnsupportedScheme { .. } => "unsupported".into(),
            UrlMatchOutcome::DeferToPython { .. } => "defer".into(),
        };
        let want = case.rust.as_ref().unwrap_or(&case.python);
        if &got != want {
            differences.push(format!("{:?} python={} want={want} rust={got}", case.url, case.python));
        }
    }
    assert!(differences.is_empty(), "{} of {} differ:\n{}", differences.len(), cases.len(), differences.join("\n"));
}
