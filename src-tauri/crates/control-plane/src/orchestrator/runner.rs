//! Orchestrated task execution with RAII lease/ledger guards, fail-closed VPN/route checks,
//! 10 Hz in-memory / 1 Hz SQLite progress flush, `transfer-core` crash respawn, and retries.

use crate::control_plane::rename_file;
use crate::orchestrator::moving::{self, Moves};
use crate::control_plane::core_session::CoreSession;
use crate::control_plane::direct_transfer::link::refused;
use crate::control_plane::dev_log::DevLogSink;
use crate::control_plane::direct_transfer::{may_go_direct, Stop, VpnProbe, VpnWatch};
use crate::control_plane::direct_url::{build_transfer_core_download_params, DirectProbeMeta};
use crate::control_plane::disk_ledger::DiskLedger;
use crate::control_plane::events::{ControlPlaneEventHub, ProgressDeltaEvent};
use crate::orchestrator::found_link;
use crate::orchestrator::db_actor::{AcquiredLease, DbActor};
use crate::orchestrator::engine_runs::EngineRuns;
use crate::orchestrator::host_feedback;
use crate::orchestrator::link_cache::EphemeralLinkCache;
use crate::orchestrator::lookup::{look_up, Looked};
use crate::orchestrator::route_gate::{self, Gate};
use crate::orchestrator::speed_limits::SpeedLimits;
use crate::orchestrator::unpack::{self, Unpacking};
use crate::wave2::reliability::{classify_transport_signal, parse_retry_after, RetryPolicy};
use mossdl_scheduler_core::{LocalFaultKind, SchedulerEngine};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tokio::sync::Notify;
use url::Url;

pub type ResolveEngineCall = Arc<dyn Fn(&str, Value) -> Result<Value, String> + Send + Sync>;

pub(crate) type SharedCoreSession = Arc<Mutex<Option<CoreSession>>>;

#[derive(Clone)]
pub struct ActiveRunInfo {
    pub lease_id: String,
    pub attempt: i64,
    pub host: String,
    pub route_id: String,
    pub completed_bytes: u64,
    pub speed_bps: f64,
    pub stall_restarts: u32,
    pub stop_requested: Arc<AtomicBool>,
    pub stop_kind: Arc<Mutex<Option<String>>>,
    pub(crate) stop: Arc<Stop>,
}

pub type ActiveRunsMap = Arc<Mutex<HashMap<String, ActiveRunInfo>>>;

/// Shared retry/backoff & failure-streak state updated by finished task runners.
#[derive(Default)]
pub struct RetryBookkeeping {
    pub not_before_ms: HashMap<String, u64>,
    pub failure_streaks: HashMap<String, u32>,
    pub stall_restarts: HashMap<String, u32>,
    /// How often transfer-core stopped during a download, and the most bytes it had by then.
    /// New addresses found in a row for a download whose link ended, and the bytes at the last one.
    pub(super) link_finds: HashMap<String, (usize, u64)>,
    pub core_stops: HashMap<String, (u32, u64)>,
}

impl RetryBookkeeping {
    /// The user started it, or it is done: earlier failures no longer count.
    pub fn forget(&mut self, task_id: &str) {
        self.not_before_ms.remove(task_id);
        self.failure_streaks.remove(task_id);
        self.stall_restarts.remove(task_id);
        self.core_stops.remove(task_id);
        self.link_finds.remove(task_id);
    }

    /// Count a stop of transfer-core. Returns how many came in a row without new bytes.
    fn core_stopped(&mut self, task_id: &str, bytes: u64) -> u32 {
        let (count, best) = self.core_stops.entry(task_id.to_owned()).or_default();
        if bytes > *best {
            (*count, *best) = (0, bytes);
        }
        *count += 1;
        *count
    }
}

/// Stops of transfer-core in a row, without new bytes, after which a download fails.
pub(super) const MAX_CORE_STOPS: u32 = 5;

pub struct RunnerContext {
    pub db: Arc<DbActor>,
    pub events: Arc<ControlPlaneEventHub>,
    pub ledger: Arc<DiskLedger>,
    pub dev_log: Option<Arc<DevLogSink>>,
    pub core_path: PathBuf,
    pub archive_worker_path: Option<PathBuf>,
    pub engine_caller: Arc<OnceLock<ResolveEngineCall>>,
    pub link_cache: Arc<EphemeralLinkCache>,
    pub(crate) session: SharedCoreSession,
    pub limits: Arc<SpeedLimits>,
    pub engine: Arc<Mutex<SchedulerEngine>>,
    pub active: ActiveRunsMap,
    pub engine_runs: Arc<EngineRuns>,
    pub unpacking: Arc<Unpacking>,
    pub moves: Arc<Moves>,
    pub retries: Arc<Mutex<RetryBookkeeping>>,
    pub wakeup: Arc<Notify>,
    pub(crate) vpn: VpnProbe,
}

/// RAII cleanup guard (`ORCH-G5b`): releases disk reservation, active slot, and live progress
/// on normal exit, error, or cancellation, then wakes the reconcile pump immediately.
struct TaskLeaseGuard {
    task_id: String,
    lease_id: String,
    attempt: i64,
    ledger: Arc<DiskLedger>,
    db: Arc<DbActor>,
    active: ActiveRunsMap,
    wakeup: Arc<Notify>,
}

impl Drop for TaskLeaseGuard {
    fn drop(&mut self) {
        self.ledger.release(&self.task_id);
        self.db.store().clear_live_progress(&self.task_id, self.attempt);
        if let Ok(mut map) = self.active.lock() {
            if map
                .get(&self.task_id)
                .is_some_and(|info| info.lease_id == self.lease_id)
            {
                map.remove(&self.task_id);
            }
        }
        self.wakeup.notify_one();
    }
}

pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

pub(crate) fn core_request_with_bw(
    session: &SharedCoreSession,
    core_path: &Path,
    dev_log: Option<Arc<DevLogSink>>,
    limits: &SpeedLimits,
    method: &str,
    params: Value,
) -> Result<std::sync::mpsc::Receiver<Value>, String> {
    let mut slot = session.lock().unwrap_or_else(|p| p.into_inner());
    let respawned = slot.as_mut().is_none_or(CoreSession::exited);
    if respawned {
        limits.first_request(slot.insert(CoreSession::spawn(core_path, dev_log)?))?;
    }
    slot.as_mut()
        .ok_or_else(|| "transfer-core unavailable".to_string())?
        .request(method, params)
}

pub fn run_orchestrated_task(
    ctx: Arc<RunnerContext>,
    task_id: String,
    lease: AcquiredLease,
) {
    let host = Url::parse(&lease.source_url)
        .ok()
        .and_then(|u| u.host_str().map(|h| h.to_ascii_lowercase()))
        .unwrap_or_default();
    let route_id = lease
        .route_profile_id
        .clone()
        .unwrap_or_else(|| "direct".into());
    let stop_requested = Arc::new(AtomicBool::new(false));
    let stop_kind: Arc<Mutex<Option<String>>> = Arc::new(Mutex::new(None));
    let stall_restarts = ctx
        .retries
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .stall_restarts
        .get(&task_id)
        .copied()
        .unwrap_or(0);

    let stop: Arc<Stop> = Arc::default();

    {
        let mut active = ctx.active.lock().unwrap_or_else(|p| p.into_inner());
        active.insert(
            task_id.clone(),
            ActiveRunInfo {
                lease_id: lease.lease_id.clone(),
                attempt: lease.attempt_count,
                host: host.clone(),
                route_id: route_id.clone(),
                completed_bytes: lease.completed_bytes,
                speed_bps: 0.0,
                stall_restarts,
                stop_requested: Arc::clone(&stop_requested),
                stop_kind: Arc::clone(&stop_kind),
                stop: Arc::clone(&stop),
            },
        );
    }
    // Everything was paused after the lease and before this download could be told.
    if ctx.db.store().flag("engine_paused").unwrap_or(false) {
        *stop_kind.lock().unwrap_or_else(|p| p.into_inner()) = Some("pause".into());
        stop_requested.store(true, Ordering::Release);
        *stop.asked.lock().unwrap_or_else(|p| p.into_inner()) = Some("pause".into());
    }

    let guard = TaskLeaseGuard {
        task_id: task_id.clone(),
        lease_id: lease.lease_id.clone(),
        attempt: lease.attempt_count,
        ledger: Arc::clone(&ctx.ledger),
        db: Arc::clone(&ctx.db),
        active: Arc::clone(&ctx.active),
        wakeup: Arc::clone(&ctx.wakeup),
    };

    let settings = match ctx.db.store().get_settings() {
        Ok(s) => s,
        Err(e) => {
            let _ = ctx.db.complete_or_fail(
                &task_id,
                &lease.lease_id,
                "failed",
                None,
                None,
                Some(&e),
                None,
                false,
                None,
            );
            return;
        }
    };

    // 1. Fail-closed route / VPN check (ORCH-G5a), by the native path's rules.
    let finish = |end: route_gate::End| {
        route_gate::finish(&ctx, &task_id, &lease, &host, &route_id, &stop, end)
    };
    let mut route = match route_gate::admit(&ctx, &settings, &task_id, lease.route_profile_id.as_deref()) {
        Gate::Go(route) => route,
        Gate::End(end) => return finish(end),
    };

    match ctx.db.store().get_task(&task_id) {
        Ok(Some(task)) if task["selected_item_ids"].as_array().is_some_and(|ids| !ids.is_empty()) => {
            return finish(route_gate::End::HandOver("only some files of a folder are wanted".into()));
        }
        Ok(_) => {}
        Err(e) => return finish(route_gate::End::Failed(e)),
    }
    if found_link::is_playlist(&lease.filename, &lease.source_url) {
        return finish(route_gate::End::HandOver("the link is a list of media pieces".into()));
    }

    // 1b. Step 6B: find the file's address for non-generic/unresolved tasks, kept in memory only.
    let mut effective_url = lease.source_url.clone();
    let mut effective_filename = lease.filename.clone();
    let mut effective_size = lease.size;
    let mut effective_accept_ranges = lease.accept_ranges;
    let mut effective_headers: HashMap<String, String> = HashMap::new();

    let mut checksum = None;
    let lookup_started = Instant::now();
    let mut just_found = false;
    let looked_up = lease.provider != "generic" || effective_filename.is_empty();
    if looked_up {
        let looked = look_up(&ctx, &task_id, &lease, &route, &stop);
        // A VPN drop during the lookup explains whatever it answered.
        if matches!(&looked, Looked::End(end) if !matches!(end, route_gate::End::Stopped)) && route_gate::vpn_lost(&ctx, &settings, &route) {
            return finish(route_gate::End::vpn_off(&route));
        }
        match looked {
            Looked::Found(link) => {
                effective_url = link.direct_url.clone();
                match found_link::settle(&ctx, &task_id, &lease, &link) {
                    Ok(name) => effective_filename = name,
                    Err(end) => return finish(end),
                }
                just_found = link.cached_at >= lookup_started;
                checksum = link.checksum.clone();
                effective_size = link.size.or(effective_size);
                effective_accept_ranges = link.accept_ranges;
                effective_headers = link.merged_headers();
            }
            Looked::End(end) => return finish(end),
        }
    }

    // 2. Destination path, symlink & DiskLedger reservation (ORCH-G5b).
    let dir = Path::new(&lease.destination);
    let filename = if effective_filename.is_empty() {
        Url::parse(&effective_url)
            .ok()
            .and_then(|u| u.path_segments().and_then(|mut s| s.next_back()).map(String::from))
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| format!("{task_id}.bin"))
    } else {
        effective_filename
    };

    if !dir.is_absolute()
        || [".part", ".part.ranges.json"].iter().any(|suffix| {
            dir.join(format!("{filename}{suffix}"))
                .symlink_metadata()
                .is_ok_and(|m| !m.is_file())
        })
    {
        let _ = ctx.db.complete_or_fail(
            &task_id,
            &lease.lease_id,
            "failed",
            None,
            None,
            Some("Invalid or unsafe destination path"),
            None,
            false,
            None,
        );
        return;
    }

    if dir.join(&filename).symlink_metadata().is_ok() {
        if lease.duplicate_strategy != "skip" {
            return finish(route_gate::End::HandOver("a file with this name exists".into()));
        }
        let msg = format!("{filename} already exists in the download folder");
        let _ = ctx.db.complete_or_fail(
            &task_id,
            &lease.lease_id,
            "failed",
            None,
            None,
            Some(&msg),
            None,
            false,
            None,
        );
        return;
    }

    if let Err(e) = std::fs::create_dir_all(dir) {
        let msg = format!("Failed to create destination folder: {e}");
        let _ = ctx.db.complete_or_fail(
            &task_id,
            &lease.lease_id,
            "failed",
            None,
            None,
            Some(&msg),
            None,
            false,
            None,
        );
        return;
    }

    if let Err(e) = ctx
        .ledger
        .reserve(&task_id, dir, effective_size, lease.completed_bytes)
    {
        // ORCH-G5d: ENOSPC is a local fault — never trips host breaker!
        if let Ok(mut eng) = ctx.engine.lock() {
            eng.record_local_fault(&host, &route_id, LocalFaultKind::DiskFullEnospc);
        }
        // The engine checks again and then asks the user to make room.
        return finish(route_gate::End::HandOver(e.to_string()));
    }

    // The lookup can take minutes: the VPN and the settings are asked again.
    if looked_up {
        route = match route_gate::admit(&ctx, &settings, &task_id, lease.route_profile_id.as_deref()) {
            Gate::Go(route) => route,
            Gate::End(end) => return finish(end),
        };
    }

    // 3. Dispatch transfer to shared CoreSession (omitting bandwidth_bytes_per_second so
    // the global limiter set by `set_bandwidth` is never overwritten!).
    let meta = DirectProbeMeta {
        final_url: effective_url,
        filename: filename.clone(),
        size: effective_size,
        accept_ranges: effective_accept_ranges,
        content_type: None,
    };
    let mut params = build_transfer_core_download_params(&task_id, &meta, dir);
    params["no_clobber"] = json!(true);
    params["max_segments"] = settings["network"]["connectionsPerFile"].clone();
    params["planner_route"] = json!(if route.vpn_off.is_some() { "direct" } else { &route.profile_id });
    if !effective_headers.is_empty() {
        params["headers"] = json!(effective_headers);
    }
    if let Some(checksum) = checksum {
        params["checksum"] = json!(checksum);
    }
    if let Some(proxy) = route.proxy_url.as_deref() {
        params["proxy"] = json!(proxy);
    }

    // Held until the request is sent, so a pause or cancel stops it here or reaches the transfer.
    let asked = stop.asked.lock().unwrap_or_else(|p| p.into_inner());
    if asked.is_some() {
        drop(asked);
        return finish(route_gate::End::Stopped);
    }
    // Stopped or deleted before this run was listed as active.
    if !route_gate::still_leased(&ctx, &task_id, &lease) {
        return;
    }
    let send = {
        let (ctx, task_id) = (Arc::clone(&ctx), task_id.clone());
        move |mut params: Value| -> Result<std::sync::mpsc::Receiver<Value>, String> {
            ctx.limits.apply_to(&task_id, &mut params);
            let sent = params["transfer_bandwidth_bytes_per_second"].as_u64().unwrap_or(0);
            let request = |method: &str, params: Value| {
                core_request_with_bw(&ctx.session, &ctx.core_path, ctx.dev_log.clone(), &ctx.limits, method, params)
            };
            let replies = request("download", params)?;
            // The pump may have sent a new limit just before this transfer existed.
            let now = ctx.limits.of_task(&task_id);
            if now != sent {
                request("set_transfer_bandwidth", json!({ "transfer_id": task_id, "bytes_per_second": now }))?;
            }
            Ok(replies)
        }
    };
    let sent = send(params.clone());
    drop(asked);
    let mut rx = match sent {
        Ok(rx) => rx,
        Err(e) => {
            handle_core_unavailable(&ctx, &task_id, &lease, &host, &route_id, lease.completed_bytes, &e);
            return;
        }
    };
    route_gate::log(&ctx, "INFO", &format!("[ORCH_STARTED] Downloading {filename}"), &task_id,
        json!({ "size": effective_size, "from": lease.completed_bytes, "attempt": lease.attempt_count }));
    // Tells the user when the VPN is off, holds or resumes the transfer as the setting says.
    let watch = (route.kind == "system_vpn").then(|| {
        VpnWatch::new(
            route.clone(), Arc::clone(&ctx.vpn.up), Arc::clone(ctx.db.store()), ctx.dev_log.clone(), &task_id,
            Arc::clone(&ctx.session), Box::new(send), params, Arc::clone(&stop), may_go_direct(&settings),
        )
    });
    let mut vpn_retries = 0;
    let hold_vpn = |bytes: u64, total: Option<u64>| {
        if let Ok(mut eng) = ctx.engine.lock() {
            eng.record_local_fault(&host, &route_id, LocalFaultKind::VpnDisconnected);
        }
        let reason = crate::control_plane::direct_transfer::off_reason(&route.vpn_name);
        let _ = ctx.db.complete_or_fail(
            &task_id, &lease.lease_id, "paused", Some(bytes), total, Some(&reason), Some(&reason), false, None,
        );
        ctx.events.ingest_progress(ProgressDeltaEvent {
            task_id: task_id.clone(),
            bytes,
            total,
            speed_bps: 0.0,
            state: Some("paused".into()),
            ts_ms: now_ms(),
        });
    };

    // 4. Observe progress (10 Hz in-memory overlay, 1 Hz SQLite flush via DbActor)
    // and enforce mid-transfer fail-closed VPN drop guard (ORCH-G5a).
    let mut last_mem_emit = Instant::now() - Duration::from_secs(1);
    let mut last_db_flush = Instant::now();
    let mut last_vpn_check = Instant::now();
    let vpn_check_interval = if cfg!(test) {
        Duration::from_millis(120)
    } else {
        Duration::from_secs(1)
    };
    let transfer_started = Instant::now();
    let mut last_bytes = lease.completed_bytes;
    let mut last_speed = 0.0_f64;
    let mut last_total = lease.size;
    let mut speed_anchor_bytes = lease.completed_bytes;
    let mut speed_anchor_time = Instant::now();

    loop {
        if let Some(watch) = &watch {
            if last_vpn_check.elapsed() >= vpn_check_interval {
                last_vpn_check = Instant::now();
                watch.check();
                if watch.held() {
                    return hold_vpn(last_bytes, last_total);
                }
            }
        }
        match rx.recv_timeout(Duration::from_millis(250)) {
            Ok(msg) if msg["method"] == "progress" => {
                let bytes = msg["params"]["bytes"].as_u64().unwrap_or(last_bytes);
                let total = msg["params"]["total"].as_u64().or(last_total);
                let dt = speed_anchor_time.elapsed().as_secs_f64();
                if dt >= 0.25 {
                    last_speed = bytes.saturating_sub(speed_anchor_bytes) as f64 / dt;
                    speed_anchor_bytes = bytes;
                    speed_anchor_time = Instant::now();
                }
                last_bytes = bytes;
                last_total = total;

                if let Ok(mut active) = ctx.active.lock() {
                    if let Some(info) = active.get_mut(&task_id) {
                        info.completed_bytes = bytes;
                        info.speed_bps = last_speed;
                    }
                }

                if last_mem_emit.elapsed() >= Duration::from_millis(100) {
                    last_mem_emit = Instant::now();
                    ctx.db.store().record_live_progress(
                        &task_id,
                        lease.attempt_count,
                        Some(bytes),
                        total,
                        last_speed,
                    );
                    ctx.events.ingest_progress(ProgressDeltaEvent {
                        task_id: task_id.clone(),
                        bytes,
                        total,
                        speed_bps: last_speed,
                        state: Some("downloading".into()),
                        ts_ms: now_ms(),
                    });
                }
                if last_db_flush.elapsed() >= Duration::from_secs(1) {
                    last_db_flush = Instant::now();
                    let _ = ctx.db.flush_progress(
                        &task_id,
                        &lease.lease_id,
                        bytes,
                        total,
                        last_speed,
                        Some("downloading"),
                    );
                }
            }
            Ok(msg) if msg.get("error").is_some_and(|e| !e.is_null()) => {
                let err_obj = &msg["error"];
                let code = err_obj["code"].as_str().unwrap_or("");
                let message = err_obj["message"]
                    .as_str()
                    .unwrap_or("transfer failed")
                    .to_string();

                let requested_stop = stop_kind.lock().unwrap_or_else(|p| p.into_inner()).clone();
                if requested_stop.as_deref() == Some("stall_restart") {
                    if let Ok(mut retries) = ctx.retries.lock() {
                        *retries.stall_restarts.entry(task_id.clone()).or_insert(0) += 1;
                        retries.not_before_ms.insert(task_id.clone(), now_ms() + 250);
                    }
                    let _ = ctx.db.complete_or_fail(
                        &task_id,
                        &lease.lease_id,
                        "queued",
                        Some(last_bytes),
                        last_total,
                        Some("Restarted stalled stream once (host ceiling unchanged)"),
                        None,
                        false,
                        None,
                    );
                    return;
                }
                if let Some(watch) = watch.as_ref().filter(|_| !stop_requested.load(Ordering::Acquire)) {
                    if !watch.held() {
                        // Connections that died with the VPN are asked for again, when that is allowed.
                        if let Some(next) = watch.resume(&message, vpn_retries) {
                            vpn_retries += 1;
                            rx = next;
                            continue;
                        }
                    }
                    if watch.held() {
                        return hold_vpn(last_bytes, last_total);
                    }
                }
                if stop_requested.load(Ordering::Acquire)
                    || matches!(code, "PAUSED" | "CANCELED")
                    || requested_stop.as_deref().is_some_and(|k| k == "pause" || k == "cancel")
                {
                    let target = if requested_stop.as_deref() == Some("cancel") || code == "CANCELED" {
                        "canceled"
                    } else {
                        "paused"
                    };
                    if let Ok(mut eng) = ctx.engine.lock() {
                        eng.record_local_fault(
                            &host,
                            &route_id,
                            if target == "canceled" {
                                LocalFaultKind::CanceledByUser
                            } else {
                                LocalFaultKind::PausedByUser
                            },
                        );
                    }
                    let _ = ctx.db.complete_or_fail(
                        &task_id,
                        &lease.lease_id,
                        target,
                        Some(last_bytes),
                        last_total,
                        None,
                        if target == "paused" { Some("Paused by user") } else { None },
                        false,
                        None,
                    );
                    return;
                }

                if crate::wave2::reliability::is_disk_space_error(&message) {
                    if let Ok(mut eng) = ctx.engine.lock() {
                        eng.record_local_fault(&host, &route_id, LocalFaultKind::DiskFullEnospc);
                    }
                    return finish(route_gate::End::HandOver(message));
                }
                if looked_up && refused(&message) {
                    if let Some(end) = found_link::expired(&ctx, &task_id, &lease, just_found, last_bytes, last_total, &message) {
                        return finish(end);
                    }
                    return;
                }
                handle_transfer_error(&ctx, &settings, &task_id, &lease, &host, &route_id, last_bytes, last_total, &message);
                return;
            }
            Ok(msg) if msg.get("result").is_some_and(|r| !r.is_null()) => {
                let final_bytes = msg["result"]["bytes"].as_u64().or(last_total).unwrap_or(last_bytes);
                let saved = ctx.db.complete_or_fail(
                    &task_id,
                    &lease.lease_id,
                    "completed",
                    Some(final_bytes),
                    Some(final_bytes),
                    None,
                    None,
                    false,
                    None,
                );
                host_feedback::succeeded(&ctx, &host, &route_id, final_bytes.saturating_sub(lease.completed_bytes), transfer_started.elapsed());
                if let Ok(mut retries) = ctx.retries.lock() {
                    retries.forget(&task_id);
                }
                ctx.link_cache.evict(&task_id);
                ctx.events.ingest_progress(ProgressDeltaEvent {
                    task_id: task_id.clone(),
                    bytes: final_bytes,
                    total: Some(final_bytes),
                    speed_bps: 0.0,
                    state: Some("completed".into()),
                    ts_ms: now_ms(),
                });
                match saved {
                    Ok(true) => {
                        let filename = rename_file::give_new_name(ctx.db.store(), &task_id, dir, &filename).unwrap_or_else(|error| {
                            route_gate::log(&ctx, "WARN", "[RENAME_REFUSED] The file keeps its old name", &task_id, json!({ "error": error }));
                            filename.clone()
                        });
                        let dir = &moving::after_download(&ctx, &task_id, dir);
                        route_gate::log(&ctx, "INFO", &format!("[ORCH_COMPLETED] {filename} is complete"), &task_id,
                            json!({ "bytes": final_bytes, "seconds": transfer_started.elapsed().as_secs_f64() }));
                        let done = unpack::Finished {
                            task_id: &task_id,
                            attempt: lease.attempt_count,
                            dir,
                            file: &filename,
                            bytes: final_bytes,
                            expected: effective_size.or(last_total),
                            stop: &stop,
                        };
                        unpack::after_download(&ctx, done, move || drop(guard));
                    }
                    Ok(false) => route_gate::log(&ctx, "INFO", "[UNPACK_SKIPPED] The download was removed or stopped as it finished", &task_id, json!({})),
                    Err(e) => route_gate::log(&ctx, "ERROR", "[ORCH_END_NOT_SAVED] The download's state could not be saved", &task_id, json!({ "error": e })),
                }
                return;
            }
            Ok(_) => {}
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {
                // Keep looping while transfer-core is working.
            }
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                let requested_stop = stop_kind.lock().unwrap_or_else(|p| p.into_inner()).clone();
                if requested_stop.as_deref() == Some("pause") || requested_stop.as_deref() == Some("cancel") {
                    let target = if requested_stop.as_deref() == Some("cancel") { "canceled" } else { "paused" };
                    let _ = ctx.db.complete_or_fail(
                        &task_id,
                        &lease.lease_id,
                        target,
                        Some(last_bytes),
                        last_total,
                        None,
                        None,
                        false,
                        None,
                    );
                    return;
                }
                if watch.as_ref().is_some_and(VpnWatch::held) {
                    return hold_vpn(last_bytes, last_total);
                }
                // transfer-core crashed / SIGKILL'd — respawn cleanly without tripping host breaker!
                handle_core_unavailable(
                    &ctx,
                    &task_id,
                    &lease,
                    &host,
                    &route_id,
                    last_bytes,
                    "transfer-core process exited unexpectedly",
                );
                return;
            }
        }
    }
}

fn handle_core_unavailable(
    ctx: &RunnerContext,
    task_id: &str,
    lease: &AcquiredLease,
    host: &str,
    route_id: &str,
    bytes: u64,
    reason: &str,
) {
    // ORCH-G5d: CoreUnavailable is a local fault — NEVER trips host breaker!
    if let Ok(mut eng) = ctx.engine.lock() {
        eng.record_local_fault(host, route_id, LocalFaultKind::CoreUnavailable);
    }
    let stops = ctx.retries.lock().unwrap_or_else(|p| p.into_inner()).core_stopped(task_id, bytes);
    if stops >= MAX_CORE_STOPS {
        let message = format!("The download helper stopped {stops} times in a row without progress ({reason}). Press Retry to try again");
        route_gate::log(ctx, "ERROR", "[ORCH_CORE_GAVE_UP] The download fails: transfer-core keeps stopping", task_id, json!({ "stops": stops, "error": reason }));
        save_end(ctx, task_id, lease, "failed", bytes, &message);
        return;
    }
    let delay_ms = 250_u64 << (stops - 1);
    route_gate::log(ctx, "WARN", "[ORCH_CORE_STOPPED] transfer-core stopped; the download is tried again", task_id, json!({ "stops": stops, "delay_ms": delay_ms, "error": reason }));
    if let Err(e) = ctx.db.record_retry_attempt(task_id, "core_unavailable", reason, None, delay_ms as f64 / 1000.0) {
        route_gate::log(ctx, "WARN", "[ORCH_RETRY_NOT_NOTED] The retry is missing from the history", task_id, json!({ "error": e }));
    }
    if let Ok(mut retries) = ctx.retries.lock() {
        retries.not_before_ms.insert(task_id.to_string(), now_ms() + delay_ms);
    }
    save_end(ctx, task_id, lease, "queued", bytes, reason);
}

fn save_end(ctx: &RunnerContext, task_id: &str, lease: &AcquiredLease, state: &str, bytes: u64, error: &str) {
    if let Err(e) = ctx.db.complete_or_fail(task_id, &lease.lease_id, state, Some(bytes), None, Some(error), None, false, None) {
        route_gate::log(ctx, "ERROR", "[ORCH_END_NOT_SAVED] The download's state could not be saved", task_id, json!({ "error": e }));
    }
}

#[allow(clippy::too_many_arguments)]
fn handle_transfer_error(
    ctx: &RunnerContext,
    settings: &Value,
    task_id: &str,
    lease: &AcquiredLease,
    host: &str,
    route_id: &str,
    completed_bytes: u64,
    total_bytes: Option<u64>,
    message: &str,
) {
    let status_code = extract_http_status(message);
    let retry_after_s = extract_retry_after_seconds(message);
    let headers = BTreeMap::new();
    let signal = classify_transport_signal(status_code, message, &headers);

    let retry_enabled = settings["general"]["retryFailed"].as_bool().unwrap_or(true);
    let max_retries = settings["general"]["retryCount"].as_i64().unwrap_or(3).max(0);
    let is_host_pressure = matches!(status_code, Some(429 | 503 | 520 | 522 | 524))
        || signal.category == "throttle";

    if !is_host_pressure {
        host_feedback::failed(ctx, host, route_id, message);
        // The address may have expired; the next try looks it up again.
        ctx.link_cache.evict(task_id);
    }
    if is_host_pressure {
        let now = now_ms();
        let delay_ms = if let Ok(mut eng) = ctx.engine.lock() {
            eng.record_host_refusal(host, route_id, now, retry_after_s, 0.25)
        } else {
            2_000
        };
        let cd_until_secs = (now.saturating_add(delay_ms) as f64) / 1000.0;
        let _ = ctx.db.store().record_host_cooldown(
            host,
            cd_until_secs,
            &signal.category,
            None,
        );
        if retry_enabled && lease.retry_count < max_retries {
            let _ = ctx.db.record_retry_attempt(
                task_id,
                &signal.category,
                message,
                status_code.map(|c| c as i64),
                (delay_ms as f64) / 1000.0,
            );
            if let Ok(mut retries) = ctx.retries.lock() {
                let until = now.saturating_add(retry_after_s.map(|s| (s * 1000.0) as u64).unwrap_or(delay_ms));
                retries.not_before_ms.insert(task_id.to_string(), until);
                *retries.failure_streaks.entry(task_id.to_string()).or_insert(0) += 1;
            }
            let _ = ctx.db.complete_or_fail(
                task_id,
                &lease.lease_id,
                "queued",
                Some(completed_bytes),
                total_bytes,
                Some(message),
                None,
                true,
                None,
            );
            return;
        }
    } else if retry_enabled && signal.retryable() && lease.retry_count < max_retries {
        let policy = RetryPolicy {
            max_attempts: max_retries as usize,
            ..RetryPolicy::default()
        };
        let decision = policy.decide(message, (lease.retry_count + 1) as usize, status_code, retry_after_s);
        let delay_s = decision.delay_seconds;
        let delay_ms = (delay_s * 1000.0).round() as u64;
        let _ = ctx.db.record_retry_attempt(
            task_id,
            &signal.category,
            message,
            status_code.map(|c| c as i64),
            delay_s,
        );
        if let Ok(mut retries) = ctx.retries.lock() {
            retries
                .not_before_ms
                .insert(task_id.to_string(), now_ms().saturating_add(delay_ms.max(100)));
            *retries.failure_streaks.entry(task_id.to_string()).or_insert(0) += 1;
        }
        let _ = ctx.db.complete_or_fail(
            task_id,
            &lease.lease_id,
            "queued",
            Some(completed_bytes),
            total_bytes,
            Some(message),
            None,
            true,
            None,
        );
        return;
    }

    route_gate::log(ctx, "ERROR", "[ORCH_FAILED] The download failed", task_id, json!({ "error": message, "bytes": completed_bytes }));
    let _ = ctx.db.complete_or_fail(
        task_id,
        &lease.lease_id,
        "failed",
        Some(completed_bytes),
        total_bytes,
        Some(message),
        None,
        false,
        None,
    );
    ctx.events.ingest_progress(ProgressDeltaEvent {
        task_id: task_id.to_string(),
        bytes: completed_bytes,
        total: total_bytes,
        speed_bps: 0.0,
        state: Some("failed".into()),
        ts_ms: now_ms(),
    });
}

fn extract_http_status(msg: &str) -> Option<u16> {
    for token in msg.split(|c: char| !c.is_ascii_digit()) {
        if token.len() == 3 {
            if let Ok(code) = token.parse::<u16>() {
                if (400..=599).contains(&code) {
                    return Some(code);
                }
            }
        }
    }
    None
}

fn extract_retry_after_seconds(msg: &str) -> Option<f64> {
    let low = msg.to_ascii_lowercase();
    let idx = low.find("retry-after")?;
    let rest = &msg[idx + "retry-after".len()..];
    let trimmed = rest.trim_start_matches([':', '=', ' ']);
    let token = trimmed.split_whitespace().next()?;
    parse_retry_after(Some(token.trim_matches(|c: char| !c.is_ascii_alphanumeric() && c != '.')))
}
