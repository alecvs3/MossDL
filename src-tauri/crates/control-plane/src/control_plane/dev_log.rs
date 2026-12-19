//! Unified structured rotating JSONL dev-log sink for Rust shell, control plane,
//! UI events, and captured Python stderr.
//!
//! Writes exclusively to `<data_dir>/logs/shell.jsonl` (single-writer per file to
//! prevent Windows file-lock rotation races with Python's `engine.jsonl`) and emits
//! `<data_dir>/logs/session.json` so query tools can correlate across tiers.

use crate::control_plane::livewire::is_livewire_enabled;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::collections::VecDeque;
use std::fs::{self, File, OpenOptions};
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tokio::sync::broadcast;
use url::Url;

#[cfg(debug_assertions)]
pub const DEFAULT_MAX_BYTES: u64 = 50 * 1024 * 1024;
#[cfg(not(debug_assertions))]
pub const DEFAULT_MAX_BYTES: u64 = 10 * 1024 * 1024;
pub const DEFAULT_BACKUP_COUNT: usize = 3;
pub const DEFAULT_RING_CAPACITY: usize = 2000;
const BROADCAST_CAPACITY: usize = 2048;
const RELEASE_IDLE_RING_CAPACITY: usize = 64;
const RELEASE_IDLE_BROADCAST_CAPACITY: usize = 64;
const FLUSH_LINE_INTERVAL: usize = 16;
const FLUSH_TIME_INTERVAL: Duration = Duration::from_secs(2);

const EXACT_SECRET_KEYS: &[&str] = &[
    "authorization", "cookie", "cookies", "password", "token", "tokens",
    "secret", "secrets", "signature", "signed_url", "credential",
    "credential_ref", "api_key", "apikey", "bearer", "session", "session_id", "auth",
];

const SECRET_SUBSTRINGS: &[&str] = &[
    "password", "token", "secret", "cookie", "api_key", "apikey",
    "credential", "session_id", "bearer", "authorization", "continuation",
];

const SENSITIVE_QUERY_KEYS: &[&str] = &[
    "token", "auth", "key", "secret", "sig", "signature", "password",
    "cookie", "session", "credential", "api_key", "apikey", "bearer",
    "access_token", "refresh_token", "expires", "x-amz-signature",
    "x-amz-credential", "x-amz-security-token",
];

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct DevLogRecord {
    pub id: u64,
    pub timestamp: String,
    pub epoch_ms: u64,
    pub level: String,
    pub tier: String,
    pub subsystem: String,
    pub message: String,
    pub session_id: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub req_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub task_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub interaction_id: Option<String>,
    pub context: Option<Value>,
    pub error: Option<Value>,
    pub duration_ms: Option<f64>,
}

struct SinkState {
    next_id: u64,
    ring: VecDeque<DevLogRecord>,
    ring_capacity: usize,
    current_bytes: u64,
    max_bytes: u64,
    backup_count: usize,
    writer: Option<BufWriter<File>>,
    unflushed_lines: usize,
    last_flush: Instant,
}

pub struct DevLogSink {
    session_id: String,
    data_dir: PathBuf,
    log_path: PathBuf,
    broadcaster: broadcast::Sender<DevLogRecord>,
    state: Mutex<SinkState>,
}

impl DevLogSink {
    pub fn new(data_dir: &Path) -> Self {
        Self::with_limits(data_dir, DEFAULT_MAX_BYTES, DEFAULT_BACKUP_COUNT, DEFAULT_RING_CAPACITY)
    }

    pub fn with_limits(
        data_dir: &Path,
        max_bytes: u64,
        backup_count: usize,
        ring_capacity: usize,
    ) -> Self {
        let logs_dir = data_dir.join("logs");
        let _ = fs::create_dir_all(&logs_dir);
        let log_path = logs_dir.join("shell.jsonl");
        let (ts, epoch_ms) = now_utc_iso_and_ms();
        let pid = std::process::id();
        let session_id = format!("s-{}-{pid}", epoch_ms / 1000);
        let current_bytes = fs::metadata(&log_path).map(|m| m.len()).unwrap_or(0);

        let session_meta = json!({
            "session_id": session_id,
            "started_at": ts,
            "started_epoch_ms": epoch_ms,
            "pid": pid,
            "data_dir": data_dir.to_string_lossy(),
            "build_mode": if cfg!(debug_assertions) { "debug" } else { "release" },
            "files": {
                "shell": log_path.to_string_lossy(),
                "engine": logs_dir.join("engine.jsonl").to_string_lossy(),
            }
        });
        let session_path = logs_dir.join("session.json");
        if let Ok(serialized) = serde_json::to_string_pretty(&session_meta) {
            let _ = fs::write(&session_path, serialized);
        }

        let cap = ring_capacity.max(1);
        let compact = !cfg!(debug_assertions) && !is_livewire_enabled();
        let initial_ring_cap = if compact { cap.min(RELEASE_IDLE_RING_CAPACITY) } else { cap };
        let bcast_cap = if compact { RELEASE_IDLE_BROADCAST_CAPACITY } else { BROADCAST_CAPACITY };
        let (broadcaster, _) = broadcast::channel(bcast_cap);
        Self {
            session_id,
            data_dir: data_dir.to_path_buf(),
            log_path,
            broadcaster,
            state: Mutex::new(SinkState {
                next_id: 0,
                ring: VecDeque::with_capacity(initial_ring_cap),
                ring_capacity: cap,
                current_bytes,
                max_bytes: max_bytes.max(1024),
                backup_count,
                writer: None,
                unflushed_lines: 0,
                last_flush: Instant::now(),
            }),
        }
    }

    pub fn session_id(&self) -> &str {
        &self.session_id
    }

    pub fn data_dir(&self) -> &Path {
        &self.data_dir
    }

    pub fn log_path(&self) -> &Path {
        &self.log_path
    }

    pub fn subscribe(&self) -> broadcast::Receiver<DevLogRecord> {
        self.broadcaster.subscribe()
    }

    pub fn subscriber_count(&self) -> usize {
        self.broadcaster.receiver_count()
    }

    pub fn ring_len(&self) -> usize {
        self.state.lock().unwrap_or_else(|e| e.into_inner()).ring.len()
    }

    pub fn snapshot_since_ms(&self, cutoff_epoch_ms: u64) -> Vec<DevLogRecord> {
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.ring
            .iter()
            .filter(|e| e.epoch_ms >= cutoff_epoch_ms)
            .cloned()
            .collect()
    }

    #[allow(clippy::too_many_arguments)]
    pub fn record(
        &self,
        level: &str,
        tier: &str,
        subsystem: &str,
        message: &str,
        req_id: Option<String>,
        task_id: Option<String>,
        duration_ms: Option<f64>,
        context: Option<Value>,
        error: Option<Value>,
    ) -> u64 {
        let inferred_ix = context
            .as_ref()
            .and_then(|v| v.get("interaction_id"))
            .and_then(Value::as_str)
            .map(String::from);
        self.record_full(
            level,
            tier,
            subsystem,
            message,
            req_id,
            task_id,
            inferred_ix,
            duration_ms,
            context,
            error,
        )
    }

    #[allow(clippy::too_many_arguments)]
    pub fn record_full(
        &self,
        level: &str,
        tier: &str,
        subsystem: &str,
        message: &str,
        req_id: Option<String>,
        task_id: Option<String>,
        interaction_id: Option<String>,
        duration_ms: Option<f64>,
        context: Option<Value>,
        error: Option<Value>,
    ) -> u64 {
        let level_norm = normalize_level(level);
        let (timestamp, epoch_ms) = now_utc_iso_and_ms();
        let sanitized_msg = redact_string(message);
        let sanitized_ctx = context.map(|v| redact_value(&v));
        let sanitized_err = error.map(|v| redact_value(&v));
        let rounded_dur = duration_ms.map(|d| (d * 100.0).round() / 100.0);

        let rec = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            st.next_id += 1;
            let id = st.next_id;
            let rec = DevLogRecord {
                id,
                timestamp,
                epoch_ms,
                level: level_norm,
                tier: tier.to_string(),
                subsystem: if subsystem.is_empty() { "shell:core".to_string() } else { subsystem.to_string() },
                message: sanitized_msg,
                session_id: self.session_id.clone(),
                req_id: req_id.filter(|s| !s.is_empty()),
                task_id: task_id.filter(|s| !s.is_empty()),
                interaction_id: interaction_id.filter(|s| !s.is_empty()),
                context: sanitized_ctx,
                error: sanitized_err,
                duration_ms: rounded_dur,
            };

            if st.ring.len() >= st.ring_capacity {
                st.ring.pop_front();
            }
            st.ring.push_back(rec.clone());

            if let Ok(mut line) = serde_json::to_string(&rec) {
                line.push('\n');
                let bytes = line.as_bytes();
                if st.current_bytes + bytes.len() as u64 > st.max_bytes {
                    // Flush and close handle before rotating (required on Windows for fs::rename).
                    if let Some(mut w) = st.writer.take() {
                        let _ = w.flush();
                    }
                    rotate_files(&self.log_path, st.backup_count);
                    st.current_bytes = 0;
                    st.unflushed_lines = 0;
                }
                if st.writer.is_none() {
                    st.writer = open_log_writer(&self.log_path);
                }
                let urgent = matches!(rec.level.as_str(), "WARN" | "ERROR" | "FATAL");
                let should_flush = urgent
                    || st.unflushed_lines + 1 >= FLUSH_LINE_INTERVAL
                    || st.last_flush.elapsed() >= FLUSH_TIME_INTERVAL;
                let mut wrote_ok = false;
                let mut flushed_ok = false;
                let mut write_failed = false;
                if let Some(ref mut w) = st.writer {
                    if w.write_all(bytes).is_ok() {
                        wrote_ok = true;
                        if should_flush {
                            if w.flush().is_ok() {
                                flushed_ok = true;
                            } else {
                                write_failed = true;
                            }
                        }
                    } else {
                        write_failed = true;
                    }
                }
                if wrote_ok {
                    st.current_bytes += bytes.len() as u64;
                    if flushed_ok {
                        st.unflushed_lines = 0;
                        st.last_flush = Instant::now();
                    } else if !write_failed {
                        st.unflushed_lines += 1;
                    }
                }
                if write_failed {
                    st.writer = None;
                    st.unflushed_lines = 0;
                    if let Some(mut w) = open_log_writer(&self.log_path) {
                        if w.write_all(bytes).is_ok() {
                            st.current_bytes += bytes.len() as u64;
                            if urgent {
                                let _ = w.flush();
                                st.last_flush = Instant::now();
                            } else {
                                st.unflushed_lines = 1;
                            }
                            st.writer = Some(w);
                        }
                    }
                }
            }
            rec
        };
        let id = rec.id;
        let _ = self.broadcaster.send(rec);
        id
    }

    pub fn query(
        &self,
        since_id: Option<u64>,
        min_level: Option<&str>,
        subsystem: Option<&str>,
        limit: usize,
    ) -> Vec<DevLogRecord> {
        let min_weight = min_level.map(level_weight).unwrap_or(0);
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let mut out: Vec<DevLogRecord> = st
            .ring
            .iter()
            .filter(|e| since_id.map(|s| e.id > s).unwrap_or(true))
            .filter(|e| level_weight(&e.level) >= min_weight)
            .filter(|e| subsystem.map(|f| subsystem_matches(&e.subsystem, f)).unwrap_or(true))
            .cloned()
            .collect();
        if limit > 0 && out.len() > limit {
            out = out.split_off(out.len() - limit);
        }
        out
    }

    pub fn clear(&self) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.ring.clear();
    }

    pub fn flush(&self) {
        if let Ok(mut st) = self.state.lock() {
            if let Some(ref mut w) = st.writer {
                if w.flush().is_ok() {
                    st.unflushed_lines = 0;
                    st.last_flush = Instant::now();
                }
            }
        }
    }
}

impl Drop for DevLogSink {
    fn drop(&mut self) {
        if let Ok(mut st) = self.state.lock() {
            if let Some(mut w) = st.writer.take() {
                let _ = w.flush();
            }
        }
    }
}

fn open_log_writer(log_path: &Path) -> Option<BufWriter<File>> {
    match OpenOptions::new().create(true).append(true).open(log_path) {
        Ok(fh) => Some(BufWriter::new(fh)),
        Err(_) => {
            if let Some(parent) = log_path.parent() {
                let _ = fs::create_dir_all(parent);
            }
            OpenOptions::new()
                .create(true)
                .append(true)
                .open(log_path)
                .ok()
                .map(BufWriter::new)
        }
    }
}

pub fn normalize_level(level: &str) -> String {
    match level.trim().to_ascii_uppercase().as_str() {
        "TRACE" => "TRACE",
        "DEBUG" => "DEBUG",
        "INFO" => "INFO",
        "WARN" | "WARNING" => "WARN",
        "ERROR" => "ERROR",
        "FATAL" | "CRITICAL" => "FATAL",
        _ => "INFO",
    }
    .to_string()
}

fn level_weight(level: &str) -> u8 {
    match normalize_level(level).as_str() {
        "TRACE" => 0,
        "DEBUG" => 1,
        "INFO" => 2,
        "WARN" => 3,
        "ERROR" => 4,
        "FATAL" => 5,
        _ => 2,
    }
}

fn subsystem_matches(actual: &str, filter: &str) -> bool {
    filter == "*"
        || filter == actual
        || filter
            .strip_suffix('*')
            .map(|p| actual.starts_with(p))
            .unwrap_or_else(|| actual.starts_with(filter))
}

fn is_secret_key(key: &str) -> bool {
    let lower = key.to_ascii_lowercase();
    EXACT_SECRET_KEYS.iter().any(|&k| k == lower)
        || SECRET_SUBSTRINGS.iter().any(|&sub| lower.contains(sub))
}

pub fn redact_value(value: &Value) -> Value {
    match value {
        Value::Object(map) => {
            let mut out = Map::with_capacity(map.len());
            for (k, v) in map {
                if is_secret_key(k) {
                    out.insert(k.clone(), Value::String("[REDACTED]".to_string()));
                } else {
                    out.insert(k.clone(), redact_value(v));
                }
            }
            Value::Object(out)
        }
        Value::Array(items) => Value::Array(items.iter().map(redact_value).collect()),
        Value::String(s) => Value::String(redact_string(s)),
        other => other.clone(),
    }
}

pub fn redact_string(input: &str) -> String {
    if input.starts_with("http://") || input.starts_with("https://") || input.starts_with("ftp://") {
        return redact_url(input);
    }
    if input.contains("http://") || input.contains("https://") {
        return input
            .split_whitespace()
            .map(|tok| {
                if tok.starts_with("http://") || tok.starts_with("https://") {
                    redact_url(tok)
                } else {
                    tok.to_string()
                }
            })
            .collect::<Vec<_>>()
            .join(" ");
    }
    input.to_string()
}

fn redact_url(raw: &str) -> String {
    let Ok(mut parsed) = Url::parse(raw) else {
        return raw.to_string();
    };
    if parsed.password().is_some() {
        let _ = parsed.set_password(Some("REDACTED"));
    }
    let pairs: Vec<(String, String)> = parsed
        .query_pairs()
        .map(|(k, v)| {
            let k_lower = k.to_ascii_lowercase();
            let sensitive = SENSITIVE_QUERY_KEYS.iter().any(|&s| k_lower == s || k_lower.contains(s));
            if sensitive {
                (k.into_owned(), "REDACTED".to_string())
            } else {
                (k.into_owned(), v.into_owned())
            }
        })
        .collect();
    if !pairs.is_empty() {
        let mut qp = parsed.query_pairs_mut();
        qp.clear();
        for (k, v) in pairs {
            qp.append_pair(&k, &v);
        }
    }
    parsed.to_string()
}

fn rotate_files(base: &Path, backup_count: usize) {
    if backup_count == 0 {
        let _ = fs::remove_file(base);
        return;
    }
    let base_str = base.to_string_lossy();
    let oldest = PathBuf::from(format!("{base_str}.{backup_count}"));
    let _ = fs::remove_file(&oldest);
    for i in (1..backup_count).rev() {
        let src = PathBuf::from(format!("{base_str}.{i}"));
        let dst = PathBuf::from(format!("{base_str}.{}", i + 1));
        if src.exists() {
            let _ = fs::rename(&src, &dst);
        }
    }
    if base.exists() {
        let _ = fs::rename(base, PathBuf::from(format!("{base_str}.1")));
    }
}

pub(crate) fn now_utc_iso_and_ms() -> (String, u64) {
    let dur = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default();
    (format_iso8601_utc(dur.as_secs()), dur.as_millis() as u64)
}

fn format_iso8601_utc(unix_secs: u64) -> String {
    let (days, rem) = ((unix_secs / 86_400) as i64, unix_secs % 86_400);
    let (hour, min, sec) = (rem / 3_600, (rem % 3_600) / 60, rem % 60);
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = (yoe as i64) + era * 400 + if m <= 2 { 1 } else { 0 };
    format!("{year:04}-{m:02}-{d:02}T{hour:02}:{min:02}:{sec:02}Z")
}
