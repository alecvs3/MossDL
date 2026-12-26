//! Fast Rust URL matcher against `plugins/plugins_index.json` with parity to
//! `engine/plugins.py` (`PluginRegistry.provider_for` / `_matches_manifest`).
//!
//! Only `GenericDirectCandidate` lets Rust act on a URL; every other outcome is
//! handed to Python. So Rust may claim more URLs than Python (demoted, disabled,
//! quarantined or `match`-hook plugins, which only Python can rule out) but must
//! never call a URL generic when Python would give it to a plugin.
//! Shared cases: `tests/fixtures/plugin_matcher_cases.json`.

use serde::Deserialize;
use std::path::Path;
use url::Url;

const GENERIC_SKIP_IDS: &[&str] = &["generic", "page", "media", "shortlink"];

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UrlMatchOutcome {
    MatchedPlugin { plugin_id: String, dir: String },
    GenericDirectCandidate { reason: &'static str },
    UnsupportedScheme { scheme: String },
    /// Python and Rust read this URL differently, so Python has to pick.
    DeferToPython { reason: &'static str },
}

#[derive(Debug, Clone)]
struct PluginRule {
    id: String,
    dir: String,
    hosts: Vec<String>,
    schemes: Vec<String>,
    path_regex: Option<String>,
}

#[derive(Debug, Clone)]
pub struct PluginIndexMatcher {
    rules: Vec<PluginRule>,
}

#[derive(Deserialize)]
struct RawPluginIndex {
    plugins: Vec<RawPluginEntry>,
}

#[derive(Deserialize)]
struct RawPluginEntry {
    dir: String,
    manifest: RawManifest,
}

#[derive(Deserialize)]
struct RawManifest {
    id: String,
    #[serde(default)]
    hosts: Vec<String>,
    #[serde(default)]
    roles: Vec<String>,
    #[serde(default, rename = "match")]
    match_cfg: RawMatchConfig,
}

#[derive(Default, Deserialize)]
struct RawMatchConfig {
    #[serde(default)]
    schemes: Vec<String>,
    #[serde(default)]
    path_regex: Option<String>,
}

impl PluginIndexMatcher {
    pub fn from_index_file(path: &Path) -> Result<Self, String> {
        let raw = std::fs::read_to_string(path)
            .map_err(|e| format!("failed to read plugin index {}: {e}", path.display()))?;
        Self::from_json_str(&raw)
    }

    pub fn from_json_str(raw: &str) -> Result<Self, String> {
        let parsed: RawPluginIndex = serde_json::from_str(raw)
            .map_err(|e| format!("failed to parse plugin index JSON: {e}"))?;
        let mut rules = Vec::new();
        for entry in parsed.plugins {
            let m = entry.manifest;
            if GENERIC_SKIP_IDS.contains(&m.id.to_ascii_lowercase().as_str()) {
                continue;
            }
            if !m.roles.is_empty() && !m.roles.iter().any(|r| r == "resolver") {
                continue;
            }
            let hosts: Vec<String> = m.hosts.into_iter().map(|h| h.to_ascii_lowercase()).collect();
            if hosts.is_empty() || (hosts.len() == 1 && hosts[0] == "*") {
                continue;
            }
            let schemes = m.match_cfg.schemes.into_iter().map(|s| s.to_ascii_lowercase()).collect();
            rules.push(PluginRule { id: m.id, dir: entry.dir, hosts, schemes, path_regex: m.match_cfg.path_regex });
        }
        rules.sort_by(|a, b| a.id.cmp(&b.id));
        Ok(Self { rules })
    }

    pub fn plugin_count(&self) -> usize {
        self.rules.len()
    }

    pub fn match_url(&self, raw_url: &str) -> UrlMatchOutcome {
        let parsed = match Url::parse(raw_url.trim()) {
            Ok(u) => u,
            Err(_) => {
                let scheme = raw_url.trim().split_once(':').map(|(s, _)| s.to_ascii_lowercase()).unwrap_or_default();
                return UrlMatchOutcome::UnsupportedScheme { scheme };
            }
        };
        let scheme = parsed.scheme().to_ascii_lowercase();
        if scheme != "http" && scheme != "https" {
            return UrlMatchOutcome::UnsupportedScheme { scheme };
        }
        let host = parsed.host_str().unwrap_or("").to_ascii_lowercase();
        if host.is_empty() {
            return UrlMatchOutcome::UnsupportedScheme { scheme };
        }
        // Python keeps backslashes where `url` turns them into `/`, which can
        // change which host each side sees.
        if raw_url.contains('\\') {
            return defer(&host, "backslash_in_url");
        }
        let path = parsed.path();
        // Python matches the path as typed; `url` collapses `.` and `..`.
        let typed = typed_path(raw_url);
        for rule in &self.rules {
            if !rule.schemes.is_empty() && !rule.schemes.iter().any(|s| s == &scheme) {
                continue;
            }
            if !rule.hosts.iter().any(|pat| host_matches(&host, pat)) {
                continue;
            }
            if let Some(pat) = rule.path_regex.as_deref() {
                if !path_matches(pat, path) {
                    if typed.as_deref().is_some_and(|p| path_matches(pat, p)) {
                        return defer(&host, "dot_segments_change_plugin_path");
                    }
                    continue;
                }
            }
            return UrlMatchOutcome::MatchedPlugin { plugin_id: rule.id.clone(), dir: rule.dir.clone() };
        }
        UrlMatchOutcome::GenericDirectCandidate { reason: "no_specialized_plugin_match" }
    }
}

fn defer(host: &str, reason: &'static str) -> UrlMatchOutcome {
    eprintln!("[PluginMatcher] DeferToPython host={host} reason={reason}");
    UrlMatchOutcome::DeferToPython { reason }
}

/// The path before `url` normalisation, as Python's `urlsplit` returns it.
fn typed_path(raw_url: &str) -> Option<String> {
    let clean = raw_url.trim().replace(['\t', '\r', '\n'], "");
    let rest = clean.split_once("://")?.1;
    let start = rest.find(['/', '?', '#'])?;
    let tail = &rest[start..];
    let end = tail.find(['?', '#']).unwrap_or(tail.len());
    Some(tail[..end].to_string())
}

fn host_matches(host: &str, pat: &str) -> bool {
    if pat == "*" || host == pat {
        return true;
    }
    if !pat.contains('*') && !pat.contains('?') {
        return host.len() > pat.len() && host.ends_with(pat) && host.as_bytes()[host.len() - pat.len() - 1] == b'.';
    }
    glob_match(host.as_bytes(), pat.as_bytes())
}

fn glob_match(text: &[u8], pat: &[u8]) -> bool {
    let (mut ti, mut pi, mut star_pi, mut star_ti) = (0usize, 0usize, None, 0usize);
    while ti < text.len() {
        if pi < pat.len() && (pat[pi] == b'?' || pat[pi] == text[ti]) {
            ti += 1;
            pi += 1;
        } else if pi < pat.len() && pat[pi] == b'*' {
            star_pi = Some(pi);
            star_ti = ti;
            pi += 1;
        } else if let Some(sp) = star_pi {
            pi = sp + 1;
            star_ti += 1;
            ti = star_ti;
        } else {
            return false;
        }
    }
    while pi < pat.len() && pat[pi] == b'*' {
        pi += 1;
    }
    pi == pat.len()
}

/// True when the first path segment is an id of exactly `len` allowed bytes.
fn id_segment(path: &str, len: usize, allowed: fn(u8) -> bool) -> bool {
    path.strip_prefix('/').and_then(|r| r.split('/').next()).is_some_and(|id| id.len() == len && id.bytes().all(allowed))
}

fn path_matches(pattern: &str, path: &str) -> bool {
    match pattern {
        "" | ".*" => true,
        "^/.+" => path.starts_with('/') && path.len() > 1,
        "^/(file|folder)/" => path.starts_with("/file/") || path.starts_with("/folder/"),
        "^/[0-9a-fA-F]{32}(?:/|$)" => id_segment(path, 32, |b| b.is_ascii_hexdigit()),
        "^/[0-9a-z]{12}(?:/|$)" => id_segment(path, 12, |b| b.is_ascii_digit() || b.is_ascii_lowercase()),
        "^/(?:download/free/)?[0-9a-z]{12}(?:/|\\.|$)" => {
            let trimmed = path.strip_prefix("/download/free").unwrap_or(path);
            trimmed.strip_prefix('/').and_then(|r| r.split(['/', '.']).next())
                .is_some_and(|id| id.len() == 12 && id.bytes().all(|b| b.is_ascii_digit() || b.is_ascii_lowercase()))
        }
        "^/[A-Za-z0-9]{4,40}/file(?:/|$)" => path.strip_prefix('/').and_then(|r| r.split_once('/')).is_some_and(|(id, rest)| {
            (4..=40).contains(&id.len()) && id.bytes().all(|b| b.is_ascii_alphanumeric()) && (rest == "file" || rest.starts_with("file/"))
        }),
        "^/(?:d/|t/|[^/]+)" => path.starts_with("/d/") || path.starts_with("/t/") || (path.starts_with('/') && path.len() > 1 && !path[1..].starts_with('/')),
        "^/(mod|plugin|datapack|shader|resourcepack|modpack|project)/[^/]+" => {
            ["/mod/", "/plugin/", "/datapack/", "/shader/", "/resourcepack/", "/modpack/", "/project/"]
                .iter().any(|p| path.strip_prefix(p).is_some_and(|r| !r.is_empty() && !r.starts_with('/')))
        }
        "^/(?:projects/[^/]+/files/.+/download/?|project/[^/]+/.+)$" => {
            path.strip_prefix("/projects/").and_then(|r| r.split_once("/files/"))
                .is_some_and(|(p, rest)| {
                    let rest = rest.strip_suffix('/').unwrap_or(rest);
                    !p.is_empty() && !p.contains('/')
                        && rest.strip_suffix("/download").is_some_and(|file| !file.is_empty())
                })
                || path.strip_prefix("/project/").and_then(|r| r.split_once('/')).is_some_and(|(p, rest)| !p.is_empty() && !rest.is_empty())
        }
        p if p.starts_with('^') && !p[1..].contains(['(', ')', '[', ']', '{', '}', '*', '+', '?', '|', '.', '^', '$', '\\']) => {
            path.starts_with(&p[1..])
        }
        // Untranslated regex: claim the URL so Python, which can run it, decides.
        _ => {
            eprintln!("[PluginMatcher] path_regex not translated, leaving match to Python: {pattern}");
            true
        }
    }
}

#[cfg(test)]
mod tests {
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
        for pattern in ["^/a.b", "^/x$", "^/x{2}", "^/(new)/"] {
            assert!(path_matches(pattern, "/anything"), "{pattern}");
        }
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
}
