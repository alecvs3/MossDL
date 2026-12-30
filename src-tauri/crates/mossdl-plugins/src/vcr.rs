//! Offline VCR cassette loader and replay `PluginHttpClient`.
//!
//! Directly consumes `tests/canary/vcr/cassettes/*.vcr.json` so every migrated Rust
//! plugin can be tested deterministically against recorded live HTTP traffic with zero network.

use crate::http::{HttpRequest, HttpResponse, PluginHttpClient};
use base64::Engine as _;
use serde::Deserialize;
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::Mutex;

#[derive(Debug, Clone, Deserialize)]
pub struct VcrCassette {
    pub schema_version: u32,
    pub plugin_id: String,
    pub operation: String,
    pub input_url: String,
    #[serde(default)]
    pub match_urls: Vec<String>,
    #[serde(default)]
    pub interactions: Vec<VcrInteraction>,
    #[serde(default)]
    pub expected: serde_json::Value,
}

#[derive(Debug, Clone, Deserialize)]
pub struct VcrInteraction {
    pub request: VcrRequest,
    pub response: VcrResponse,
}

#[derive(Debug, Clone, Deserialize)]
pub struct VcrRequest {
    pub method: String,
    pub url: String,
    #[serde(default)]
    pub body_contains: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct VcrResponse {
    pub status: u16,
    pub url: String,
    #[serde(default)]
    pub headers: BTreeMap<String, String>,
    #[serde(default)]
    pub body_text: Option<String>,
    #[serde(default)]
    pub body_b64: Option<String>,
}

impl VcrCassette {
    pub fn load(path: &Path) -> Result<Self, String> {
        let raw = std::fs::read_to_string(path)
            .map_err(|e| format!("failed to read cassette '{}': {e}", path.display()))?;
        serde_json::from_str(&raw)
            .map_err(|e| format!("invalid cassette JSON '{}': {e}", path.display()))
    }
}

/// Deterministic offline HTTP client replaying recorded `VcrInteraction`s in order.
pub struct VcrHttpClient {
    interactions: Vec<VcrInteraction>,
    used: Mutex<Vec<bool>>,
}

impl VcrHttpClient {
    pub fn from_cassette(cassette: &VcrCassette) -> Self {
        let len = cassette.interactions.len();
        Self {
            interactions: cassette.interactions.clone(),
            used: Mutex::new(vec![false; len]),
        }
    }

    fn decode_body(resp: &VcrResponse) -> Result<String, String> {
        if let Some(ref text) = resp.body_text {
            return Ok(text.clone());
        }
        if let Some(ref b64) = resp.body_b64 {
            let bytes = base64::engine::general_purpose::STANDARD
                .decode(b64)
                .map_err(|e| format!("cassette body_b64 decode failed: {e}"))?;
            return Ok(String::from_utf8_lossy(&bytes).into_owned());
        }
        Ok(String::new())
    }
}

impl PluginHttpClient for VcrHttpClient {
    fn is_offline_replay(&self) -> bool {
        true
    }

    fn execute(&self, req: &HttpRequest) -> Result<HttpResponse, String> {
        let mut used = self.used.lock().unwrap_or_else(|e| e.into_inner());
        let req_method = req.method.to_ascii_uppercase();

        // First pass: exact unused method + URL match (and optional body_contains).
        for (idx, inter) in self.interactions.iter().enumerate() {
            if used[idx] {
                continue;
            }
            if inter.request.method.eq_ignore_ascii_case(&req_method)
                && inter.request.url == req.url
            {
                if let Some(ref needle) = inter.request.body_contains {
                    let body = req.body.as_deref().unwrap_or("");
                    if !body.contains(needle) {
                        continue;
                    }
                }
                used[idx] = true;
                return Ok(HttpResponse {
                    status: inter.response.status,
                    url: inter.response.url.clone(),
                    headers: inter
                        .response
                        .headers
                        .iter()
                        .map(|(k, v)| (k.to_ascii_lowercase(), v.clone()))
                        .collect(),
                    body: Self::decode_body(&inter.response)?,
                });
            }
        }

        // Second pass: match by method + URL base (ignoring volatile query params like `?id=` or `?token=`).
        let req_base = req.url.split('?').next().unwrap_or(&req.url);
        for (idx, inter) in self.interactions.iter().enumerate() {
            if used[idx] {
                continue;
            }
            let inter_base = inter.request.url.split('?').next().unwrap_or(&inter.request.url);
            if inter.request.method.eq_ignore_ascii_case(&req_method) && inter_base == req_base {
                used[idx] = true;
                return Ok(HttpResponse {
                    status: inter.response.status,
                    url: inter.response.url.clone(),
                    headers: inter
                        .response
                        .headers
                        .iter()
                        .map(|(k, v)| (k.to_ascii_lowercase(), v.clone()))
                        .collect(),
                    body: Self::decode_body(&inter.response)?,
                });
            }
        }

        // Third pass: allow re-matching an already-used identical GET interaction (idempotent reads).
        for inter in &self.interactions {
            if inter.request.method.eq_ignore_ascii_case(&req_method)
                && inter.request.url == req.url
            {
                return Ok(HttpResponse {
                    status: inter.response.status,
                    url: inter.response.url.clone(),
                    headers: inter
                        .response
                        .headers
                        .iter()
                        .map(|(k, v)| (k.to_ascii_lowercase(), v.clone()))
                        .collect(),
                    body: Self::decode_body(&inter.response)?,
                });
            }
        }

        Err(format!(
            "[VCR_MISS] no recorded interaction for {} {}",
            req_method, req.url
        ))
    }
}
