//! Opt-in `aria2` JSON-RPC 2.0 protocol handler & security guards.
//!
//! Enables AriaNg, userscripts, and existing aria2 browser extensions to send
//! downloads directly to MossDL without adding any new dependencies.
//!
//! Security invariants:
//! - Disabled by default; callers must explicitly pass `token:<secret>` matching
//!   in constant time (`constant_time_eq`).
//! - Failed authentication attempts trigger per-origin backoff via `AuthLimiter`.
//! - Non-local/browser callers cannot specify arbitrary output directories; paths
//!   must stay inside one of the configured `allowed_roots`.
//! - Cookies and authorization headers are never returned in RPC responses.

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant};

/// Standard aria2 compatibility version string advertised by `aria2.getVersion`.
pub const ARIA2_COMPAT_VERSION: &str = "1.37.0";

/// Supported JSON-RPC methods listed by `system.listMethods`.
pub const SUPPORTED_METHODS: &[&str] = &[
    "aria2.addUri",
    "aria2.pause",
    "aria2.forcePause",
    "aria2.unpause",
    "aria2.remove",
    "aria2.forceRemove",
    "aria2.tellActive",
    "aria2.tellWaiting",
    "aria2.tellStopped",
    "aria2.getGlobalStat",
    "aria2.getVersion",
    "system.listMethods",
    "system.listNotifications",
    "system.multicall",
];

pub const SUPPORTED_NOTIFICATIONS: &[&str] = &[
    "aria2.onDownloadStart",
    "aria2.onDownloadPause",
    "aria2.onDownloadStop",
    "aria2.onDownloadComplete",
    "aria2.onDownloadError",
];

/// Constant-time byte comparison to prevent timing side channels on RPC tokens.
pub fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (&x, &y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

/// Derive a deterministic 16-hex-char aria2 GID from an internal MossDL `task_id`.
pub fn task_id_to_gid(task_id: &str) -> String {
    let digest = Sha256::digest(task_id.as_bytes());
    let mut out = String::with_capacity(16);
    for byte in &digest[..8] {
        use std::fmt::Write;
        let _ = write!(&mut out, "{byte:02x}");
    }
    out
}

/// Verify an aria2 RPC secret (`token:<secret>`). Returns `Err` if missing or invalid.
pub fn verify_secret(params: &[Value], expected_secret: &str) -> Result<usize, &'static str> {
    if expected_secret.len() < 16 {
        return Err("RPC secret is not configured securely");
    }
    let Some(first) = params.first().and_then(Value::as_str) else {
        return Err("Unauthorized");
    };
    let Some(supplied) = first.strip_prefix("token:") else {
        return Err("Unauthorized");
    };
    if constant_time_eq(supplied.as_bytes(), expected_secret.as_bytes()) {
        Ok(1)
    } else {
        Err("Unauthorized")
    }
}

/// Enforce that `requested_dir` stays inside one of `allowed_roots` for
/// non-loopback or browser-origin callers.
pub fn validate_output_dir(requested_dir: &Path, allowed_roots: &[PathBuf]) -> Result<PathBuf, String> {
    let normalized = requested_dir
        .canonicalize()
        .unwrap_or_else(|_| requested_dir.to_path_buf());
    for root in allowed_roots {
        let root_norm = root.canonicalize().unwrap_or_else(|_| root.to_path_buf());
        if normalized.starts_with(&root_norm) {
            return Ok(normalized);
        }
    }
    Err(format!(
        "output directory outside allowed download roots: {}",
        requested_dir.display()
    ))
}

/// Simple per-client auth failure rate limiter (prevents brute-forcing secrets).
#[derive(Default)]
pub struct AuthLimiter {
    failures: Mutex<HashMap<String, (u32, Instant)>>,
}

impl AuthLimiter {
    pub fn is_blocked(&self, client_key: &str) -> bool {
        let map = self.failures.lock().unwrap_or_else(|p| p.into_inner());
        let Some(&(count, last)) = map.get(client_key) else {
            return false;
        };
        if count < 5 {
            return false;
        }
        last.elapsed() < Duration::from_secs(30)
    }

    pub fn record_failure(&self, client_key: &str) {
        let mut map = self.failures.lock().unwrap_or_else(|p| p.into_inner());
        let entry = map
            .entry(client_key.to_string())
            .or_insert((0, Instant::now()));
        entry.0 = entry.0.saturating_add(1);
        entry.1 = Instant::now();
    }

    pub fn clear(&self, client_key: &str) {
        let mut map = self.failures.lock().unwrap_or_else(|p| p.into_inner());
        map.remove(client_key);
    }
}

/// Format a MossDL task JSON object into an aria2 status object (secret-free).
pub fn task_to_aria2_status(task: &Value) -> Value {
    let id = task.get("id").and_then(Value::as_str).unwrap_or("");
    let state = task.get("state").and_then(Value::as_str).unwrap_or("queued");
    let aria_status = match state {
        "downloading" | "verifying" | "postprocessing" | "preflight" | "resolving" => "active",
        "paused" => "paused",
        "queued" | "pending_probe" | "retrying" | "needs_user" => "waiting",
        "completed" => "complete",
        "canceled" => "removed",
        _ => "error",
    };
    let total = task.get("size").and_then(Value::as_u64).unwrap_or(0);
    let done = task
        .get("completed_bytes")
        .or_else(|| task.get("downloaded"))
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let speed = task
        .get("speed_bytes_per_second")
        .or_else(|| task.get("speed"))
        .and_then(Value::as_f64)
        .map(|s| s.max(0.0) as u64)
        .unwrap_or(0);
    let dir = task.get("destination").and_then(Value::as_str).unwrap_or("");
    let file_name = task
        .get("display_name")
        .or_else(|| task.get("filename"))
        .and_then(Value::as_str)
        .unwrap_or("");
    json!({
        "gid": task_id_to_gid(id),
        "status": aria_status,
        "totalLength": total.to_string(),
        "completedLength": done.to_string(),
        "downloadSpeed": speed.to_string(),
        "uploadSpeed": "0",
        "dir": dir,
        "files": [{
            "index": "1",
            "path": if dir.is_empty() { file_name.to_string() } else { format!("{dir}/{file_name}") },
            "length": total.to_string(),
            "completedLength": done.to_string(),
            "selected": "true",
        }],
    })
}

/// Handle stateless/read-only `aria2` discovery methods and enforce secret auth.
/// Returns `Ok(Some(response))` if handled, or `Ok(None)` when the caller should
/// dispatch a mutating action (`addUri`, `pause`, `unpause`, `remove`) against the store.
pub fn dispatch_readonly(
    method: &str,
    params: &[Value],
    expected_secret: &str,
    tasks: &[Value],
) -> Result<Option<Value>, &'static str> {
    if method == "system.listMethods" {
        return Ok(Some(json!(SUPPORTED_METHODS)));
    }
    if method == "system.listNotifications" {
        return Ok(Some(json!(SUPPORTED_NOTIFICATIONS)));
    }
    let arg_start = verify_secret(params, expected_secret)?;
    let _args = &params[arg_start..];
    match method {
        "aria2.getVersion" => Ok(Some(json!({
            "version": ARIA2_COMPAT_VERSION,
            "enabledFeatures": ["MossDL", env!("CARGO_PKG_VERSION")],
        }))),
        "aria2.tellActive" => Ok(Some(Value::Array(
            tasks
                .iter()
                .map(task_to_aria2_status)
                .filter(|v| v.get("status").and_then(Value::as_str) == Some("active"))
                .collect(),
        ))),
        "aria2.tellWaiting" => Ok(Some(Value::Array(
            tasks
                .iter()
                .map(task_to_aria2_status)
                .filter(|v| matches!(v.get("status").and_then(Value::as_str), Some("waiting" | "paused")))
                .collect(),
        ))),
        "aria2.tellStopped" => Ok(Some(Value::Array(
            tasks
                .iter()
                .map(task_to_aria2_status)
                .filter(|v| matches!(v.get("status").and_then(Value::as_str), Some("complete" | "error" | "removed")))
                .collect(),
        ))),
        "aria2.getGlobalStat" => {
            let mut active = 0u64;
            let mut waiting = 0u64;
            let mut stopped = 0u64;
            let mut speed = 0u64;
            for t in tasks {
                let st = task_to_aria2_status(t);
                match st.get("status").and_then(Value::as_str) {
                    Some("active") => {
                        active += 1;
                        speed += t.get("speed").and_then(Value::as_u64).unwrap_or(0);
                    }
                    Some("waiting" | "paused") => waiting += 1,
                    _ => stopped += 1,
                }
            }
            Ok(Some(json!({
                "downloadSpeed": speed.to_string(),
                "uploadSpeed": "0",
                "numActive": active.to_string(),
                "numWaiting": waiting.to_string(),
                "numStopped": stopped.to_string(),
            })))
        }
        _ => Ok(None),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SECRET: &str = "0123456789abcdef0123456789abcdef";

    #[test]
    fn verifies_secret_constant_time_and_rate_limits() {
        assert!(verify_secret(&[json!(format!("token:{SECRET}"))], SECRET).is_ok());
        assert!(verify_secret(&[json!("token:wrong")], SECRET).is_err());
        assert!(verify_secret(&[], SECRET).is_err());
        assert!(verify_secret(&[json!("token:short")], "short").is_err());

        let limiter = AuthLimiter::default();
        for _ in 0..4 {
            limiter.record_failure("127.0.0.1");
            assert!(!limiter.is_blocked("127.0.0.1"));
        }
        limiter.record_failure("127.0.0.1");
        assert!(limiter.is_blocked("127.0.0.1"));
        limiter.clear("127.0.0.1");
        assert!(!limiter.is_blocked("127.0.0.1"));
    }

    #[test]
    fn dispatches_version_lists_and_hides_secrets() {
        let tasks = vec![json!({
            "id": "task-1",
            "state": "downloading",
            "size": 1000,
            "downloaded": 250,
            "speed": 50,
            "destination": "C:/Downloads",
            "display_name": "archive.zip",
            "headers": {"Cookie": "sid=SECRET", "Authorization": "Bearer x"},
        })];
        let active = dispatch_readonly("aria2.tellActive", &[json!(format!("token:{SECRET}"))], SECRET, &tasks)
            .unwrap()
            .unwrap();
        let serialized = active.to_string();
        assert!(!serialized.contains("SECRET"));
        assert!(!serialized.contains("Bearer"));
        assert_eq!(active.as_array().unwrap().len(), 1);
        assert_eq!(active[0]["gid"], task_id_to_gid("task-1"));

        let stat = dispatch_readonly("aria2.getGlobalStat", &[json!(format!("token:{SECRET}"))], SECRET, &tasks)
            .unwrap()
            .unwrap();
        assert_eq!(stat["numActive"], "1");
        assert_eq!(stat["downloadSpeed"], "50");
    }

    #[test]
    fn confines_output_dir_to_allowed_roots() {
        let root = std::env::temp_dir().join(format!("mossdl_aria2_root_{}", std::process::id()));
        let child = root.join("sub");
        let _ = std::fs::create_dir_all(&child);
        assert!(validate_output_dir(&child, std::slice::from_ref(&root)).is_ok());
        assert!(validate_output_dir(Path::new("/etc/evil"), std::slice::from_ref(&root)).is_err());
        let _ = std::fs::remove_dir_all(&root);
    }
}
