//! Durable task finite state machine, monotonic fencing tokens, and signed-URL leases.

use serde::{Deserialize, Serialize};

/// Durable control-plane states for a download task.
///
/// Invariant: no retryable error may transition into a terminal state.
/// Transient network, HTTP 429/5xx, expired URLs, and worker crashes transition
/// only to `BackoffWait` or `Queued` with an explicit finite `not_before_at_ms`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TaskFsmState {
    Queued,
    Resolving,
    ChallengeWait,
    ReadyLeased,
    Downloading,
    BackoffWait,
    NeedsUser,
    Completed,
    FailedPermanent,
}

#[allow(dead_code)]
impl TaskFsmState {
    pub fn is_terminal(self) -> bool {
        matches!(self, Self::Completed | Self::FailedPermanent)
    }

    pub fn is_runnable(self) -> bool {
        matches!(self, Self::Queued | Self::ReadyLeased | Self::BackoffWait)
    }
}

/// Explicit TTL-guarded direct download URL bound to a route and fencing epoch.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ResolvedUrlLease {
    pub direct_url: String,
    pub storage_host: String,
    pub route_id: String,
    pub resolved_at_ms: u64,
    pub expires_at_ms: u64,
    #[serde(default)]
    pub single_use: bool,
    pub fencing_epoch: u64,
}

impl ResolvedUrlLease {
    /// True when the lease is still fresh enough to dial the CDN on `active_route`.
    pub fn is_valid(&self, now_ms: u64, safety_margin_ms: u64, active_route: &str) -> bool {
        if self.direct_url.is_empty() {
            return false;
        }
        if !self.route_id.is_empty() && !active_route.is_empty() && self.route_id != active_route {
            return false;
        }
        now_ms.saturating_add(safety_margin_ms) < self.expires_at_ms
    }
}

/// Per-rung escalation attempt counters (never silently skipped).
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct AttemptVector {
    pub same: u32,
    pub resolve: u32,
    pub captcha: u32,
    pub route: u32,
}

/// Control-plane task record tracked by the level-triggered reconciler.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskRecord {
    pub task_id: String,
    pub source_host: String,
    #[serde(default)]
    pub storage_host: String,
    #[serde(default = "default_route")]
    pub route_id: String,
    #[serde(default)]
    pub package_key: String,
    #[serde(default)]
    pub priority: i32,
    #[serde(default)]
    pub paused: bool,
    #[serde(default = "default_state")]
    pub state: TaskFsmState,
    #[serde(default)]
    pub lease_epoch: u64,
    #[serde(default)]
    pub lease_owner: Option<String>,
    #[serde(default)]
    pub lease_expires_at_ms: Option<u64>,
    #[serde(default)]
    pub not_before_at_ms: u64,
    #[serde(default)]
    pub penalty_tier: u8,
    #[serde(default)]
    pub consecutive_failures: u32,
    #[serde(default)]
    pub attempts: AttemptVector,
    #[serde(default)]
    pub url_lease: Option<ResolvedUrlLease>,
    #[serde(default)]
    pub remaining_bytes: u64,
    #[serde(default)]
    pub speed_bps: f64,
    #[serde(default)]
    pub has_alternate_mirror: bool,
    #[serde(default)]
    pub insertion_seq: u64,
}

fn default_route() -> String {
    "direct".to_string()
}

fn default_state() -> TaskFsmState {
    TaskFsmState::Queued
}

impl TaskRecord {
    /// Merge any wait deadline via idempotent `max` to eliminate stacked double timers.
    pub fn merge_not_before(&mut self, deadline_ms: u64) {
        if deadline_ms > self.not_before_at_ms {
            self.not_before_at_ms = deadline_ms;
        }
    }

    /// Issue a new fenced lease for an activity (resolve or download).
    pub fn grant_lease(&mut self, owner: &str, now_ms: u64, ttl_ms: u64, next_state: TaskFsmState) -> u64 {
        self.lease_epoch = self.lease_epoch.saturating_add(1);
        self.lease_owner = Some(owner.to_string());
        self.lease_expires_at_ms = Some(now_ms.saturating_add(ttl_ms));
        self.state = next_state;
        self.lease_epoch
    }

    /// Reject stale/zombie worker callbacks whose fencing epoch no longer matches.
    pub fn verify_epoch(&self, reported_epoch: Option<u64>) -> bool {
        match reported_epoch {
            Some(ep) if ep > 0 => ep == self.lease_epoch,
            _ => true,
        }
    }

    /// Reclaim an expired worker lease cleanly and invalidate stale direct URLs.
    pub fn reclaim_expired_lease(&mut self, now_ms: u64) -> bool {
        if !matches!(self.state, TaskFsmState::Resolving | TaskFsmState::Downloading) {
            return false;
        }
        let Some(exp) = self.lease_expires_at_ms else {
            return false;
        };
        if now_ms < exp {
            return false;
        }
        self.lease_epoch = self.lease_epoch.saturating_add(1);
        self.lease_owner = None;
        self.lease_expires_at_ms = None;
        self.state = TaskFsmState::Queued;
        true
    }

    /// Estimated remaining transfer duration (ms) for JIT CONWIP lookahead.
    pub fn estimated_remaining_ms(&self) -> f64 {
        if self.remaining_bytes == 0 {
            return 0.0;
        }
        let floor_bps = 256.0 * 1024.0;
        let rate = self.speed_bps.max(floor_bps);
        (self.remaining_bytes as f64 / rate) * 1000.0
    }

    /// Effective data-plane host (prefers CDN storage host when known).
    pub fn effective_data_host(&self) -> &str {
        if let Some(ref lease) = self.url_lease {
            if !lease.storage_host.is_empty() {
                return &lease.storage_host;
            }
        }
        if !self.storage_host.is_empty() {
            return &self.storage_host;
        }
        &self.source_host
    }
}
