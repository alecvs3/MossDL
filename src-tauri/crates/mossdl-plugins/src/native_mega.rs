//! Pure-Rust native MEGA (`mega.nz`) and Transfer.it (`transfer.it`) resolver.
//!
//! Speaks MEGA's `g.api.mega.co.nz/cs` JSON API and decrypts MEGA `at` / `a`
//! node attributes with AES-128-CBC (zero IV) using the workspace `aes`/`cbc` crates.

use crate::http::{HttpRequest, PluginHttpClient};
use crate::{PluginItem, PluginOutcome, ResolveContext, FALLBACK_PREFIX};
use aes::cipher::{block_padding::NoPadding, BlockDecryptMut, KeyIvInit};
use base64::Engine as _;
use regex::Regex;
use serde_json::{json, Value};
use std::collections::BTreeMap;

type Aes128CbcDec = cbc::Decryptor<aes::Aes128>;

fn fallback(provider: &str, detail: impl std::fmt::Display) -> PluginOutcome {
    PluginOutcome::FallbackToPython {
        provider: provider.to_string(),
        reason: format!("{FALLBACK_PREFIX} provider={provider} {detail}"),
    }
}

fn mega_b64_decode(s: &str) -> Result<Vec<u8>, String> {
    let clean = s.trim().replace('-', "+").replace('_', "/");
    let pad = (4 - (clean.len() % 4)) % 4;
    let padded = format!("{clean}{}", "=".repeat(pad));
    base64::engine::general_purpose::STANDARD
        .decode(padded)
        .map_err(|e| format!("mega_b64_decode: {e}"))
}

/// Derive 16-byte AES key from MEGA's 32-byte file key (XOR first 16 bytes with last 16 bytes).
fn derive_mega_file_key(raw_key: &[u8]) -> Option<[u8; 16]> {
    if raw_key.len() == 16 {
        let mut out = [0u8; 16];
        out.copy_from_slice(raw_key);
        return Some(out);
    }
    if raw_key.len() >= 32 {
        let mut out = [0u8; 16];
        for i in 0..16 {
            out[i] = raw_key[i] ^ raw_key[i + 16];
        }
        return Some(out);
    }
    None
}

/// Decrypt MEGA `MEGA{...}` JSON attribute blob using AES-128-CBC with zero IV.
pub fn decrypt_mega_attrs(attr_b64: &str, key_16: &[u8; 16]) -> Option<Value> {
    let mut buf = mega_b64_decode(attr_b64).ok()?;
    if buf.is_empty() || buf.len() % 16 != 0 {
        return None;
    }
    let iv = [0u8; 16];
    let pt = Aes128CbcDec::new(key_16.into(), &iv.into())
        .decrypt_padded_mut::<NoPadding>(&mut buf)
        .ok()?;
    let trimmed = pt.iter().copied().take_while(|&b| b != 0).collect::<Vec<u8>>();
    let text = String::from_utf8_lossy(&trimmed);
    let json_str = text.strip_prefix("MEGA")?;
    serde_json::from_str(json_str).ok()
}

fn mega_api_post(
    url: &str,
    payload: &Value,
    ctx: &ResolveContext,
    http: &dyn PluginHttpClient,
) -> Result<Value, String> {
    let mut headers = BTreeMap::new();
    headers.insert("Content-Type".into(), "application/json".into());
    headers.insert("Accept".into(), "application/json".into());
    let req = HttpRequest {
        method: "POST".into(),
        url: url.to_string(),
        headers,
        body: Some(payload.to_string()),
        timeout_ms: 20_000,
        allow_redirects: true,
        proxy_url: ctx.proxy_url.clone(),
        task_id: ctx.task_id.clone(),
        route_key: ctx.route_key.clone(),
    };
    let resp = http.execute(&req)?;
    if !(200..300).contains(&resp.status) {
        return Err(format!("mega_api_http_{}", resp.status));
    }
    serde_json::from_str(&resp.body).map_err(|e| format!("mega_api_json: {e}"))
}

/// Resolve `https://mega.nz/file/<handle>#<key>` (and legacy `/#!<handle>!<key>`).
pub fn resolve_mega(raw_url: &str, ctx: &ResolveContext, http: &dyn PluginHttpClient) -> PluginOutcome {
    let re = Regex::new(r"mega\.(?:nz|co\.nz)/(?:file/|#!)([A-Za-z0-9_-]+)[#!]([A-Za-z0-9_-]+)").unwrap();
    let Some(caps) = re.captures(raw_url.trim()) else {
        return fallback("mega", "unsupported_or_folder_url");
    };
    let handle = &caps[1];
    let key_str = &caps[2];
    let Ok(raw_key) = mega_b64_decode(key_str) else {
        return fallback("mega", "invalid_key_b64");
    };
    let Some(aes_key) = derive_mega_file_key(&raw_key) else {
        return fallback("mega", "invalid_key_len");
    };

    let body = json!([{ "a": "g", "g": 1, "p": handle }]);
    let val = match mega_api_post("https://g.api.mega.co.nz/cs?id=1", &body, ctx, http) {
        Ok(v) => v,
        Err(e) => return fallback("mega", e),
    };
    let Some(first) = val.as_array().and_then(|a| a.first()) else {
        return fallback("mega", "empty_api_response");
    };
    if let Some(code) = first.as_i64() {
        if code == -9 || code == -16 {
            return PluginOutcome::NotFound {
                provider: "mega".into(),
                message: format!("MEGA file not found (error {code})"),
            };
        }
        return fallback("mega", format!("mega_err_{code}"));
    }

    let direct_url = first.get("g").and_then(|v| v.as_str()).map(String::from);
    let size = first.get("s").and_then(|v| v.as_u64());
    let filename = first
        .get("at")
        .and_then(|v| v.as_str())
        .and_then(|at| decrypt_mega_attrs(at, &aes_key))
        .and_then(|obj| obj.get("n").and_then(|n| n.as_str()).map(String::from))
        .unwrap_or_else(|| format!("{handle}.bin"));

    let mut meta = BTreeMap::new();
    meta.insert("mega_key".into(), json!(key_str));
    meta.insert("encrypted_stream".into(), json!(true));

    PluginOutcome::Items {
        items: vec![PluginItem {
            provider: "mega".into(),
            source_url: raw_url.trim().to_string(),
            direct_url,
            filename,
            size,
            headers: BTreeMap::new(),
            accept_ranges: true,
            item_id: Some(handle.to_string()),
            relative_path: None,
            metadata: meta,
        }],
    }
}

/// Resolve `https://transfer.it/t/<code>` (MEGA Transfer.it public transfer shares).
pub fn resolve_transferit(raw_url: &str, ctx: &ResolveContext, http: &dyn PluginHttpClient) -> PluginOutcome {
    let re = Regex::new(r"transfer\.it/t/([A-Za-z0-9_-]+)").unwrap();
    let Some(caps) = re.captures(raw_url.trim()) else {
        return fallback("transfer.it", "unsupported_url");
    };
    let code = &caps[1];

    // Step 1: Transfer summary (`xi`)
    let info = match mega_api_post(
        "https://g.api.mega.co.nz/cs?id=1",
        &json!([{ "a": "xi", "x": code }]),
        ctx,
        http,
    ) {
        Ok(v) => v,
        Err(e) => return fallback("transfer.it", format!("xi:{e}")),
    };
    let title_name = info
        .as_array()
        .and_then(|a| a.first())
        .and_then(|o| o.get("t"))
        .and_then(|t| t.as_str())
        .and_then(|b| mega_b64_decode(b).ok())
        .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
        .filter(|s| !s.is_empty());

    // Step 2: File tree (`f`)
    let tree = match mega_api_post(
        &format!("https://g.api.mega.co.nz/cs?id=2&x={code}"),
        &json!([{ "a": "f", "c": 1, "r": 1, "xnc": 1 }]),
        ctx,
        http,
    ) {
        Ok(v) => v,
        Err(e) => return fallback("transfer.it", format!("f:{e}")),
    };
    let nodes = tree
        .as_array()
        .and_then(|a| a.first())
        .and_then(|o| o.get("f"))
        .and_then(|f| f.as_array())
        .cloned()
        .unwrap_or_default();

    let file_node = nodes
        .iter()
        .find(|n| n.get("t").and_then(|t| t.as_i64()) == Some(0))
        .or_else(|| nodes.first());

    let Some(node) = file_node else {
        return PluginOutcome::NotFound {
            provider: "transfer.it".into(),
            message: "Transfer.it share has no files".into(),
        };
    };
    let node_handle = node.get("h").and_then(|h| h.as_str()).unwrap_or(code);
    let node_size = node.get("s").and_then(|s| s.as_u64());

    // Step 3: Download URL (`g`)
    let dl = match mega_api_post(
        &format!("https://g.api.mega.co.nz/cs?id=3&x={code}"),
        &json!([{ "a": "g", "g": 1, "n": node_handle }]),
        ctx,
        http,
    ) {
        Ok(v) => v,
        Err(e) => return fallback("transfer.it", format!("g:{e}")),
    };
    let dl_obj = dl.as_array().and_then(|a| a.first());
    let direct_url = dl_obj
        .and_then(|o| o.get("g"))
        .and_then(|g| g.as_str())
        .map(String::from);
    let size = dl_obj
        .and_then(|o| o.get("s"))
        .and_then(|s| s.as_u64())
        .or(node_size);
    let filename = title_name.unwrap_or_else(|| format!("{code}.bin"));

    PluginOutcome::Items {
        items: vec![PluginItem {
            provider: "transfer.it".into(),
            source_url: raw_url.trim().to_string(),
            direct_url,
            filename,
            size,
            headers: BTreeMap::new(),
            accept_ranges: true,
            item_id: Some(node_handle.to_string()),
            relative_path: None,
            metadata: BTreeMap::new(),
        }],
    }
}
