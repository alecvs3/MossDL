//! Native Rust Control Plane event batcher & bounded Dev Logs ring buffer.
//! Wired into `control_plane/mod.rs` at Gate 2 (`pub mod events;`).
#![allow(dead_code)]

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub const EVENT_PROGRESS_DELTA: &str = "transfer:progress_delta";
pub const EVENT_TELEMETRY: &str = "transfer:telemetry";
pub const DEFAULT_TELEMETRY_RING_CAPACITY: usize = 500;
pub const DEFAULT_PROGRESS_COALESCE_MS: u64 = 75;
const TERMINAL_STATES: &[&str] = &["completed", "failed", "paused", "cancelled"];

/// Pluggable UI event emitter (unit-testable without Tauri; wraps `app.emit` in Wave 3).
pub type EventEmitter = Arc<dyn Fn(&str, Value) + Send + Sync>;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ProgressDeltaEvent {
    pub task_id: String,
    pub bytes: u64,
    pub total: Option<u64>,
    pub speed_bps: f64,
    pub state: Option<String>,
    pub ts_ms: u64,
}

impl ProgressDeltaEvent {
    pub fn is_terminal(&self) -> bool {
        self.state.as_deref().map(is_terminal_state).unwrap_or(false)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TelemetryEventEntry {
    pub id: u64,
    pub ts: String,
    pub epoch_ms: u64,
    pub level: String,
    pub subsystem: String,
    pub event: String,
    pub task_id: Option<String>,
    pub context: Value,
}

fn is_terminal_state(state: &str) -> bool {
    let lower = state.trim().to_ascii_lowercase();
    TERMINAL_STATES.iter().any(|&s| s == lower)
}

fn level_weight(level: &str) -> u8 {
    match level.trim().to_ascii_uppercase().as_str() {
        "TRACE" => 0, "DEBUG" => 1, "INFO" => 2,
        "WARN" | "WARNING" => 3, "ERROR" => 4, "FATAL" | "CRITICAL" => 5,
        _ => 2,
    }
}

fn subsystem_matches(actual: &str, filter: &str) -> bool {
    filter == "*" || filter == actual || filter.strip_suffix('*').map(|p| actual.starts_with(p)).unwrap_or(false)
}

fn now_epoch_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as u64
}

struct HubState {
    next_id: u64,
    ring_capacity: usize,
    ring: VecDeque<TelemetryEventEntry>,
    coalesce_window: Duration,
    last_emitted: HashMap<String, Instant>,
    pending: HashMap<String, ProgressDeltaEvent>,
}

/// Thread-safe event hub coalescing `transfer-core` progress deltas and buffering Dev Logs.
pub struct ControlPlaneEventHub {
    emitter: EventEmitter,
    state: Mutex<HubState>,
}

impl ControlPlaneEventHub {
    pub fn new(emitter: EventEmitter) -> Self {
        Self::with_config(emitter, DEFAULT_TELEMETRY_RING_CAPACITY, DEFAULT_PROGRESS_COALESCE_MS)
    }
    pub fn with_config(emitter: EventEmitter, ring_capacity: usize, coalesce_window_ms: u64) -> Self {
        let cap = ring_capacity.max(1);
        Self {
            emitter,
            state: Mutex::new(HubState {
                next_id: 0, ring_capacity: cap, ring: VecDeque::with_capacity(cap),
                coalesce_window: Duration::from_millis(coalesce_window_ms),
                last_emitted: HashMap::new(), pending: HashMap::new(),
            }),
        }
    }
    pub fn ingest_progress(&self, delta: ProgressDeltaEvent) -> bool { self.ingest_progress_at(delta, Instant::now()) }
    pub fn ingest_progress_at(&self, delta: ProgressDeltaEvent, now: Instant) -> bool {
        let to_emit = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if delta.is_terminal() {
                st.pending.remove(&delta.task_id);
                st.last_emitted.remove(&delta.task_id);
                Some(delta)
            } else if st.last_emitted.get(&delta.task_id).map(|&p| now.saturating_duration_since(p) >= st.coalesce_window).unwrap_or(true) {
                st.pending.remove(&delta.task_id);
                st.last_emitted.insert(delta.task_id.clone(), now);
                Some(delta)
            } else {
                st.pending.insert(delta.task_id.clone(), delta);
                None
            }
        };
        if let Some(d) = to_emit { self.emit_deltas(vec![d]); true } else { false }
    }
    pub fn flush_due_progress(&self) -> usize { self.flush_due_progress_at(Instant::now()) }
    pub fn flush_due_progress_at(&self, now: Instant) -> usize {
        let batch: Vec<ProgressDeltaEvent> = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            let due_ids: Vec<String> = st.pending.keys().filter(|id| {
                st.last_emitted.get(*id).map(|&p| now.saturating_duration_since(p) >= st.coalesce_window).unwrap_or(true)
            }).cloned().collect();
            due_ids.into_iter().filter_map(|id| {
                let d = st.pending.remove(&id)?;
                st.last_emitted.insert(id, now);
                Some(d)
            }).collect()
        };
        let count = batch.len();
        if count > 0 { self.emit_deltas(batch); }
        count
    }

    pub fn flush_all_progress(&self) -> usize {
        let batch: Vec<ProgressDeltaEvent> = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            st.last_emitted.clear();
            st.pending.drain().map(|(_, v)| v).collect()
        };
        let count = batch.len();
        if count > 0 { self.emit_deltas(batch); }
        count
    }

    pub fn ingest_telemetry(&self, mut entry: TelemetryEventEntry) -> u64 {
        let id = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            st.next_id += 1;
            entry.id = st.next_id;
            if st.ring.len() >= st.ring_capacity { st.ring.pop_front(); }
            st.ring.push_back(entry.clone());
            entry.id
        };
        if let Ok(payload) = serde_json::to_value(&entry) { (self.emitter)(EVENT_TELEMETRY, payload); }
        id
    }

    pub fn query_telemetry(
        &self,
        since_id: Option<u64>,
        min_level: Option<&str>,
        subsystem: Option<&str>,
        limit: usize,
    ) -> Vec<TelemetryEventEntry> {
        let min_w = min_level.map(level_weight).unwrap_or(0);
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let cap = limit.max(1).min(st.ring_capacity);
        st.ring.iter()
            .filter(|e| since_id.map(|s| e.id > s).unwrap_or(true))
            .filter(|e| level_weight(&e.level) >= min_w)
            .filter(|e| subsystem.map(|f| subsystem_matches(&e.subsystem, f)).unwrap_or(true))
            .take(cap).cloned().collect()
    }

    pub fn recent_telemetry(&self, limit: usize) -> Vec<TelemetryEventEntry> {
        let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let n = limit.min(st.ring.len());
        st.ring.iter().skip(st.ring.len() - n).cloned().collect()
    }

    pub fn clear_telemetry(&self) { self.state.lock().unwrap_or_else(|e| e.into_inner()).ring.clear(); }
    pub fn ring_len(&self) -> usize { self.state.lock().unwrap_or_else(|e| e.into_inner()).ring.len() }

    fn emit_deltas(&self, deltas: Vec<ProgressDeltaEvent>) {
        (self.emitter)(EVENT_PROGRESS_DELTA, json!({ "deltas": deltas, "emitted_at_ms": now_epoch_ms() }));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn capture_hub(cap: usize, window_ms: u64) -> (ControlPlaneEventHub, Arc<Mutex<Vec<(String, Value)>>>) {
        let log = Arc::new(Mutex::new(Vec::new()));
        let sink = Arc::clone(&log);
        let emitter: EventEmitter = Arc::new(move |ev, val| sink.lock().unwrap().push((ev.to_string(), val)));
        (ControlPlaneEventHub::with_config(emitter, cap, window_ms), log)
    }

    #[test]
    fn ring_buffer_bounds_and_emits_telemetry() {
        let (hub, events) = capture_hub(3, 75);
        for i in 1..=5 {
            hub.ingest_telemetry(TelemetryEventEntry {
                id: 0, ts: "2026-12-07T00:00:00Z".into(), epoch_ms: i,
                level: if i == 5 { "ERROR".into() } else { "INFO".into() },
                subsystem: "transfer_core:download".into(), event: "PROGRESS".into(),
                task_id: Some(format!("t{i}")), context: json!({}),
            });
        }
        assert_eq!(hub.ring_len(), 3);
        let ids: Vec<u64> = hub.recent_telemetry(10).into_iter().map(|e| e.id).collect();
        assert_eq!(ids, vec![3, 4, 5]);
        assert_eq!(hub.query_telemetry(None, Some("ERROR"), Some("transfer_core:*"), 10).len(), 1);
        assert_eq!(events.lock().unwrap().len(), 5);
        assert_eq!(events.lock().unwrap()[0].0, EVENT_TELEMETRY);
    }

    #[test]
    fn coalesces_progress_and_flushes_terminal() {
        let (hub, events) = capture_hub(10, 75);
        let t0 = Instant::now();
        let mk = |bytes, state: Option<&str>| ProgressDeltaEvent {
            task_id: "t1".into(), bytes, total: Some(1000), speed_bps: 100.0, state: state.map(String::from), ts_ms: 1,
        };
        assert!(hub.ingest_progress_at(mk(100, None), t0));
        assert!(!hub.ingest_progress_at(mk(250, None), t0 + Duration::from_millis(10)));
        assert_eq!(hub.flush_due_progress_at(t0 + Duration::from_millis(80)), 1);
        assert!(hub.ingest_progress_at(mk(1000, Some("completed")), t0 + Duration::from_millis(85)));
        let captured = events.lock().unwrap();
        assert_eq!(captured.len(), 3);
        assert_eq!(captured[0].0, EVENT_PROGRESS_DELTA);
        assert_eq!(captured[2].1["deltas"][0]["state"], "completed");
    }
}
