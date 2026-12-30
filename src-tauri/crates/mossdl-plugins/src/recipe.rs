//! Declarative `recipe.jsonc` parser and multi-step executor.
//!
//! Handles Tier-1 plugins (HTTP GET/POST + JSON Pointer / CSS / Regex / Header extraction)
//! with zero JavaScript, zero Python, and strict manifest host-allowlist enforcement.

use crate::http::{classify_challenge, is_host_allowed, ChallengeVerdict, HttpRequest, PluginHttpClient};
use crate::{PluginItem, PluginOutcome, ResolveContext, FALLBACK_PREFIX};
use regex::Regex;
use scraper::{Html, Selector};
use serde::Deserialize;
use std::collections::{BTreeMap, HashMap};
use std::path::Path;
use url::Url;

#[derive(Debug, Clone, Deserialize)]
pub struct RecipeSpec {
    pub schema_version: u32,
    pub provider_id: String,
    #[serde(default)]
    pub allowed_hosts: Vec<String>,
    pub url_regex: String,
    #[serde(default)]
    pub steps: Vec<RecipeStep>,
    pub direct_url_template: String,
    pub filename_template: String,
    #[serde(default)]
    pub size_var: Option<String>,
    #[serde(default = "default_true")]
    pub accept_ranges: bool,
    #[serde(default)]
    pub download_headers: BTreeMap<String, String>,
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Deserialize)]
pub struct RecipeStep {
    #[serde(default = "default_get")]
    pub method: String,
    pub url_template: String,
    #[serde(default)]
    pub headers: BTreeMap<String, String>,
    #[serde(default)]
    pub body_template: Option<String>,
    #[serde(default = "default_timeout_ms")]
    pub timeout_ms: u64,
    #[serde(default)]
    pub extract: BTreeMap<String, ExtractRule>,
}

fn default_get() -> String {
    "GET".to_string()
}
fn default_timeout_ms() -> u64 {
    15_000
}

#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ExtractRule {
    JsonPointer { pointer: String, #[serde(default)] optional: bool },
    CssAttr { selector: String, attr: String, #[serde(default)] optional: bool },
    CssText { selector: String, #[serde(default)] optional: bool },
    Regex { pattern: String, #[serde(default = "default_group")] group: usize, #[serde(default)] optional: bool },
    Header { name: String, #[serde(default)] optional: bool },
}

fn default_group() -> usize {
    1
}

/// Strip `//` line comments, `/* ... */` block comments, and trailing commas outside strings.
pub fn parse_jsonc(raw: &str) -> Result<serde_json::Value, String> {
    let bytes = raw.as_bytes();
    let mut out = String::with_capacity(raw.len());
    let mut i = 0;
    let mut in_str = false;
    let mut esc = false;
    while i < bytes.len() {
        let b = bytes[i];
        if in_str {
            out.push(b as char);
            if esc {
                esc = false;
            } else if b == b'\\' {
                esc = true;
            } else if b == b'"' {
                in_str = false;
            }
            i += 1;
            continue;
        }
        if b == b'"' {
            in_str = true;
            out.push('"');
            i += 1;
            continue;
        }
        if b == b'/' && i + 1 < bytes.len() && bytes[i + 1] == b'/' {
            i += 2;
            while i < bytes.len() && bytes[i] != b'\n' {
                i += 1;
            }
            continue;
        }
        if b == b'/' && i + 1 < bytes.len() && bytes[i + 1] == b'*' {
            i += 2;
            while i + 1 < bytes.len() && !(bytes[i] == b'*' && bytes[i + 1] == b'/') {
                i += 1;
            }
            i = (i + 2).min(bytes.len());
            continue;
        }
        out.push(b as char);
        i += 1;
    }

    // Strip trailing commas before `]` or `}` outside strings.
    let mut cleaned = String::with_capacity(out.len());
    let ob = out.as_bytes();
    let mut j = 0;
    in_str = false;
    esc = false;
    while j < ob.len() {
        let b = ob[j];
        if in_str {
            cleaned.push(b as char);
            if esc {
                esc = false;
            } else if b == b'\\' {
                esc = true;
            } else if b == b'"' {
                in_str = false;
            }
            j += 1;
            continue;
        }
        if b == b'"' {
            in_str = true;
            cleaned.push('"');
            j += 1;
            continue;
        }
        if b == b',' {
            let mut k = j + 1;
            while k < ob.len() && ob[k].is_ascii_whitespace() {
                k += 1;
            }
            if k < ob.len() && (ob[k] == b']' || ob[k] == b'}') {
                j += 1;
                continue;
            }
        }
        cleaned.push(b as char);
        j += 1;
    }

    serde_json::from_str(&cleaned).map_err(|e| format!("invalid jsonc: {e}"))
}

pub fn load_recipe_file(path: &Path) -> Result<RecipeSpec, String> {
    let raw = std::fs::read_to_string(path)
        .map_err(|e| format!("failed to read '{}': {e}", path.display()))?;
    let val = parse_jsonc(&raw)?;
    serde_json::from_value(val).map_err(|e| format!("recipe schema error: {e}"))
}

fn render_template(tpl: &str, vars: &HashMap<String, String>) -> String {
    let mut out = tpl.to_string();
    for (k, v) in vars {
        out = out.replace(&format!("{{{k}}}"), v);
    }
    out
}

fn fallback(provider: &str, detail: impl std::fmt::Display) -> PluginOutcome {
    PluginOutcome::FallbackToPython {
        provider: provider.to_string(),
        reason: format!("{FALLBACK_PREFIX} provider={provider} {detail}"),
    }
}

pub fn run_recipe(
    spec: &RecipeSpec,
    raw_url: &str,
    ctx: &ResolveContext,
    http: &dyn PluginHttpClient,
) -> PluginOutcome {
    let re = match Regex::new(&spec.url_regex) {
        Ok(r) => r,
        Err(e) => return fallback(&spec.provider_id, format!("bad_url_regex={e}")),
    };
    let trimmed = raw_url.trim();
    let Some(caps) = re.captures(trimmed) else {
        return fallback(&spec.provider_id, "url_regex_mismatch");
    };

    let mut vars: HashMap<String, String> = HashMap::new();
    vars.insert("source_url".into(), trimmed.to_string());
    if let Ok(parsed) = Url::parse(trimmed) {
        if let Some(last) = parsed.path_segments().and_then(|s| s.filter(|p| !p.is_empty()).last()) {
            vars.insert("basename".into(), last.to_string());
        }
    }
    for name in re.capture_names().flatten() {
        if let Some(m) = caps.name(name) {
            vars.insert(name.to_string(), m.as_str().to_string());
        }
    }

    let allow = if !spec.allowed_hosts.is_empty() {
        &spec.allowed_hosts
    } else {
        &ctx.allowed_hosts
    };

    for (idx, step) in spec.steps.iter().enumerate() {
        let step_url = render_template(&step.url_template, &vars);
        if let Err(err) = is_host_allowed(&step_url, allow) {
            return fallback(&spec.provider_id, format!("step_{idx}_allowlist={err}"));
        }
        let headers = step
            .headers
            .iter()
            .map(|(k, v)| (k.clone(), render_template(v, &vars)))
            .collect();
        let body = step.body_template.as_ref().map(|b| render_template(b, &vars));

        let req = HttpRequest {
            method: step.method.clone(),
            url: step_url.clone(),
            headers,
            body,
            timeout_ms: step.timeout_ms,
            allow_redirects: true,
            proxy_url: ctx.proxy_url.clone(),
            task_id: ctx.task_id.clone(),
            route_key: ctx.route_key.clone(),
        };
        let resp = match http.execute(&req) {
            Ok(r) => r,
            Err(err) => return fallback(&spec.provider_id, format!("step_{idx}_http={err}")),
        };
        if resp.status == 404 || resp.status == 410 {
            return PluginOutcome::NotFound {
                provider: spec.provider_id.clone(),
                message: format!("{} returned HTTP {}", spec.provider_id, resp.status),
            };
        }
        if resp.status == 429 {
            return PluginOutcome::RateLimited {
                provider: spec.provider_id.clone(),
                retry_after_secs: resp.header("retry-after").and_then(|v| v.parse().ok()),
                message: format!("{} rate limited (HTTP 429)", spec.provider_id),
            };
        }
        match classify_challenge(&resp) {
            ChallengeVerdict::Clear => {}
            ChallengeVerdict::CloudflareTurnstile { site_key } => {
                return PluginOutcome::NeedsCaptcha {
                    provider: spec.provider_id.clone(),
                    kind: "turnstile".into(),
                    page_url: resp.url,
                    site_key,
                    reason: "cloudflare_turnstile".into(),
                };
            }
            ChallengeVerdict::CloudflareInterstitial => {
                return PluginOutcome::NeedsCaptcha {
                    provider: spec.provider_id.clone(),
                    kind: "browser_session".into(),
                    page_url: resp.url,
                    site_key: None,
                    reason: "cloudflare_interstitial".into(),
                };
            }
            ChallengeVerdict::GenericBotChallenge { reason } => {
                return PluginOutcome::NeedsCaptcha {
                    provider: spec.provider_id.clone(),
                    kind: "browser_session".into(),
                    page_url: resp.url,
                    site_key: None,
                    reason,
                };
            }
        }
        if !(200..300).contains(&resp.status) {
            return fallback(&spec.provider_id, format!("step_{idx}_status={}", resp.status));
        }

        let json_cache: Option<serde_json::Value> = if step
            .extract
            .values()
            .any(|r| matches!(r, ExtractRule::JsonPointer { .. }))
        {
            serde_json::from_str(&resp.body).ok()
        } else {
            None
        };
        let html_cache: Option<Html> = if step
            .extract
            .values()
            .any(|r| matches!(r, ExtractRule::CssAttr { .. } | ExtractRule::CssText { .. }))
        {
            Some(Html::parse_document(&resp.body))
        } else {
            None
        };

        for (var_name, rule) in &step.extract {
            let extracted: Option<String> = match rule {
                ExtractRule::JsonPointer { pointer, .. } => json_cache
                    .as_ref()
                    .and_then(|j| j.pointer(pointer))
                    .and_then(|v| match v {
                        serde_json::Value::String(s) => Some(s.clone()),
                        serde_json::Value::Number(n) => Some(n.to_string()),
                        serde_json::Value::Bool(b) => Some(b.to_string()),
                        _ => None,
                    }),
                ExtractRule::CssAttr { selector, attr, .. } => Selector::parse(selector)
                    .ok()
                    .and_then(|sel| html_cache.as_ref()?.select(&sel).next())
                    .and_then(|el| el.value().attr(attr).map(|s| s.to_string())),
                ExtractRule::CssText { selector, .. } => Selector::parse(selector)
                    .ok()
                    .and_then(|sel| html_cache.as_ref()?.select(&sel).next())
                    .map(|el| el.text().collect::<String>().trim().to_string())
                    .filter(|s| !s.is_empty()),
                ExtractRule::Regex { pattern, group, .. } => Regex::new(pattern)
                    .ok()
                    .and_then(|r| r.captures(&resp.body))
                    .and_then(|c| c.get(*group))
                    .map(|m| m.as_str().to_string()),
                ExtractRule::Header { name, .. } => resp.header(name).map(|s| s.to_string()),
            };
            let is_optional = matches!(
                rule,
                ExtractRule::JsonPointer { optional: true, .. }
                    | ExtractRule::CssAttr { optional: true, .. }
                    | ExtractRule::CssText { optional: true, .. }
                    | ExtractRule::Regex { optional: true, .. }
                    | ExtractRule::Header { optional: true, .. }
            );
            match extracted {
                Some(val) => {
                    vars.insert(var_name.clone(), val);
                }
                None if is_optional => {}
                None => {
                    return fallback(&spec.provider_id, format!("step_{idx}_missing_var={var_name}"));
                }
            }
        }
    }

    let direct_url = render_template(&spec.direct_url_template, &vars);
    let filename = render_template(&spec.filename_template, &vars);
    let size = spec
        .size_var
        .as_ref()
        .and_then(|k| vars.get(k))
        .and_then(|v| v.parse::<u64>().ok());
    let headers = spec
        .download_headers
        .iter()
        .map(|(k, v)| (k.clone(), render_template(v, &vars)))
        .collect();

    PluginOutcome::Items {
        items: vec![PluginItem {
            provider: spec.provider_id.clone(),
            source_url: trimmed.to_string(),
            direct_url: Some(direct_url),
            filename,
            size,
            headers,
            accept_ranges: spec.accept_ranges,
            item_id: vars.get("id").cloned(),
            relative_path: None,
            metadata: BTreeMap::new(),
        }],
    }
}
