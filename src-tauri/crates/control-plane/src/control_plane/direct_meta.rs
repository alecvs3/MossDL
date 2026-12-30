use serde::{Deserialize, Serialize};
use serde_json::json;
use std::path::Path;
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DirectProbeMeta {
    pub final_url: String,
    pub filename: String,
    pub size: Option<u64>,
    pub accept_ranges: bool,
    pub content_type: Option<String>,
}

#[allow(dead_code)] // Shared with the probe-only transfer-core side.
pub fn build_transfer_core_download_params(
    task_id: &str,
    meta: &DirectProbeMeta,
    destination_dir: &Path,
) -> serde_json::Value {
    json!({
        "url": meta.final_url,
        "root": destination_dir.to_string_lossy(),
        "relative_path": meta.filename,
        "headers": {},
        "size": meta.size,
        "known_size": meta.size,
        "known_accept_ranges": meta.accept_ranges,
        "transfer_id": task_id,
    })
}

#[allow(dead_code)]
pub(super) fn percent_decode(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let Ok(hex) = std::str::from_utf8(&bytes[i + 1..i + 3]) {
                if let Ok(val) = u8::from_str_radix(hex, 16) {
                    out.push(val);
                    i += 3;
                    continue;
                }
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

#[allow(dead_code)]
pub(super) fn sanitize_filename(raw: &str) -> String {
    let base = raw.rsplit(['/', '\\']).next().unwrap_or(raw).trim();
    base.chars()
        .map(|c| if matches!(c, '<' | '>' | ':' | '"' | '|' | '?' | '*') || c.is_control() { '_' } else { c })
        .collect::<String>()
        .trim_matches('.')
        .to_string()
}
