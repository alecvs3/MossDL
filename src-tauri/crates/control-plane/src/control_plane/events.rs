//! Native Rust Control Plane event batcher & bounded Dev Logs ring buffer.
//! Wired into `control_plane/mod.rs` at Gate 2 (`pub mod events;`).
#![allow(dead_code)]

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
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
/// Supports 0%-CPU tray telemetry gating: when `ui_visible` is false, progress/telemetry IPC
/// emissions are suppressed while latest deltas stay coalesced for instant flush on restore.
pub struct ControlPlaneEventHub {
    emitter: EventEmitter,
    ui_visible: AtomicBool,
    suppressed_emissions: AtomicU64,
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
            ui_visible: AtomicBool::new(true),
            suppressed_emissions: AtomicU64::new(0),
            state: Mutex::new(HubState {
                next_id: 0, ring_capacity: cap, ring: VecDeque::with_capacity(cap),
                coalesce_window: Duration::from_millis(coalesce_window_ms),
                last_emitted: HashMap::new(), pending: HashMap::new(),
            }),
        }
    }

    /// Gate IPC telemetry emission based on main window visibility (0%-CPU tray mode).
    /// Transitioning `false -> true` immediately flushes latest pending deltas.
    pub fn set_ui_visible(&self, visible: bool) -> usize {
        let prev = self.ui_visible.swap(visible, Ordering::AcqRel);
        if visible && !prev {
            self.flush_all_progress()
        } else {
            0
        }
    }

    pub fn is_ui_visible(&self) -> bool {
        self.ui_visible.load(Ordering::Acquire)
    }

    pub fn suppressed_emissions(&self) -> u64 {
        self.suppressed_emissions.load(Ordering::Relaxed)
    }

    pub fn ingest_progress(&self, delta: ProgressDeltaEvent) -> bool { self.ingest_progress_at(delta, Instant::now()) }
    pub fn ingest_progress_at(&self, delta: ProgressDeltaEvent, now: Instant) -> bool {
        if !self.is_ui_visible() {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            st.pending.insert(delta.task_id.clone(), delta);
            self.suppressed_emissions.fetch_add(1, Ordering::Relaxed);
            return false;
        }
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
        if !self.is_ui_visible() {
            return 0;
        }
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
        if self.is_ui_visible() {
            if let Ok(payload) = serde_json::to_value(&entry) { (self.emitter)(EVENT_TELEMETRY, payload); }
        } else {
            self.suppressed_emissions.fetch_add(1, Ordering::Relaxed);
        }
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

    pub fn emit_raw(&self, event: &str, payload: Value) {
        (self.emitter)(event, payload);
    }

    fn emit_deltas(&self, deltas: Vec<ProgressDeltaEvent>) {
        (self.emitter)(EVENT_PROGRESS_DELTA, json!({ "deltas": deltas, "emitted_at_ms": now_epoch_ms() }));
    }
}

#[cfg(test)]
#[path = "events_tests.rs"]
mod tests;
