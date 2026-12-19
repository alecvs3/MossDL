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
