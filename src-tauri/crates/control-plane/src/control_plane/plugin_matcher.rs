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
    name: String,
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
    display_name: Option<String>,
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
            let name = m.display_name.unwrap_or_else(|| m.id.clone());
            rules.push(PluginRule { id: m.id, name, dir: entry.dir, hosts, schemes, path_regex: m.match_cfg.path_regex });
        }
        rules.sort_by(|a, b| a.id.cmp(&b.id));
        Ok(Self { rules })
    }

    pub fn plugin_count(&self) -> usize {
        self.rules.len()
    }

    /// The name people know the site by.
    pub fn display_name<'a>(&'a self, plugin_id: &'a str) -> &'a str {
        self.rules.iter().find(|rule| rule.id == plugin_id).map_or(plugin_id, |rule| rule.name.as_str())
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
        // Compiled regex matching for all remaining manifest path_regex patterns.
        pat => match regex::Regex::new(pat) {
            Ok(re) => re.is_match(path),
            Err(err) => {
                eprintln!("[PluginMatcher] invalid path_regex '{pat}': {err}; leaving match to Python");
                true
            }
        },
    }
}

#[cfg(test)]
#[path = "plugin_matcher_tests.rs"]
mod tests;
