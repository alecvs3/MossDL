//! Structured rotating JSONL telemetry & progress event sink for `transfer-core`.
#![allow(dead_code)]

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::fs::{self, File, OpenOptions};
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, SyncSender, TrySendError};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub const DEFAULT_COALESCE_WINDOW_MS: u64 = 75;
pub const DEFAULT_MAX_BYTES: u64 = 50 * 1024 * 1024;
pub const DEFAULT_BACKUP_COUNT: usize = 3;
const CHANNEL_CAPACITY: usize = 2048;
const TERMINAL_STATES: &[&str] = &["completed", "failed", "paused", "cancelled"];

/// Structured JSONL telemetry record matching `engine/download_logger.py` & `engine/telemetry.py`.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TelemetryRecord {
    pub ts: String,
    pub epoch_ms: u64,
    pub level: String,
    pub subsystem: String,
    pub event: String,
    pub task_id: Option<String>,
    pub context: Value,
}

impl TelemetryRecord {
    pub fn new(level: impl Into<String>, subsystem: impl Into<String>, event: impl Into<String>, task_id: Option<String>, context: Value) -> Self {
        let (ts, epoch_ms) = now_utc_iso_and_ms();
        Self { ts, epoch_ms, level: normalize_level(&level.into()), subsystem: subsystem.into(), event: event.into(), task_id, context }
    }
}

/// High-frequency progress update emitted per chunk or state transition.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ProgressDelta {
    pub task_id: String,
    pub bytes: u64,
    pub total: Option<u64>,
    pub speed_bps: f64,
    pub state: Option<String>,
    pub ts_ms: u64,
}

impl ProgressDelta {
    pub fn is_terminal(&self) -> bool { self.state.as_deref().map(is_terminal_state).unwrap_or(false) }
}

pub fn is_terminal_state(state: &str) -> bool {
    let lower = state.trim().to_ascii_lowercase();
    TERMINAL_STATES.iter().any(|&s| s == lower)
}

fn normalize_level(level: &str) -> String {
    match level.trim().to_ascii_uppercase().as_str() {
        "TRACE" => "TRACE", "DEBUG" => "DEBUG", "INFO" => "INFO",
        "WARN" | "WARNING" => "WARN", "ERROR" => "ERROR", "FATAL" | "CRITICAL" => "FATAL",
        _ => "INFO",
    }.to_string()
}

pub fn now_utc_iso_and_ms() -> (String, u64) {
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

/// Coalesces per-chunk progress updates per `task_id` over a window; flushes terminal states immediately.
pub struct ProgressCoalescer {
    window: Duration,
    last_emitted: HashMap<String, Instant>,
    pending: HashMap<String, ProgressDelta>,
}

impl ProgressCoalescer {
    pub fn new(window_ms: u64) -> Self {
        Self { window: Duration::from_millis(window_ms), last_emitted: HashMap::new(), pending: HashMap::new() }
    }
    pub fn push(&mut self, update: ProgressDelta) -> Option<ProgressDelta> { self.push_at(update, Instant::now()) }
    pub fn push_at(&mut self, update: ProgressDelta, now: Instant) -> Option<ProgressDelta> {
        if update.is_terminal() {
            self.pending.remove(&update.task_id);
            self.last_emitted.remove(&update.task_id);
            return Some(update);
        }
        if self.last_emitted.get(&update.task_id).map(|&p| now.saturating_duration_since(p) >= self.window).unwrap_or(true) {
            self.pending.remove(&update.task_id);
            self.last_emitted.insert(update.task_id.clone(), now);
            Some(update)
        } else {
            self.pending.insert(update.task_id.clone(), update);
            None
        }
    }
    pub fn flush_due(&mut self) -> Vec<ProgressDelta> { self.flush_due_at(Instant::now()) }
    pub fn flush_due_at(&mut self, now: Instant) -> Vec<ProgressDelta> {
        let due_ids: Vec<String> = self.pending.keys().filter(|id| {
            self.last_emitted.get(*id).map(|&p| now.saturating_duration_since(p) >= self.window).unwrap_or(true)
        }).cloned().collect();
        due_ids.into_iter().filter_map(|id| {
            let delta = self.pending.remove(&id)?;
            self.last_emitted.insert(id, now);
            Some(delta)
        }).collect()
    }
    pub fn flush_all(&mut self) -> Vec<ProgressDelta> {
        self.last_emitted.clear();
        self.pending.drain().map(|(_, v)| v).collect()
    }
}

impl Default for ProgressCoalescer {
    fn default() -> Self { Self::new(DEFAULT_COALESCE_WINDOW_MS) }
}

enum SinkCmd { Write(String), Flush(mpsc::Sender<()>), Shutdown }

/// Non-blocking structured rotating JSONL file sink backed by a dedicated writer thread.
pub struct RotatingTelemetrySink {
    tx: SyncSender<SinkCmd>,
    worker: Option<JoinHandle<()>>,
    path: PathBuf,
}

impl RotatingTelemetrySink {
    pub fn new(path: impl Into<PathBuf>, max_bytes: u64, backup_count: usize) -> std::io::Result<Self> {
        let path = path.into();
        if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
            fs::create_dir_all(parent)?;
        }
        let (tx, rx) = mpsc::sync_channel::<SinkCmd>(CHANNEL_CAPACITY);
        let worker_path = path.clone();
        let max_bytes = max_bytes.max(1);
        let worker = thread::Builder::new()
            .name("transfer-core-telemetry".into())
            .spawn(move || writer_loop(worker_path, max_bytes, backup_count, rx))?;
        Ok(Self { tx, worker: Some(worker), path })
    }
    pub fn path(&self) -> &Path { &self.path }
    pub fn record(&self, record: &TelemetryRecord) -> bool {
        let Ok(mut line) = serde_json::to_string(record) else { return false; };
        line.push('\n');
        !matches!(self.tx.try_send(SinkCmd::Write(line)), Err(TrySendError::Full(_) | TrySendError::Disconnected(_)))
    }
    pub fn record_progress(&self, delta: &ProgressDelta) -> bool {
        let event = delta.state.as_deref().map(|s| s.to_ascii_uppercase()).unwrap_or_else(|| "PROGRESS".into());
        let level = if event == "FAILED" { "ERROR" } else { "INFO" };
        let ctx = json!({ "bytes": delta.bytes, "total": delta.total, "speed_bps": delta.speed_bps, "state": delta.state });
        self.record(&TelemetryRecord::new(level, "transfer_core:download", event, Some(delta.task_id.clone()), ctx))
    }
    pub fn flush(&self) {
        let (ack_tx, ack_rx) = mpsc::channel();
        if self.tx.send(SinkCmd::Flush(ack_tx)).is_ok() { let _ = ack_rx.recv(); }
    }
}

impl Drop for RotatingTelemetrySink {
    fn drop(&mut self) {
        let _ = self.tx.send(SinkCmd::Shutdown);
        if let Some(handle) = self.worker.take() { let _ = handle.join(); }
    }
}

fn writer_loop(path: PathBuf, max_bytes: u64, backup_count: usize, rx: mpsc::Receiver<SinkCmd>) {
    let mut writer: Option<BufWriter<File>> = None;
    let mut current_bytes: u64 = fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
    for cmd in rx {
        match cmd {
            SinkCmd::Write(line) => {
                let len = line.len() as u64;
                if current_bytes > 0 && current_bytes + len > max_bytes {
                    if let Some(mut w) = writer.take() { let _ = w.flush(); }
                    rotate_files(&path, backup_count);
                    current_bytes = 0;
                }
                if writer.is_none() {
                    if let Ok(f) = OpenOptions::new().create(true).append(true).open(&path) {
                        current_bytes = f.metadata().map(|m| m.len()).unwrap_or(0);
                        writer = Some(BufWriter::with_capacity(16 * 1024, f));
                    }
                }
                if let Some(w) = writer.as_mut() { if w.write_all(line.as_bytes()).is_ok() { current_bytes += len; } }
            }
            SinkCmd::Flush(ack) => { if let Some(w) = writer.as_mut() { let _ = w.flush(); } let _ = ack.send(()); }
            SinkCmd::Shutdown => { if let Some(mut w) = writer.take() { let _ = w.flush(); } break; }
        }
    }
}

fn rotate_files(path: &Path, backup_count: usize) {
    if backup_count == 0 { let _ = fs::remove_file(path); return; }
    let Some(name) = path.file_name().and_then(|n| n.to_str()) else { return; };
    for i in (1..backup_count).rev() {
        let (src, dst) = (path.with_file_name(format!("{name}.{i}")), path.with_file_name(format!("{name}.{}", i + 1)));
        if src.exists() { let _ = fs::remove_file(&dst); let _ = fs::rename(&src, &dst); }
    }
    if path.exists() {
        let first = path.with_file_name(format!("{name}.1"));
        let _ = fs::remove_file(&first);
        let _ = fs::rename(path, &first);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_delta(id: &str, bytes: u64, state: Option<&str>) -> ProgressDelta {
        ProgressDelta { task_id: id.into(), bytes, total: Some(1000), speed_bps: 500.0, state: state.map(String::from), ts_ms: 1 }
    }

    #[test]
    fn coalescer_throttles_and_flushes_on_window() {
        let (mut c, t0) = (ProgressCoalescer::new(75), Instant::now());
        assert_eq!(c.push_at(mk_delta("t1", 100, None), t0).unwrap().bytes, 100);
        assert!(c.push_at(mk_delta("t1", 200, None), t0 + Duration::from_millis(20)).is_none());
        assert!(c.push_at(mk_delta("t1", 350, None), t0 + Duration::from_millis(50)).is_none());
        assert!(c.flush_due_at(t0 + Duration::from_millis(60)).is_empty());
        let flushed = c.flush_due_at(t0 + Duration::from_millis(80));
        assert_eq!(flushed.len(), 1);
        assert_eq!(flushed[0].bytes, 350);
    }

    #[test]
    fn coalescer_immediately_flushes_terminal_states() {
        let (mut c, t0) = (ProgressCoalescer::new(75), Instant::now());
        for term in TERMINAL_STATES {
            let id = format!("task-{term}");
            assert!(c.push_at(mk_delta(&id, 50, None), t0).is_some());
            let out = c.push_at(mk_delta(&id, 100, Some(term)), t0 + Duration::from_millis(5));
            assert_eq!(out.unwrap().state.as_deref(), Some(*term));
        }
    }

    #[test]
    fn rotating_sink_writes_jsonl_and_rotates() {
        let dir = std::env::temp_dir().join(format!("mossdl_telemetry_sink_test_{}", now_utc_iso_and_ms().1));
        let log_path = dir.join("transfer_core.jsonl");
        let sink = RotatingTelemetrySink::new(&log_path, 220, 2).expect("sink init");
        for i in 0..6 {
            let rec = TelemetryRecord::new("info", "transfer_core:download", "PROGRESS", Some(format!("task-{i}")), json!({"bytes": i * 1024}));
            assert!(sink.record(&rec));
        }
        sink.flush();
        drop(sink);
        assert!(log_path.exists() && dir.join("transfer_core.jsonl.1").exists());
        let parsed: Value = serde_json::from_str(fs::read_to_string(&log_path).unwrap().lines().next().unwrap()).unwrap();
        for key in ["ts", "level", "subsystem", "event", "task_id", "context"] {
            assert!(parsed.get(key).is_some(), "missing key {key}");
        }
        let _ = fs::remove_dir_all(&dir);
    }
}
