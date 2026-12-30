//! The one owner of WireGuard tunnels. Two tunnels with the same key make the server switch between them and both
//! break, so the Python engine asks for the address here instead of starting its own (`engine/host_link.py`).
//!
//! The tunnels run in a transfer-core of their own: one that only downloads may be restarted at any time. Everything
//! reaches a tunnel through a SOCKS port on 127.0.0.1, which refuses connections once the tunnel is gone.

use super::core_session::CoreSession;
use super::dev_log::DevLogSink;
use super::keychain::{name_of, Keychain};
use super::route_health::NoCheck;
use super::store::RustTaskStore;
use super::vpn::key_exchange;
use super::wireguard_conf::{tunnel_config, NoConfig};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock, Weak};
use std::time::{Duration, Instant};

/// The first handshake may take 10 s inside the core; the rest is for looking up the server and starting.
const START_LIMIT: Duration = Duration::from_secs(25);
const ASK_LIMIT: Duration = Duration::from_secs(5);
/// How long a tunnel that neither the active route nor a download uses stays, for example after a route check.
const UNUSED_LIMIT: Duration = Duration::from_secs(300);
const LOOK_AGAIN: Duration = Duration::from_secs(30);

/// Why there is no tunnel. Nothing may go out directly instead.
#[derive(Debug, PartialEq)]
pub(crate) enum NoTunnel {
    /// Only the Python engine can prepare it.
    Engine(&'static str),
    Failed(String),
}

struct Up {
    /// The process it runs in. A new process has no tunnels.
    pid: u32,
    socks: String,
    used: Instant,
}

#[derive(Default)]
struct Entry {
    /// Held while the tunnel starts, so that one unreachable server never holds up another route.
    gate: Arc<Mutex<()>>,
    /// Counts the times it was told to stop, which also ends a start that is still going on.
    stops: u64,
    up: Option<Up>,
    /// The last start that failed. Those who waited for it get the same answer instead of trying in turn.
    failed: Option<(Instant, String)>,
}

pub(crate) struct Tunnels {
    pub path: OnceLock<PathBuf>,
    /// The database, once there is one.
    pub store: OnceLock<Arc<RustTaskStore>>,
    secrets: Arc<Keychain>,
    dev_log: Arc<DevLogSink>,
    core: Mutex<Option<CoreSession>>,
    entries: Mutex<HashMap<String, Entry>>,
    starting: AtomicUsize,
    watched: AtomicBool,
}

/// Counts a start for as long as it lasts, so the core is not closed under it.
struct Starting<'a>(&'a AtomicUsize);

impl Drop for Starting<'_> {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

/// WireGuard routes saved with their keys run here; older ones without expect the WireGuard app to carry them.
pub(crate) fn runs_here(profile: &Value) -> bool {
    profile["kind"] == "wireguard"
        && profile["credential_ref"].as_str().is_some_and(|r| !r.is_empty())
        && profile["tunnel"].as_str().filter(|t| !t.is_empty()).unwrap_or("core") == "core"
}

impl Tunnels {
    pub fn new(secrets: Arc<Keychain>, dev_log: Arc<DevLogSink>) -> Arc<Self> {
        Arc::new(Self {
            path: OnceLock::new(), store: OnceLock::new(), secrets, dev_log, core: Mutex::default(),
            entries: Mutex::default(), starting: AtomicUsize::new(0), watched: AtomicBool::new(false),
        })
    }

    fn log(&self, level: &str, message: &str, context: Value) {
        self.dev_log.record(level, "control_plane", "cp:tunnels", message, None, None, None, Some(context), None);
    }

    /// Send a request to the core, which is started when it is not running. Waits for nothing.
    fn send(&self, method: &str, params: Value) -> Result<(std::sync::mpsc::Receiver<Value>, u32), String> {
        let mut core = lock(&self.core);
        if core.as_mut().is_none_or(CoreSession::exited) {
            let path = self.path.get().ok_or("transfer-core unavailable")?;
            *core = Some(CoreSession::spawn(path, Some(Arc::clone(&self.dev_log)))?);
        }
        let core = core.as_mut().ok_or("transfer-core unavailable")?;
        Ok((core.request(method, params)?, core.pid()))
    }

    fn ask(&self, method: &str, params: Value, limit: Duration) -> Result<(Value, u32), String> {
        let (answer, pid) = self.send(method, params)?;
        let answer = answer.recv_timeout(limit).map_err(|_| format!("transfer-core did not answer {method}"))?;
        if !answer["error"].is_null() {
            return Err(answer["error"]["message"].as_str().unwrap_or("the tunnel failed").to_owned());
        }
        Ok((answer["result"].clone(), pid))
    }

    /// The process the tunnels are in, while it lives.
    fn core_pid(&self) -> Option<u32> {
        lock(&self.core).as_mut().and_then(|core| (!core.exited()).then(|| core.pid()))
    }

    fn address(&self, id: &str) -> Option<String> {
        let pid = self.core_pid();
        let mut entries = lock(&self.entries);
        let entry = entries.get_mut(id)?;
        if entry.up.as_ref().is_some_and(|up| Some(up.pid) != pid) {
            entry.up = None;
        }
        let up = entry.up.as_mut()?;
        up.used = Instant::now();
        Some(up.socks.clone())
    }

    /// The tunnel's SOCKS address, starting it when needed. `config` comes from the engine when only it can make one.
    pub fn ensure(self: &Arc<Self>, profile: &Value, config: Option<Value>) -> Result<String, NoTunnel> {
        let id = profile["id"].as_str().filter(|id| !id.is_empty()).ok_or_else(|| NoTunnel::Failed("the route has no id".into()))?;
        let asked = Instant::now();
        let gate = Arc::clone(&lock(&self.entries).entry(id.to_owned()).or_default().gate);
        let _one_start = lock(&gate);
        if let Some(socks) = self.address(id) {
            return Ok(socks);
        }
        // Read before the keys: a stop after this may mean that they changed.
        let stops = {
            let mut entries = lock(&self.entries);
            let entry = entries.entry(id.to_owned()).or_default();
            if let Some((_, why)) = entry.failed.as_ref().filter(|(at, _)| *at > asked) {
                return Err(NoTunnel::Failed(why.clone()));
            }
            entry.stops
        };
        let config = match config {
            Some(config) => config,
            None => self.config(id, profile)?,
        };
        self.starting.fetch_add(1, Ordering::AcqRel);
        let _starting = Starting(&self.starting);
        let started = self.ask("tunnel_start", json!({ "tunnel_id": id, "config": config }), START_LIMIT).and_then(|(answer, pid)| {
            let socks = answer["socks"].as_str().ok_or("transfer-core named no address for the tunnel")?.to_owned();
            Ok((answer, socks, pid))
        });
        let (answer, socks, pid) = started.map_err(|why| {
            self.log("WARN", "[TUNNEL_DOWN] The tunnel did not come up; nothing goes out without it", json!({ "route_id": id, "reason": why }));
            lock(&self.entries).entry(id.to_owned()).or_default().failed = Some((Instant::now(), why.clone()));
            NoTunnel::Failed(why)
        })?;
        {
            let mut entries = lock(&self.entries);
            let entry = entries.entry(id.to_owned()).or_default();
            if entry.stops == stops {
                entry.up = Some(Up { pid, socks: socks.clone(), used: Instant::now() });
            } else {
                drop(entries);
                self.close(id);
                return Err(NoTunnel::Failed("the route was changed while its tunnel was starting".into()));
            }
        }
        self.log("INFO", "[TUNNEL_UP] A WireGuard tunnel is ready",
            json!({ "route_id": id, "endpoint": answer["endpoint"], "socks": socks, "handshake_age": answer["handshake_age"] }));
        self.watch();
        Ok(socks)
    }

    fn config(&self, id: &str, profile: &Value) -> Result<Value, NoTunnel> {
        if !self.secrets.available() {
            return Err(NoTunnel::Engine("keychain_needs_python"));
        }
        let secret = self.secrets.resolve(profile["credential_ref"].as_str().unwrap_or_default()).map_err(NoTunnel::Failed)?
            .filter(|secret| !secret.is_empty())
            .ok_or_else(|| NoTunnel::Failed(format!("the WireGuard keys for {id:?} are missing from the keychain")))?;
        let (provider, mut device) = match tunnel_config(profile, &secret) {
            Ok(config) => return Ok(config),
            Err(NoConfig::Broken(why)) => return Err(NoTunnel::Failed(why)),
            Err(NoConfig::Exchange(provider, device)) => (provider, device),
        };
        let before = device.clone();
        let config = key_exchange::config(provider, profile, &mut device);
        if device != before {
            // A renewed sign-in replaces the old one, which may not work a second time.
            let kept = name_of(profile["credential_ref"].as_str().unwrap_or_default()).and_then(|name| self.secrets.set(&name, &device.to_string()));
            if let Err(why) = kept {
                self.log("ERROR", "[TUNNEL_SIGN_IN_NOT_KEPT] The renewed sign-in could not be saved", json!({ "route_id": id, "reason": why }));
            }
        }
        config.map_err(|why| match why {
            NoCheck::Engine(reason) => NoTunnel::Engine(reason),
            NoCheck::Failed(why) => NoTunnel::Failed(why),
        })
    }

    fn close(&self, id: &str) {
        if self.core_pid().is_none() {
            return; // Its tunnels went with it.
        }
        match self.ask("tunnel_stop", json!({ "tunnel_id": id }), ASK_LIMIT) {
            Ok(_) => self.log("INFO", "[TUNNEL_CLOSED] A WireGuard tunnel was closed", json!({ "route_id": id })),
            Err(why) => self.log("WARN", "[TUNNEL_STOP] The tunnel may still be open", json!({ "route_id": id, "reason": why })),
        }
    }

    /// Close a tunnel whatever uses it: the route is gone or has new keys.
    pub fn stop(&self, id: &str) {
        let was_up = {
            let mut entries = lock(&self.entries);
            let Some(entry) = entries.get_mut(id) else { return };
            entry.stops += 1;
            entry.failed = None;
            entry.up.take().is_some()
        };
        if was_up {
            self.close(id);
        }
    }

    /// Close the tunnels that nothing uses. `keep` names what the engine is using.
    pub fn retain(&self, keep: &HashSet<String>) {
        self.close_unused(keep, Duration::ZERO);
    }

    fn close_unused(&self, keep: &HashSet<String>, unused_for: Duration) {
        let needed = match self.store.get().map(|store| store.routes_in_use()) {
            Some(Ok(needed)) => needed,
            Some(Err(why)) => return self.log("WARN", "[TUNNELS_KEPT] Which routes are in use could not be read", json!({ "reason": why })),
            None if keep.is_empty() => return,
            None => HashSet::new(),
        };
        let idle: Vec<String> = lock(&self.entries).iter()
            .filter(|(id, entry)| !keep.contains(*id) && !needed.contains(*id) && entry.up.as_ref().is_some_and(|up| up.used.elapsed() >= unused_for))
            .map(|(id, _)| id.clone()).collect();
        idle.iter().for_each(|id| self.stop(id));
    }

    pub fn status(&self) -> Result<Value, String> {
        let pid = self.core_pid();
        if pid.is_none() || !lock(&self.entries).values().any(|entry| entry.up.is_some()) {
            return Ok(json!({}));
        }
        self.ask("tunnel_status", json!({}), ASK_LIMIT).map(|(answer, _)| answer)
    }

    /// One thread, for as long as there are tunnels, closes those that nothing uses, and in the end the core.
    fn watch(self: &Arc<Self>) {
        if self.watched.swap(true, Ordering::AcqRel) {
            return;
        }
        let tunnels: Weak<Self> = Arc::downgrade(self);
        std::thread::spawn(move || loop {
            std::thread::sleep(LOOK_AGAIN);
            let Some(tunnels) = tunnels.upgrade() else { return };
            tunnels.close_unused(&HashSet::new(), UNUSED_LIMIT);
            if tunnels.close_core_if_empty() {
                return;
            }
        });
    }

    fn close_core_if_empty(&self) -> bool {
        // A start counts itself before it takes the core, so none can slip in between.
        let mut core = lock(&self.core);
        if self.starting.load(Ordering::Acquire) > 0 || lock(&self.entries).values().any(|entry| entry.up.is_some()) {
            return false;
        }
        self.watched.store(false, Ordering::Release);
        *core = None;
        true
    }

    #[cfg(test)]
    pub fn kill_core_for_test(&self) {
        if let Some(core) = lock(&self.core).as_mut() {
            core.kill_now();
        }
    }
}

#[cfg(test)]
#[path = "tunnels_tests.rs"]
mod tests;
