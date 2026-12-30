//! The browsers that answer captchas, the Node program they use, and the lists of ads: installed, updated and
//! removed here, also while the Python engine runs. It finds them on disk like before.

mod adblock;
mod browsers;
mod camoufox;
mod clearcote;
mod fetch;
#[cfg(test)]
mod installs_tests;
mod node;
#[cfg(any(test, not(windows)))]
mod tarball;

pub(crate) use adblock::changed as adblock_changed;

use super::browser_status::{camoufox_status_from_dir, clearcote_status_from_dir, default_solver_root, fresh_sandbox_root};
use super::dev_log::DevLogSink;
use super::router::{RouteDecision, RustControlPlane};
use crate::archive::ranges::Way;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};

const CALLS: &[&str] = &[
    "clearcote_status", "clearcote_install", "clearcote_install_start", "clearcote_install_progress", "clearcote_uninstall",
    "camoufox_status", "camoufox_install", "camoufox_install_start", "camoufox_install_progress", "camoufox_uninstall",
    "node_driver_status", "stealth_browsers_install_start", "stealth_browsers_install_progress",
    "stealth_sandbox_enter", "stealth_sandbox_exit", "stealth_sandbox_status",
];

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

/// Shown while it runs: percent and what happens.
type Notify<'a> = &'a dyn Fn(i64, &str);

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Kind {
    Node,
    Clearcote,
    Camoufox,
}

impl Kind {
    const ALL: [Self; 3] = [Self::Node, Self::Clearcote, Self::Camoufox];

    fn name(self) -> &'static str {
        match self {
            Self::Node => "node",
            Self::Clearcote => "clearcote",
            Self::Camoufox => "camoufox",
        }
    }
}

/// Where the programs are, and the way to the web.
#[derive(Clone)]
struct Site {
    root: PathBuf,
    /// A new, empty place for trying the setup: nothing outside it counts as installed.
    sandbox: bool,
    way: Way,
    log: Arc<DevLogSink>,
}

impl Site {
    fn folder(&self, kind: Kind) -> PathBuf {
        self.root.join(kind.name())
    }

    fn status(&self, kind: Kind) -> Value {
        status(kind, &self.root, self.sandbox)
    }

    fn install(&self, kind: Kind, notify: Notify) -> Result<Value, String> {
        let told = |percent: i64, message: &str| {
            log(&self.log, "DEBUG", &format!("[INSTALL] {}: {percent}% - {message}", kind.name()), Value::Null);
            notify(percent, message);
        };
        std::fs::create_dir_all(self.folder(kind)).map_err(|e| format!("{}: {e}", self.folder(kind).display()))?;
        match kind {
            Kind::Node => node::install(self, &told),
            Kind::Clearcote => clearcote::install(self, &told),
            Kind::Camoufox => camoufox::install(self, &told),
        }
    }
}

fn log(log: &DevLogSink, level: &str, message: &str, context: Value) {
    log.record(level, "control_plane", "cp:installs", message, None, None, None, Some(context), None);
}

fn status(kind: Kind, root: &Path, sandbox: bool) -> Value {
    let given = |name: &str| std::env::var_os(name).map(PathBuf::from).filter(|p| !sandbox && !p.as_os_str().is_empty() && p.exists());
    match kind {
        Kind::Node => node::status(root, sandbox),
        Kind::Clearcote => {
            let folder = given("CLEARCOTE_DIR").unwrap_or_else(|| root.join("clearcote"));
            let mut status = clearcote_status_from_dir(Some(&folder), !sandbox);
            let (supported, reason) = clearcote::supported();
            status["supported"] = json!(supported);
            if let Some(reason) = reason {
                status["unsupported_reason"] = json!(reason);
            }
            status
        }
        Kind::Camoufox => camoufox_status_from_dir(Some(&given("CAMOUFOX_DIR").unwrap_or_else(|| root.join("camoufox"))), !sandbox),
    }
}

fn idle() -> Value {
    json!({ "running": false, "percent": 0, "message": "", "error": null, "status": null })
}

pub(crate) struct Installs {
    sandbox: Mutex<Option<PathBuf>>,
    clearcote: Arc<Mutex<Value>>,
    camoufox: Arc<Mutex<Value>>,
    both: Arc<Mutex<browsers::Batch>>,
    /// The Python engine was asked, because of the route; its progress is what counts then.
    by_engine: AtomicBool,
    lists: Arc<AtomicBool>,
}

impl Default for Installs {
    fn default() -> Self {
        Self {
            sandbox: Mutex::default(), clearcote: Arc::new(Mutex::new(idle())), camoufox: Arc::new(Mutex::new(idle())),
            both: Arc::default(), by_engine: AtomicBool::new(false), lists: Arc::default(),
        }
    }
}

impl Drop for Installs {
    fn drop(&mut self) {
        if let Some(folder) = lock(&self.sandbox).take() {
            remove(&folder);
        }
    }
}

/// Removes a folder of ours; what is still in use stays.
fn remove(folder: &Path) -> bool {
    match std::fs::remove_dir_all(folder) {
        Ok(()) => true,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => false,
        Err(e) => {
            eprintln!("[INSTALL_FILES_LEFT] {}: {e}", folder.display());
            true
        }
    }
}

impl Installs {
    fn sandbox(&self) -> Option<PathBuf> {
        lock(&self.sandbox).clone().or_else(fresh_sandbox_root)
    }

    /// Takes a sandbox from an earlier start again. Only one of ours, in the folder for temporary files.
    fn attach(&self, folder: &str) -> Result<(), String> {
        let refuse = || format!("Refusing non-temp sandbox path: {folder}");
        let path = PathBuf::from(folder);
        let below = path.strip_prefix(std::env::temp_dir()).map_err(|_| refuse())?;
        let ours = below.components().next().is_some_and(|first| first.as_os_str().to_string_lossy().starts_with("mossdl-fresh-"));
        if !ours || below.components().any(|part| !matches!(part, std::path::Component::Normal(_))) {
            return Err(refuse());
        }
        std::fs::create_dir_all(&path).map_err(|e| e.to_string())?;
        *lock(&self.sandbox) = Some(path);
        Ok(())
    }

    fn job(&self, kind: Kind) -> &Arc<Mutex<Value>> {
        if kind == Kind::Camoufox { &self.camoufox } else { &self.clearcote }
    }

    /// One install at a time, on a thread of its own.
    fn start(&self, kind: Kind, site: Site) -> Value {
        let job = Arc::clone(self.job(kind));
        let mut state = lock(&job);
        if state["running"] == true {
            return state.clone();
        }
        *state = json!({ "running": true, "percent": 0, "message": "Starting", "error": null, "status": null });
        let shown = state.clone();
        let mine = Arc::clone(&job);
        std::thread::spawn(move || {
            let done = site.install(kind, &|percent, message| {
                let mut state = lock(&mine);
                (state["percent"], state["message"]) = (json!(percent), json!(message));
            });
            let mut state = lock(&mine);
            state["running"] = json!(false);
            match done {
                Ok(status) => (state["percent"], state["status"]) = (json!(100), status),
                Err(why) => {
                    log(&site.log, "ERROR", &format!("[INSTALL_FAILED] {}: {why}", kind.name()), Value::Null);
                    state["error"] = json!(why);
                }
            }
        });
        shown
    }
}

impl RustControlPlane {
    pub(super) fn try_handle_installs(&self, method: &str, params: &Value, python_running: bool) -> Result<Option<RouteDecision>, String> {
        if !CALLS.contains(&method) {
            return Ok(None);
        }
        let installs = &self.installs;
        let engine_has_it = python_running && installs.by_engine.load(Ordering::Relaxed);
        if method.ends_with("_progress") && engine_has_it {
            return Ok(Some(RouteDecision::ForwardToPython { reason: "the_engine_installs" }));
        }
        let folder = params["sandbox_dir"].as_str().map(str::trim).filter(|s| !s.is_empty());
        if let Some(folder) = folder.filter(|_| method != "stealth_sandbox_exit" || installs.sandbox().is_none()) {
            installs.attach(folder)?;
        }
        let sandbox = installs.sandbox();
        let root = match &sandbox {
            Some(root) => root.clone(),
            None => default_solver_root().ok_or("there is no folder for programs of this user")?,
        };
        let kind = if method.starts_with("camoufox") { Kind::Camoufox } else { Kind::Clearcote };
        let answer = match method {
            "node_driver_status" => status(Kind::Node, &root, sandbox.is_some()),
            "clearcote_status" | "camoufox_status" => status(kind, &root, sandbox.is_some()),
            "clearcote_install_progress" | "camoufox_install_progress" => lock(installs.job(kind)).clone(),
            "clearcote_uninstall" | "camoufox_uninstall" => {
                if kind == Kind::Clearcote {
                    mossdl_stealth_cdp::pool::close_shared(); // Its open files could not be removed.
                }
                let folder = default_solver_root().ok_or("there is no folder for programs of this user")?.join(kind.name());
                let removed = remove(&folder);
                log(&self.dev_log(), "INFO", &format!("[UNINSTALLED] {}", kind.name()), json!({ "was_there": removed }));
                json!({ "uninstalled": removed })
            }
            "stealth_browsers_install_progress" => browsers::shown(&lock(&installs.both), sandbox.as_deref()),
            "stealth_sandbox_status" => json!({ "active": sandbox.is_some(), "sandbox_dir": sandbox }),
            "stealth_sandbox_enter" => {
                if let Some(old) = lock(&installs.sandbox).take() {
                    remove(&old);
                }
                *lock(&installs.both) = Default::default();
                let folder = std::env::temp_dir().join(format!("mossdl-fresh-sandbox-{}", super::wave4_rpc::new_uuid_v4()?));
                std::fs::create_dir_all(&folder).map_err(|e| e.to_string())?;
                *lock(&installs.sandbox) = Some(folder.clone());
                json!({ "active": true, "sandbox_dir": folder })
            }
            "stealth_sandbox_exit" => {
                let old = lock(&installs.sandbox).take();
                if let Some(old) = &old {
                    remove(old);
                }
                *lock(&installs.both) = Default::default();
                json!({ "active": false, "cleaned": true, "removed_dir": old })
            }
            _ => {
                let Some(store) = self.store()? else { return Ok(None) };
                let way = match self.direct.way_for(&store, None)? {
                    Ok(way) => way,
                    Err(reason) => {
                        installs.by_engine.store(true, Ordering::Relaxed);
                        return Ok(Some(RouteDecision::ForwardToPython { reason }));
                    }
                };
                installs.by_engine.store(false, Ordering::Relaxed);
                let site = Site { root, sandbox: sandbox.is_some(), way, log: self.dev_log() };
                match method {
                    "stealth_browsers_install_start" => browsers::start(&installs.both, site, &params["targets"], sandbox),
                    "clearcote_install" | "camoufox_install" => site.install(kind, &|_, _| {})?,
                    _ => installs.start(kind, site),
                }
            }
        };
        Ok(Some(RouteDecision::Handled(answer)))
    }
}
