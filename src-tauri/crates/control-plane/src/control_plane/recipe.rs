//! Lightweight declarative JSON recipe runner for zero-auth public providers.
//! Wired into `control_plane/mod.rs` and `router.rs` at Gate 3 (`pub mod recipe;`).
#![allow(dead_code)]

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::time::Duration;
use url::Url;

pub const FALLBACK_PREFIX: &str = "[RUST_RECIPE_FALLBACK_PYTHON]";
const DEFAULT_USER_AGENT: &str = "MossDL/1.0 (rust-recipe)";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ResolvedRecipeItem {
    pub provider: String, pub source_url: String, pub direct_url: String, pub filename: String,
    pub size: Option<u64>, pub accept_ranges: bool, pub headers: HashMap<String, String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub enum RecipeOutcome {
    Resolved(Vec<ResolvedRecipeItem>),
    FallbackToPython { provider: String, reason: String },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SegmentRule { Literal(&'static str), OneOf(&'static [&'static str]), Capture(&'static str), CaptureRest(&'static str) }

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HttpMethod { Get, Post }

#[derive(Debug, Clone)]
pub struct ApiStep {
    pub method: HttpMethod, pub url_template: String, pub headers: Vec<(String, String)>,
    pub body_template: Option<String>, pub timeout_ms: u64,
    pub filename_pointer: Option<String>, pub size_pointer: Option<String>, pub direct_url_pointer: Option<String>,
}

#[derive(Debug, Clone)]
pub struct RustRecipe {
    pub provider_id: &'static str, pub schemes: &'static [&'static str], pub hosts: &'static [&'static str],
    pub segments: &'static [SegmentRule], pub api: Option<ApiStep>,
    pub direct_url_template: String, pub filename_template: String,
    pub accept_ranges: bool, pub download_headers: Vec<(String, String)>,
}

/// Built-in declarative recipes for stable, zero-auth public file patterns.
pub fn builtin_recipes() -> Vec<RustRecipe> {
    vec![
        RustRecipe {
            provider_id: "pixeldrain",
            schemes: &["https", "http"],
            hosts: &["pixeldrain.com", "www.pixeldrain.com"],
            segments: &[SegmentRule::Literal("u"), SegmentRule::Capture("id")],
            api: Some(ApiStep {
                method: HttpMethod::Get,
                url_template: "https://pixeldrain.com/api/file/{id}/info".into(),
                headers: vec![("Accept".into(), "application/json".into())],
                body_template: None, timeout_ms: 10_000,
                filename_pointer: Some("/name".into()), size_pointer: Some("/size".into()), direct_url_pointer: None,
            }),
            direct_url_template: "https://pixeldrain.com/api/file/{id}?download".into(),
            filename_template: "{id}".into(), accept_ranges: true, download_headers: vec![],
        },
        RustRecipe {
            provider_id: "catbox",
            schemes: &["https", "http"],
            hosts: &["files.catbox.moe"],
            segments: &[SegmentRule::Capture("filename")],
            api: None,
            direct_url_template: "{source_url}".into(),
            filename_template: "{filename}".into(), accept_ranges: true, download_headers: vec![],
        },
        RustRecipe {
            provider_id: "huggingface",
            schemes: &["https", "http"],
            hosts: &["huggingface.co", "www.huggingface.co", "hf.co", "www.hf.co"],
            segments: &[
                SegmentRule::Capture("org"), SegmentRule::Capture("repo"),
                SegmentRule::OneOf(&["blob", "resolve"]), SegmentRule::Capture("rev"), SegmentRule::CaptureRest("path"),
            ],
            api: None,
            direct_url_template: "https://huggingface.co/{org}/{repo}/resolve/{rev}/{path}?download=true".into(),
            filename_template: "{basename}".into(), accept_ranges: true, download_headers: vec![],
        },
    ]
}

fn fallback(provider: &str, detail: impl std::fmt::Display) -> RecipeOutcome {
    RecipeOutcome::FallbackToPython {
        provider: provider.to_string(),
        reason: format!("{FALLBACK_PREFIX} provider={provider} {detail}"),
    }
}

fn match_url(recipe: &RustRecipe, raw_url: &str) -> Result<HashMap<String, String>, String> {
    let trimmed = raw_url.trim();
    let parsed = Url::parse(trimmed).map_err(|e| format!("invalid url: {e}"))?;
    if !recipe.schemes.iter().any(|&s| s.eq_ignore_ascii_case(parsed.scheme())) {
        return Err(format!("unsupported scheme '{}'", parsed.scheme()));
    }
    let host = parsed.host_str().ok_or_else(|| "missing host".to_string())?;
    if !recipe.hosts.iter().any(|&h| h.eq_ignore_ascii_case(host)) {
        return Err(format!("unsupported host '{host}'"));
    }
    let segs: Vec<&str> = parsed.path_segments().map(|it| it.filter(|s| !s.is_empty()).collect()).unwrap_or_default();
    let (mut caps, mut idx) = (HashMap::new(), 0usize);
    for rule in recipe.segments {
        match *rule {
            SegmentRule::Literal(lit) if segs.get(idx).copied() == Some(lit) => idx += 1,
            SegmentRule::Literal(lit) => return Err(format!("expected segment '/{lit}' at {idx}")),
            SegmentRule::OneOf(opts) => match segs.get(idx).copied() {
                Some(seg) if opts.contains(&seg) => idx += 1,
                Some(seg) => return Err(format!("unsupported path variant '/{seg}'")),
                None => return Err(format!("missing segment at {idx}")),
            },
            SegmentRule::Capture(name) => match segs.get(idx).copied() {
                Some(seg) if seg != "." && seg != ".." => { caps.insert(name.into(), seg.into()); idx += 1; }
                Some(seg) => return Err(format!("unsafe path segment '{seg}'")),
                None => return Err(format!("missing capture '{name}'")),
            },
            SegmentRule::CaptureRest(name) => {
                if idx >= segs.len() { return Err(format!("missing trailing path for '{name}'")); }
                let rest = &segs[idx..];
                if rest.iter().any(|&s| s == "." || s == "..") { return Err("unsafe path traversal".into()); }
                caps.insert(name.into(), rest.join("/"));
                if let Some(&last) = rest.last() { caps.insert("basename".into(), last.into()); }
                idx = segs.len();
            }
        }
    }
    if idx != segs.len() { return Err(format!("unexpected trailing segments ({} > {idx})", segs.len())); }
    caps.insert("source_url".into(), trimmed.into());
    if !caps.contains_key("basename") {
        if let Some(&last) = segs.last() { caps.insert("basename".into(), last.into()); }
    }
    Ok(caps)
}

fn interpolate(template: &str, caps: &HashMap<String, String>) -> String {
    caps.iter().fold(template.to_string(), |acc, (k, v)| acc.replace(&format!("{{{k}}}"), v))
}

fn sanitize_filename(raw: &str) -> Option<String> {
    let base = raw.trim().rsplit(['/', '\\']).next()?.trim();
    (!base.is_empty() && base != "." && base != "..").then(|| base.to_string())
}

fn extract_u64(val: &Value, pointer: &str) -> Option<u64> {
    let node = val.pointer(pointer)?;
    node.as_u64().or_else(|| node.as_str().and_then(|s| s.trim().parse::<u64>().ok()))
}

/// Execute a single declarative `RustRecipe` against `url`.
pub async fn execute_recipe(client: &reqwest::Client, recipe: &RustRecipe, url: &str) -> RecipeOutcome {
    let provider = recipe.provider_id;
    let caps = match match_url(recipe, url) { Ok(c) => c, Err(e) => return fallback(provider, e) };
    let (mut api_name, mut api_size, mut api_direct) = (None, None, None);
    if let Some(api) = &recipe.api {
        let api_url = interpolate(&api.url_template, &caps);
        let mut req = match api.method { HttpMethod::Get => client.get(&api_url), HttpMethod::Post => client.post(&api_url) }
            .header("User-Agent", DEFAULT_USER_AGENT)
            .timeout(Duration::from_millis(api.timeout_ms.max(500)));
        for (k, v) in &api.headers { req = req.header(k.as_str(), interpolate(v, &caps)); }
        if let Some(body) = &api.body_template { req = req.body(interpolate(body, &caps)); }
        let resp = match req.send().await { Ok(r) => r, Err(e) => return fallback(provider, format!("http failed: {e}")) };
        if !resp.status().is_success() { return fallback(provider, format!("non-2xx status {}", resp.status().as_u16())); }
        let bytes = match resp.bytes().await { Ok(b) => b, Err(e) => return fallback(provider, format!("body read: {e}")) };
        let json: Value = match serde_json::from_slice(&bytes) { Ok(v) => v, Err(e) => return fallback(provider, format!("json parse: {e}")) };
        if let Some(ptr) = &api.filename_pointer {
            let Some(n) = json.pointer(ptr).and_then(Value::as_str).and_then(sanitize_filename) else {
                return fallback(provider, format!("missing required json field '{ptr}'"));
            };
            api_name = Some(n);
        }
        if let Some(ptr) = &api.size_pointer { api_size = extract_u64(&json, ptr); }
        if let Some(ptr) = &api.direct_url_pointer {
            let Some(u) = json.pointer(ptr).and_then(Value::as_str).filter(|s| !s.trim().is_empty()) else {
                return fallback(provider, format!("missing required json field '{ptr}'"));
            };
            api_direct = Some(u.trim().to_string());
        }
    }
    let direct_url = api_direct.unwrap_or_else(|| interpolate(&recipe.direct_url_template, &caps));
    if direct_url.trim().is_empty() { return fallback(provider, "empty direct_url"); }
    let raw_name = api_name.unwrap_or_else(|| interpolate(&recipe.filename_template, &caps));
    let Some(filename) = sanitize_filename(&raw_name) else { return fallback(provider, "invalid filename"); };
    let headers = recipe.download_headers.iter().map(|(k, v)| (k.clone(), interpolate(v, &caps))).collect();
    RecipeOutcome::Resolved(vec![ResolvedRecipeItem {
        provider: provider.into(), source_url: url.trim().into(), direct_url, filename,
        size: api_size, accept_ranges: recipe.accept_ranges, headers,
    }])
}

/// Attempt zero-Python resolution using the built-in Rust recipe registry.
pub async fn try_resolve_recipe(client: &reqwest::Client, provider_id: &str, url: &str) -> RecipeOutcome {
    let pid = provider_id.trim().to_ascii_lowercase();
    let Some(recipe) = builtin_recipes().into_iter().find(|r| r.provider_id == pid) else {
        return fallback(&pid, "no built-in rust recipe");
    };
    execute_recipe(client, &recipe, url).await
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    async fn spawn_mock_server() -> u16 {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        tokio::spawn(async move {
            while let Ok((mut sock, _)) = listener.accept().await {
                tokio::spawn(async move {
                    let mut buf = [0u8; 2048];
                    let n = sock.read(&mut buf).await.unwrap_or(0);
                    let path = String::from_utf8_lossy(&buf[..n]).lines().next()
                        .and_then(|l| l.split_whitespace().nth(1)).unwrap_or("/").to_string();
                    let (status, body) = match path.as_str() {
                        "/api/file/abc123/info" => ("200 OK", r#"{"id":"abc123","name":"archive.zip","size":1048576}"#),
                        "/api/file/forbid/info" => ("403 Forbidden", r#"{"success":false}"#),
                        "/api/file/err500/info" => ("500 Internal Server Error", "boom"),
                        "/api/file/badjson/info" => ("200 OK", "not-json"),
                        "/api/file/noname/info" => ("200 OK", r#"{"size":42}"#),
                        _ => ("404 Not Found", "{}"),
                    };
                    let resp = format!("HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
                    let _ = sock.write_all(resp.as_bytes()).await;
                });
            }
        });
        port
    }

    #[tokio::test]
    async fn pixeldrain_resolves_and_falls_back_on_errors() {
        let port = spawn_mock_server().await;
        let client = reqwest::Client::new();
        let mut recipe = builtin_recipes().into_iter().find(|r| r.provider_id == "pixeldrain").unwrap();
        recipe.api.as_mut().unwrap().url_template = format!("http://127.0.0.1:{port}/api/file/{{id}}/info");
        assert_eq!(execute_recipe(&client, &recipe, "https://pixeldrain.com/u/abc123").await,
            RecipeOutcome::Resolved(vec![ResolvedRecipeItem {
                provider: "pixeldrain".into(), source_url: "https://pixeldrain.com/u/abc123".into(),
                direct_url: "https://pixeldrain.com/api/file/abc123?download".into(),
                filename: "archive.zip".into(), size: Some(1_048_576), accept_ranges: true, headers: HashMap::new(),
            }]));
        for url in ["https://pixeldrain.com/l/album1", "https://pixeldrain.com/u/forbid", "https://pixeldrain.com/u/..",
                    "https://pixeldrain.com/u/err500", "https://pixeldrain.com/u/badjson", "https://pixeldrain.com/u/noname"] {
            assert!(matches!(execute_recipe(&client, &recipe, url).await,
                RecipeOutcome::FallbackToPython { ref provider, ref reason } if provider == "pixeldrain" && reason.starts_with(FALLBACK_PREFIX)));
        }
    }

    #[tokio::test]
    async fn catbox_and_huggingface_recipes_and_fallbacks() {
        let client = reqwest::Client::new();
        assert_eq!(try_resolve_recipe(&client, "catbox", "https://files.catbox.moe/sample.png").await,
            RecipeOutcome::Resolved(vec![ResolvedRecipeItem {
                provider: "catbox".into(), source_url: "https://files.catbox.moe/sample.png".into(),
                direct_url: "https://files.catbox.moe/sample.png".into(),
                filename: "sample.png".into(), size: None, accept_ranges: true, headers: HashMap::new(),
            }]));
        for hf_url in [
            "https://huggingface.co/org/repo/blob/main/dir/model.safetensors",
            "https://hf.co/org/repo/resolve/main/dir/model.safetensors",
        ] {
            assert_eq!(try_resolve_recipe(&client, "huggingface", hf_url).await,
                RecipeOutcome::Resolved(vec![ResolvedRecipeItem {
                    provider: "huggingface".into(), source_url: hf_url.into(),
                    direct_url: "https://huggingface.co/org/repo/resolve/main/dir/model.safetensors?download=true".into(),
                    filename: "model.safetensors".into(), size: None, accept_ranges: true, headers: HashMap::new(),
                }]));
        }
        for (p, u) in [("catbox", "https://catbox.moe/c/album1"), ("huggingface", "https://huggingface.co/org/repo/tree/main"),
                       ("huggingface", "https://huggingface.co/org/repo"), ("huggingface", "https://huggingface.co/datasets/org/repo/blob/main/a.parquet"),
                       ("mega", "https://mega.nz/file/abc#key")] {
            assert!(matches!(try_resolve_recipe(&client, p, u).await,
                RecipeOutcome::FallbackToPython { ref reason, .. } if reason.starts_with(FALLBACK_PREFIX)));
        }
    }
}
