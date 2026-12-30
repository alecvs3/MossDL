use super::{
    core_session::CoreSession,
    dev_log::DevLogSink,
    direct_url::DirectProbeMeta,
    disk_ledger::DiskLedger,
    events::ControlPlaneEventHub,
    router::RouteDecision,
    store::RustTaskStore,
};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::{mpsc::Receiver, Arc, Condvar, Mutex, OnceLock},
    time::Duration,
};

#[derive(Clone)]
pub(super) struct Attempt {
    attempt: i64,
    done: Arc<(Mutex<bool>, Condvar)>,
    stop: Arc<Stop>,
}

type ActiveMap = Arc<Mutex<HashMap<String, Attempt>>>;
/// Asks the Python engine, starting it when it sleeps.
pub(crate) type EngineCall = Arc<dyn Fn(&str, Value) -> Result<Value, String> + Send + Sync>;
type SharedSession = Arc<Mutex<Option<CoreSession>>>;

#[derive(Default)]
pub(crate) struct RustDirectTransferHost {
    pub path: OnceLock<PathBuf>,
    pub dev_log: OnceLock<Arc<DevLogSink>>,
    pub vpn: OnceLock<VpnProbe>,
    pub tunnels: OnceLock<Arc<super::tunnels::Tunnels>>,
    pub secrets: OnceLock<Arc<super::keychain::Keychain>>,
    session: SharedSession,
    active: ActiveMap,
    links: Arc<Links>,
    pub(super) finder: OnceLock<Finder>,
    pub engine: OnceLock<EngineCall>,
}

#[path = "direct_names.rs"]
pub(crate) mod direct_names;
#[path = "direct_look.rs"]
mod look;
#[path = "direct_link.rs"]
pub(crate) mod link;
#[path = "direct_observe.rs"]
mod observe;
#[path = "direct_run.rs"]
mod run;
#[path = "direct_intake.rs"]
mod intake;
#[path = "direct_route.rs"]
mod route;
#[path = "vpn_watch.rs"]
mod vpn_watch;
use intake::{candidate, file_name};
pub(crate) use route::{resolve_route_unthrottled, wireguard_app_up, ResolvedRoute, RouteCheck, VpnProbe};
use route::resolve_route;
pub(crate) use intake::browser_hooks;
use link::{Finder, LinkRun, Links};
pub(crate) use run::ask_to_unpack;
use run::{transfer_params, Run};
pub(crate) use vpn_watch::{may_go_direct, off_reason, Stop, VpnWatch};

/// Ask the shared transfer-core process, starting it when it is not running.
fn core_request(session: &SharedSession, path: Option<&Path>, log: Option<Arc<DevLogSink>>, method: &str, p: Value) -> Result<Receiver<Value>, String> {
    let mut slot = session.lock().unwrap_or_else(|p| p.into_inner());
    if slot.as_mut().is_none_or(CoreSession::exited) {
        *slot = Some(CoreSession::spawn(path.ok_or("transfer-core unavailable")?, log)?);
    }
    slot.as_mut().ok_or("transfer-core unavailable")?.request(method, p)
}

/// Ask over the VPN which address the internet sees, before anything is downloaded on it.
pub(crate) fn verify_system_vpn_egress(
    r: &ResolvedRoute,
    request: impl FnOnce(&str, Value) -> Result<Receiver<Value>, String>,
) -> Result<(), String> {
    if r.kind != "system_vpn" || r.vpn_off.is_some() {
        return Ok(());
    }
    let mut p = json!({});
    if let Some(url) = r.healthcheck_url.as_deref() {
        p["url"] = json!(url);
    }
    let rx = request("egress_ip", p).map_err(|e| format!("VPN leak check unavailable: {e}"))?;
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

impl RustDirectTransferHost {
    pub(super) fn log(&self, level: &str, subsystem: &str, msg: &str, task_id: Option<&str>, context: Option<Value>) {
        if let Some(sink) = self.dev_log.get() {
            sink.record(level, "control_plane", subsystem, msg, None, task_id.map(String::from), None, context, None);
        }
    }

    fn request(&self, method: &str, p: Value) -> Result<Receiver<Value>, String> {
        core_request(&self.session, self.path.get().map(PathBuf::as_path), self.dev_log.get().cloned(), method, p)
    }

    /// Archives whose download ended just before MossDL closed.
    pub fn resume_unpacking(&self, store: &RustTaskStore) {
        let ids = store.pending_unpacks().unwrap_or_else(|e| {
            self.log("ERROR", "direct:transfer", "[UNPACK_WAITS] Could not look for archives left to unpack", None, Some(json!({ "error": e })));
            Vec::new()
        });
        if !ids.is_empty() {
            let (engine, log) = (self.engine.get().cloned(), self.dev_log.get().cloned());
            std::thread::spawn(move || ids.iter().for_each(|id| {
                ask_to_unpack(engine.as_ref(), log.as_deref(), id);
            }));
        }
    }

    /// Extractions the Python engine was running when MossDL crashed. Starting it is enough.
    pub fn resume_engine_archives(&self, store: &RustTaskStore) {
        let waiting = match store.engine_archives_waiting() {
            Ok(0) => return,
            Ok(waiting) => waiting,
            Err(e) => {
                return self.log("ERROR", "direct:transfer", "[ARCHIVE_WAITS] Could not look for interrupted extractions", None, Some(json!({ "error": e })));
            }
        };
        let (engine, log) = (self.engine.get().cloned(), self.dev_log.get().cloned());
        std::thread::spawn(move || {
            let woken = match engine {
                Some(engine) => engine("engine_background_work", json!({})).map(drop),
                None => Err("the Python engine is not available".into()),
            };
            if let (Err(e), Some(sink)) = (woken, log) {
                sink.record("WARN", "control_plane", "direct:transfer", "[ARCHIVE_WAITS] Interrupted extractions wait until the engine starts",
                    None, None, None, Some(json!({ "error": e, "waiting": waiting })), None);
            }
        });
    }

    fn vpn(&self) -> &VpnProbe {
        self.vpn.get_or_init(|| VpnProbe { tunnels: self.tunnels.get().cloned(), secrets: self.secrets.get().cloned(), ..VpnProbe::default() })
    }

    pub(crate) fn vpn_probe(&self) -> VpnProbe {
        self.vpn().clone()
    }

    /// Execute a bounded RPC on the shared supervised `transfer-core` helper process.
    pub(crate) fn call_core_rpc(&self, method: &str, params: Value, timeout_ms: u64) -> Result<Value, String> {
        let rx = core_request(
            &self.session,
            self.path.get().map(PathBuf::as_path),
            self.dev_log.get().cloned(),
            method,
            params,
        )?;
        let reply = rx
            .recv_timeout(Duration::from_millis(timeout_ms.clamp(500, 60_000)))
            .map_err(|e| format!("transfer-core {method} timeout/closed: {e}"))?;
        if let Some(err) = reply.get("error").filter(|v| !v.is_null()) {
            return Err(format!("transfer-core {method} error: {err}"));
        }
        Ok(reply.get("result").cloned().unwrap_or(Value::Null))
    }

    /// Log a start that was refused because of the VPN, and hand back what to tell the user.
    fn held(&self, task_id: Option<&str>, reason: String, detail: &str) -> String {
        self.log("WARN", "direct:route", "[VPN_OFF_HELD] Not started: the VPN is off and the normal connection is not allowed",
            task_id, Some(json!({ "message": reason, "reason": detail })));
        reason
    }

    fn verify_system_vpn_egress(&self, r: &ResolvedRoute) -> Result<(), String> {
        verify_system_vpn_egress(r, |method, p| self.request(method, p))
    }

    pub fn control(
        &self,
        store: &Arc<RustTaskStore>,
        events: &Arc<ControlPlaneEventHub>,
        ledger: &Arc<DiskLedger>,
        method: &str,
        p: &Value,
    ) -> Result<Option<RouteDecision>, String> {
        let prune = |map: &mut HashMap<String, Attempt>| {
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
            let finished = task["state"] == "completed";
            if finished && method != "retry_task" {
                return Err("completed downloads cannot be resumed; download them again".into());
            }
            let previous = if finished { 0 } else { task["completed_bytes"].as_u64().unwrap_or(0) };
            let finds = task["provider"].as_str().is_some_and(|p| p != "generic");
            let item = &task["resolved"][0];
            let dir = Path::new(task["destination"].as_str().ok_or("missing directory")?);
            let meta = DirectProbeMeta {
                final_url: task["source_url"].as_str().unwrap_or_default().into(),
                filename: item["relative_path"].as_str().unwrap_or_default().into(),
                size: task["size"].as_u64(),
                accept_ranges: item["metadata"]["accept_ranges"] == true,
                content_type: None,
            };
            // Neither name nor address is known before a plugin has found the file; both are checked then.
            if !dir.is_absolute() || !finds && (!candidate(&meta.final_url) || !file_name(&meta.filename)) {
                return Err("invalid direct transfer".into());
            }
            if !meta.filename.is_empty() {
                if [".part", ".part.ranges.json"].iter().any(|suffix| {
                    dir.join(format!("{}{suffix}", meta.filename))
                        .symlink_metadata()
                        .is_ok_and(|m| !m.is_file())
                }) {
                    return Err("unsafe partial file".into());
                }
                if dir.join(&meta.filename).symlink_metadata().is_ok() {
                    return Err(format!("{} already exists in the download folder", meta.filename));
                }
            }
            if !finds {
                std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
                if let Err(e) = ledger.reserve(id, dir, meta.size, previous) {
                    // Python checks again and then asks the user to make room.
                    self.log("WARN", "direct:transfer", &format!("[DISK_FULL] {e}"), Some(id), None);
                    return Ok(Some(RouteDecision::ForwardToPython { reason: "direct_disk_space" }));
                }
            }
            let attempt = store
                .start_direct(id, task["revision"].as_i64().unwrap_or_default(), if finds { "resolving" } else { "downloading" })
                .inspect_err(|_| ledger.release(id))?;
            let at = Attempt { attempt, done: Arc::default(), stop: Arc::default() };
            let run = Run {
                id: id.to_owned(), attempt, at: at.clone(), active: Arc::clone(&self.active),
                store: Arc::clone(store), events: Arc::clone(events), ledger: Arc::clone(ledger),
                log: self.dev_log.get().cloned(), session: Arc::clone(&self.session), core: self.path.get().cloned(),
                up: Arc::clone(&self.vpn().up), engine: self.engine.get().cloned(), settings: s, route, previous,
            };
            if finds {
                let link = LinkRun {
                    attempt, route: run.route.clone(), up: Arc::clone(&run.up), store: Arc::clone(store), log: run.log.clone(),
                    links: Arc::clone(&self.links), finder: Arc::clone(self.finder.get_or_init(link::plugins)), stop: Arc::clone(&at.stop), task,
                };
                active.insert(id.to_owned(), at);
                drop(active);
                std::thread::spawn(move || run.find_and_follow(&link));
            } else {
                let params = transfer_params(id, &meta, dir, &run.settings, &run.route);
                let replies = match self.request("download", params.clone()) {
                    Ok(replies) => replies,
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
                active.insert(id.to_owned(), at);
                drop(active);
                std::thread::spawn(move || run.follow(replies, &params, &meta.filename));
            }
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
            stop.browser.cancel();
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
