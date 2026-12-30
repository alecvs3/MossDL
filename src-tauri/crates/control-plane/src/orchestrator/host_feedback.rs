//! What the scheduler learns about a host from its downloads, and the slot of a host's test download.

use crate::orchestrator::runner::{now_ms, ActiveRunsMap, RunnerContext};
use mossdl_scheduler_core::SchedulerEngine;
use std::collections::HashSet;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::sync::Notify;

/// Held by a test download from its admission to its end. Dropping it frees the slot on every way out:
/// not started, any result, a pause, a delete, a stopped transfer-core or a panic.
pub(super) struct CanarySlot {
    engine: Arc<Mutex<SchedulerEngine>>,
    host: String,
    route_id: String,
    wakeup: Arc<Notify>,
}

impl CanarySlot {
    pub(super) fn new(engine: &Arc<Mutex<SchedulerEngine>>, wakeup: &Arc<Notify>, host: &str, route_id: &str) -> Self {
        Self { engine: Arc::clone(engine), host: host.into(), route_id: route_id.into(), wakeup: Arc::clone(wakeup) }
    }
}

impl Drop for CanarySlot {
    fn drop(&mut self) {
        self.engine.lock().unwrap_or_else(|p| p.into_inner()).release_canary(&self.host, &self.route_id);
        self.wakeup.notify_one();
    }
}

/// Hosts whose downloads are moving, so that a long file reopens its host after a refusal.
pub(super) fn note_progress(engine: &mut SchedulerEngine, active: &ActiveRunsMap, now: u64) {
    let moving: HashSet<(String, String)> = active
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .values()
        .filter(|run| run.speed_bps > 0.0)
        .map(|run| (run.host.clone(), run.route_id.clone()))
        .collect();
    for (host, route_id) in moving {
        engine.record_host_progress(&host, &route_id, now);
    }
}

/// A download finished: its speed times the host's parallel downloads approximates the host's total,
/// as in `window_sample` of `engine/host_control.py`.
pub(super) fn succeeded(ctx: &RunnerContext, host: &str, route_id: &str, bytes: u64, took: Duration) {
    let width = {
        let active = ctx.active.lock().unwrap_or_else(|p| p.into_inner());
        active.values().filter(|run| run.host == host && run.route_id == route_id).count().max(1)
    };
    let seconds = took.as_secs_f64();
    let goodput = if bytes > 0 && seconds > 0.0 { bytes as f64 / seconds * width as f64 } else { 0.0 };
    let mut engine = ctx.engine.lock().unwrap_or_else(|p| p.into_inner());
    engine.record_host_success(host, route_id, now_ms(), goodput, width);
}

/// A download failed without host pressure. A full disk says nothing about the host.
pub(super) fn failed(ctx: &RunnerContext, host: &str, route_id: &str, error: &str) {
    if !crate::wave2::reliability::is_disk_space_error(error) {
        ctx.engine.lock().unwrap_or_else(|p| p.into_inner()).record_transfer_failure(host, route_id);
    }
}
