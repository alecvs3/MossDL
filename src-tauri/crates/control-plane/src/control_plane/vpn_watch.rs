//! Downloads whose route is a VPN app, while that VPN is off.
//!
//! With `routes.allowDirectFallback` on they carry on over the normal connection. With it off they pause and
//! say which VPN to reconnect. The Python engine does the same with the same words and log names.
use super::{ResolvedRoute, SharedSession};
use crate::control_plane::{dev_log::DevLogSink, failure_reason, store::RustTaskStore};
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{channel, Receiver};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

const EVERY: Duration = Duration::from_secs(1);
/// Waits before asking again for a download whose connections died with the VPN.
const RESUME_AFTER: [Duration; 3] = [Duration::from_secs(2), Duration::from_secs(4), Duration::from_secs(8)];

/// The schema default is already merged into `settings`.
pub(crate) fn may_go_direct(settings: &Value) -> bool {
    settings["routes"]["allowDirectFallback"] == true
}

/// The UI matches this sentence to translate it.
pub(crate) fn off_reason(vpn: &str) -> String {
    format!("{vpn} is off. Reconnect it, then press Resume")
}

/// A pause or cancel the user asked for, seen also while no transfer is there to receive it.
#[derive(Default)]
pub(crate) struct Stop {
    pub asked: Mutex<Option<String>>,
    pub changed: Condvar,
    /// Ends the browser step of a download whose address is still being found.
    pub browser: mossdl_plugins::browser_bridge::CancelToken,
}

pub(crate) type SendDownload = Box<dyn Fn(Value) -> Result<Receiver<Value>, String> + Send + Sync>;

pub(crate) struct VpnWatch {
    pub route: ResolvedRoute,
    pub up: Arc<dyn Fn(&str) -> bool + Send + Sync>,
    pub store: Arc<RustTaskStore>,
    pub log: Option<Arc<DevLogSink>>,
    pub task_id: String,
    pub session: SharedSession,
    /// Asks transfer-core for the download again.
    pub send: SendDownload,
    pub download: Value,
    pub stop: Arc<Stop>,
    /// The VPN went away during this download.
    lost: AtomicBool,
    /// The download was paused because of that.
    held: AtomicBool,
    told: AtomicBool,
    allowed: AtomicBool,
}

impl VpnWatch {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        route: ResolvedRoute,
        up: Arc<dyn Fn(&str) -> bool + Send + Sync>,
        store: Arc<RustTaskStore>,
        log: Option<Arc<DevLogSink>>,
        task_id: &str,
        session: SharedSession,
        send: SendDownload,
        download: Value,
        stop: Arc<Stop>,
        allowed: bool,
    ) -> Self {
        let watch = Self {
            route, up, store, log, task_id: task_id.to_owned(), session, send, download, stop,
            lost: AtomicBool::new(false),
            held: AtomicBool::new(false),
            told: AtomicBool::new(false),
            allowed: AtomicBool::new(allowed),
        };
        if let Some(why) = watch.route.vpn_off.clone() {
            watch.tell_direct(&why);
        }
        watch
    }

    pub(crate) fn held(&self) -> bool {
        self.held.load(Ordering::Acquire)
    }

    /// The setting as it is now; the last known value when the database is busy.
    fn may_go_direct(&self) -> bool {
        if let Ok(settings) = self.store.get_settings() {
            self.allowed.store(may_go_direct(&settings), Ordering::Release);
        }
        self.allowed.load(Ordering::Acquire)
    }

    fn record(&self, level: &str, message: &str, context: Value) {
        if let Some(sink) = &self.log {
            sink.record(level, "control_plane", "direct:route", message, None, Some(self.task_id.clone()), None, Some(context), None);
        }
    }

    /// Once per download.
    fn tell_direct(&self, why: &str) {
        if !self.told.swap(true, Ordering::AcqRel) {
            self.record("INFO", "[VPN_OFF] Using the normal connection because the VPN is off",
                json!({ "route_id": self.route.profile_id, "vpn": self.route.vpn_name, "reason": why }));
            if let Err(e) = self.store.tell_vpn_off(&self.route.profile_id, &self.route.vpn_name) {
                eprintln!("[VPN_OFF] event not stored: {e}");
            }
        }
    }

    fn off_now(&self) -> bool {
        !(self.up)(&self.route.profile_id)
    }

    pub(crate) fn check(&self) {
        if !self.off_now() {
            return;
        }
        if self.route.vpn_off.is_none() {
            self.lost.store(true, Ordering::Release);
        }
        if self.may_go_direct() {
            // Connections that died with the VPN are reopened by transfer-core, or by `resume`.
            self.tell_direct("disconnected during the download");
            return;
        }
        self.held.store(true, Ordering::Release);
        // Asked again on every check until the download has stopped.
        let mut slot = self.session.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(Err(e)) = slot.as_mut().map(|core| core.request("pause", json!({ "transfer_id": self.task_id }))) {
            eprintln!("[VPN_LOST] pause failed: {e}");
        }
    }

    /// Check the VPN until the download is done.
    pub fn start(self: &Arc<Self>, done: Arc<(Mutex<bool>, Condvar)>) {
        let watch = Arc::clone(self);
        std::thread::spawn(move || {
            let (lock, finished) = &*done;
            loop {
                let guard = lock.lock().unwrap_or_else(|p| p.into_inner());
                let (guard, _) = finished
                    .wait_timeout_while(guard, EVERY, |finished| !*finished)
                    .unwrap_or_else(|p| p.into_inner());
                if *guard {
                    return;
                }
                drop(guard);
                watch.check();
            }
        });
    }

    /// The transfer failed. When the VPN going away explains it, the replies of its next try; else None.
    /// `tries` counts the ones already made.
    pub fn resume(&self, error: &str, tries: usize) -> Option<Receiver<Value>> {
        if !matches!(failure_reason::classify(error), "network" | "unknown") {
            return None;
        }
        if self.route.vpn_off.is_none() && self.off_now() {
            self.lost.store(true, Ordering::Release);
        }
        if !self.lost.load(Ordering::Acquire) {
            return None;
        }
        if self.held() || !self.may_go_direct() {
            self.held.store(true, Ordering::Release);
            return Some(ended("PAUSED"));
        }
        self.tell_direct("disconnected during the download");
        let Some(wait) = RESUME_AFTER.get(tries) else {
            self.record("WARN", "[VPN_OFF_RESUME_GAVE_UP] The download still fails without the VPN", json!({ "error": error, "tries": tries }));
            return None;
        };
        self.record("INFO", "[VPN_OFF_RESUME] Reconnecting the download over the normal connection", json!({ "error": error, "try": tries + 1 }));
        let asked = self.stop.asked.lock().unwrap_or_else(|p| p.into_inner());
        // Held until the request is sent, so a pause or cancel reaches either this wait or the new transfer.
        let (asked, _) = self.stop.changed
            .wait_timeout_while(asked, *wait, |asked| asked.is_none())
            .unwrap_or_else(|p| p.into_inner());
        if let Some(method) = asked.as_deref() {
            return Some(ended(if method == "cancel" { "CANCELED" } else { "PAUSED" }));
        }
        // The setting may have been turned off, or the VPN may be back, during the wait.
        if !self.may_go_direct() && self.off_now() {
            self.held.store(true, Ordering::Release);
            return Some(ended("PAUSED"));
        }
        match (self.send)(self.download.clone()) {
            Ok(replies) => Some(replies),
            Err(e) => {
                self.record("ERROR", "[VPN_OFF_RESUME_FAILED] The download could not be started again", json!({ "error": e }));
                None
            }
        }
    }
}

/// The answer transfer-core gives for a transfer that was stopped.
pub(super) fn ended(code: &str) -> Receiver<Value> {
    let (tx, rx) = channel();
    let _ = tx.send(json!({ "error": { "code": code } }));
    rx
}
