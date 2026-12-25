use super::{
    core_session::CoreSession,
    dev_log::DevLogSink,
    direct_url::{build_transfer_core_download_params, DirectProbeMeta},
    disk_ledger::DiskLedger,
    events::{ControlPlaneEventHub, ProgressDeltaEvent},
    router::RouteDecision,
    store::RustTaskStore,
};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::{mpsc::Receiver, Arc, Condvar, Mutex, OnceLock},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

struct ActiveAttempt {
    attempt: i64,
    done: Arc<(Mutex<bool>, Condvar)>,
    stop: Arc<Stop>,
}

type SharedSession = Arc<Mutex<Option<CoreSession>>>;

#[derive(Default)]
pub(super) struct RustDirectTransferHost {
    pub path: OnceLock<PathBuf>,
    pub dev_log: OnceLock<Arc<DevLogSink>>,
    pub vpn: OnceLock<VpnProbe>,
    session: SharedSession,
    active: Arc<Mutex<HashMap<String, ActiveAttempt>>>,
}

#[path = "direct_intake.rs"]
mod intake;
#[path = "direct_route.rs"]
mod route;
#[path = "vpn_watch.rs"]
mod vpn_watch;
use intake::{candidate, file_name};
pub(super) use route::VpnProbe;
use route::{resolve_route, ResolvedRoute, RouteCheck};
use vpn_watch::{may_go_direct, off_reason, Stop, VpnWatch};

/// Ask the shared transfer-core process, starting it when it is not running.
fn core_request(session: &SharedSession, path: Option<&Path>, log: Option<Arc<DevLogSink>>, method: &str, p: Value) -> Result<Receiver<Value>, String> {
    let mut slot = session.lock().unwrap_or_else(|p| p.into_inner());
    if slot.as_mut().is_none_or(CoreSession::exited) {
        *slot = Some(CoreSession::spawn(path.ok_or("transfer-core unavailable")?, log)?);
    }
    slot.as_mut().ok_or("transfer-core unavailable")?.request(method, p)
}

impl RustDirectTransferHost {
    pub(super) fn log(&self, level: &str, subsystem: &str, msg: &str, task_id: Option<&str>, context: Option<Value>) {
        if let Some(sink) = self.dev_log.get() {
            sink.record(level, "control_plane", subsystem, msg, None, task_id.map(String::from), None, context, None);
        }
    }

    fn request(&self, method: &str, p: Value) -> Result<Receiver<Value>, String> {
        core_request(&self.session, self.path.get().map(PathBuf::as_path), self.dev_log.get().cloned(), method, p)
    }

    fn vpn(&self) -> &VpnProbe {
        self.vpn.get_or_init(VpnProbe::default)
    }

    /// Log a start that was refused because of the VPN, and hand back what to tell the user.
    fn held(&self, task_id: Option<&str>, reason: String, detail: &str) -> String {
        self.log("WARN", "direct:route", "[VPN_OFF_HELD] Not started: the VPN is off and the normal connection is not allowed",
            task_id, Some(json!({ "message": reason, "reason": detail })));
        reason
    }

    fn verify_system_vpn_egress(&self, r: &ResolvedRoute) -> Result<(), String> {
        if r.kind != "system_vpn" || r.vpn_off.is_some() {
            return Ok(());
        }
        let mut p = json!({});
        if let Some(url) = r.healthcheck_url.as_deref() {
            p["url"] = json!(url);
        }
        let rx = self.request("egress_ip", p)
            .map_err(|e| format!("VPN leak check unavailable: {e}"))?;
        let reply = rx.recv_timeout(Duration::from_secs(8))
            .map_err(|_| "The VPN leak check timed out, so the download waits.".to_string())?;
        if reply.get("error").is_some() {
            return Err("The VPN is connected but its internet check failed, so the download waits.".into());
        }
        let egress = reply["result"]["ip"].as_str().map(str::trim).filter(|s| !s.is_empty());
        if let (Some(home), Some(seen)) = (r.verify_not_ip.as_deref(), egress) {
            if home == seen {
                return Err("ExpressVPN split-tunnel leak detected: traffic exited via home ISP IP.".into());
            }
        }
        Ok(())
    }


    pub fn control(
        &self,
        store: &Arc<RustTaskStore>,
        events: &Arc<ControlPlaneEventHub>,
        ledger: &Arc<DiskLedger>,
        method: &str,
        p: &Value,
    ) -> Result<Option<RouteDecision>, String> {
        let prune = |map: &mut HashMap<String, ActiveAttempt>| {
            map.retain(|_, a| !*a.done.0.lock().unwrap_or_else(|p| p.into_inner()));
        };
        if method == "delete_task" {
            let to_stop: Vec<(String, i64, Arc<(Mutex<bool>, Condvar)>, Arc<Stop>)> = {
                let mut active = self.active.lock().unwrap_or_else(|p| p.into_inner());
                prune(&mut active);
                p["id"]
                    .as_str()
                    .into_iter()
                    .chain(
                        p["ids"]
                            .as_array()
                            .into_iter()
                            .flatten()
                            .filter_map(Value::as_str),
                    )
                    .filter_map(|id| {
                        active
                            .get(id)
                            .map(|a| (id.to_owned(), a.attempt, Arc::clone(&a.done), Arc::clone(&a.stop)))
                    })
                    .collect()
            };
            for (id, attempt, done, stop) in to_stop {
                self.stop(&id, "cancel", &done, &stop)?;
                let mut active = self.active.lock().unwrap_or_else(|p| p.into_inner());
                if active.get(&id).is_some_and(|a| a.attempt == attempt) {
                    active.remove(&id);
                }
            }
            return Ok(None);
        }
        let Some(id) = p["id"].as_str() else {
            return Ok(None);
        };
        let Some(task) = store.get_task(id)? else {
            return Ok(None);
        };
        let active_entry = {
            let mut active = self.active.lock().unwrap_or_else(|p| p.into_inner());
            prune(&mut active);
            active.get(id).map(|a| (a.attempt, Arc::clone(&a.done), Arc::clone(&a.stop)))
        };
        if task["backend"] != "rust-direct"
            || (active_entry.is_none()
                && !matches!(
                    task["state"].as_str(),
                    Some("paused" | "failed" | "canceled" | "completed")
                ))
        {
            return Ok(None);
        }
        if p["expected_revision"].is_number() && p["expected_revision"] != task["revision"] {
            return Err("task revision conflict".into());
        }
        if method == "download_task" && (active_entry.is_some() || task["state"] == "completed") {
            return Ok(Some(RouteDecision::Handled(task)));
        }
        if let Some((attempt, done, stop)) = active_entry {
            match method {
                "pause_task" => self.stop(id, "pause", &done, &stop)?,
                "cancel_task" => self.stop(id, "cancel", &done, &stop)?,
                _ => return Err("direct task already active".into()),
            }
            let mut active = self.active.lock().unwrap_or_else(|p| p.into_inner());
            if active.get(id).is_some_and(|a| a.attempt == attempt) {
                active.remove(id);
            }
        } else if matches!(method, "pause_task" | "cancel_task") {
            store.set_idle_task_status_checked(
                id,
                if method == "pause_task" {
                    "paused"
                } else {
                    "canceled"
                },
                p["expected_revision"].as_i64(),
            )?;
        } else {
            let mut active = self.active.lock().unwrap_or_else(|p| p.into_inner());
            prune(&mut active);
            if active.contains_key(id) {
                return if method == "download_task" {
                    Ok(Some(RouteDecision::Handled(task)))
                } else {
                    Err("direct task already active".into())
                };
            }
            let s = store.get_settings()?;
            if !task["scheduled_at"].is_null()
                || store
                    .list_bandwidth_profiles()?
                    .iter()
                    .any(|b| b["enabled"] == true)
                || active.len() + store.count_active_non_direct_tasks()?
                    >= s["general"]["maxConcurrent"].as_u64().unwrap_or(0) as usize
                || store.list_queues()?.iter().any(|q| {
                    q["id"] == task["queue_id"]
                        && (q["paused"] == true
                            || q["enabled"] == false
                            || !q["end_hour"].is_null()
                            || !q["start_hour"].is_null()
                            || !q["max_active"].is_null())
                })
            {
                return Ok(Some(RouteDecision::ForwardToPython {
                    reason: "direct_scheduler_policy",
                }));
            }
            let route = match resolve_route(store, &s, task["route_profile_id"].as_str(), self.vpn())? {
                RouteCheck::Ready(r) => r,
                RouteCheck::Fallback(reason) => {
                    return Ok(Some(RouteDecision::ForwardToPython { reason }));
                }
                RouteCheck::Blocked(err) => return Err(err),
                RouteCheck::Held { reason, detail } => {
                    store.hold_direct(id, &reason)?;
                    return Err(self.held(Some(id), reason, &detail));
                }
            };
            if let Err(problem) = self.verify_system_vpn_egress(&route) {
                if !may_go_direct(&s) {
                    store.hold_direct(id, &problem)?;
                    return Err(self.held(Some(id), problem, "leak check"));
                }
                self.log("WARN", "direct:route", "[VPN_CHECK_FAILED] Starting anyway: the normal connection is allowed",
                    Some(id), Some(json!({ "route_id": route.profile_id, "vpn": route.vpn_name, "reason": problem })));
            }
            let item = &task["resolved"][0];
            let dir = Path::new(task["destination"].as_str().ok_or("missing directory")?);
            let meta = DirectProbeMeta {
                final_url: task["source_url"].as_str().unwrap_or_default().into(),
                filename: item["relative_path"].as_str().unwrap_or_default().into(),
                size: task["size"].as_u64(),
                accept_ranges: item["metadata"]["accept_ranges"] == true,
                content_type: None,
            };
            if !candidate(&meta.final_url) || !file_name(&meta.filename) || !dir.is_absolute() {
                return Err("invalid direct transfer".into());
            }
            if [".part", ".part.ranges.json"].iter().any(|suffix| {
                dir.join(format!("{}{suffix}", meta.filename))
                    .symlink_metadata()
                    .is_ok_and(|m| !m.is_file())
            }) {
                return Err("unsafe partial file".into());
            }
            if dir.join(&meta.filename).symlink_metadata().is_ok() {
                return Err("destination already exists".into());
            }
            std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
            ledger
                .reserve(
                    id,
                    dir,
                    meta.size,
                    task["completed_bytes"].as_u64().unwrap_or(0),
                )
                .map_err(|e| e.to_string())?;
            let attempt = store
                .start_direct(id, task["revision"].as_i64().unwrap_or_default())
                .inspect_err(|_| ledger.release(id))?;
            let mut params = build_transfer_core_download_params(id, &meta, dir);
            params["no_clobber"] = json!(true);
            params["max_segments"] = s["network"]["connectionsPerFile"].clone();
            params["planner_route"] = json!(if route.vpn_off.is_some() { "direct" } else { &route.profile_id });
            if let Some(proxy) = route.proxy_url.as_deref() {
                params["proxy"] = json!(proxy);
            }
            let rx = match self.request("download", params.clone()) {
                Ok(rx) => rx,
                Err(e) => {
                    ledger.release(id);
                    self.log("ERROR", "direct:transfer", &format!("Failed to dispatch rust-direct download: {e}"), Some(id), Some(json!({ "error": e })));
                    store.update_direct(id, attempt, "failed", None, None, 0., Some(&e))?;
                    return Err(e);
                }
            };
            self.log(
                "INFO",
                "direct:transfer",
                &format!("Started rust-direct download ({})", meta.filename),
                Some(id),
                Some(json!({ "size": meta.size, "accept_ranges": meta.accept_ranges })),
            );
            let previous = task["completed_bytes"].as_u64().unwrap_or(0);
            let done_signal = Arc::new((Mutex::new(false), Condvar::new()));
            let stop = Arc::new(Stop::default());
            active.insert(
                id.to_owned(),
                ActiveAttempt {
                    attempt,
                    done: Arc::clone(&done_signal),
                    stop: Arc::clone(&stop),
                },
            );
            drop(active);
            let vpn = (route.kind == "system_vpn").then(|| {
                let watch = Arc::new(VpnWatch::new(
                    route, Arc::clone(&self.vpn().up), Arc::clone(store), self.dev_log.get().cloned(), id,
                    Arc::clone(&self.session), self.path.get().cloned(), params, stop, may_go_direct(&s),
                ));
                watch.start(Arc::clone(&done_signal));
                watch
            });
            let (store, events, ledger, active_map, log_sink, id) = (
                store.clone(),
                events.clone(),
                ledger.clone(),
                Arc::clone(&self.active),
                self.dev_log.get().cloned(),
                id.to_owned(),
            );
            std::thread::spawn(move || {
                if let Err(e) = observe(&store, &events, &ledger, log_sink.as_deref(), &id, attempt, rx, previous, vpn.as_deref()) {
                    eprintln!("[DIRECT_TRANSFER_ERROR] task={id} {e}");
                    if let Some(sink) = log_sink.as_deref() {
                        sink.record("ERROR", "control_plane", "direct:transfer", &format!("Observer error: {e}"), None, Some(id.clone()), None, None, Some(json!({ "message": e })));
                    }
                }
                if let Some(watch) = vpn.filter(|watch| watch.held()) {
                    if let Some(sink) = log_sink.as_deref() {
                        sink.record("WARN", "control_plane", "direct:route", "[VPN_LOST] Paused the download: the VPN disconnected", None, Some(id.clone()), None, None, None);
                    }
                    if let Err(e) = store.explain_pause(&id, attempt, &off_reason(&watch.route.vpn_name)) {
                        eprintln!("[VPN_LOST] task={id} {e}");
                    }
                }
                {
                    let mut map = active_map.lock().unwrap_or_else(|p| p.into_inner());
                    let still_owner = map.get(&id).is_none_or(|a| a.attempt == attempt);
                    if still_owner {
                        ledger.release(&id);
                        if map.get(&id).is_some_and(|a| a.attempt == attempt) {
                            map.remove(&id);
                        }
                    }
                }
                let (lock, cvar) = &*done_signal;
                *lock.lock().unwrap_or_else(|p| p.into_inner()) = true;
                cvar.notify_all();
            });
        }
        Ok(Some(RouteDecision::Handled(
            store.get_task(id)?.ok_or("task disappeared")?,
        )))
    }
    fn stop(&self, id: &str, method: &str, done: &(Mutex<bool>, Condvar), stop: &Stop) -> Result<(), String> {
        {
            let mut asked = stop.asked.lock().unwrap_or_else(|p| p.into_inner());
            *asked = Some(method.to_owned());
            stop.changed.notify_all();
            self.request(method, json!({"transfer_id":id}))?;
        }
        let (lock, cvar) = done;
        let guard = lock.lock().unwrap_or_else(|p| p.into_inner());
        let (guard, _) = cvar
            .wait_timeout_while(guard, Duration::from_secs(15), |finished| !*finished)
            .unwrap_or_else(|p| p.into_inner());
        if *guard {
            Ok(())
        } else {
            Err("core did not acknowledge stop".to_string())
        }
    }
}

fn observe(
    store: &RustTaskStore,
    events: &ControlPlaneEventHub,
    ledger: &DiskLedger,
    log_sink: Option<&DevLogSink>,
    id: &str,
    attempt: i64,
    mut rx: Receiver<Value>,
    mut previous: u64,
    vpn: Option<&VpnWatch>,
) -> Result<(), String> {
    let mut last = Instant::now();
    let started = Instant::now();
    let mut last_db_flush = Instant::now();
    let mut resumed = 0;

    loop {
        let msg = rx
            .recv()
            .unwrap_or_else(|_| json!({"error":{"message":"transfer-core disconnected"}}));
        let progress = msg["method"] == "progress";
        let payload = if progress {
            &msg["params"]
        } else {
            &msg["result"]
        };
        let bytes = payload["bytes"].as_u64();
        let state = if progress {
            "downloading"
        } else if bytes.is_some() {
            "completed"
        } else {
            match msg["error"]["code"].as_str() {
                Some("PAUSED") => "paused",
                Some("CANCELED") => "canceled",
                _ => "failed",
            }
        };
        if state == "failed" {
            let error = msg["error"]["message"].as_str().unwrap_or_default();
            if let Some(replies) = vpn.and_then(|vpn| vpn.resume(error, resumed)) {
                (rx, last, resumed) = (replies, Instant::now(), resumed + 1);
                continue;
            }
        }
        let total = if state == "completed" {
            bytes
        } else {
            payload["total"].as_u64()
        };
        let elapsed = last.elapsed();
        if progress && elapsed < Duration::from_millis(100) {
            continue;
        }
        let speed = if progress {
            bytes.unwrap_or(0).saturating_sub(previous) as f64 / elapsed.as_secs_f64()
        } else {
            0.
        };
        previous = bytes.unwrap_or(previous);
        last = Instant::now();
        let error = if state == "failed" {
            msg["error"]["message"].as_str()
        } else {
            None
        };
        if !progress || last_db_flush.elapsed() >= Duration::from_secs(1) {
            let mut saved = store.update_direct(id, attempt, state, bytes, total, speed, error);
            // A busy database must not leave a finished download showing as active.
            for _ in 0..3 {
                if progress || !saved.as_ref().is_err_and(|e| e.contains("locked") || e.contains("busy")) {
                    break;
                }
                std::thread::sleep(Duration::from_secs(1));
                saved = store.update_direct(id, attempt, state, bytes, total, speed, error);
            }
            match saved {
                Err(e) if progress && (e.contains("locked") || e.contains("busy")) => {
                    eprintln!("[DIRECT_TRANSFER_PROGRESS_SKIPPED] task={id} {e}");
                    store.record_live_progress(id, attempt, bytes, total, speed);
                }
                other => other?,
            }
            last_db_flush = Instant::now();
        } else {
            store.record_live_progress(id, attempt, bytes, total, speed);
        }
        if let Some(size) = total {
            ledger.update_written(id, size, previous)
        }
        events.ingest_progress(ProgressDeltaEvent {
            task_id: id.into(),
            bytes: previous,
            total,
            speed_bps: speed,
            state: Some(state.into()),
            ts_ms: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis() as u64,
        });
        if !progress {
            if let Some(sink) = log_sink {
                let dur_ms = started.elapsed().as_secs_f64() * 1000.0;
                let lvl = if state == "failed" { "ERROR" } else { "INFO" };
                sink.record(
                    lvl,
                    "control_plane",
                    "direct:transfer",
                    &format!("rust-direct task transitioned to '{state}'"),
                    None,
                    Some(id.to_string()),
                    Some(dur_ms),
                    Some(json!({ "state": state, "bytes": previous, "total": total })),
                    error.map(|m| json!({ "type": "DirectTransferError", "message": m })),
                );
            }
            return Ok(());
        }
    }
}
