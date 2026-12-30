//! Rust-native level-triggered download orchestrator for `transfer-core`.
//!
//! Unifies desired-state reconciliation, fenced leases, decoupled Control-Plane
//! GCRA + Data-Plane Gradient2/AIMD controllers, JIT CONWIP pull pipelining,
//! Failure Escalation Lattice, and Two-Level WDRR + Penalty Box fairness.

pub use mossdl_scheduler_core::{escalation, fsm, host_control, item_prober};
mod host_signals;
mod package_gate;
#[cfg(test)]
mod tests;

use std::collections::{BTreeMap, HashMap, VecDeque};
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use escalation::{
    classify_and_escalate, BlastRadiusTracker, EscalationAction, EscalationDecision,
    FailureSignal, FailureStage,
};
use fsm::{ResolvedUrlLease, TaskFsmState, TaskRecord};
use host_control::HostController;

const RESYNC_BOUND_MS: u64 = 250;
const URL_SAFETY_MARGIN_MS: u64 = 5_000;
const RESOLVE_LEASE_TTL_MS: u64 = 45_000;
const DOWNLOAD_LEASE_TTL_MS: u64 = 60_000;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DispatchGrant {
    pub task_id: String,
    pub host: String,
    pub route_id: String,
    pub lease_epoch: u64,
    pub is_canary: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReconcileResult {
    pub admit_download: Vec<DispatchGrant>,
    pub admit_resolve: Vec<DispatchGrant>,
    pub reclaimed_leases: Vec<String>,
    pub invalidated_urls: Vec<String>,
    pub next_wakeup_ms: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OutcomeReport {
    pub task_id: String,
    pub lease_epoch: Option<u64>,
    pub stage: FailureStage,
    pub host: String,
    #[serde(default = "default_route")]
    pub route_id: String,
    pub ok: bool,
    #[serde(default)]
    pub http_status: Option<u16>,
    #[serde(default)]
    pub retry_after_s: Option<f64>,
    #[serde(default)]
    pub body_sig: String,
    #[serde(default)]
    pub transport_err: String,
    #[serde(default)]
    pub duration_ms: Option<f64>,
    #[serde(default)]
    pub ttfb_ms: Option<f64>,
    #[serde(default)]
    pub aggregate_goodput_bps: Option<f64>,
    #[serde(default)]
    pub active_width: Option<usize>,
    #[serde(default)]
    pub has_alternate_route: bool,
    #[serde(default)]
    pub url_lease: Option<ResolvedUrlLease>,
    #[serde(default)]
    pub wait_until_ms: Option<u64>,
    #[serde(default)]
    pub now_ms: u64,
}

fn default_route() -> String {
    "direct".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OutcomeResponse {
    pub accepted: bool,
    pub stale_epoch: bool,
    pub new_state: TaskFsmState,
    pub lease_epoch: u64,
    pub not_before_at_ms: u64,
    pub escalation: Option<EscalationDecision>,
}

struct Inner {
    tasks: HashMap<String, TaskRecord>,
    hosts: HashMap<(String, String), HostController>,
    blast_radius: BlastRadiusTracker,
    global_data_cap: usize,
    global_resolve_cap: usize,
    wdrr_rotation: VecDeque<String>,
    wdrr_deficits: HashMap<String, i64>,
    seq: u64,
    jitter_counter: u64,
}

impl Default for Inner {
    fn default() -> Self {
        Self {
            tasks: HashMap::new(),
            hosts: HashMap::new(),
            blast_radius: BlastRadiusTracker::default(),
            global_data_cap: 6,
            global_resolve_cap: 3,
            wdrr_rotation: VecDeque::new(),
            wdrr_deficits: HashMap::new(),
            seq: 0,
            jitter_counter: 1,
        }
    }
}

impl Inner {
    fn next_jitter_unit(&mut self) -> f64 {
        // Deterministic splitmix-style pseudo-random in [0.15, 0.95] for testability and smooth spread.
        self.jitter_counter = self.jitter_counter.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        let frac = ((self.jitter_counter >> 33) as f64) / ((1u64 << 31) as f64);
        0.15 + 0.80 * frac.clamp(0.0, 1.0)
    }

    fn host_ctrl(&mut self, host: &str, route_id: &str) -> &mut HostController {
        let key = (host.to_lowercase(), route_id.to_string());
        self.hosts
            .entry(key)
            .or_insert_with(|| HostController::new(host, route_id))
    }

    fn sync_task(&mut self, mut record: TaskRecord) -> TaskRecord {
        if let Some(existing) = self.tasks.get(&record.task_id) {
            record.insertion_seq = existing.insertion_seq;
            if record.lease_epoch == 0 {
                record.lease_epoch = existing.lease_epoch;
            }
        } else {
            self.seq = self.seq.saturating_add(1);
            record.insertion_seq = self.seq;
        }
        let id = record.task_id.clone();
        self.tasks.insert(id, record.clone());
        record
    }

    fn reconcile(&mut self, now_ms: u64) -> ReconcileResult {
        let mut reclaimed_leases = Vec::new();
        let mut invalidated_urls = Vec::new();
        let mut next_wakeup_ms = now_ms.saturating_add(RESYNC_BOUND_MS);

        // 1. Reclaim expired leases, promote elapsed BackoffWait, and expire stale URL leases.
        let mut expired_ages: Vec<(String, String, u64)> = Vec::new();
        for task in self.tasks.values_mut() {
            if task.reclaim_expired_lease(now_ms) {
                reclaimed_leases.push(task.task_id.clone());
            }
            if task.state == TaskFsmState::BackoffWait && !task.paused {
                if task.not_before_at_ms <= now_ms {
                    task.state = TaskFsmState::Queued;
                } else {
                    next_wakeup_ms = next_wakeup_ms.min(task.not_before_at_ms);
                }
            }
            if task.state == TaskFsmState::ReadyLeased {
                let stale = match &task.url_lease {
                    Some(lease) => !lease.is_valid(now_ms, URL_SAFETY_MARGIN_MS, &task.route_id),
                    None => true,
                };
                if stale {
                    if let Some(lease) = task.url_lease.take() {
                        let age = now_ms.saturating_sub(lease.resolved_at_ms);
                        expired_ages.push((task.source_host.clone(), task.route_id.clone(), age));
                    }
                    task.state = TaskFsmState::Queued;
                    invalidated_urls.push(task.task_id.clone());
                }
            }
        }
        for (h, r, age) in expired_ages {
            self.host_ctrl(&h, &r).jit.observe_url_expired(age);
        }

        // 2. Count current active data-plane and pipeline work per (host, route).
        let mut active_dl_total = 0usize;
        let mut active_res_total = 0usize;
        let mut active_dl_by_host: HashMap<(String, String), usize> = HashMap::new();
        let mut active_dl_by_src: HashMap<(String, String), usize> = HashMap::new();
        let mut min_rem_by_src: HashMap<(String, String), f64> = HashMap::new();
        let mut pipe_by_src: HashMap<(String, String), usize> = HashMap::new();

        for task in self.tasks.values() {
            let src_key = (task.source_host.to_lowercase(), task.route_id.clone());
            match task.state {
                TaskFsmState::Downloading => {
                    active_dl_total += 1;
                    let data_key = (task.effective_data_host().to_lowercase(), task.route_id.clone());
                    *active_dl_by_host.entry(data_key).or_insert(0) += 1;
                    *active_dl_by_src.entry(src_key.clone()).or_insert(0) += 1;
                    let rem = task.estimated_remaining_ms();
                    min_rem_by_src
                        .entry(src_key)
                        .and_modify(|v| *v = v.min(rem))
                        .or_insert(rem);
                }
                TaskFsmState::Resolving => {
                    active_res_total += 1;
                    *pipe_by_src.entry(src_key).or_insert(0) += 1;
                }
                TaskFsmState::ReadyLeased => {
                    *pipe_by_src.entry(src_key).or_insert(0) += 1;
                }
                _ => {}
            }
        }

        // 3. Dispatch Data-Plane downloads for ReadyLeased tasks (WDRR + Penalty Box).
        let ready_ordered = self.wdrr_candidates(now_ms, TaskFsmState::ReadyLeased);
        let mut admit_download = Vec::new();
        for task_id in ready_ordered {
            if active_dl_total >= self.global_data_cap {
                break;
            }
            let (data_host, route_id) = match self.tasks.get(&task_id) {
                Some(t) => (t.effective_data_host().to_lowercase(), t.route_id.clone()),
                None => continue,
            };
            let key = (data_host.clone(), route_id.clone());
            let cur_active = *active_dl_by_host.get(&key).unwrap_or(&0);
            let ctrl = self.host_ctrl(&data_host, &route_id);
            let width = ctrl.data_ctrl.effective_width();
            if cur_active >= width {
                continue;
            }
            let (allowed, wait_ms, is_canary) = ctrl.data_cb.try_admit(now_ms);
            if !allowed {
                next_wakeup_ms = next_wakeup_ms.min(now_ms.saturating_add(wait_ms));
                continue;
            }
            if let Some(task) = self.tasks.get_mut(&task_id) {
                let epoch = task.grant_lease("transfer-core", now_ms, DOWNLOAD_LEASE_TTL_MS, TaskFsmState::Downloading);
                let src_key = (task.source_host.to_lowercase(), route_id.clone());
                active_dl_total += 1;
                *active_dl_by_host.entry(key).or_insert(0) += 1;
                *active_dl_by_src.entry(src_key.clone()).or_insert(0) += 1;
                if let Some(p) = pipe_by_src.get_mut(&src_key) {
                    *p = p.saturating_sub(1);
                }
                admit_download.push(DispatchGrant {
                    task_id,
                    host: data_host,
                    route_id,
                    lease_epoch: epoch,
                    is_canary,
                });
            }
        }

        // 4. JIT CONWIP Pull for Queued tasks -> Resolving (GCRA + Ctrl CB gated).
        let queued_ordered = self.wdrr_candidates(now_ms, TaskFsmState::Queued);
        let mut admit_resolve = Vec::new();
        for task_id in queued_ordered {
            if active_res_total >= self.global_resolve_cap {
                break;
            }
            let (src_host, route_id) = match self.tasks.get(&task_id) {
                Some(t) => (t.source_host.to_lowercase(), t.route_id.clone()),
                None => continue,
            };
            let src_key = (src_host.clone(), route_id.clone());
            let cur_dl = *active_dl_by_src.get(&src_key).unwrap_or(&0);
            let cur_pipe = *pipe_by_src.get(&src_key).unwrap_or(&0);
            let min_rem = min_rem_by_src.get(&src_key).copied();
            let ctrl = self.host_ctrl(&src_host, &route_id);
            let target_width = ctrl.data_ctrl.effective_width();
            if !ctrl.jit.should_pull_resolve(cur_dl, cur_pipe, target_width, min_rem) {
                continue;
            }
            let (cb_ok, cb_wait, is_canary) = ctrl.ctrl_cb.try_admit(now_ms);
            if !cb_ok {
                next_wakeup_ms = next_wakeup_ms.min(now_ms.saturating_add(cb_wait));
                continue;
            }
            if let Err(gcra_wait) = ctrl.ctrl_gcra.try_admit(now_ms) {
                if is_canary {
                    ctrl.ctrl_cb.canary_in_flight = false;
                }
                next_wakeup_ms = next_wakeup_ms.min(now_ms.saturating_add(gcra_wait));
                continue;
            }
            if let Some(task) = self.tasks.get_mut(&task_id) {
                let epoch = task.grant_lease("python-resolver", now_ms, RESOLVE_LEASE_TTL_MS, TaskFsmState::Resolving);
                active_res_total += 1;
                *pipe_by_src.entry(src_key).or_insert(0) += 1;
                admit_resolve.push(DispatchGrant {
                    task_id,
                    host: src_host,
                    route_id,
                    lease_epoch: epoch,
                    is_canary,
                });
            }
        }

        ReconcileResult {
            admit_download,
            admit_resolve,
            reclaimed_leases,
            invalidated_urls,
            next_wakeup_ms,
        }
    }

    /// Two-Level Weighted Deficit Round Robin (WDRR) across hosts + Penalty Box within each host.
    fn wdrr_candidates(&mut self, now_ms: u64, target_state: TaskFsmState) -> Vec<String> {
        let mut by_group: BTreeMap<String, Vec<&TaskRecord>> = BTreeMap::new();
        for task in self.tasks.values() {
            if task.state != target_state || task.paused || task.not_before_at_ms > now_ms {
                continue;
            }
            let group = if !task.package_key.is_empty() {
                task.package_key.clone()
            } else {
                task.source_host.to_lowercase()
            };
            by_group.entry(group).or_default().push(task);
        }
        for group in by_group.keys() {
            if !self.wdrr_rotation.iter().any(|g| g == group) {
                self.wdrr_rotation.push_back(group.clone());
            }
        }
        let mut queues: HashMap<String, VecDeque<String>> = HashMap::new();
        for (group, mut items) in by_group {
            // Level 2 Penalty Box: healthy (penalty_tier=0) tasks always run ahead of
            // chronically failing/flapping siblings regardless of user priority.
            items.sort_by_key(|t| (t.penalty_tier, -t.priority, t.insertion_seq));
            queues.insert(group, items.into_iter().map(|t| t.task_id.clone()).collect());
        }
        let mut out = Vec::new();
        let max_rounds = queues.values().map(VecDeque::len).sum::<usize>() + 1;
        for _ in 0..max_rounds {
            let active_groups = self.wdrr_rotation.len();
            if active_groups == 0 || queues.is_empty() {
                break;
            }
            let mut progressed = false;
            for _ in 0..active_groups {
                let Some(group) = self.wdrr_rotation.pop_front() else {
                    break;
                };
                let Some(q) = queues.get_mut(&group) else {
                    continue;
                };
                let deficit = self.wdrr_deficits.entry(group.clone()).or_insert(0);
                *deficit += 1;
                if let Some(tid) = q.pop_front() {
                    *deficit -= 1;
                    out.push(tid);
                    progressed = true;
                }
                if !q.is_empty() {
                    self.wdrr_rotation.push_back(group);
                } else {
                    queues.remove(&group);
                }
            }
            if !progressed {
                break;
            }
        }
        out
    }

    fn report_outcome(&mut self, report: OutcomeReport) -> Result<OutcomeResponse, String> {
        let Some(existing) = self.tasks.get(&report.task_id) else {
            return Err(format!("unknown task_id: {}", report.task_id));
        };
        if !existing.verify_epoch(report.lease_epoch) {
            return Ok(OutcomeResponse {
                accepted: false,
                stale_epoch: true,
                new_state: existing.state,
                lease_epoch: existing.lease_epoch,
                not_before_at_ms: existing.not_before_at_ms,
                escalation: None,
            });
        }

        let jitter = self.next_jitter_unit();
        let is_dns_err = report.transport_err.to_lowercase().contains("dns")
            || report.transport_err.to_lowercase().contains("nxdomain")
            || report.transport_err.to_lowercase().contains("enetunreach");
        self.blast_radius
            .record_outcome(&report.host, report.now_ms, report.ok, is_dns_err);
        let local_offline = self.blast_radius.is_local_offline(report.now_ms);

        if report.ok {
            let ctrl = self.host_ctrl(&report.host, &report.route_id);
            match report.stage {
                FailureStage::Resolve => {
                    ctrl.ctrl_cb.record_success();
                    ctrl.ctrl_gcra.observe_success();
                    if let Some(dur) = report.duration_ms {
                        ctrl.jit.observe_resolve_ms(dur);
                    }
                }
                FailureStage::Data | FailureStage::Verify => {
                    let recovered = ctrl.data_cb.record_success();
                    if recovered {
                        // Conservative half-start on canary recovery to prevent thundering herd.
                        ctrl.data_ctrl.limit = (ctrl.data_ctrl.limit * 0.5).floor().max(1.0);
                    }
                    ctrl.data_ctrl.observe_window(
                        report.ttfb_ms,
                        report.aggregate_goodput_bps.unwrap_or(0.0),
                        report.active_width.unwrap_or(1),
                    );
                }
            }
            let task = self.tasks.get_mut(&report.task_id).unwrap();
            task.lease_owner = None;
            task.lease_expires_at_ms = None;
            task.consecutive_failures = 0;
            task.penalty_tier = 0;
            if let Some(wait_until) = report.wait_until_ms {
                task.merge_not_before(wait_until);
            }
            match report.stage {
                FailureStage::Resolve => {
                    if let Some(lease) = report.url_lease {
                        if !lease.storage_host.is_empty() {
                            task.storage_host = lease.storage_host.clone();
                        }
                        task.url_lease = Some(lease);
                        task.state = TaskFsmState::ReadyLeased;
                    } else {
                        task.state = TaskFsmState::Queued;
                    }
                }
                FailureStage::Data | FailureStage::Verify => {
                    task.url_lease = None;
                    task.state = TaskFsmState::Completed;
                }
            }
            return Ok(OutcomeResponse {
                accepted: true,
                stale_epoch: false,
                new_state: task.state,
                lease_epoch: task.lease_epoch,
                not_before_at_ms: task.not_before_at_ms,
                escalation: None,
            });
        }

        // Failure path: classify through Escalation Lattice + update decoupled controller.
        let signal = FailureSignal {
            stage: report.stage,
            http_status: report.http_status,
            body_sig: report.body_sig.clone(),
            transport_err: report.transport_err.clone(),
            retry_after_s: report.retry_after_s,
        };
        let (has_alt_mirror, mut attempts) = {
            let t = self.tasks.get(&report.task_id).unwrap();
            (t.has_alternate_mirror, t.attempts.clone())
        };
        let decision = classify_and_escalate(
            &signal,
            &mut attempts,
            report.has_alternate_route,
            has_alt_mirror,
            local_offline,
        );

        let mut backoff_ms = 0u64;
        let host_degraded = self.blast_radius.host_is_degraded(&report.host, report.now_ms);
        if decision.blast_radius != escalation::BlastRadius::LocalEnv {
            let ctrl = self.host_ctrl(&report.host, &report.route_id);
            match report.stage {
                FailureStage::Resolve => {
                    if decision.severe_host_pressure || host_degraded {
                        ctrl.ctrl_gcra.observe_rate_limit(report.now_ms, report.retry_after_s);
                        backoff_ms = ctrl.ctrl_cb.record_failure(report.now_ms, report.retry_after_s, decision.severe_host_pressure, jitter);
                    } else if matches!(decision.action, EscalationAction::ReSolveCaptcha) {
                        // Captcha is a normal flow step, not a transport failure: gently pace GCRA only.
                        let gentle = ((ctrl.ctrl_gcra.emission_ms as f64) * 1.2) as u64;
                        ctrl.ctrl_gcra.emission_ms = gentle.min(ctrl.ctrl_gcra.max_emission_ms);
                    }
                }
                FailureStage::Data | FailureStage::Verify => {
                    if decision.severe_host_pressure || host_degraded {
                        ctrl.data_ctrl.observe_congestion(decision.severe_host_pressure);
                        backoff_ms = ctrl.data_cb.record_failure(report.now_ms, report.retry_after_s, decision.severe_host_pressure, jitter);
                    } else if matches!(decision.action, EscalationAction::RetrySameUrl) {
                        backoff_ms = 1_500;
                    }
                }
            }
        } else if matches!(decision.action, EscalationAction::GlobalOfflineWait) {
            backoff_ms = 5_000;
        }

        let task = self.tasks.get_mut(&report.task_id).unwrap();
        task.lease_epoch = task.lease_epoch.saturating_add(1);
        task.lease_owner = None;
        task.lease_expires_at_ms = None;
        task.attempts = attempts;
        if decision.invalidate_url_lease {
            task.url_lease = None;
        }
        if decision.blast_radius == escalation::BlastRadius::TaskLocal {
            task.consecutive_failures = task.consecutive_failures.saturating_add(1);
            task.penalty_tier = task.consecutive_failures.min(4) as u8;
        }
        if let Some(wait_until) = report.wait_until_ms {
            task.merge_not_before(wait_until);
        }
        if backoff_ms > 0 {
            task.merge_not_before(report.now_ms.saturating_add(backoff_ms));
        }

        task.state = match decision.action {
            EscalationAction::PermanentFail => TaskFsmState::FailedPermanent,
            EscalationAction::PauseForUser => TaskFsmState::NeedsUser,
            EscalationAction::ReSolveCaptcha => TaskFsmState::ChallengeWait,
            EscalationAction::RetrySameUrl
            | EscalationAction::ReResolveUrl
            | EscalationAction::RotateRouteOrIp
            | EscalationAction::CrossMirrorFailover
            | EscalationAction::HostBackoff
            | EscalationAction::GlobalOfflineWait => {
                if task.not_before_at_ms > report.now_ms {
                    TaskFsmState::BackoffWait
                } else {
                    TaskFsmState::Queued
                }
            }
        };

        Ok(OutcomeResponse {
            accepted: true,
            stale_epoch: false,
            new_state: task.state,
            lease_epoch: task.lease_epoch,
            not_before_at_ms: task.not_before_at_ms,
            escalation: Some(decision),
        })
    }
}

/// Thread-safe handle owned by `transfer-core`'s JSON-RPC server.
#[derive(Default)]
pub struct Orchestrator {
    inner: Mutex<Inner>,
}

impl Orchestrator {
    pub fn request(&self, method: &str, params: &Value) -> Result<Value, String> {
        let mut inner = self.inner.lock().map_err(|_| "orchestrator mutex poisoned".to_string())?;
        match method {
            "orchestrator_configure" => {
                if let Some(cap) = params.get("global_data_cap").and_then(Value::as_u64) {
                    inner.global_data_cap = (cap as usize).max(1);
                }
                if let Some(cap) = params.get("global_resolve_cap").and_then(Value::as_u64) {
                    inner.global_resolve_cap = (cap as usize).max(1);
                }
                Ok(json!({
                    "global_data_cap": inner.global_data_cap,
                    "global_resolve_cap": inner.global_resolve_cap,
                }))
            }
            "orchestrator_sync_task" => {
                let record: TaskRecord =
                    serde_json::from_value(params.clone()).map_err(|e| format!("invalid task record: {e}"))?;
                let saved = inner.sync_task(record);
                serde_json::to_value(saved).map_err(|e| e.to_string())
            }
            "orchestrator_remove_task" => {
                let id = params.get("task_id").and_then(Value::as_str).unwrap_or_default();
                let removed = inner.tasks.remove(id).is_some();
                Ok(json!({ "removed": removed }))
            }
            "orchestrator_reconcile" => {
                let now_ms = params.get("now_ms").and_then(Value::as_u64).unwrap_or_else(now_unix_ms);
                let result = inner.reconcile(now_ms);
                serde_json::to_value(result).map_err(|e| e.to_string())
            }
            "orchestrator_acquire_ctrl" => {
                let host = params.get("host").and_then(Value::as_str).unwrap_or_default();
                let route_id = params.get("route_id").and_then(Value::as_str).unwrap_or("direct");
                let now_ms = params.get("now_ms").and_then(Value::as_u64).unwrap_or_else(now_unix_ms);
                let ctrl = inner.host_ctrl(host, route_id);
                let (cb_ok, cb_wait, is_canary) = ctrl.ctrl_cb.try_admit(now_ms);
                if !cb_ok {
                    return Ok(json!({
                        "allowed": false,
                        "wait_ms": cb_wait,
                        "cb_state": ctrl.ctrl_cb.state,
                        "is_canary": false,
                    }));
                }
                match ctrl.ctrl_gcra.try_admit(now_ms) {
                    Ok(()) => Ok(json!({
                        "allowed": true,
                        "wait_ms": 0,
                        "cb_state": ctrl.ctrl_cb.state,
                        "is_canary": is_canary,
                    })),
                    Err(wait_ms) => {
                        if is_canary {
                            ctrl.ctrl_cb.canary_in_flight = false;
                        }
                        Ok(json!({
                            "allowed": false,
                            "wait_ms": wait_ms,
                            "cb_state": ctrl.ctrl_cb.state,
                            "is_canary": false,
                        }))
                    }
                }
            }
            "orchestrator_report_outcome" => {
                let mut report: OutcomeReport =
                    serde_json::from_value(params.clone()).map_err(|e| format!("invalid outcome report: {e}"))?;
                if report.now_ms == 0 {
                    report.now_ms = now_unix_ms();
                }
                let resp = inner.report_outcome(report)?;
                serde_json::to_value(resp).map_err(|e| e.to_string())
            }
            "orchestrator_reset_host" => {
                let host = params.get("host").and_then(Value::as_str).unwrap_or_default().to_lowercase();
                for ((h, _), ctrl) in inner.hosts.iter_mut() {
                    if host.is_empty() || h == &host {
                        ctrl.ctrl_cb.reset();
                        ctrl.data_cb.reset();
                    }
                }
                Ok(json!({ "reset": true, "host": host }))
            }
            "orchestrator_host_signal" => {
                let now_ms = params.get("now_ms").and_then(Value::as_u64).unwrap_or_else(now_unix_ms);
                host_signals::host_signal(&mut inner, params, now_ms)
            }
            "orchestrator_host_width_sample" => host_signals::host_width_sample(&mut inner, params),
            "orchestrator_item_width_tick" => {
                let now_ms = params.get("now_ms").and_then(Value::as_u64).unwrap_or_else(now_unix_ms);
                host_signals::item_width_tick(&mut inner, params, now_ms)
            }
            "orchestrator_hydrate_item_ceiling" => {
                let now_ms = params.get("now_ms").and_then(Value::as_u64).unwrap_or_else(now_unix_ms);
                host_signals::hydrate_item_ceiling(&mut inner, params, now_ms)
            }
            "orchestrator_package_gate" => package_gate::package_gate(params),
            "orchestrator_host_pace" => {
                let now_ms = params.get("now_ms").and_then(Value::as_u64).unwrap_or_else(now_unix_ms);
                host_signals::host_pace(&mut inner, params, now_ms)
            }
            "orchestrator_host_status" => {
                let now_ms = params.get("now_ms").and_then(Value::as_u64).unwrap_or_else(now_unix_ms);
                Ok(host_signals::host_status(&inner, now_ms))
            }
            "orchestrator_snapshot" => {
                let hosts: Vec<&HostController> = inner.hosts.values().collect();
                let tasks: Vec<&TaskRecord> = inner.tasks.values().collect();
                Ok(json!({
                    "global_data_cap": inner.global_data_cap,
                    "global_resolve_cap": inner.global_resolve_cap,
                    "host_count": hosts.len(),
                    "task_count": tasks.len(),
                    "hosts": hosts,
                    "tasks": tasks,
                }))
            }
            other => Err(format!("unknown orchestrator method: {other}")),
        }
    }
}

fn now_unix_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}
