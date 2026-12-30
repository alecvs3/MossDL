//! Event-driven Tokio Reconcile Pump, Dynamic Timer Wheel, 2s Watchdog, and Unified Controls.
//!
//! Enforces:
//! - Bounded Tokio runtime (`worker_threads(2)`) — no unbounded `std::thread::spawn` per task.
//! - `#![deny(clippy::await_holding_lock)]` — no std::sync::Mutex ever held across `.await`.
//! - Global speed limit applied via `set_bandwidth` without per-transfer overwrites.
//! - Live `OrchestratorSnapshot` (`engine_paused`, `active_tasks`, `queue_waits`, `hosts_refusing`).

use crate::control_plane::dev_log::DevLogSink;
use crate::control_plane::direct_transfer::VpnProbe;
use crate::control_plane::disk_ledger::DiskLedger;
use crate::control_plane::events::ControlPlaneEventHub;
use crate::control_plane::store::RustTaskStore;
use crate::orchestrator::db_actor::DbActor;
use crate::orchestrator::engine_runs::{Control, EngineRuns};
use crate::orchestrator::host_feedback::{note_progress, CanarySlot};
use crate::orchestrator::moving::Moves;
use crate::orchestrator::link_cache::EphemeralLinkCache;
use crate::orchestrator::runner::{
    now_ms, run_orchestrated_task, ActiveRunsMap, ResolveEngineCall,
    RetryBookkeeping, RunnerContext, SharedCoreSession,
};
use crate::orchestrator::speed_limits::{SentLimits, SpeedLimits};
use crate::orchestrator::unpack::Unpacking;
use crate::orchestrator::OrchestratorMode;
use mossdl_scheduler_core::admission::{Directive, QueueWait};
use mossdl_scheduler_core::bandwidth::{allocate_per_task_limits, ActiveTransferBandwidthInput};
use mossdl_scheduler_core::host_control::CircuitState;
use mossdl_scheduler_core::watchdog::{WatchdogAction, WatchdogTaskSnapshot};
use mossdl_scheduler_core::SchedulerEngine;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock, RwLock};
use std::time::Duration;
use tokio::runtime::{Handle, Runtime};
use tokio::sync::Notify;

/// Longer than a worker gets to stop by itself.
const UNPACK_STOP: Duration = Duration::from_secs(6);

#[derive(Debug, Clone, Default)]
pub struct OrchestratorSnapshot {
    pub mode: OrchestratorMode,
    pub engine_paused: bool,
    pub active_tasks: usize,
    pub queue_waits: HashMap<String, QueueWait>,
    pub hosts_refusing: Vec<String>,
    pub global_bandwidth_bps: Option<u64>,
}

pub struct RustOrchestrator {
    runtime: Mutex<Option<Runtime>>,
    pub(super) runtime_handle: Handle,
    pub(super) db: Arc<DbActor>,
    pub(super) ledger: Arc<DiskLedger>,
    session: SharedCoreSession,
    dev_log: Option<Arc<DevLogSink>>,
    engine_caller: Arc<OnceLock<ResolveEngineCall>>,
    limits: Arc<SpeedLimits>,
    link_cache: Arc<EphemeralLinkCache>,
    engine: Arc<Mutex<SchedulerEngine>>,
    pub(super) active: ActiveRunsMap,
    engine_runs: Arc<EngineRuns>,
    pub(super) unpacking: Arc<Unpacking>,
    pub(super) moves: Arc<Moves>,
    explicit_starts: Arc<Mutex<HashSet<String>>>,
    retries: Arc<Mutex<RetryBookkeeping>>,
    snapshot: Arc<RwLock<OrchestratorSnapshot>>,
    wakeup: Arc<Notify>,
    closed: Arc<AtomicBool>,
    epoch: Arc<AtomicU64>,
    local_hour_override: Arc<Mutex<Option<u8>>>,
}

impl RustOrchestrator {
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn start(
        store: Arc<RustTaskStore>,
        events: Arc<ControlPlaneEventHub>,
        ledger: Arc<DiskLedger>,
        dev_log: Option<Arc<DevLogSink>>,
        core_path: PathBuf,
        archive_worker_path: Option<PathBuf>,
        engine_caller: Option<ResolveEngineCall>,
        vpn: VpnProbe,
    ) -> Result<Arc<Self>, String> {
        let db = DbActor::spawn(store.db_path(), Arc::clone(&store), dev_log.clone())?;
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .max_blocking_threads(32)
            .thread_name("mossdl-orch-worker")
            .enable_all()
            .build()
            .map_err(|e| format!("failed to build orchestrator tokio runtime: {e}"))?;

        let session: SharedCoreSession = Arc::new(Mutex::new(None));
        let limits: Arc<SpeedLimits> = Arc::default();
        let link_cache: Arc<EphemeralLinkCache> = Arc::default();
        let engine = Arc::new(Mutex::new(SchedulerEngine::new()));
        let active: ActiveRunsMap = Arc::new(Mutex::new(HashMap::new()));
        let engine_runs: Arc<EngineRuns> = Arc::default();
        let unpacking: Arc<Unpacking> = Arc::default();
        let moves: Arc<Moves> = Arc::default();
        let explicit_starts = Arc::new(Mutex::new(HashSet::new()));
        let retries = Arc::new(Mutex::new(RetryBookkeeping::default()));
        let snapshot = Arc::new(RwLock::new(OrchestratorSnapshot::default()));
        let wakeup = Arc::new(Notify::new());
        let closed = Arc::new(AtomicBool::new(false));
        let epoch = Arc::new(AtomicU64::new(1));
        let local_hour_override = Arc::new(Mutex::new(None));

        let engine_caller_slot = Arc::new(OnceLock::new());
        if let Some(call) = engine_caller {
            let _ = engine_caller_slot.set(call);
        }

        let runner_ctx = Arc::new(RunnerContext {
            db: Arc::clone(&db),
            events,
            ledger: Arc::clone(&ledger),
            dev_log: dev_log.clone(),
            core_path,
            archive_worker_path,
            engine_caller: Arc::clone(&engine_caller_slot),
            link_cache: Arc::clone(&link_cache),
            session: Arc::clone(&session),
            limits: Arc::clone(&limits),
            engine: Arc::clone(&engine),
            active: Arc::clone(&active),
            engine_runs: Arc::clone(&engine_runs),
            unpacking: Arc::clone(&unpacking),
            moves: Arc::clone(&moves),
            retries: Arc::clone(&retries),
            wakeup: Arc::clone(&wakeup),
            vpn,
        });

        let runtime_handle = runtime.handle().clone();
        let orch = Arc::new(Self {
            runtime: Mutex::new(Some(runtime)),
            runtime_handle: runtime_handle.clone(),
            db,
            ledger,
            session,
            dev_log,
            engine_caller: engine_caller_slot,
            limits,
            link_cache,
            engine,
            active,
            engine_runs,
            unpacking,
            moves,
            explicit_starts,
            retries,
            snapshot,
            wakeup,
            closed,
            epoch,
            local_hour_override,
        });

        orch.repeat_moves();
        let loop_orch = Arc::downgrade(&orch);
        runtime_handle.spawn(async move {
            let mut last_watchdog = now_ms();
            let mut sent_limits = SentLimits::default();

            loop {
                let Some(this) = loop_orch.upgrade() else {
                    break;
                };
                if this.closed.load(Ordering::Acquire) {
                    break;
                }

                let next_sleep = this.reconcile_once(
                    &runner_ctx,
                    &mut last_watchdog,
                    &mut sent_limits,
                );
                let notify = Arc::clone(&this.wakeup);
                drop(this);

                tokio::select! {
                    _ = notify.notified() => {}
                    _ = tokio::time::sleep(next_sleep) => {}
                }
            }
        });

        Ok(orch)
    }

    fn current_mode(&self) -> OrchestratorMode {
        self.db.store().scheduler_mode()
    }

    fn current_local_hour(&self) -> u8 {
        if let Some(h) = *self.local_hour_override.lock().unwrap_or_else(|p| p.into_inner()) {
            return h % 24;
        }
        // Fast local hour from OS wall clock (outside pure scheduler-core).
        #[cfg(windows)]
        {
            use windows_sys::Win32::System::SystemInformation::GetLocalTime;
            use windows_sys::Win32::Foundation::SYSTEMTIME;
            let mut st: SYSTEMTIME = unsafe { std::mem::zeroed() };
            unsafe { GetLocalTime(&mut st) };
            (st.wHour as u8) % 24
        }
        // Queue hours are local time, which std cannot tell; SQLite can.
        #[cfg(not(windows))]
        {
            self.db.local_hour()
        }
    }

    fn reconcile_once(
        &self,
        runner_ctx: &Arc<RunnerContext>,
        last_watchdog_ms: &mut u64,
        sent_limits: &mut SentLimits,
    ) -> Duration {
        let mode = self.current_mode();
        if !mode.rust_pump_enabled() {
            if let Ok(mut snap) = self.snapshot.write() {
                snap.mode = mode;
                snap.active_tasks = self.active.lock().map(|m| m.len()).unwrap_or(0);
            }
            return Duration::from_secs(2);
        }

        let now = now_ms();
        let explicit = self
            .explicit_starts
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clone();
        let (not_before, streaks) = {
            let r = self.retries.lock().unwrap_or_else(|p| p.into_inner());
            (r.not_before_ms.clone(), r.failure_streaks.clone())
        };

        let allow_any_backend = mode == OrchestratorMode::RustAuthoritative;
        let engine_runs = self.engines_downloads();
        let world = match self.db.load_world_state(
            self.current_local_hour(),
            &explicit,
            &not_before,
            &streaks,
            &engine_runs,
            allow_any_backend,
        ) {
            Ok(w) => w,
            Err(e) => {
                if let Some(ref sink) = self.dev_log {
                    sink.record(
                        "WARN",
                        "orchestrator",
                        "orch:pump",
                        &format!("[ORCH_WORLD_READ_FAILED] {e}"),
                        None,
                        None,
                        None,
                        None,
                        None,
                    );
                }
                return Duration::from_millis(500);
            }
        };

        let (plan, hosts_refusing) = {
            let mut eng = self.engine.lock().unwrap_or_else(|p| p.into_inner());
            note_progress(&mut eng, &self.active, now);
            let plan = eng.reconcile(now, &world);
            let refusing: Vec<String> = eng
                .hosts
                .iter()
                .filter(|(_, ctrl)| ctrl.data_cb.state != CircuitState::Closed)
                .map(|((h, _), _)| h.clone())
                .collect();
            (plan, refusing)
        };

        // Step 6C: Push per-task weighted max-min fair-share bandwidth caps live via `set_transfer_bandwidth`.
        let mut active_bw_inputs: Vec<ActiveTransferBandwidthInput> = world
            .active_tasks
            .iter()
            .map(|a| ActiveTransferBandwidthInput {
                task_id: a.task_id.clone(),
                queue_id: a.queue_id.clone(),
                provider: a.provider.clone(),
                account_ref: a.account_ref.clone(),
                weight: 1,
            })
            .collect();
        for d in &plan.directives {
            if let Directive::DispatchDownload { task_id, .. } = d {
                if let Some(q) = world.queued_tasks.iter().find(|t| &t.task_id == task_id) {
                    active_bw_inputs.push(ActiveTransferBandwidthInput {
                        task_id: q.task_id.clone(),
                        queue_id: q.queue_id.clone(),
                        provider: q.provider.clone(),
                        account_ref: q.account_ref.clone(),
                        weight: (q.priority.clamp(0, 10) as u32) + 1,
                    });
                }
            }
        }
        let per_task_alloc = allocate_per_task_limits(
            plan.global_bandwidth_bps,
            &world.bandwidth_profiles,
            &active_bw_inputs,
            world.local_hour,
        );
        let caps = per_task_alloc.iter().map(|(id, cap)| (id.clone(), cap.unwrap_or(0))).collect();
        if let Err(e) = sent_limits.sync(&self.limits, &self.session, plan.global_bandwidth_bps, caps) {
            self.log("WARN", "[ORCH_SPEED_LIMIT] The speed limit was not set; trying again", None, json!({ "error": e }));
        }

        // Dispatch admitted downloads onto the bounded blocking pool.
        for directive in &plan.directives {
            if let Directive::DispatchDownload { task_id, host, route_id, is_canary } = directive {
                let canary = is_canary.then(|| CanarySlot::new(&self.engine, &self.wakeup, host, route_id));
                let already_active = self
                    .active
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .contains_key(task_id);
                if already_active {
                    continue;
                }
                let ep = self.epoch.fetch_add(1, Ordering::AcqRel);
                match self
                    .db
                    .acquire_rust_lease_mode(task_id, ep, "downloading", allow_any_backend)
                {
                    Ok(Some(lease)) => {
                        let ctx = Arc::clone(runner_ctx);
                        let tid = task_id.clone();
                        self.runtime_handle.spawn_blocking(move || {
                            let _canary = canary;
                            run_orchestrated_task(ctx, tid, lease);
                        });
                    }
                    Ok(None) => {}
                    Err(e) => {
                        if let Some(ref sink) = self.dev_log {
                            sink.record(
                                "WARN",
                                "orchestrator",
                                "orch:lease",
                                &format!("[ORCH_LEASE_FAILED] {e}"),
                                None,
                                Some(task_id.clone()),
                                None,
                                None,
                                None,
                            );
                        }
                    }
                }
            }
        }

        // 2s Startup & Dead-Stream Watchdog (ORCH-G6: ceiling strictly preserved).
        if now.saturating_sub(*last_watchdog_ms) >= 2_000 {
            *last_watchdog_ms = now;
            let snaps: Vec<WatchdogTaskSnapshot> = self
                .active
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .iter()
                .map(|(id, info)| WatchdogTaskSnapshot {
                    task_id: id.clone(),
                    host: info.host.clone(),
                    state: "downloading".into(),
                    completed_bytes: info.completed_bytes,
                    speed_bps: info.speed_bps,
                    legitimately_waiting: false,
                    has_started_streaming: info.completed_bytes > 0,
                    stall_restart_count: info.stall_restarts,
                })
                .collect();
            let wd_actions = self
                .engine
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .evaluate_watchdog(now, &snaps);
            for act in wd_actions {
                match act {
                    WatchdogAction::EmitStartupStallWarning {
                        task_id,
                        state,
                        elapsed_ms,
                    } => {
                        if let Some(ref sink) = self.dev_log {
                            sink.record(
                                "WARN",
                                "orchestrator",
                                "orch:watchdog",
                                &format!(
                                    "[STALL DETECTED] Task {task_id} stalled in {state} for {}s",
                                    elapsed_ms / 1000
                                ),
                                None,
                                Some(task_id),
                                None,
                                None,
                                None,
                            );
                        }
                    }
                    WatchdogAction::RestartDeadStreamOnce {
                        task_id,
                        host,
                        productive_siblings,
                        ..
                    } => {
                        if let Some(ref sink) = self.dev_log {
                            sink.record(
                                "WARN",
                                "orchestrator",
                                "orch:watchdog",
                                &format!(
                                    "[STORAGE_HOST_STALL_DROPPED] Restarting stalled stream on {host} once ({productive_siblings} productive siblings); host ceiling unchanged"
                                ),
                                None,
                                Some(task_id.clone()),
                                None,
                                None,
                                None,
                            );
                        }
                        self.signal_active_stop(&task_id, "stall_restart");
                    }
                }
            }
        }

        // Update live snapshot state for lock-free ui_snapshot reads.
        let active_count = self.active.lock().map(|m| m.len()).unwrap_or(0);
        if let Ok(mut snap) = self.snapshot.write() {
            snap.mode = mode;
            snap.engine_paused = world.engine_paused;
            snap.active_tasks = active_count;
            snap.queue_waits = plan.waits;
            snap.hosts_refusing = hosts_refusing;
            snap.global_bandwidth_bps = plan.global_bandwidth_bps;
        }

        let max_sleep_ms = 2_000_u64;
        if let Some(wake_ms) = plan.next_wakeup_ms {
            let delta = wake_ms.saturating_sub(now).clamp(25, max_sleep_ms);
            Duration::from_millis(delta)
        } else if active_count > 0 || !world.queued_tasks.is_empty() {
            Duration::from_millis(250)
        } else {
            Duration::from_millis(max_sleep_ms)
        }
    }

    /// The downloads the engine has now; one that has ended is forgotten.
    fn engines_downloads(&self) -> HashSet<String> {
        let mut ids = self.engine_runs.ids();
        ids.retain(|id| {
            self.engine_runs.has(&self.db, id).unwrap_or_else(|e| {
                self.log("WARN", "[ORCH_ENGINE_STATE] Could not read a download the engine has", Some(id), json!({ "error": e }));
                true
            })
        });
        ids
    }

    pub(super) fn log(&self, level: &str, message: &str, task_id: Option<&str>, context: Value) {
        if let Some(sink) = &self.dev_log {
            sink.record(level, "orchestrator", "orch:pump", message, None, task_id.map(String::from), None, Some(context), None);
        }
    }

    /// The Python engine is gone: the downloads it had, which nobody runs now.
    pub(crate) fn engine_gone(&self) -> Vec<String> {
        self.engine_runs.engine_gone()
    }

    fn signal_active_stop(&self, task_id: &str, kind: &str) -> bool {
        let info = {
            // Held until the request is noted: a runner that hands over leaves the list first and looks after.
            let active = self.active.lock().unwrap_or_else(|p| p.into_inner());
            let Some(info) = active.get(task_id).cloned() else {
                return false;
            };
            *info.stop_kind.lock().unwrap_or_else(|p| p.into_inner()) = Some(kind.to_string());
            info.stop_requested.store(true, Ordering::Release);
            if kind != "stall_restart" {
                // Seen by a runner that has no transfer yet: still looking the link up, or waiting to resume.
                *info.stop.asked.lock().unwrap_or_else(|p| p.into_inner()) = Some(kind.to_string());
                info.stop.changed.notify_all();
            }
            info
        };
        if kind != "stall_restart" {
            info.stop.browser.cancel();
        }
        let rpc = if kind == "cancel" || kind == "stall_restart" {
            "cancel"
        } else {
            "pause"
        };
        let mut slot = self.session.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(core) = slot.as_mut() {
            if !core.exited() {
                let _ = core.request(rpc, json!({ "transfer_id": task_id }));
            }
        }
        true
    }

    pub fn wake(&self) {
        self.wakeup.notify_one();
    }

    pub fn set_engine_caller(&self, call: ResolveEngineCall) {
        let _ = self.engine_caller.set(call);
    }

    /// `engine_alive`: the Python engine is running. A download it had is nobody's once it is not.
    pub(super) fn engine_has(&self, task_id: &str, engine_alive: bool) -> Result<bool, String> {
        if engine_alive {
            return self.engine_runs.has(&self.db, task_id);
        }
        Ok(self.engine_runs.being_asked(task_id))
    }

    pub fn enqueue(&self, task_id: &str, expected_revision: Option<i64>, engine_alive: bool) -> Result<Control, String> {
        if self.moves.has(task_id) {
            self.db.store().after_move(task_id, "start")?;
            return Ok(Control::Done(true));
        }
        if self.engine_has(task_id, engine_alive)? {
            return Ok(Control::Engine);
        }
        let allow_any_backend = self.current_mode() == OrchestratorMode::RustAuthoritative;
        let ok = self
            .db
            .enqueue_task_mode(task_id, expected_revision, allow_any_backend)?;
        if ok {
            self.explicit_starts
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .insert(task_id.to_string());
            if let Ok(mut retries) = self.retries.lock() {
                retries.forget(task_id);
            }
            self.wake();
        } else {
            self.log("WARN", "[ORCH_NOT_QUEUED] The download cannot be started from its state", Some(task_id), json!({}));
        }
        Ok(Control::Done(ok))
    }

    pub fn pause_task(&self, task_id: &str, reason: Option<&str>, engine_alive: bool) -> Result<Control, String> {
        self.stop_task(task_id, "pause", reason.or(Some("Paused by user")), engine_alive)
    }

    pub fn cancel_task(&self, task_id: &str, engine_alive: bool) -> Result<Control, String> {
        self.stop_task(task_id, "cancel", None, engine_alive)
    }

    pub(super) fn stop_task(&self, task_id: &str, kind: &str, reason: Option<&str>, engine_alive: bool) -> Result<Control, String> {
        self.explicit_starts
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .remove(task_id);
        if kind == "cancel" {
            self.link_cache.evict(task_id);
            self.cancel_move(task_id);
        }
        if self.moves.has(task_id) && !self.is_active(task_id) {
            // Paused already; it only does not go on afterwards.
            self.db.store().after_move(task_id, "")?;
            return Ok(Control::Done(true));
        }
        // Both: a download that is just finishing starts unpacking next.
        let stopped = self.signal_active_stop(task_id, kind);
        let unpacking = kind == "cancel" && self.unpacking.stop(task_id);
        if stopped {
            // The answer shows the stopped download, and a Resume right after it finds one that can start.
            self.wait_until_stopped(task_id, Duration::from_secs(15));
        }
        if unpacking || stopped {
            return Ok(Control::Done(true));
        }
        if self.engine_has(task_id, engine_alive)? {
            return Ok(Control::Engine);
        }
        let changed = self.db.pause_or_cancel(task_id, if kind == "cancel" { "canceled" } else { "paused" }, reason)?;
        self.wake();
        Ok(Control::Done(changed))
    }

    pub(crate) fn unpacking(&self) -> Arc<Unpacking> {
        Arc::clone(&self.unpacking)
    }

    /// Stop unpacking by job. False when the job is not one that runs here.
    pub fn cancel_unpacking(&self, job_id: &str) -> bool {
        self.unpacking.stop_job(job_id)
    }

    pub fn stop_for_delete(&self, task_id: &str) {
        self.explicit_starts
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .remove(task_id);
        self.link_cache.evict(task_id);
        self.cancel_move(task_id);
        self.signal_active_stop(task_id, "cancel");
        // Its files are closed then.
        self.wait_until_stopped(task_id, Duration::from_secs(5));
        if !self.unpacking.stop_and_wait(task_id, UNPACK_STOP) {
            self.log("WARN", "[UNPACK_STILL_STOPPING] The archive worker has not ended yet", Some(task_id), json!({}));
        }
    }

    fn wait_until_stopped(&self, task_id: &str, most: Duration) {
        let deadline = std::time::Instant::now() + most;
        while self.active.lock().unwrap_or_else(|p| p.into_inner()).contains_key(task_id) {
            if std::time::Instant::now() >= deadline {
                self.log("WARN", "[ORCH_STILL_STOPPING] The download has not stopped yet", Some(task_id), json!({ "waited_s": most.as_secs() }));
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    pub fn set_engine_paused(&self, paused: bool) -> Result<(), String> {
        self.db.set_engine_paused(paused)?;
        if paused {
            let active_ids: Vec<String> = self
                .active
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .keys()
                .cloned()
                .collect();
            for id in active_ids {
                self.signal_active_stop(&id, "pause");
            }
            self.pause_engines_downloads();
        }
        self.wake();
        Ok(())
    }

    fn pause_engines_downloads(&self) {
        let ids = self.engines_downloads();
        let Some(engine) = self.engine_caller.get().filter(|_| !ids.is_empty()) else {
            return;
        };
        for id in ids {
            if let Err(e) = engine("pause_task", json!({ "id": id, "_rust_handed_off": true })) {
                self.log("ERROR", "[ORCH_ENGINE_STOP] The engine did not pause the download", Some(&id), json!({ "error": e }));
            }
        }
    }

    pub fn snapshot(&self) -> OrchestratorSnapshot {
        self.snapshot
            .read()
            .map(|g| g.clone())
            .unwrap_or_default()
    }

    pub fn set_local_hour_override(&self, hour: Option<u8>) {
        *self
            .local_hour_override
            .lock()
            .unwrap_or_else(|p| p.into_inner()) = hour;
        self.wake();
    }

    #[cfg(test)]
    pub fn kill_core_for_test(&self) -> bool {
        let mut slot = self.session.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(core) = slot.as_mut() {
            core.kill_now();
            return true;
        }
        false
    }

    #[cfg(test)]
    pub(super) fn engine_for_test(&self) -> &Mutex<SchedulerEngine> {
        &self.engine
    }

    #[cfg(test)]
    pub(super) fn link_cache_for_test(&self) -> &EphemeralLinkCache {
        &self.link_cache
    }

    #[cfg(test)]
    pub fn active_count(&self) -> usize {
        self.active.lock().map(|m| m.len()).unwrap_or(0)
    }

    pub fn shutdown(&self) {
        if self.closed.swap(true, Ordering::AcqRel) {
            return;
        }
        self.wakeup.notify_waiters();
        let active_ids: Vec<String> = self
            .active
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .keys()
            .cloned()
            .collect();
        for id in active_ids {
            self.signal_active_stop(&id, "pause");
        }
        if !self.moves.close(UNPACK_STOP) {
            self.log("WARN", "[ORCH_STILL_MOVING] Closing before every move has stopped", None, json!({}));
        }
        if !self.unpacking.close(UNPACK_STOP) {
            self.log("WARN", "[UNPACK_STILL_STOPPING] Closing before every archive worker has ended", None, json!({}));
        }
        let _ = self.db.release_all_rust_leases();
        if let Ok(mut slot) = self.session.lock() {
            *slot = None;
        }
        self.db.shutdown();
        if let Ok(mut rt) = self.runtime.lock() {
            if let Some(runtime) = rt.take() {
                runtime.shutdown_background();
            }
        }
    }
}

impl Drop for RustOrchestrator {
    fn drop(&mut self) {
        self.shutdown();
    }
}
