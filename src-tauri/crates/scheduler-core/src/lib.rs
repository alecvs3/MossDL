//! `mossdl-scheduler-core`: Pure, deterministic, I/O-free scheduling math for MossDL.
//!
//! Enforces `ORCH-G3` (no clocks, no randomness, no SQLite, no network, no filesystem).
//! Shared between `mossdl-control-plane` (live orchestrator) and `transfer-core`.

pub mod admission;
pub mod bandwidth;
pub mod escalation;
pub mod fairness;
pub mod fsm;
pub mod host_control;
pub mod item_prober;
pub mod package_gate;
pub mod recovery;
pub mod watchdog;

#[cfg(test)]
mod recovery_tests;
#[cfg(test)]
mod sim_tests;

use admission::{reconcile_admission, ReconcilePlan, WorldState};
use fairness::WdrrFairness;
use fsm::TaskFsmState;
use host_control::HostController;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use watchdog::{StallWatchdog, WatchdogAction, WatchdogTaskSnapshot};

/// Strict legal transitions on durable `tasks.state` (`ORCH-G4`).
///
/// Terminal states (`Completed`, `FailedPermanent`) never rewind from stale worker
/// events; explicit user retry/redownload must allocate a new revision/attempt.
pub fn is_legal_state_transition(from: TaskFsmState, to: TaskFsmState) -> bool {
    if from == to {
        return true;
    }
    match from {
        TaskFsmState::Queued => matches!(
            to,
            TaskFsmState::Resolving
                | TaskFsmState::ReadyLeased
                | TaskFsmState::Downloading
                | TaskFsmState::BackoffWait
                | TaskFsmState::NeedsUser
                | TaskFsmState::FailedPermanent
        ),
        TaskFsmState::Resolving => matches!(
            to,
            TaskFsmState::ChallengeWait
                | TaskFsmState::ReadyLeased
                | TaskFsmState::Downloading
                | TaskFsmState::BackoffWait
                | TaskFsmState::NeedsUser
                | TaskFsmState::Queued
                | TaskFsmState::FailedPermanent
        ),
        TaskFsmState::ChallengeWait => matches!(
            to,
            TaskFsmState::Resolving
                | TaskFsmState::ReadyLeased
                | TaskFsmState::BackoffWait
                | TaskFsmState::NeedsUser
                | TaskFsmState::Queued
                | TaskFsmState::FailedPermanent
        ),
        TaskFsmState::ReadyLeased => matches!(
            to,
            TaskFsmState::Downloading
                | TaskFsmState::Resolving
                | TaskFsmState::BackoffWait
                | TaskFsmState::Queued
                | TaskFsmState::FailedPermanent
        ),
        TaskFsmState::Downloading => matches!(
            to,
            TaskFsmState::Resolving
                | TaskFsmState::BackoffWait
                | TaskFsmState::Queued
                | TaskFsmState::NeedsUser
                | TaskFsmState::Completed
                | TaskFsmState::FailedPermanent
        ),
        TaskFsmState::BackoffWait => matches!(
            to,
            TaskFsmState::Queued
                | TaskFsmState::Resolving
                | TaskFsmState::Downloading
                | TaskFsmState::FailedPermanent
        ),
        TaskFsmState::NeedsUser => matches!(
            to,
            TaskFsmState::Queued
                | TaskFsmState::Resolving
                | TaskFsmState::BackoffWait
                | TaskFsmState::FailedPermanent
        ),
        TaskFsmState::Completed | TaskFsmState::FailedPermanent => false,
    }
}

/// Local outcomes that MUST NEVER trip host circuit breakers or shrink host width (`ORCH-G5d`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum LocalFaultKind {
    PausedByUser,
    CanceledByUser,
    NeedsUser,
    CoreUnavailable,
    DiskFullEnospc,
    VpnDisconnected,
}

/// Top-level pure orchestrator state engine consumed by `mossdl-control-plane`.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct SchedulerEngine {
    pub hosts: HashMap<(String, String), HostController>,
    pub fairness: WdrrFairness,
    pub watchdog: StallWatchdog,
}

impl SchedulerEngine {
    pub fn new() -> Self {
        Self {
            hosts: HashMap::new(),
            fairness: WdrrFairness::new(1),
            watchdog: StallWatchdog::default(),
        }
    }

    /// Level-triggered admission pass. Pure function of `(now_ms, world, self)`.
    pub fn reconcile(&mut self, now_ms: u64, world: &WorldState) -> ReconcilePlan {
        reconcile_admission(now_ms, world, &mut self.hosts, &mut self.fairness)
    }

    /// Evaluate startup stalls and dead-stream single-retry restarts (`ORCH-G6`).
    pub fn evaluate_watchdog(
        &mut self,
        now_ms: u64,
        tasks: &[WatchdogTaskSnapshot],
    ) -> Vec<WatchdogAction> {
        self.watchdog.evaluate(now_ms, tasks)
    }

    /// Record an explicit host refusal (429 / throttling 403 / 503 / Retry-After).
    pub fn record_host_refusal(
        &mut self,
        host: &str,
        route_id: &str,
        now_ms: u64,
        retry_after_s: Option<f64>,
        jitter_unit: f64,
    ) -> u64 {
        let key = (host.to_ascii_lowercase(), route_id.to_string());
        let ctrl = self.hosts.entry(key).or_default();
        let delay = ctrl.data_cb.record_failure(now_ms, retry_after_s, true, jitter_unit);
        ctrl.data_ctrl.begin_sample(None);
        ctrl.data_ctrl.observe_congestion(true);
        delay
    }

    /// Record a local fault (`ORCH-G5d`): clears any in-flight canary without tripping
    /// the host breaker or shrinking host concurrency width.
    pub fn record_local_fault(&mut self, host: &str, route_id: &str, _kind: LocalFaultKind) {
        let key = (host.to_ascii_lowercase(), route_id.to_string());
        if let Some(ctrl) = self.hosts.get_mut(&key) {
            ctrl.data_cb.canary_in_flight = false;
        }
    }
}
