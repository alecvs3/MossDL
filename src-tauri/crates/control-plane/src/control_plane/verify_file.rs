//! Checking a downloaded file, as `engine/reliability.py::verify_file` does it.

use super::store::RustTaskStore;
use md5::Md5;
use rusqlite::params;
use serde_json::{json, Value};
use sha1::Sha1;
use sha2::{Digest, Sha224, Sha256, Sha384, Sha512};
use std::io::Read;
use std::path::Path;

/// `None` when the sum is of a kind only Python works out.
pub fn verify_download(store: &RustTaskStore, params: &Value) -> Result<Option<Value>, String> {
    let algorithm = params["algorithm"].as_str().unwrap_or("sha256");
    let path = params["path"].as_str().ok_or("path is required")?;
    let task_id = params["task_id"].as_str().filter(|id| !id.is_empty());
    let task = task_id.map(|id| store.get_task(id)).transpose()?.flatten();
    let known = task.as_ref().map_or(Value::Null, |t| t["integrity"].clone());
    let expected_size = params["expected_size"].as_i64().or_else(|| known["expected_size"].as_i64());
    let expected_sum = params["expected_checksum"].as_str().filter(|s| !s.is_empty());
    let mut report = json!({
        "path": path, "state": "corrupt", "expected_size": expected_size, "observed_size": null,
        "checksum_algorithm": null, "expected_checksum": params["expected_checksum"], "observed_checksum": null,
        "content_type": null, "etag": null, "last_modified": null, "reason": "output file is missing", "metadata": {},
    });
    let target = Path::new(path);
    if target.is_file() {
        let size = std::fs::metadata(target).map_err(|e| e.to_string())?.len() as i64;
        let Some((sum, head)) = hash(target, algorithm)? else { return Ok(None) };
        let content_type = params["content_type"].as_str().unwrap_or("").to_lowercase();
        let suffix = target.extension().map(|e| e.to_string_lossy().to_lowercase()).unwrap_or_default();
        let says_html = content_type.starts_with("text/html");
        let is_page = !matches!(suffix.as_str(), "html" | "htm" | "xhtml")
            && (says_html || !content_type.starts_with("text/"))
            && has_html_prefix(&head);
        let (state, reason) = if expected_size.is_some_and(|expected| expected != size) {
            ("corrupt", Some("observed size does not match expected size"))
        } else if expected_sum.is_some_and(|expected| !expected.eq_ignore_ascii_case(&sum)) {
            ("corrupt", Some("checksum mismatch"))
        } else if is_page {
            ("provider_rejected", Some(if says_html { "provider returned HTML instead of a file" }
                else { "provider returned an HTML error page instead of a file" }))
        } else if expected_sum.is_some() {
            ("verified", None)
        } else if expected_size.is_some() {
            // The length alone proves nothing about the content.
            ("size_verified", Some("length matched; no checksum published by the provider"))
        } else {
            ("unverifiable", None)
        };
        report = json!({
            "path": path, "state": state, "expected_size": expected_size, "observed_size": size,
            "checksum_algorithm": algorithm, "expected_checksum": params["expected_checksum"], "observed_checksum": sum,
            "content_type": params["content_type"], "etag": params["etag"], "last_modified": params["last_modified"],
            "reason": reason, "metadata": {},
        });
    }
    // A match with the provider's own checksum says more than a sum without one.
    let better = known["state"] != "verified" || matches!(report["state"].as_str(), Some("verified" | "corrupt"));
    if let (Some(id), Some(_), true) = (task_id, &task, better) {
        store.with_conn(|c| {
            c.execute("UPDATE tasks SET integrity_json=?2, revision=revision+1, updated_at=CAST(strftime('%s','now') AS REAL) WHERE id=?1",
                params![id, report.to_string()]).map_err(|e| e.to_string())
        })?;
        store.bump_tasks_rev();
    }
    Ok(Some(report))
}

fn has_html_prefix(head: &[u8]) -> bool {
    let head = String::from_utf8_lossy(head).trim_start().to_ascii_lowercase();
    ["<!doctype html", "<html", "<head", "<body"].iter().any(|tag| head.starts_with(tag))
}

/// The sum of a file and its first bytes.
fn hash(path: &Path, algorithm: &str) -> Result<Option<(String, Vec<u8>)>, String> {
    match algorithm.to_ascii_lowercase().as_str() {
        "sha256" => digest::<Sha256>(path).map(Some),
        "sha512" => digest::<Sha512>(path).map(Some),
        "sha384" => digest::<Sha384>(path).map(Some),
        "sha224" => digest::<Sha224>(path).map(Some),
        "sha1" => digest::<Sha1>(path).map(Some),
        "md5" => digest::<Md5>(path).map(Some),
        _ => Ok(None),
    }
}

fn digest<D: Digest>(path: &Path) -> Result<(String, Vec<u8>), String> {
    let failed = |e: std::io::Error| format!("the file could not be read: {e}");
    let mut file = std::fs::File::open(path).map_err(failed)?;
    let (mut sum, mut head, mut buffer) = (D::new(), Vec::new(), vec![0u8; 1 << 20]);
    loop {
        let read = file.read(&mut buffer).map_err(failed)?;
        if read == 0 {
            break;
        }
        if head.len() < 512 {
            head.extend_from_slice(&buffer[..read.min(512 - head.len())]);
        }
        sum.update(&buffer[..read]);
    }
    Ok((sum.finalize().iter().map(|b| format!("{b:02x}")).collect(), head))
}
