//! `EngineHost`: one `request(method, params)` entry point over the control plane and lazy Python.
//!
//! The Tauri shell still routes through its own `engine_request`; both use the same bridge,
//! spawner and path rules from this crate.

use crate::browser_bridge::{engine_params, RustBrowserBridge};
use crate::paths::{provider_count, resolve_helper_binary};
use crate::rpc_bridge::{EngineProcess, EngineState};
use crate::spawn::spawn_engine;
use mossdl_control_plane::cnl::server::CnlBatch;
use mossdl_control_plane::control_plane::bulk::{bulk_handled_ids, merge_bulk};
use mossdl_control_plane::control_plane::events::EventEmitter;
use mossdl_control_plane::control_plane::router::{RouteDecision, RustControlPlane};
use mossdl_platform_shell::shell_open::sanitize_host_env;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock, Weak};
use std::time::{Duration, Instant};

/// Python goes back to sleep after this long without a request or running work.
const PYTHON_IDLE_SLEEP: Duration = Duration::from_secs(300);
const IDLE_CHECK_INTERVAL: Duration = Duration::from_secs(30);

pub struct HostConfig {
    pub data_dir: PathBuf,
    /// Installed resources: helper binaries, `plugins`, the frozen engine.
    pub resource_dir: Option<PathBuf>,
    /// A source checkout. When set, the engine runs from its Python source.
    pub workspace: Option<PathBuf>,
    /// Port for Click'N'Load. Tests pass 0 so they never take the port of a running MossDL.
    pub cnl_port: Option<u16>,
    /// Refuse to start Python; requests that need it fail with a reason.
    pub native_only: bool,
    /// Rust starts every download instead of only its own.
    pub rust_starts_all: bool,
}

pub struct EngineHost {
    config: HostConfig,
    control: Arc<RustControlPlane>,
    python: EngineState,
    last_python_use: Mutex<Instant>,
    next_req: AtomicU64,
    /// Where the browser extension reaches the app.
    bridge: Mutex<Option<Arc<RustBrowserBridge>>>,
    closed: AtomicBool,
}

impl EngineHost {
    pub fn start(config: HostConfig, emitter: EventEmitter) -> Result<Arc<Self>, String> {
        std::fs::create_dir_all(&config.data_dir)
            .map_err(|e| format!("could not create {}: {e}", config.data_dir.display()))?;
        // The listener outlives this call but starts before the control plane exists to receive from it.
        let receiver: Arc<OnceLock<Weak<RustControlPlane>>> = Arc::default();
        let (batch_target, batch_emitter) = (Arc::clone(&receiver), Arc::clone(&emitter));
        let on_cnl_batch = Arc::new(move |batch: CnlBatch| {
            let stored = match batch_target.get().and_then(Weak::upgrade) {
                Some(control) => control.ingest_cnl_batch(&batch),
                None => Err("the engine is not ready".into()),
            };
            if let Err(err) = stored {
                eprintln!("[EngineHost] Click'N'Load batch was not saved: {err}");
            }
            if let Ok(payload) = serde_json::to_value(&batch) {
                batch_emitter("transfer:cnl_batch", payload);
            }
        });
        let control = Arc::new(match config.cnl_port {
            Some(port) => RustControlPlane::new_with_cnl_port(config.data_dir.clone(), port, emitter, on_cnl_batch),
            None => RustControlPlane::new(config.data_dir.clone(), emitter, on_cnl_batch),
        });
        let _ = receiver.set(Arc::downgrade(&control));
        if config.rust_starts_all {
            control.let_rust_start_all();
        }
        #[cfg(target_os = "linux")]
        if let Some(program) = mossdl_platform_shell::shell_open::resolve_autostart_executable(std::env::var_os("APPIMAGE").as_deref(), std::env::current_exe().ok()) {
            control.write_missing_autostart(&program);
        }
        if let Some(core) = config.helper("transfer-core") {
            control.set_transfer_core(core);
        }
        if let Some(worker) = config.helper("archive-worker") {
            control.set_archive_worker(worker);
        }
        if let Some(plugins) = config.plugin_dir() {
            control.set_plugins_dir(plugins);
        }
        let host = Arc::new(Self {
            config,
            control,
            python: EngineState::new(),
            last_python_use: Mutex::new(Instant::now()),
            next_req: AtomicU64::new(1),
            bridge: Mutex::new(None),
            closed: AtomicBool::new(false),
        });
        let engine = Arc::downgrade(&host);
        host.control.set_engine_caller(Arc::new(move |method, params| match engine.upgrade() {
            Some(host) => host.request(method, params),
            None => Err("MossDL is closing".into()),
        }));
        host.start_browser_bridge();
        host.start_idle_watch();
        if !host.config.native_only && host.control.needs_eager_python() {
            let boot = Arc::clone(&host);
            std::thread::spawn(move || {
                if let Err(err) = boot.python() {
                    boot.log("ERROR", "cp:startup", &format!("Engine start at launch failed: {err}"), None);
                }
            });
        }
        Ok(host)
    }

    /// Answers the extension at once; only links and logins it sends wake Python.
    fn start_browser_bridge(self: &Arc<Self>) {
        let weak = Arc::downgrade(self);
        let forward = Arc::new(move |conn_id: &str, hello: Option<&Value>, message: Option<&Value>, close: bool| {
            let host = weak.upgrade().ok_or("MossDL is closing")?;
            if close && !host.python_running() {
                return Ok(json!({ "closed": true }));
            }
            host.request("browser_bridge_handle", engine_params(conn_id, hello, message, close))
        });
        match RustBrowserBridge::start(&self.config.data_dir, forward) {
            Ok(bridge) => *self.bridge.lock().unwrap_or_else(|e| e.into_inner()) = Some(bridge),
            Err(err) => self.log("ERROR", "shell:bridge", &format!("The browser extension cannot reach MossDL: {err}"), None),
        }
    }

    pub fn control(&self) -> &Arc<RustControlPlane> {
        &self.control
    }

    pub fn data_dir(&self) -> &Path {
        &self.config.data_dir
    }

    pub fn python_running(&self) -> bool {
        self.python.is_running()
    }

    /// Answer in Rust when possible, otherwise through Python. Blocks: never call on a UI thread.
    pub fn request(&self, method: &str, mut params: Value) -> Result<Value, String> {
        if self.closed.load(Ordering::Acquire) {
            return Err("MossDL is closing".into());
        }
        let native_bulk = self.control.bulk_native(method)?;
        if let Some(done) = &native_bulk {
            if done["engine_needed"] == false {
                return Ok(done.clone());
            }
            params["handled_ids"] = Value::Array(bulk_handled_ids(done));
        }
        let running = self.python.is_running_now(|| self.control.engine_stopped(true));
        match self.control.try_handle_native(method, &params, running) {
            Ok(RouteDecision::Handled(value)) => return Ok(value),
            Ok(RouteDecision::ForwardToPython { reason }) => {
                if self.config.native_only {
                    return Err(format!("'{method}' needs the Python engine, which is off ({reason})"));
                }
                if !self.python.is_running() {
                    self.log("INFO", "cp:escalate", &format!("Starting Python for '{method}' ({reason})"), None);
                }
            }
            Err(err) => {
                self.log("ERROR", "cp:ipc", &format!("Native '{method}' failed: {err}"), None);
                return Err(err);
            }
        }
        let mut result = self.python_request(method, &params)?;
        if let Some(done) = &native_bulk {
            merge_bulk(&mut result, done);
        }
        if !matches!(method, "ui_snapshot" | "list_events") {
            // The engine may have put a download in the queue that Rust owns.
            self.control.wake_scheduler();
        }
        if method == "ui_snapshot" {
            if let Some(health) = result.get_mut("health").and_then(Value::as_object_mut) {
                health.insert("cnl".into(), self.control.cnl().status());
                health.insert("engine_ready".into(), Value::Bool(true));
            }
        }
        Ok(result)
    }

    fn python_request(&self, method: &str, params: &Value) -> Result<Value, String> {
        let (engine, _in_flight, _) = self.python.get_or_spawn(|| self.spawn_python(), |_| false)?;
        self.control.try_attach_store();
        let req_id = format!("rs-{}", self.next_req.fetch_add(1, Ordering::Relaxed));
        let started = Instant::now();
        let reply = engine.call(method, params, &req_id, None);
        // Polling alone must not keep Python awake.
        if !matches!(method, "ui_snapshot" | "list_events") {
            self.touch_python();
        }
        let (_, response) = reply.map_err(|err| {
            self.log("ERROR", "shell:ipc", &format!("Engine call '{method}' failed: {err}"), Some(&req_id));
            self.python.clear_if_dead(engine.pid(), || self.control.engine_stopped(true));
            err
        })?;
        if let Some(error) = response.get("error") {
            let message = error["message"].as_str().unwrap_or("engine error").to_string();
            self.log("ERROR", "shell:ipc", &format!("Engine error on '{method}': {message}"), Some(&req_id));
            return Err(message);
        }
        if started.elapsed() > Duration::from_millis(250) {
            let message = format!("'{method}' took {} ms in Python", started.elapsed().as_millis());
            self.log("WARN", "shell:ipc", &message, Some(&req_id));
        }
        Ok(response.get("result").cloned().unwrap_or(Value::Null))
    }

    fn python(&self) -> Result<(), String> {
        self.python.get_or_spawn(|| self.spawn_python(), |_| false)?;
        self.touch_python();
        self.control.try_attach_store();
        Ok(())
    }

    /// Restart Python, for example after an extractor update.
    pub fn restart_python(&self) -> Result<(), String> {
        self.python.replace_with(|| self.spawn_python())?;
        self.touch_python();
        Ok(())
    }

    fn spawn_python(&self) -> Result<Arc<EngineProcess>, String> {
        if self.closed.load(Ordering::Acquire) {
            return Err("MossDL is closing".into());
        }
        // No engine is alive here, so whatever it left active belongs to nobody.
        self.control.engine_stopped(false);
        let mut command = self.config.engine_command()?;
        command.env("TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE", "1");
        command.env("MOSSDL_SCHEDULER_OWNER", self.control.scheduler_owner_env());
        let sink = self.control.dev_log();
        command.env("MOSSDL_SESSION_ID", sink.session_id());
        let details = json!({ "data_dir": self.config.data_dir.to_string_lossy() });
        spawn_engine(command, Some(sink), details, self.control.host_calls())
    }

    fn touch_python(&self) {
        *self.last_python_use.lock().unwrap_or_else(|e| e.into_inner()) = Instant::now();
    }

    fn start_idle_watch(self: &Arc<Self>) {
        let weak = Arc::downgrade(self);
        std::thread::spawn(move || loop {
            std::thread::sleep(IDLE_CHECK_INTERVAL);
            let Some(host) = weak.upgrade() else { return };
            if host.closed.load(Ordering::Acquire) {
                return;
            }
            host.sleep_python_if_idle();
        });
    }

    fn sleep_python_if_idle(&self) {
        let idle = self.last_python_use.lock().unwrap_or_else(|e| e.into_inner()).elapsed();
        let Some(engine) = self.python.current() else { return };
        if idle < PYTHON_IDLE_SLEEP || engine.in_flight_count() > 0 {
            return;
        }
        // Work in the database, then work only the engine knows about, such as installing a component.
        let busy = self.control.engine_work().is_some()
            || match engine.call("engine_background_work", &json!({}), "idle-check", None) {
                Ok((_, reply)) => reply["result"]["work"].as_array().is_some_and(|work| !work.is_empty()),
                Err(_) => engine.is_alive(),
            };
        if busy {
            self.touch_python();
        } else if engine.in_flight_count() == 0 {
            self.python.shutdown();
            self.log("INFO", "shell:engine", "Idle Python engine put to sleep", None);
        }
    }

    fn log(&self, level: &str, subsystem: &str, message: &str, req_id: Option<&str>) {
        self.control.dev_log().record(level, "shell", subsystem, message, req_id.map(String::from), None, None, None, None);
    }

    /// Stop everything in the order the engine needs. Safe to call twice.
    pub fn shutdown(&self) {
        if self.closed.swap(true, Ordering::AcqRel) {
            return;
        }
        let bridge = self.bridge.lock().unwrap_or_else(|e| e.into_inner()).take();
        if let Some(bridge) = bridge {
            bridge.shutdown();
        }
        self.python.shutdown();
        self.control.clear_on_exit();
        self.control.dev_log().flush();
    }
}

impl HostConfig {
    fn helper(&self, name: &str) -> Option<PathBuf> {
        let file = if cfg!(windows) { format!("{name}.exe") } else { name.to_string() };
        let workspace = self.workspace.clone().unwrap_or_default();
        resolve_helper_binary(self.resource_dir.as_ref(), &workspace, name, &file)
    }

    fn plugin_dir(&self) -> Option<PathBuf> {
        let resources = self.resource_dir.iter();
        let installed = resources.flat_map(|dir| [dir.join("plugins"), dir.join("resources/plugins"), dir.join("_up_/plugins")]);
        self.workspace.iter().map(|dir| dir.join("plugins")).chain(installed).find(|dir| provider_count(dir) > 0)
    }

    fn engine_command(&self) -> Result<Command, String> {
        let mut command = if let Some(workspace) = &self.workspace {
            let mut command = Command::new(if cfg!(windows) { "python" } else { "python3" });
            sanitize_host_env(&mut command);
            command.args(["-m", "engine.service"]).arg(&self.data_dir).current_dir(workspace);
            let inherited = std::env::var_os("PYTHONPATH");
            let paths = std::iter::once(workspace.clone()).chain(inherited.iter().flat_map(std::env::split_paths));
            command.env("PYTHONPATH", std::env::join_paths(paths).map_err(|e| e.to_string())?);
            command
        } else {
            let path = self.helper("transfer-engine").ok_or("the MossDL engine is missing from this installation")?;
            let mut command = Command::new(path);
            sanitize_host_env(&mut command);
            command.arg(&self.data_dir);
            command
        };
        for (key, value) in [
            ("TRANSFER_CORE_PATH", self.helper("transfer-core")),
            ("ARCHIVE_WORKER_PATH", self.helper("archive-worker")),
            ("TRANSFER_PLUGIN_DIRS", self.plugin_dir()),
        ] {
            match value {
                Some(path) => {
                    command.env(key, path);
                }
                None => eprintln!("[EngineHost] {key}: nothing found; the engine will run without it"),
            }
        }
        Ok(command)
    }
}
