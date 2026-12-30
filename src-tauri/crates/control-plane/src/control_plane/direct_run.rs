//! One started download on its own thread: address, transfer, and what follows its end.
use super::{
    direct_names as names,
    link::{FoundLink, LinkRun, NoLink},
    observe::{observe, Observer},
    vpn_watch::{may_go_direct, off_reason, VpnWatch},
    ActiveMap, Attempt, EngineCall, ResolvedRoute, SharedSession,
};
use crate::control_plane::{dev_log::DevLogSink, direct_url::{build_transfer_core_download_params, DirectProbeMeta}, disk_ledger::DiskLedger, events::ControlPlaneEventHub, store::RustTaskStore};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::{mpsc::Receiver, Arc};

pub(super) struct Run {
    pub id: String,
    pub attempt: i64,
    pub at: Attempt,
    pub active: ActiveMap,
    pub store: Arc<RustTaskStore>,
    pub events: Arc<ControlPlaneEventHub>,
    pub ledger: Arc<DiskLedger>,
    pub log: Option<Arc<DevLogSink>>,
    pub session: SharedSession,
    pub core: Option<PathBuf>,
    pub up: Arc<dyn Fn(&str) -> bool + Send + Sync>,
    pub engine: Option<EngineCall>,
    pub settings: Value,
    pub route: ResolvedRoute,
    pub previous: u64,
}

pub(super) fn transfer_params(id: &str, meta: &DirectProbeMeta, dir: &Path, settings: &Value, route: &ResolvedRoute) -> Value {
    let mut params = build_transfer_core_download_params(id, meta, dir);
    params["no_clobber"] = json!(true);
    params["max_segments"] = settings["network"]["connectionsPerFile"].clone();
    params["planner_route"] = json!(if route.vpn_off.is_some() { "direct" } else { &route.profile_id });
    if let Some(proxy) = route.proxy_url.as_deref() {
        params["proxy"] = json!(proxy);
    }
    params
}

impl Run {
    fn record(&self, level: &str, message: &str, context: Value) {
        if let Some(sink) = &self.log {
            sink.record(level, "control_plane", "direct:transfer", message, None, Some(self.id.clone()), None, Some(context), None);
        }
    }

    fn watch(&self, params: &Value) -> Option<Arc<VpnWatch>> {
        (self.route.kind == "system_vpn").then(|| {
            let (session, core, log) = (Arc::clone(&self.session), self.core.clone(), self.log.clone());
            let send = Box::new(move |p: Value| super::core_request(&session, core.as_deref(), log.clone(), "download", p));
            let watch = Arc::new(VpnWatch::new(
                self.route.clone(), Arc::clone(&self.up), Arc::clone(&self.store), self.log.clone(), &self.id,
                Arc::clone(&self.session), send, params.clone(), Arc::clone(&self.at.stop), may_go_direct(&self.settings),
            ));
            watch.start(Arc::clone(&self.at.done));
            watch
        })
    }

    fn observer<'a>(&'a self, vpn: Option<&'a VpnWatch>) -> Observer<'a> {
        Observer {
            store: &self.store, events: &self.events, ledger: &self.ledger, log: self.log.as_deref(),
            id: &self.id, attempt: self.attempt, previous: self.previous, vpn,
        }
    }

    /// A transfer that is already on its way.
    pub fn follow(self, replies: Receiver<Value>, params: &Value, filename: &str) {
        let vpn = self.watch(params);
        let state = observe(&self.observer(vpn.as_deref()), replies, &mut |_, _| None);
        self.explain_vpn(vpn);
        self.end(state, filename);
    }

    /// A download whose address has to be found first.
    pub fn find_and_follow(self, link: &LinkRun) {
        let (mut filename, mut vpn) = (String::new(), None);
        let outcome = link.link().and_then(|(found, new)| {
            let (params, name) = self.prepare(link, &found)?;
            filename = name;
            let request = |p: Value| super::core_request(&self.session, self.core.as_deref(), self.log.clone(), "download", p);
            let replies = link.send(&params, &request)?;
            link.record("INFO", "Started rust-direct download from a found link", json!({ "provider": found.provider, "headers": found.headers.len(), "found_now": new }));
            vpn = self.watch(&params);
            link.follow(&self.observer(vpn.as_deref()), replies, params, new, &request)
        });
        self.explain_vpn(vpn);
        let stopped = |state: &'static str, error: Option<&str>| {
            self.store.update_direct(&self.id, self.attempt, state, None, None, 0., error).map(|()| state)
        };
        match outcome {
            Ok(state) => self.end(Ok(state), &filename),
            Err(NoLink::Stopped(method)) => {
                let end = stopped(if method == "cancel" { "canceled" } else { "paused" }, None);
                self.end(end, &filename);
            }
            Err(NoLink::Failed(why)) => {
                link.record("ERROR", "[DIRECT_LINK_FAILED] No file", json!({ "error": why }));
                let end = stopped("failed", Some(&why));
                self.end(end, &filename);
            }
            Err(NoLink::Engine(why)) if self.route.kind == "system_vpn" && self.route.vpn_off.is_none()
                && !(self.up)(&self.route.profile_id) && !may_go_direct(&self.settings) =>
            {
                link.record("WARN", "[VPN_LOST] Paused before a link was found: the VPN disconnected", json!({ "error": why }));
                let end = stopped("paused", None);
                self.say_vpn_off(&self.route.vpn_name);
                self.end(end, &filename);
            }
            Err(NoLink::Engine(why)) => self.hand_over(&why),
        }
    }

    fn prepare(&self, link: &LinkRun, found: &FoundLink) -> Result<(Value, String), NoLink> {
        let (meta, dir) = link.settle(found)?;
        std::fs::create_dir_all(&dir).map_err(|e| NoLink::Failed(e.to_string()))?;
        self.ledger.reserve(&self.id, &dir, meta.size, self.previous).map_err(|e| NoLink::Failed(e.to_string()))?;
        let mut params = transfer_params(&self.id, &meta, &dir, &self.settings, &self.route);
        params["headers"] = json!(found.headers);
        Ok((params, meta.filename))
    }

    fn say_vpn_off(&self, vpn: &str) {
        if let Err(e) = self.store.explain_pause(&self.id, self.attempt, &off_reason(vpn)) {
            self.record("ERROR", "[VPN_LOST] The reason could not be saved", json!({ "error": e }));
        }
    }

    fn explain_vpn(&self, vpn: Option<Arc<VpnWatch>>) {
        if let Some(watch) = vpn.filter(|watch| watch.held()) {
            self.record("WARN", "[VPN_LOST] Paused the download: the VPN disconnected", json!({}));
            self.say_vpn_off(&watch.route.vpn_name);
        }
    }

    /// Free the disk space and the slot, then wake whoever waits for the end.
    fn close(&self) {
        {
            let mut map = self.active.lock().unwrap_or_else(|p| p.into_inner());
            if map.get(&self.id).is_none_or(|a| a.attempt == self.attempt) {
                self.ledger.release(&self.id);
                map.remove(&self.id);
            }
        }
        let (lock, cvar) = &*self.at.done;
        *lock.lock().unwrap_or_else(|p| p.into_inner()) = true;
        cvar.notify_all();
    }

    fn end(&self, state: Result<&'static str, String>, filename: &str) {
        let mut unpack = false;
        match state {
            Ok("completed") if names::is_archive(filename) => match self.store.wants_unpack(&self.id) {
                Ok(true) => match self.store.mark_unpack(&self.id) {
                    Ok(()) => unpack = true,
                    Err(e) => self.record("ERROR", "[UNPACK_NOT_ASKED] The archive stays packed", json!({ "error": e })),
                },
                Ok(false) => self.record("INFO", "[UNPACK_OFF] Unpacking is turned off for this download", json!({ "file": filename })),
                Err(e) => self.record("ERROR", "[UNPACK_NOT_ASKED] The archive stays packed", json!({ "error": e })),
            },
            Ok(_) => {}
            Err(e) => {
                eprintln!("[DIRECT_TRANSFER_ERROR] task={} {e}", self.id);
                self.record("ERROR", "Observer error", json!({ "error": e }));
            }
        }
        self.close();
        if unpack {
            ask_to_unpack(self.engine.as_ref(), self.log.as_deref(), &self.id);
        }
    }

    fn hand_over(&self, why: &str) {
        self.record("INFO", "[DIRECT_LINK_TO_ENGINE] The Python engine takes this download", json!({ "reason": why }));
        let released = self.store.release_to_engine(&self.id, self.attempt);
        self.close();
        let taken = match (released, &self.engine) {
            (Ok(true), Some(engine)) => engine("download_task", json!({ "id": self.id })).map(drop),
            (Ok(true), None) => Err("the Python engine is not available".into()),
            // Paused, cancelled or removed in the meantime.
            (Ok(false), _) => Ok(()),
            (Err(e), _) => Err(e),
        };
        if let Err(e) = taken {
            self.record("ERROR", "[DIRECT_LINK_ENGINE_REFUSED] The Python engine did not take the download", json!({ "error": e, "reason": why }));
            if let Err(e) = self.store.engine_refused(&self.id, self.attempt, why) {
                self.record("ERROR", "The failure could not be saved", json!({ "error": e }));
            }
        }
    }
}

/// The engine unpacks, so that passwords, folders and clean-up follow one set of rules.
/// False when it could not be asked; the next start does that then.
pub(crate) fn ask_to_unpack(engine: Option<&EngineCall>, log: Option<&DevLogSink>, id: &str) -> bool {
    let asked = match engine {
        Some(engine) => engine("native_download_completed", json!({ "id": id })).map(drop),
        None => Err("the Python engine is not available".into()),
    };
    let taken = asked.is_ok();
    if let (Err(e), Some(sink)) = (asked, log) {
        sink.record("ERROR", "control_plane", "direct:transfer", "[UNPACK_WAITS] The engine did not take the archive; it is asked again at the next start",
            None, Some(id.to_owned()), None, Some(json!({ "error": e })), None);
    }
    taken
}
