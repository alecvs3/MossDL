pub use mossdl_control_plane::{cnl, control_plane};
use mossdl_control_plane::control_plane::events::EventEmitter;
use mossdl_control_plane::control_plane::bulk::{bulk_handled_ids, merge_bulk};
use mossdl_control_plane::control_plane::router::{RouteDecision, RustControlPlane};
use mossdl_control_plane::control_plane::store::RustTaskStore;
use mossdl_native_host as native_host;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::{path::BaseDirectory, Emitter, Manager, WebviewUrl, WebviewWindowBuilder};
use url::Url;

mod browser_bridge;
mod bundle_prune;
mod rpc_bridge;
mod shell_open;
mod tray;
mod updates;
mod win_capture;
mod win_dwm;
mod win_instance;
mod win_quiet;
mod win_shell;

use rpc_bridge::{EngineProcess, EngineState};

static TRAY_AVAILABLE: AtomicBool = AtomicBool::new(false);
static WINDOW_DARK_MODE: AtomicBool = AtomicBool::new(true);
static MAIN_WINDOW_SHOWN_ONCE: AtomicBool = AtomicBool::new(false);
static TRIM_GENERATION: AtomicU64 = AtomicU64::new(0);
static TRIM_THREAD_ACTIVE: AtomicBool = AtomicBool::new(false);
const TRIM_IDLE_DELAY: std::time::Duration = std::time::Duration::from_secs(30);

static LAST_PYTHON_RPC_SECS: AtomicU64 = AtomicU64::new(0);
static ACTIVE_PYTHON_RPCS: AtomicU64 = AtomicU64::new(0);
static GLOBAL_DEV_LOG: std::sync::OnceLock<Arc<mossdl_control_plane::control_plane::dev_log::DevLogSink>> =
    std::sync::OnceLock::new();
const DEFAULT_PYTHON_IDLE_SLEEP_SECS: u64 = 300;
const PYTHON_IDLE_CHECK_INTERVAL_SECS: u64 = 60;
const RESOURCE_MONITOR_INTERVAL_SECS: u64 = 30;

fn install_panic_hook() {
    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        if let Some(sink) = GLOBAL_DEV_LOG.get() {
            let loc = info
                .location()
                .map(|l| format!("{}:{}:{}", l.file(), l.line(), l.column()))
                .unwrap_or_else(|| "unknown".to_string());
            let payload = info
                .payload()
                .downcast_ref::<&str>()
                .copied()
                .or_else(|| info.payload().downcast_ref::<String>().map(String::as_str))
                .unwrap_or("panic");
            sink.record(
                "FATAL",
                "shell",
                "shell:panic",
                &format!("Rust panic at {loc}: {payload}"),
                None,
                None,
                None,
                Some(json!({ "location": loc, "thread": std::thread::current().name().unwrap_or("unnamed") })),
                Some(json!({ "type": "RustPanic", "message": payload })),
            );
            sink.flush();
        }
        default_hook(info);
    }));
}

fn spawn_resource_monitor(app: tauri::AppHandle) {
    if !mossdl_control_plane::control_plane::livewire::is_livewire_enabled() {
        return;
    }
    std::thread::Builder::new()
        .name("mossdl-resource-monitor".into())
        .spawn(move || loop {
            std::thread::sleep(std::time::Duration::from_secs(RESOURCE_MONITOR_INTERVAL_SECS));
            let mem = win_capture::sample_process_memory_mb();
            let (py_running, active_rpcs) = (
                app.try_state::<EngineState>().is_some_and(|s| s.is_running()),
                ACTIVE_PYTHON_RPCS.load(Ordering::Acquire),
            );
            if let Some(cp) = app.try_state::<Arc<RustControlPlane>>() {
                let mut ctx = json!({
                    "python_running": py_running,
                    "active_python_rpcs": active_rpcs,
                    "ring_len": cp.dev_log().ring_len(),
                    "livewire_subscribers": cp.dev_log().subscriber_count(),
                });
                if let (Some((ws_mb, priv_mb)), Some(obj)) = (mem, ctx.as_object_mut()) {
                    obj.insert("working_set_mb".into(), json!(ws_mb));
                    obj.insert("private_mb".into(), json!(priv_mb));
                }
                cp.dev_log().record(
                    "INFO",
                    "shell",
                    "env:resources",
                    "Periodic resource snapshot",
                    None,
                    None,
                    None,
                    Some(ctx),
                    None,
                );
            }
        })
        .ok();
}

fn epoch_secs_now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn touch_last_python_rpc() {
    LAST_PYTHON_RPC_SECS.store(epoch_secs_now(), Ordering::Release);
}

fn parse_idle_sleep_secs(raw: Option<&str>) -> u64 {
    match raw.map(str::trim).filter(|s| !s.is_empty()) {
        Some(val) => val.parse::<u64>().unwrap_or(DEFAULT_PYTHON_IDLE_SLEEP_SECS),
        None => DEFAULT_PYTHON_IDLE_SLEEP_SECS,
    }
}

fn python_idle_sleep_threshold_secs() -> u64 {
    let raw = std::env::var("MOSSDL_PYTHON_IDLE_SLEEP_SECS").ok();
    parse_idle_sleep_secs(raw.as_deref())
}

struct ActivePythonRpcGuard;

impl ActivePythonRpcGuard {
    fn enter() -> Self {
        ACTIVE_PYTHON_RPCS.fetch_add(1, Ordering::AcqRel);
        Self
    }
}

impl Drop for ActivePythonRpcGuard {
    fn drop(&mut self) {
        ACTIVE_PYTHON_RPCS.fetch_sub(1, Ordering::AcqRel);
    }
}

fn is_idle_task_state(state: &str) -> bool {
    matches!(state, "completed" | "canceled" | "failed" | "paused")
}

fn is_idle_archive_state(state: &str) -> bool {
    matches!(state, "completed" | "canceled" | "failed" | "needs_user")
}

/// Returns `true` if SQLite contains any non-terminal/active download task or archive job
/// (or if the store cannot be inspected, failing safe so Python is never put to sleep
/// during active work).
fn control_plane_has_active_work(cp: &RustControlPlane) -> bool {
    let db_path = cp.data_dir().join("downloads.sqlite3");
    let Ok(store) = RustTaskStore::open(&db_path) else {
        return true;
    };
    match store.list_tasks() {
        Ok(tasks) => {
            if tasks.iter().any(|task| {
                let state = task.get("state").and_then(Value::as_str).unwrap_or("");
                !is_idle_task_state(state)
            }) {
                return true;
            }
        }
        Err(_) => return true,
    }
    match store.list_archive_jobs(None) {
        Ok(jobs) => jobs.iter().any(|job| {
            let state = job.get("state").and_then(Value::as_str).unwrap_or("");
            !is_idle_archive_state(state)
        }),
        Err(_) => true,
    }
}

fn spawn_python_idle_reaper(app: tauri::AppHandle) {
    let threshold = python_idle_sleep_threshold_secs();
    if threshold == 0 {
        return;
    }
    let check_interval =
        std::time::Duration::from_secs(PYTHON_IDLE_CHECK_INTERVAL_SECS.min(threshold.max(1)));
    tauri::async_runtime::spawn(async move {
        loop {
            let _ = tauri::async_runtime::spawn_blocking(move || {
                std::thread::sleep(check_interval);
            })
            .await;

            let app_check = app.clone();
            let _ = tauri::async_runtime::spawn_blocking(move || {
                let state = app_check.state::<EngineState>();
                if !state.is_running() {
                    return;
                }
                if ACTIVE_PYTHON_RPCS.load(Ordering::Acquire) > 0 {
                    touch_last_python_rpc();
                    return;
                }
                let now = epoch_secs_now();
                let last = LAST_PYTHON_RPC_SECS.load(Ordering::Acquire);
                if last == 0 {
                    touch_last_python_rpc();
                    return;
                }
                let idle_secs = now.saturating_sub(last);
                if idle_secs < threshold {
                    return;
                }
                let Some(cp) = app_check.try_state::<Arc<RustControlPlane>>() else {
                    return;
                };
                if !cp.is_store_ready() && !cp.try_attach_store() {
                    return;
                }
                if control_plane_has_active_work(&cp) {
                    touch_last_python_rpc();
                    return;
                }
                // Work that is not in the database, such as installing a component.
                let busy = state.current().map(|engine| engine.call("engine_background_work", &json!({}), "idle-check", None));
                if let Some(Ok((_, reply))) = &busy {
                    let work = &reply["result"]["work"];
                    if work.as_array().is_some_and(|work| !work.is_empty()) {
                        shell_log(&app_check, "DEBUG", "shell", "shell:engine", &format!("Engine kept awake: {work}"), None, None, None, None, None);
                        touch_last_python_rpc();
                        return;
                    }
                }
                // Re-verify no RPC raced in while we inspected SQLite.
                if ACTIVE_PYTHON_RPCS.load(Ordering::Acquire) > 0 || !state.is_running() {
                    return;
                }
                let final_idle = epoch_secs_now().saturating_sub(LAST_PYTHON_RPC_SECS.load(Ordering::Acquire));
                if final_idle < threshold {
                    return;
                }
                state.shutdown();
                eprintln!(
                    "[Engine] Idle Python engine put to sleep after {final_idle}s; control returned to Rust Control Plane"
                );
                shell_log(
                    &app_check,
                    "INFO",
                    "shell",
                    "shell:engine",
                    "Idle Python engine put to sleep; control returned to Rust Control Plane",
                    None,
                    None,
                    None,
                    Some(json!({
                        "idle_secs": final_idle,
                        "threshold_secs": threshold,
                    })),
                    None,
                );
            })
            .await;
        }
    });
}

fn is_window_tucked_away(window: &tauri::WebviewWindow) -> bool {
    let hidden = !window.is_visible().unwrap_or(true);
    let minimized = window.is_minimized().unwrap_or(false);
    hidden || minimized
}

fn schedule_deferred_working_set_trim(window: &tauri::WebviewWindow) {
    let gen = TRIM_GENERATION.fetch_add(1, Ordering::AcqRel).wrapping_add(1);
    if !is_window_tucked_away(window) {
        return;
    }
    if TRIM_THREAD_ACTIVE.swap(true, Ordering::AcqRel) {
        return;
    }
    let trim_win = window.clone();
    std::thread::spawn(move || {
        let mut expected_gen = gen;
        loop {
            std::thread::sleep(TRIM_IDLE_DELAY);
            if !is_window_tucked_away(&trim_win) {
                TRIM_THREAD_ACTIVE.store(false, Ordering::Release);
                return;
            }
            let current_gen = TRIM_GENERATION.load(Ordering::Acquire);
            if current_gen != expected_gen {
                expected_gen = current_gen;
                continue;
            }
            win_shell::trim_working_set();
            if MAIN_WINDOW_SHOWN_ONCE.load(Ordering::Acquire)
                && !trim_win.is_visible().unwrap_or(true)
            {
                win_shell::suspend_webview_for_tray(&trim_win);
            }
            TRIM_THREAD_ACTIVE.store(false, Ordering::Release);
            return;
        }
    });
}

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Prevent Windows from allocating a visible console window when this GUI app
/// spawns a console-subsystem child process (Python, transfer-engine, etc.).
fn apply_no_window(command: &mut Command) -> &mut Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command
}

/// Resolve a helper binary that ships as a bundle resource but is also compiled
/// into `src-tauri/target` during development.
///
/// `tauri dev` copies `bundle.resources` into the target directory once, and that
/// copy then goes stale: a debug run would keep launching a weeks-old binary long
/// after `cargo build` produced a fixed one, with no indication anything was
/// wrong. Debug builds therefore prefer the most recently compiled artifact and
/// fall back to the packaged copy; release builds keep the packaged copy first.
fn resolve_helper_binary(
    resource_dir: Option<&PathBuf>,
    workspace: &Path,
    dir_name: &str,
    file_name: &str,
) -> Option<PathBuf> {
    let packaged = || {
        let exe_dir = std::env::current_exe().ok().and_then(|p| p.parent().map(|d| d.to_path_buf()));
        resource_dir
            .map(|dir| dir.join("resources").join(dir_name).join(file_name))
            .filter(|path| path.is_file())
            .or_else(|| {
                resource_dir
                    .map(|dir| dir.join(file_name))
                    .filter(|path| path.is_file())
            })
            .or_else(|| {
                exe_dir
                    .map(|dir| dir.join(file_name))
                    .filter(|path| path.is_file())
            })
    };
    let compiled = || {
        let target = workspace.join("src-tauri").join("target");
        [
            target.join("release").join(file_name),
            target.join("debug").join(file_name),
        ]
        .into_iter()
        .filter(|path| path.is_file())
        .max_by_key(|path| path.metadata().and_then(|meta| meta.modified()).ok())
    };
    if cfg!(debug_assertions) {
        compiled().or_else(packaged)
    } else {
        packaged().or_else(compiled)
    }
}

/// Number of provider folders (subdirectories holding a `manifest.jsonc`).
fn provider_count(dir: &Path) -> usize {
    std::fs::read_dir(dir)
        .map(|entries| {
            entries
                .flatten()
                .filter(|entry| entry.path().join("manifest.jsonc").is_file())
                .count()
        })
        .unwrap_or(0)
}

/// Locate the provider folder the engine receives through `TRANSFER_PLUGIN_DIRS`.
///
/// `bundle.resources` lists `../plugins`, which the bundler installs as
/// `_up_/plugins`; Tauri's resource resolver applies the same mapping, so the
/// installed path is never hard-coded here. Debug builds prefer the checkout's
/// `plugins` because `tauri dev` leaves a stale resource copy in `target`. The
/// flat and nested layouts remain for older bundles. Every rejected candidate is
/// logged, and an empty result is reported, because an engine without providers
/// fails every URL with "no installed provider recognizes this URL".
static SHELL_REQ_SEQ: AtomicU64 = AtomicU64::new(1);

fn next_shell_req_id() -> String {
    format!("rs-{}", SHELL_REQ_SEQ.fetch_add(1, Ordering::Relaxed))
}

fn is_noisy_poll_method(method: &str) -> bool {
    matches!(
        method,
        "ui_snapshot"
            | "list_events"
            | "logs_query"
            | "telemetry_recent"
            | "cnl_status"
            | "cnl_get_status"
            | "list_queues"
            | "list_archive_jobs"
            | "capture_review_list"
            | "capture_inbox_list"
    )
}

fn extract_task_id(params: &Value) -> Option<String> {
    params
        .get("task_id")
        .or_else(|| params.get("id"))
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .map(String::from)
}

#[allow(clippy::too_many_arguments)]
fn shell_log(
    app: &tauri::AppHandle,
    level: &str,
    tier: &str,
    subsystem: &str,
    message: &str,
    req_id: Option<String>,
    task_id: Option<String>,
    duration_ms: Option<f64>,
    context: Option<Value>,
    error: Option<Value>,
) {
    if let Some(cp) = app.try_state::<Arc<RustControlPlane>>() {
        cp.dev_log().record(
            level,
            tier,
            subsystem,
            message,
            req_id,
            task_id,
            duration_ms,
            context,
            error,
        );
    }
}

fn resolve_plugin_dir(
    app: &tauri::AppHandle,
    resource_dir: Option<&PathBuf>,
    workspace: &Path,
) -> Option<PathBuf> {
    let mut candidates: Vec<(&str, PathBuf)> = Vec::new();
    if cfg!(debug_assertions) {
        candidates.push(("workspace source", workspace.join("plugins")));
    }
    match app.path().resolve("../plugins", BaseDirectory::Resource) {
        Ok(path) => candidates.push(("bundled resource", path)),
        Err(error) => eprintln!("[Engine] Providers: bundled resource path unresolvable: {error}"),
    }
    if let Some(dir) = resource_dir {
        candidates.push(("flat resource", dir.join("plugins")));
        candidates.push(("nested resource", dir.join("resources").join("plugins")));
    }
    for (label, path) in candidates {
        let count = provider_count(&path);
        if count > 0 {
            eprintln!("[Engine] Providers: using {label} {} ({count} providers)", path.display());
            return Some(path);
        }
        let reason = if path.is_dir() { "no provider manifests" } else { "missing" };
        eprintln!("[Engine] Providers: rejected {label} {}: {reason}", path.display());
    }
    eprintln!("[Engine] [FATAL] No bundled providers found; the engine will not recognize any URL");
    None
}

fn start_engine(app: &tauri::AppHandle) -> Result<Arc<EngineProcess>, String> {
    if let Some(cp) = app.try_state::<Arc<RustControlPlane>>() {
        // No engine is alive here, so whatever it left active belongs to nobody.
        cp.engine_stopped(false);
    }
    let (data_dir, sandboxed) = active_data_dir(app)?;
    if cfg!(debug_assertions) && sandboxed {
        eprintln!("[Engine] Dev isolated data_dir: {}", data_dir.display());
    }
    std::fs::create_dir_all(&data_dir).map_err(|e| e.to_string())?;
    let resource_dir = app.path().resource_dir().ok();
    let exe_dir = std::env::current_exe().ok().and_then(|p| p.parent().map(|p| p.to_path_buf()));
    let manifest_workspace = if cfg!(debug_assertions) {
        Path::new(env!("CARGO_MANIFEST_DIR")).parent().map(|p| p.to_path_buf())
    } else {
        None
    };
    let workspace = manifest_workspace
        .filter(|p| p.is_dir())
        .or_else(|| resource_dir.clone().filter(|p| p.is_dir()))
        .or_else(|| exe_dir.clone().filter(|p| p.is_dir()))
        .unwrap_or_else(|| data_dir.clone());
    let plugin_dir = resolve_plugin_dir(app, resource_dir.as_ref(), &workspace);
    let sidecar_name = if cfg!(target_os = "windows") {
        "transfer-engine.exe"
    } else {
        "transfer-engine"
    };
    // Debug builds always run the Python engine from source. A frozen
    // `transfer-engine` sidecar left in the resource directory would otherwise
    // silently shadow every local engine change, and the only symptom would be
    // fixes that appear not to work.
    let sidecar = if cfg!(debug_assertions) {
        None
    } else {
        resource_dir.as_ref().and_then(|dir| {
            let nested = dir.join("resources").join("transfer-engine").join(sidecar_name);
            if nested.exists() {
                return Some(nested);
            }
            let flat = dir.join(sidecar_name);
            if flat.exists() {
                return Some(flat);
            }
            None
        })
    };
    let core_name = if cfg!(target_os = "windows") {
        "transfer-core.exe"
    } else {
        "transfer-core"
    };
    let core_path = resolve_helper_binary(resource_dir.as_ref(), &workspace, "transfer-core", core_name);
    let archive_name = if cfg!(target_os = "windows") {
        "archive-worker.exe"
    } else {
        "archive-worker"
    };
    let archive_path =
        resolve_helper_binary(resource_dir.as_ref(), &workspace, "archive-worker", archive_name);
    let mut command = match sidecar.filter(|path| path.exists()) {
        Some(path) => {
            let mut command = Command::new(path);
            shell_open::sanitize_host_env(&mut command);
            command.arg(data_dir.to_string_lossy().as_ref());
            if let Some(path) = core_path.as_ref() {
                command.env("TRANSFER_CORE_PATH", path);
            }
            if let Some(path) = archive_path.as_ref() {
                command.env("ARCHIVE_WORKER_PATH", path);
            }
            if let Some(path) = plugin_dir.as_ref() {
                command.env("TRANSFER_PLUGIN_DIRS", path);
            }
            command
        }
        None => {
            let python = if cfg!(target_os = "windows") {
                "python"
            } else {
                "python3"
            };
            let mut command = Command::new(python);
            shell_open::sanitize_host_env(&mut command);
            command.args(["-m", "engine.service", data_dir.to_string_lossy().as_ref()]);
            command.current_dir(&workspace);
            if cfg!(debug_assertions) {
                command.env("TRANSFER_DEV_RELOAD", "1");
                if data_dir
                    .file_name()
                    .and_then(|n| n.to_str())
                    .is_some_and(|n| n.ends_with("-dev"))
                {
                    command.env("MOSSDL_KEEP_EXPLORE_ON_LAUNCH", "1");
                }
            }
            // Ensure python can import engine even if working directory is outside workspace
            let mut python_paths = Vec::new();
            python_paths.push(workspace.to_string_lossy().to_string());
            if let Some(r) = resource_dir.as_ref() {
                let r_str = r.to_string_lossy().to_string();
                if !python_paths.contains(&r_str) {
                    python_paths.push(r_str);
                }
            }
            if let Some(e) = exe_dir.as_ref() {
                python_paths.push(e.to_string_lossy().to_string());
            }
            if let Ok(existing) = std::env::var("PYTHONPATH") {
                python_paths.push(existing);
            }
            let sep = if cfg!(target_os = "windows") { ";" } else { ":" };
            command.env("PYTHONPATH", python_paths.join(sep));
            if let Some(path) = core_path.as_ref() {
                command.env("TRANSFER_CORE_PATH", path);
            }
            if let Some(path) = archive_path.as_ref() {
                command.env("ARCHIVE_WORKER_PATH", path);
            }
            if let Some(path) = plugin_dir.as_ref() {
                command.env("TRANSFER_PLUGIN_DIRS", path);
            }
            command
        }
    };
    command.env("TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE", "1");
    let dev_log_sink = app
        .try_state::<Arc<RustControlPlane>>()
        .map(|cp| cp.dev_log());
    if let Some(ref sink) = dev_log_sink {
        command.env("MOSSDL_SESSION_ID", sink.session_id());
    }
    let mut child = apply_no_window(&mut command)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("could not start Python engine: {e}"))?;
    let spawned_pid = child.id();
    shell_log(
        app,
        "INFO",
        "shell",
        "shell:engine",
        &format!("Spawned Python engine process (pid={spawned_pid})"),
        None,
        None,
        None,
        Some(json!({
            "pid": spawned_pid,
            "data_dir": data_dir.to_string_lossy(),
            "sandboxed": sandboxed,
            "plugin_dir": plugin_dir.as_ref().map(|p| p.to_string_lossy().to_string()),
        })),
        None,
    );
    let stdin = child.stdin.take().ok_or("engine stdin unavailable")?;
    let stdout = child.stdout.take().ok_or("engine stdout unavailable")?;
    if let Some(stderr) = child.stderr.take() {
        let stderr_sink = dev_log_sink.clone();
        std::thread::Builder::new()
            .name("engine-stderr-reader".into())
            .spawn(move || {
                let reader = BufReader::new(stderr);
                let mut tb_lines: Vec<String> = Vec::new();
                let flush_tb = |buf: &mut Vec<String>, sink: &Option<Arc<mossdl_control_plane::control_plane::dev_log::DevLogSink>>| {
                    if buf.is_empty() {
                        return;
                    }
                    let summary = buf.last().cloned().unwrap_or_default();
                    let full = buf.join("\n");
                    if let Some(ref s) = sink {
                        s.record(
                            "ERROR",
                            "engine_stderr",
                            "engine:stderr",
                            &summary,
                            None,
                            None,
                            None,
                            Some(json!({ "multiline_traceback": true, "lines": buf.len() })),
                            Some(json!({ "type": "PythonTraceback", "message": summary, "traceback": full })),
                        );
                    }
                    buf.clear();
                };
                for line in reader.lines().flatten() {
                    eprintln!("[engine:stderr] {}", line);
                    if line.starts_with("Traceback (most recent call last):") {
                        flush_tb(&mut tb_lines, &stderr_sink);
                        tb_lines.push(line);
                        continue;
                    }
                    if !tb_lines.is_empty() {
                        tb_lines.push(line.clone());
                        let is_indented = line.starts_with(' ') || line.starts_with('\t');
                        if (!is_indented && !line.trim().is_empty()) || tb_lines.len() >= 48 {
                            flush_tb(&mut tb_lines, &stderr_sink);
                        }
                        continue;
                    }
                    if let Some(ref sink) = stderr_sink {
                        let lvl = if line.contains("ERROR") || line.contains("FATAL") {
                            "ERROR"
                        } else if line.contains("WARN") {
                            "WARN"
                        } else {
                            "INFO"
                        };
                        sink.record(lvl, "engine_stderr", "engine:stderr", &line, None, None, None, None, None);
                    }
                }
                flush_tb(&mut tb_lines, &stderr_sink);
            })
            .ok();
    }
    Ok(EngineProcess::new(child, stdin, stdout, dev_log_sink))
}

fn newest_dev_source_mtime(root: &Path) -> Option<SystemTime> {
    let mut newest: Option<SystemTime> = None;
    let mut pending = vec![root.to_path_buf()];
    while let Some(path) = pending.pop() {
        let entries = match std::fs::read_dir(path) {
            Ok(entries) => entries,
            Err(_) => continue,
        };
        for entry in entries.flatten() {
            let entry_path = entry.path();
            let file_type = match entry.file_type() {
                Ok(file_type) => file_type,
                Err(_) => continue,
            };
            if file_type.is_dir() {
                if entry_path.file_name().and_then(|name| name.to_str()) != Some("__pycache__") {
                    pending.push(entry_path);
                }
                continue;
            }
            let is_backend_source = entry_path.extension().and_then(|ext| ext.to_str())
                .map(|ext| matches!(ext, "py" | "jsonc"))
                .unwrap_or(false);
            if !is_backend_source { continue; }
            if let Ok(modified) = entry.metadata().and_then(|metadata| metadata.modified()) {
                newest = Some(newest.map_or(modified, |current| current.max(modified)));
            }
        }
    }
    newest
}

const DEV_RELOAD_QUIESCE: std::time::Duration = std::time::Duration::from_millis(1500);

/// Waits while the engine has work that a reload would kill, and says so once per wait.
fn dev_reload_must_wait(waiting_pid: &AtomicU32, pid: u32, work: Option<String>, log: impl Fn(&str)) -> bool {
    match work {
        Some(work) => {
            if waiting_pid.swap(pid, Ordering::AcqRel) != pid {
                log(&format!("Engine source changed; reload waits because {work}"));
            }
            true
        }
        None => {
            if waiting_pid.swap(0, Ordering::AcqRel) == pid {
                log("Engine work finished; reloading the changed source now");
            }
            false
        }
    }
}

fn dev_engine_reload_required(app: &tauri::AppHandle, engine: &EngineProcess) -> bool {
    if !cfg!(debug_assertions) && std::env::var("TRANSFER_DEV_RELOAD").ok().as_deref() != Some("1") {
        return false;
    }
    if ACTIVE_PYTHON_RPCS.load(Ordering::Acquire) > 0 || engine.in_flight_count() > 0 {
        return false;
    }
    // Throttle disk scans to at most once every 2.0s to avoid hammering NTFS on every 500ms IPC snapshot
    static LAST_CHECK: Mutex<Option<std::time::Instant>> = Mutex::new(None);
    if let Ok(mut guard) = LAST_CHECK.lock() {
        if let Some(last) = *guard {
            if last.elapsed() < std::time::Duration::from_millis(2000) {
                return false;
            }
        }
        *guard = Some(std::time::Instant::now());
    }
    let workspace = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap_or_else(|| Path::new("."));
    let newest = [workspace.join("engine"), workspace.join("plugins")]
        .iter()
        .filter_map(|path| newest_dev_source_mtime(path))
        .max();
    let Some(modified) = newest.filter(|m| *m > engine.started_at()) else {
        return false;
    };
    let quiet_for = SystemTime::now().duration_since(modified).unwrap_or_default();
    if quiet_for < DEV_RELOAD_QUIESCE {
        eprintln!(
            "[DEV_RELOAD_DEFERRED] source edit seen; waiting for quiescence ({}ms < {}ms)",
            quiet_for.as_millis(),
            DEV_RELOAD_QUIESCE.as_millis()
        );
        return false;
    }
    // Only now, with newer source on disk, is the database asked.
    static WAITING_PID: AtomicU32 = AtomicU32::new(0);
    let work = app.try_state::<Arc<RustControlPlane>>().and_then(|cp| cp.engine_work());
    !dev_reload_must_wait(&WAITING_PID, engine.pid(), work, |message| {
        eprintln!("[DEV_RELOAD] {message}");
        shell_log(app, "INFO", "shell", "shell:engine", message, None, None, None, None, None);
    })
}

#[tauri::command]
async fn engine_request(
    app: tauri::AppHandle,
    method: String,
    params: Value,
    req_id: Option<String>,
    interaction_id: Option<String>,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        engine_request_sync(
            app.state::<EngineState>(),
            app.clone(),
            method,
            params,
            req_id,
            interaction_id,
        )
    }).await.map_err(|error| format!("engine request worker failed: {error}"))?
}

fn engine_request_sync(
    state: tauri::State<'_, EngineState>,
    app: tauri::AppHandle,
    method: String,
    params: Value,
    req_id_opt: Option<String>,
    interaction_id_opt: Option<String>,
) -> Result<Value, String> {
    let call_start = std::time::Instant::now();
    let corr_id = req_id_opt.filter(|s| !s.is_empty()).unwrap_or_else(next_shell_req_id);
    let ix_id = interaction_id_opt.filter(|s| !s.is_empty());
    let task_id = extract_task_id(&params);
    let mut params = params;
    if method == "clipboard_set_autostart" || method == "app_set_autostart" {
        if let Some(object) = params.as_object_mut() {
            // Only the shell decides what starts at sign-in, never the caller.
            object.remove("command");
            {
                let appimage = std::env::var_os("APPIMAGE");
                if let Some(executable) = shell_open::resolve_autostart_executable(
                    appimage.as_deref(),
                    std::env::current_exe().ok(),
                ) {
                    object.insert(
                        "command".into(),
                        json!(format!("\"{}\"", executable.display())),
                    );
                }
            }
        }
    }
    if method == "livewire_save_bundle" {
        let has_shot = params
            .get("screenshot_png_base64")
            .and_then(Value::as_str)
            .is_some_and(|s| !s.trim().is_empty());
        if !has_shot {
            if let Some(win) = app.get_webview_window("main") {
                if !is_window_tucked_away(&win) {
                    if let Some(hwnd) = win_dwm::window_hwnd(&win) {
                        if let Some(b64) = win_capture::capture_window_png_base64(hwnd) {
                            if let Some(obj) = params.as_object_mut() {
                                obj.insert("screenshot_png_base64".into(), Value::String(b64));
                            }
                        }
                    }
                }
            }
        }
    }
    let python_running = state.is_running();
    let native_bulk = match app.try_state::<Arc<RustControlPlane>>() {
        Some(cp) => cp.bulk_native(&method)?,
        None => None,
    };
    if let Some(done) = &native_bulk {
        if done["engine_needed"] == false {
            return Ok(done.clone());
        }
        params["handled_ids"] = Value::Array(bulk_handled_ids(done));
    }
    if let Some(cp) = app.try_state::<Arc<RustControlPlane>>() {
        match cp.try_handle_native(&method, &params, python_running) {
            Ok(RouteDecision::Handled(val)) => {
                let dur_ms = call_start.elapsed().as_secs_f64() * 1000.0;
                if (!is_noisy_poll_method(&method) && method != "log_event" && method != "livewire_status" && method != "livewire_save_bundle") || dur_ms > 250.0 {
                    shell_log(
                        &app,
                        if dur_ms > 250.0 { "WARN" } else { "INFO" },
                        "shell",
                        "shell:ipc",
                        &format!("IPC '{method}' handled natively"),
                        Some(corr_id),
                        task_id,
                        Some(dur_ms),
                        Some(json!({ "method": method, "route": "native", "interaction_id": ix_id })),
                        None,
                    );
                }
                return Ok(val);
            }
            Ok(RouteDecision::ForwardToPython { reason }) => {
                if !python_running {
                    eprintln!(
                        "[ControlPlane] Escalating '{}' to lazy Python engine (reason={})",
                        method, reason
                    );
                    shell_log(
                        &app,
                        "INFO",
                        "control_plane",
                        "cp:escalate",
                        &format!("Escalating '{method}' to lazy Python engine (reason={reason})"),
                        Some(corr_id.clone()),
                        task_id.clone(),
                        None,
                        Some(json!({ "method": method, "reason": reason, "interaction_id": ix_id })),
                        None,
                    );
                }
            }
            Err(err) => {
                let dur_ms = call_start.elapsed().as_secs_f64() * 1000.0;
                shell_log(
                    &app,
                    "ERROR",
                    "control_plane",
                    "cp:ipc",
                    &format!("Native IPC '{method}' failed: {err}"),
                    Some(corr_id),
                    task_id,
                    Some(dur_ms),
                    Some(json!({ "method": method, "route": "native", "interaction_id": ix_id })),
                    Some(json!({ "type": "NativeControlPlaneError", "message": err })),
                );
                return Err(err);
            }
        }
    }
    let (engine, _in_flight_guard, spawned_now) = state.get_or_spawn(
        || start_engine(&app),
        |engine| dev_engine_reload_required(&app, engine),
    )?;
    if spawned_now || !is_noisy_poll_method(&method) {
        touch_last_python_rpc();
    }
    if spawned_now {
        if let Some(cp) = app.try_state::<Arc<RustControlPlane>>() {
            let _ = cp.try_attach_store();
        }
    }
    let engine_pid = engine.pid();
    let engine_uptime_secs = engine.uptime_secs();

    let _active_rpc_guard = ActivePythonRpcGuard::enter();
    let (req_id, response) = match engine.call(&method, &params, &corr_id, ix_id.as_deref()) {
        Ok(res) => {
            if !is_noisy_poll_method(&method) {
                touch_last_python_rpc();
            }
            res
        }
        Err(err) => {
            let elapsed = call_start.elapsed();
            eprintln!("[ENGINE RPC TRANSPORT ERROR] method='{}' pid={} err={}", method, engine_pid, err);
            shell_log(
                &app,
                "ERROR",
                "shell",
                "shell:ipc",
                &format!("Engine RPC transport failure on '{method}': {err}"),
                Some(corr_id),
                task_id,
                Some(elapsed.as_secs_f64() * 1000.0),
                Some(json!({ "method": method, "engine_pid": engine_pid, "uptime_s": engine_uptime_secs, "interaction_id": ix_id, "python_woke": spawned_now })),
                Some(json!({ "type": "EngineTransportError", "message": err })),
            );
            state.clear_if_dead(engine_pid, || {
                if let Some(cp) = app.try_state::<Arc<RustControlPlane>>() {
                    cp.engine_stopped(true);
                }
            });
            return Err(err);
        }
    };

    if let Some(cp) = app.try_state::<Arc<RustControlPlane>>() {
        if !cp.is_store_ready() {
            let _ = cp.try_attach_store();
        }
    }

    // --- Handle RPC error response ---
    if let Some(error) = response.get("error") {
        let elapsed = call_start.elapsed();
        let err_msg = error
            .get("message")
            .and_then(Value::as_str)
            .unwrap_or("engine error");
        let err_code = error.get("code").and_then(Value::as_i64);
        let err_type = error.get("type").and_then(Value::as_str);
        let traceback = error.get("traceback").and_then(Value::as_str);

        eprintln!("[ENGINE RPC ERROR] method='{}' (#{}) err='{}' pid={}", method, req_id, err_msg, engine_pid);
        shell_log(
            &app,
            "ERROR",
            "shell",
            "shell:ipc",
            &format!("Engine RPC error on '{method}': {err_msg}"),
            Some(corr_id),
            task_id,
            Some(elapsed.as_secs_f64() * 1000.0),
            Some(json!({ "method": method, "rpc_id": req_id, "engine_pid": engine_pid, "code": err_code, "interaction_id": ix_id, "python_woke": spawned_now })),
            Some(json!({ "type": err_type.unwrap_or("RpcError"), "message": err_msg, "traceback": traceback })),
        );
        return Err(err_msg.into());
    }
    let dur_ms = call_start.elapsed().as_secs_f64() * 1000.0;
    if (!is_noisy_poll_method(&method) && method != "log_event") || dur_ms > 250.0 || spawned_now {
        shell_log(
            &app,
            if dur_ms > 250.0 { "WARN" } else { "INFO" },
            "shell",
            "shell:ipc",
            &format!("IPC '{method}' completed via Python"),
            Some(corr_id),
            task_id,
            Some(dur_ms),
            Some(json!({ "method": method, "route": "python", "rpc_id": req_id, "interaction_id": ix_id, "python_woke": spawned_now })),
            None,
        );
    }
    let mut result_val = response.get("result").cloned().unwrap_or(Value::Null);
    if let Some(done) = &native_bulk {
        merge_bulk(&mut result_val, done);
    }
    // Keep live Rust CNL status authoritative in `ui_snapshot.health.cnl` even when Python answers.
    if method == "ui_snapshot" {
        if let Some(cp) = app.try_state::<Arc<RustControlPlane>>() {
            if let Some(health) = result_val.get_mut("health").and_then(Value::as_object_mut) {
                health.insert("cnl".into(), cp.cnl().status());
                health.insert("engine_ready".into(), Value::Bool(true));
            }
        }
    }
    Ok(result_val)
}

#[tauri::command]
fn dev_log(
    app: tauri::AppHandle,
    level: String,
    tag: String,
    message: String,
    details: Option<Value>,
    req_id: Option<String>,
    task_id: Option<String>,
) {
    #[cfg(debug_assertions)]
    {
        eprintln!("[{level}] [{tag}] {message}");
        if let Some(ref d) = details {
            if let Ok(pretty) = serde_json::to_string_pretty(d) {
                eprintln!("  Details: {pretty}");
            }
        }
    }
    shell_log(
        &app,
        &level,
        "ui",
        &tag,
        &message,
        req_id,
        task_id,
        None,
        details,
        None,
    );
}

#[tauri::command]
async fn engine_restart(app: tauri::AppHandle) -> Result<bool, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let state = app.state::<EngineState>();
        state.replace_with(|| start_engine(&app))?;
        touch_last_python_rpc();
        Ok(true)
    })
    .await
    .map_err(|e| format!("engine_restart task failed: {e}"))?
}

fn resolve_workspace_root(app: &tauri::AppHandle) -> PathBuf {
    let resource_dir = app.path().resource_dir().ok();
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|p| p.to_path_buf()));
    let manifest_workspace = if cfg!(debug_assertions) {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .map(|p| p.to_path_buf())
    } else {
        None
    };
    manifest_workspace
        .filter(|p| p.is_dir())
        .or_else(|| resource_dir.filter(|p| p.is_dir()))
        .or_else(|| exe_dir.filter(|p| p.is_dir()))
        .unwrap_or_else(|| PathBuf::from("."))
}

fn active_data_dir(app: &tauri::AppHandle) -> Result<(PathBuf, bool), String> {
    #[cfg(debug_assertions)]
    {
        if let Some(override_dir) = std::env::var_os("MOSSDL_DEV_DATA_DIR").filter(|v| !v.is_empty()) {
            return Ok((PathBuf::from(override_dir), true));
        }
        let use_prod = std::env::var("MOSSDL_USE_PROD_DATA_DIR")
            .ok()
            .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes"))
            .unwrap_or(false);
        let base = app.path().app_data_dir().map_err(|error| error.to_string())?;
        if use_prod {
            return Ok((base, false));
        }
        let dev_dir = match base.file_name().and_then(|n| n.to_str()) {
            Some(name) if !name.ends_with("-dev") => base.with_file_name(format!("{name}-dev")),
            _ => base.join("dev"),
        };
        return Ok((dev_dir, true));
    }
    #[cfg(not(debug_assertions))]
    {
        let dir = app.path().app_data_dir().map_err(|error| error.to_string())?;
        Ok((dir, false))
    }
}

fn browser_host_path(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let shim_name = if cfg!(target_os = "windows") {
        "mossdl-native-host.exe"
    } else {
        "mossdl-native-host"
    };
    let engine_name = if cfg!(target_os = "windows") {
        "transfer-engine.exe"
    } else {
        "transfer-engine"
    };
    let resource_dir = app.path().resource_dir().ok();
    let workspace = resolve_workspace_root(app);
    if let Some(path) = resolve_helper_binary(resource_dir.as_ref(), &workspace, "native-host", shim_name) {
        return Ok(path);
    }
    if let Some(dir) = resource_dir.as_ref() {
        for candidate in [
            dir.join("resources").join("transfer-engine").join(engine_name),
            dir.join(engine_name),
        ] {
            if candidate.is_file() {
                return Ok(candidate);
            }
        }
    }
    Err("the packaged native host or transfer engine is required before browser capture installation".into())
}

fn default_registration_root(data_dir: &Path) -> PathBuf {
    data_dir.join("browser-registration")
}

#[tauri::command]
fn browser_install(
    app: tauri::AppHandle,
    registration_root: Option<String>,
    extra_extension_ids: Option<Vec<String>>,
) -> Result<Value, String> {
    let (data_dir, sandboxed) = active_data_dir(&app)?;
    let root = registration_root
        .map(PathBuf::from)
        .unwrap_or_else(|| default_registration_root(&data_dir));
    let raw_host = browser_host_path(&app)?;
    let appdir = std::env::var_os("APPDIR");
    let appimage = std::env::var_os("APPIMAGE");
    let host = shell_open::stage_persistent_native_host(
        &raw_host,
        &data_dir,
        appdir.as_deref(),
        appimage.as_deref(),
    )?;
    let extras = extra_extension_ids.unwrap_or_default();
    native_host::install(&root, &host, &extras, !sandboxed)
}

#[tauri::command]
fn browser_status(
    app: tauri::AppHandle,
    registration_root: Option<String>,
) -> Result<Value, String> {
    let (data_dir, _) = active_data_dir(&app)?;
    let root = registration_root
        .map(PathBuf::from)
        .unwrap_or_else(|| default_registration_root(&data_dir));
    let appdir = std::env::var_os("APPDIR");
    let appimage = std::env::var_os("APPIMAGE");
    let expected_host = browser_host_path(&app).ok().map(|raw_host| {
        shell_open::expected_persistent_native_host_path(
            &raw_host,
            &data_dir,
            appdir.as_deref(),
            appimage.as_deref(),
        )
    });
    Ok(native_host::status(&root, expected_host.as_deref(), Some(&data_dir)))
}

#[tauri::command]
fn browser_uninstall(
    app: tauri::AppHandle,
    registration_root: Option<String>,
    unregister_system: Option<bool>,
) -> Result<Value, String> {
    let (data_dir, sandboxed) = active_data_dir(&app)?;
    let root = registration_root
        .map(PathBuf::from)
        .unwrap_or_else(|| default_registration_root(&data_dir));
    let should_unregister = unregister_system.unwrap_or(true) && !sandboxed;
    native_host::uninstall(&root, should_unregister)
}

/// Applies a Windows 11 22H2+ backdrop material, keeping Windows 10 cleanly opaque
/// instead of falling back to legacy Blur. Syncs DWM immersive dark mode and restores
/// Win11's 8px rounded corners after enabling Acrylic.
fn apply_window_material(window: &tauri::WebviewWindow, material: &str) -> Result<String, String> {
    #[cfg(target_os = "windows")]
    {
        use tauri::utils::{WindowEffect, WindowEffectState};
        use tauri::window::EffectsBuilder;
        let dark = WINDOW_DARK_MODE.load(Ordering::Acquire);
        if let Some(hwnd) = win_dwm::window_hwnd(window) {
            win_dwm::set_immersive_dark_mode(hwnd, dark);
        }
        if material == "none" || !win_dwm::supports_win11_backdrop() {
            window
                .set_effects(EffectsBuilder::new().build())
                .map_err(|error| error.to_string())?;
            return Ok("none".into());
        }
        let order: [&str; 2] = match material {
            "acrylic" => ["acrylic", "mica"],
            _ => ["mica", "acrylic"],
        };
        let mut last_error = String::from("no supported window material");
        for name in order {
            let effect = match name {
                "acrylic" => WindowEffect::Acrylic,
                _ => WindowEffect::Mica,
            };
            match window.set_effects(
                EffectsBuilder::new()
                    .effect(effect)
                    .state(WindowEffectState::Active)
                    .build(),
            ) {
                Ok(()) => {
                    if let Some(hwnd) = win_dwm::window_hwnd(window) {
                        win_dwm::set_immersive_dark_mode(hwnd, dark);
                        if name == "acrylic" {
                            win_dwm::restore_system_corners(hwnd);
                        }
                    }
                    return Ok(name.into());
                }
                Err(error) => last_error = error.to_string(),
            }
        }
        let _ = window.set_effects(EffectsBuilder::new().build());
        Err(last_error)
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = (window, material);
        Ok("none".into())
    }
}

#[tauri::command]
fn set_window_material(window: tauri::WebviewWindow, material: String) -> Result<String, String> {
    apply_window_material(&window, &material)
}

#[cfg(not(target_os = "windows"))]
fn apply_opaque_window_background(window: &tauri::WebviewWindow, dark: bool) {
    // Keep Linux WebKitGTK and macOS WKWebView strictly opaque so disabling the
    // DMABUF renderer on Wayland/Plasma never collapses the root surface to black (#23).
    let color = if dark {
        tauri::window::Color(13, 13, 20, 255)
    } else {
        tauri::window::Color(244, 247, 251, 255)
    };
    let _ = window.set_background_color(Some(color));
}

#[tauri::command]
fn set_window_theme_dark(window: tauri::WebviewWindow, dark: bool) -> Result<(), String> {
    WINDOW_DARK_MODE.store(dark, Ordering::Release);
    win_dwm::apply_dark_menu_theme(dark);
    if let Some(hwnd) = win_dwm::window_hwnd(&window) {
        win_dwm::set_immersive_dark_mode(hwnd, dark);
    }
    #[cfg(not(target_os = "windows"))]
    apply_opaque_window_background(&window, dark);
    Ok(())
}

#[tauri::command]
async fn copy_files_to_clipboard(paths: Vec<String>) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let path_bufs: Vec<PathBuf> = paths.into_iter().map(PathBuf::from).collect();
        win_shell::copy_files_to_clipboard(&path_bufs)
    })
    .await
    .map_err(|e| format!("copy_files_to_clipboard task failed: {e}"))?
}

#[tauri::command]
async fn reveal_files_in_folder(paths: Vec<String>) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let path_bufs: Vec<PathBuf> = paths.into_iter().map(PathBuf::from).collect();
        win_shell::reveal_files_in_explorer(&path_bufs)
    })
    .await
    .map_err(|e| format!("reveal_files_in_folder task failed: {e}"))?
}

#[tauri::command]
async fn who_locks_file(
    path: String,
    timeout_ms: Option<u64>,
) -> Result<Vec<win_shell::LockHolder>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        Ok(win_shell::who_locks_path(Path::new(&path), timeout_ms.unwrap_or(3000)))
    })
    .await
    .map_err(|e| format!("who_locks_file task failed: {e}"))?
}

#[tauri::command]
fn set_taskbar_progress(
    window: tauri::WebviewWindow,
    state: String,
    completed: Option<u64>,
    total: Option<u64>,
) -> Result<(), String> {
    win_shell::set_taskbar_progress(&window, &state, completed.unwrap_or(0), total.unwrap_or(0))
}

#[tauri::command]
fn set_keep_awake(
    state: tauri::State<'_, win_shell::KeepAwakeController>,
    active: bool,
) -> bool {
    state.set_active(active)
}

#[tauri::command]
fn play_notification_sound(kind: Option<String>) {
    win_shell::play_notification_sound(kind.as_deref().unwrap_or("default"));
}

#[tauri::command]
fn is_quiet_mode_active() -> bool {
    win_quiet::is_quiet_mode_active()
}

fn restore_window(window: &tauri::WebviewWindow) -> tauri::Result<()> {
    if window.label() == "main" {
        MAIN_WINDOW_SHOWN_ONCE.store(true, Ordering::Release);
        win_shell::resume_webview_if_suspended(window);
    }
    window.show()?;
    window.unminimize()?;
    // On macOS, Tauri's set_focus also activates the app through AppKit.
    window.set_focus()?;
    if let Some(hwnd) = win_dwm::window_hwnd(window) {
        win_shell::bring_to_front(hwnd);
    }
    Ok(())
}

fn show_main_window(app: &tauri::AppHandle) {
    let Some(window) = app.get_webview_window("main") else {
        eprintln!("[Window] Cannot show the window: it no longer exists");
        return;
    };
    if let Err(error) = restore_window(&window) {
        eprintln!("[Window] Could not show the window: {error}");
    }
}

#[tauri::command]
fn window_action(app: tauri::AppHandle, window: tauri::WebviewWindow, action: String) -> Result<(), String> {
    match action.as_str() {
        "minimize" => {
            let res = window.minimize();
            win_shell::trim_working_set();
            res
        }
        "hide" => {
            let res = window.hide();
            if window.label() == "main" {
                win_shell::trim_working_set();
                if MAIN_WINDOW_SHOWN_ONCE.load(Ordering::Acquire) {
                    win_shell::suspend_webview_for_tray(&window);
                }
            }
            res
        }
        "toggle_maximize" => {
            if window.is_maximized().map_err(|error| error.to_string())? {
                window.unmaximize()
            } else {
                window.maximize()
            }
        }
        "close" => window.close(),
        "destroy" => {
            if window.label() == "main" {
                for (label, w) in app.webview_windows() {
                    if label != "main" {
                        let _ = w.destroy();
                    }
                }
            }
            window.destroy()
        }
        "start_dragging" => window.start_dragging(),
        "show" => restore_window(&window),
        _ => return Err(format!("unknown window action: {action}")),
    }
    .map_err(|error: tauri::Error| error.to_string())
}

#[tauri::command]
fn tray_available() -> bool {
    TRAY_AVAILABLE.load(Ordering::Acquire)
}

#[tauri::command]
async fn pick_directory(title: Option<String>) -> Result<Option<String>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let dialog_title = title
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("Choose download directory");
        Ok(rfd::FileDialog::new()
            .set_title(dialog_title)
            .pick_folder()
            .map(|path| path.to_string_lossy().into_owned()))
    })
    .await
    .map_err(|e| format!("pick_directory task failed: {e}"))?
}

#[tauri::command]
fn tray_set_labels(
    state: tauri::State<'_, tray::TrayState>,
    labels: std::collections::HashMap<String, String>,
) -> Result<(), String> {
    state.set_labels(&labels)
}

#[tauri::command]
async fn open_path(path: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || shell_open::open_path_blocking(path))
        .await
        .map_err(|e| format!("open_path task failed: {e}"))?
}

/// Trigger the OS "Open with…" application picker for a downloaded file.
#[tauri::command]
async fn open_with(path: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        if path.starts_with("http://") || path.starts_with("https://") {
            return Err("cannot open a URL with Open With".into());
        }
        #[cfg(target_os = "windows")]
        {
            win_shell::open_with_dialog(Path::new(&path))
        }
        #[cfg(not(target_os = "windows"))]
        {
            shell_open::open_with_blocking(path)
        }
    })
    .await
    .map_err(|e| format!("open_with task failed: {e}"))?
}

/// Open the containing folder in the OS file manager, highlighting the file when possible.
#[tauri::command]
async fn reveal_in_folder(path: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        #[cfg(target_os = "windows")]
        {
            win_shell::reveal_files_in_explorer(&[PathBuf::from(path)])
        }
        #[cfg(not(target_os = "windows"))]
        {
            shell_open::reveal_in_folder_blocking(path)
        }
    })
    .await
    .map_err(|e| format!("reveal_in_folder task failed: {e}"))?
}

#[tauri::command]
async fn check_python_environment(app: tauri::AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || check_python_environment_blocking(&app))
        .await
        .map_err(|e| format!("check_python_environment task failed: {e}"))?
}

fn check_python_environment_blocking(app: &tauri::AppHandle) -> Result<Value, String> {
    let resource_dir = app.path().resource_dir().ok();
    let sidecar_name = if cfg!(target_os = "windows") {
        "transfer-engine.exe"
    } else {
        "transfer-engine"
    };
    let sidecar_exists = resource_dir
        .as_ref()
        .map(|dir| dir.join(sidecar_name).exists() || dir.join("resources").join("transfer-engine").join(sidecar_name).exists())
        .unwrap_or(false);

    let python_cmd = if cfg!(target_os = "windows") { "python" } else { "python3" };
    let mut py_check = Command::new(python_cmd);
    shell_open::sanitize_host_env(&mut py_check);
    py_check.arg("--version");
    let output = apply_no_window(&mut py_check).output();

    match output {
        Ok(out) if out.status.success() => {
            let version_str = String::from_utf8_lossy(&out.stdout)
                .trim()
                .to_string();
            let final_ver = if version_str.is_empty() {
                String::from_utf8_lossy(&out.stderr).trim().to_string()
            } else {
                version_str
            };
            Ok(json!({
                "installed": true,
                "version": final_ver,
                "sidecar_available": sidecar_exists,
                "can_run": true
            }))
        }
        _ => {
            Ok(json!({
                "installed": false,
                "version": null,
                "sidecar_available": sidecar_exists,
                "can_run": sidecar_exists
            }))
        }
    }
}

#[tauri::command]
fn install_python_winget() -> Result<String, String> {
    #[cfg(target_os = "windows")]
    {
        let mut cmd = Command::new("powershell");
        cmd.args(["-NoProfile", "-Command", "Start-Process winget -ArgumentList 'install --id Python.Python.3.12 --exact --source winget --accept-source-agreements --accept-package-agreements' -Verb RunAs"]);
        apply_no_window(&mut cmd).spawn().map_err(|e| format!("could not launch winget installer: {e}"))?;
        Ok("Installer launched with administrator privileges".into())
    }
    #[cfg(not(target_os = "windows"))]
    {
        Err("Automatic installer is only supported on Windows. Please install Python using your system package manager.".into())
    }
}

fn get_or_create_dev_logs_window(app: &tauri::AppHandle) -> Result<tauri::WebviewWindow, String> {
    if let Some(window) = app.get_webview_window("dev-logs") {
        return Ok(window);
    }
    let initial_url = if let Ok(raw_url) = std::env::var("TRANSFER_DEV_URL") {
        if let Ok(mut parsed) = Url::parse(&raw_url) {
            parsed.set_query(Some("mode=dev-logs"));
            WebviewUrl::External(parsed)
        } else {
            WebviewUrl::App("index.html?mode=dev-logs".into())
        }
    } else {
        #[cfg(debug_assertions)]
        {
            if let Some(dev_url) = &app.config().build.dev_url {
                let mut u = dev_url.clone();
                u.set_query(Some("mode=dev-logs"));
                WebviewUrl::External(u)
            } else if let Ok(mut u) = Url::parse("http://localhost:1420") {
                u.set_query(Some("mode=dev-logs"));
                WebviewUrl::External(u)
            } else {
                WebviewUrl::App("index.html?mode=dev-logs".into())
            }
        }
        #[cfg(not(debug_assertions))]
        {
            WebviewUrl::App("index.html?mode=dev-logs".into())
        }
    };

    let window = WebviewWindowBuilder::new(app, "dev-logs", initial_url)
        .title("MossDL — Dev Logs")
        .inner_size(960.0, 600.0)
        .min_inner_size(640.0, 400.0)
        .resizable(true)
        .visible(false)
        .build()
        .map_err(|e| format!("could not create dev-logs window: {e}"))?;

    let win_clone = window.clone();
    window.on_window_event(move |event| {
        if let tauri::WindowEvent::CloseRequested { api, .. } = event {
            api.prevent_close();
            let _ = win_clone.hide();
        }
    });

    Ok(window)
}

#[tauri::command]
fn open_dev_logs_window(app: tauri::AppHandle) -> Result<(), String> {
    let window = get_or_create_dev_logs_window(&app)?;
    window.unminimize().map_err(|e| e.to_string())?;
    window.show().map_err(|e| e.to_string())?;
    window.set_focus().map_err(|e| e.to_string())?;
    Ok(())
}

#[tauri::command]
fn close_dev_logs_window(app: tauri::AppHandle) -> Result<(), String> {
    if let Some(window) = app.get_webview_window("dev-logs") {
        window.hide().map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
fn toggle_dev_logs_window(app: tauri::AppHandle) -> Result<bool, String> {
    if let Some(window) = app.get_webview_window("dev-logs") {
        let is_vis = window.is_visible().unwrap_or(false);
        if is_vis {
            window.hide().map_err(|e| e.to_string())?;
            return Ok(false);
        } else {
            window.unminimize().map_err(|e| e.to_string())?;
            window.show().map_err(|e| e.to_string())?;
            window.set_focus().map_err(|e| e.to_string())?;
            return Ok(true);
        }
    }
    let window = get_or_create_dev_logs_window(&app)?;
    window.unminimize().map_err(|e| e.to_string())?;
    window.show().map_err(|e| e.to_string())?;
    window.set_focus().map_err(|e| e.to_string())?;
    Ok(true)
}

#[tauri::command]
fn is_dev_logs_window_open(app: tauri::AppHandle) -> Result<bool, String> {
    if let Some(window) = app.get_webview_window("dev-logs") {
        Ok(window.is_visible().unwrap_or(false))
    } else {
        Ok(false)
    }
}

#[tauri::command]
async fn solve_multipart_captcha(
    app: tauri::AppHandle,
    group_id: String,
    host: String,
    page_url: String,
    req_id: Option<String>,
    interaction_id: Option<String>,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        engine_request_sync(
            app.state::<EngineState>(),
            app.clone(),
            "solve_multipart_captcha".into(),
            json!({
                "group_id": group_id,
                "host": host,
                "page_url": page_url,
            }),
            req_id,
            interaction_id,
        )
    })
    .await
    .map_err(|e| format!("solve_multipart_captcha task failed: {e}"))?
}

pub fn run() {
    #[cfg(target_os = "linux")]
    if std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_none() {
        // Avoid WebKitGTK 2.52 / Mesa 26.2 libgallium DMABUF exit crashes and UI freezes (issue #17).
        std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
    }
    win_shell::suppress_critical_error_dialogs();
    win_shell::leave_install_dir();
    win_dwm::apply_dark_menu_theme(true);

    let early_data_dir = win_instance::resolve_early_data_dir();
    let cli_args: Vec<String> = std::env::args().skip(1).collect();
    let _instance_guard = match win_instance::acquire(&early_data_dir, &cli_args) {
        win_instance::InstanceRole::Primary(guard) => guard,
        win_instance::InstanceRole::Forwarded => return,
    };

    tauri::Builder::default()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(EngineState::new())
        .manage(tray::TrayState::default())
        .manage(win_shell::KeepAwakeController::default())
        .setup(move |app| {
            // Listen on the data-dir-scoped named pipe so second launches surface
            // this instance cleanly and forward any CLI arguments/URLs.
            let pipe_handle = app.handle().clone();
            win_instance::serve(&early_data_dir, move |args| {
                show_main_window(&pipe_handle);
                let urls: Vec<String> = args
                    .iter()
                    .filter(|a| a.starts_with("http://") || a.starts_with("https://"))
                    .cloned()
                    .collect();
                if !args.is_empty() {
                    let _ = pipe_handle.emit("mossdl:second-instance", json!({ "args": args, "urls": urls }));
                }
            });
            // Initialize native Rust Control Plane immediately (<50ms boot).
            // Python is NOT spawned eagerly when SQLite schema v8 is ready; it
            // spawns lazily on the first ForwardToPython RPC.
            let (cp_data_dir, _) = active_data_dir(app.handle())
                .map_err(|e| format!("could not resolve data_dir: {e}"))?;
            std::fs::create_dir_all(&cp_data_dir)
                .map_err(|e| format!("could not create data_dir: {e}"))?;
            // Prune leftover files from previous versions in any manifest-managed
            // resource directory before helper binaries or Python are spawned.
            if let Ok(resource_dir) = app.path().resource_dir() {
                let prune_report = bundle_prune::prune_managed_bundles(
                    &resource_dir,
                    &cp_data_dir,
                    env!("CARGO_PKG_VERSION"),
                );
                if prune_report.files_removed > 0
                    || prune_report.dirs_removed > 0
                    || !prune_report.errors.is_empty()
                {
                    eprintln!(
                        "[BundlePrune] checked={} pruned={} files_removed={} dirs_removed={} errors={:?}",
                        prune_report.components_checked,
                        prune_report.components_pruned,
                        prune_report.files_removed,
                        prune_report.dirs_removed,
                        prune_report.errors,
                    );
                }
            }
            let emit_handle = app.handle().clone();
            let emitter: EventEmitter = Arc::new(move |event, payload| {
                let _ = emit_handle.emit(event, payload);
            });
            let cnl_handle = app.handle().clone();
            let on_cnl_batch = Arc::new(move |batch: crate::cnl::server::CnlBatch| {
                eprintln!(
                    "[ControlPlane] CNL batch received ({} urls, protocol={})",
                    batch.urls.len(),
                    batch.protocol
                );
                if let Some(cp) = cnl_handle.try_state::<Arc<RustControlPlane>>() {
                    if let Err(err) = cp.ingest_cnl_batch(&batch) {
                        eprintln!("[ControlPlane] CNL batch persistence failed: {err}");
                    }
                }
                if let Ok(payload) = serde_json::to_value(&batch) {
                    let _ = cnl_handle.emit("transfer:cnl_batch", payload);
                }
            });
            let rt_handle = tauri::async_runtime::handle().inner().clone();
            let bridge_data_dir = cp_data_dir.clone();
            let control_plane = Arc::new(RustControlPlane::new_with_runtime(
                cp_data_dir,
                emitter,
                on_cnl_batch,
                Some(rt_handle),
            ));
            let name = if cfg!(windows) { "transfer-core.exe" } else { "transfer-core" };
            if let Some(path) = resolve_helper_binary(app.path().resource_dir().ok().as_ref(),
                &resolve_workspace_root(app.handle()), "transfer-core", name) {
                control_plane.set_transfer_core(path);
            }
            let watches_clipboard = control_plane.watches_clipboard();
            let needs_eager_python = control_plane.needs_eager_python() || watches_clipboard;
            let initial_settings = control_plane
                .try_handle_native("ui_settings_get", &json!({}), false)
                .ok()
                .and_then(|d| match d {
                    RouteDecision::Handled(v) => Some(v),
                    _ => None,
                });
            let initial_acrylic = initial_settings
                .as_ref()
                .and_then(|v| v.get("appearance").and_then(|a| a.get("acrylic")).and_then(Value::as_bool))
                .unwrap_or(false);
            let initial_dark = initial_settings
                .as_ref()
                .and_then(|v| v.get("appearance"))
                .map(|a| {
                    let theme_name = a.get("themeName").and_then(Value::as_str).unwrap_or("");
                    let color_mode = a.get("colorMode").and_then(Value::as_str).unwrap_or("");
                    if theme_name.eq_ignore_ascii_case("daylight")
                        || theme_name.eq_ignore_ascii_case("light")
                    {
                        false
                    } else if (theme_name.is_empty() || theme_name.eq_ignore_ascii_case("system"))
                        && color_mode.eq_ignore_ascii_case("light")
                    {
                        false
                    } else {
                        true
                    }
                })
                .unwrap_or(true);
            WINDOW_DARK_MODE.store(initial_dark, Ordering::Release);
            win_dwm::apply_dark_menu_theme(initial_dark);
            let _ = GLOBAL_DEV_LOG.set(control_plane.dev_log());
            install_panic_hook();
            app.manage(control_plane);
            let bridge_handle = app.handle().clone();
            let bridge_forward: browser_bridge::ForwardFn = Arc::new(move |conn_id, hello, message, close| {
                let state = bridge_handle.state::<EngineState>();
                let req_id = format!("bridge-{conn_id}");
                let mut params = json!({
                    "connection_id": conn_id,
                    "close": close,
                });
                if let Some(h) = hello {
                    params["hello"] = h.clone();
                }
                if let Some(m) = message {
                    if browser_bridge::requests_focus(m) {
                        show_main_window(&bridge_handle);
                    }
                    params["message"] = m.clone();
                }
                if close && !state.is_running() {
                    return Ok(json!({ "closed": true }));
                }
                engine_request_sync(
                    state,
                    bridge_handle.clone(),
                    "browser_bridge_handle".into(),
                    params,
                    Some(req_id),
                    None,
                )
            });
            match browser_bridge::RustBrowserBridge::start(&bridge_data_dir, bridge_forward) {
                Ok(bridge) => {
                    eprintln!("[BrowserBridge] Rust bridge listening on 127.0.0.1:{}", bridge.port());
                    app.manage(bridge);
                }
                Err(err) => {
                    eprintln!("[BrowserBridge] Failed to start Rust bridge: {err}");
                }
            }
            spawn_python_idle_reaper(app.handle().clone());
            spawn_resource_monitor(app.handle().clone());
            if needs_eager_python {
                let why = if watches_clipboard { "clipboard watcher is on" } else { "store needs bootstrap/migration" };
                eprintln!("[ControlPlane] Spawning Python engine at launch: {why}");
                let boot_handle = app.handle().clone();
                std::thread::spawn(move || {
                    let state = boot_handle.state::<EngineState>();
                    match state.get_or_spawn(|| start_engine(&boot_handle), |_| false) {
                        Ok(_) => {
                            touch_last_python_rpc();
                            if let Some(cp) = boot_handle.try_state::<Arc<RustControlPlane>>() {
                                let _ = cp.try_attach_store();
                            }
                        }
                        Err(err) => {
                            eprintln!("[ControlPlane] Eager Python bootstrap failed: {err}");
                            shell_log(
                                &boot_handle,
                                "ERROR",
                                "control_plane",
                                "cp:startup",
                                &format!("Eager Python bootstrap failed: {err}"),
                                None,
                                None,
                                None,
                                None,
                                Some(json!({ "type": "BootstrapError", "message": err })),
                            );
                        }
                    }
                });
            }

            // The config normally creates this window, but direct EXE launches
            // can run with stale generated context. Build the one required
            // window explicitly so the process can never remain headless.
            let window = if let Some(window) = app.get_webview_window("main") {
                window
            } else {
                let builder = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                    .title("MossDL")
                    .inner_size(1180.0, 780.0)
                    .min_inner_size(720.0, 600.0)
                    .decorations(false)
                    .resizable(true)
                    .center()
                    .visible(false)
                    .focused(true);
                #[cfg(target_os = "windows")]
                let builder = builder.transparent(true);
                builder
                    .build()
                    .map_err(|e| format!("could not create main window: {e}"))?
            };
            // Ensure closing the main window tears down any hidden secondary windows (e.g. dev-logs)
            // and trim working set when minimizing or hiding to tray.
            let exit_handle = app.handle().clone();
            let trim_win = window.clone();
            window.on_window_event(move |event| match event {
                tauri::WindowEvent::Destroyed => {
                    for (label, w) in exit_handle.webview_windows() {
                        if label != "main" {
                            let _ = w.destroy();
                        }
                    }
                }
                tauri::WindowEvent::Focused(true) => {
                    MAIN_WINDOW_SHOWN_ONCE.store(true, Ordering::Release);
                    TRIM_GENERATION.fetch_add(1, Ordering::AcqRel);
                    win_shell::resume_webview_if_suspended(&trim_win);
                }
                tauri::WindowEvent::Resized(_) => {
                    if trim_win.is_visible().unwrap_or(false) && win_shell::is_webview_suspended() {
                        win_shell::resume_webview_if_suspended(&trim_win);
                    }
                    schedule_deferred_working_set_trim(&trim_win);
                }
                tauri::WindowEvent::Focused(false) => {
                    schedule_deferred_working_set_trim(&trim_win);
                }
                _ => {}
            });
            match tray::create(app) {
                Ok(()) => TRAY_AVAILABLE.store(true, Ordering::Release),
                Err(e) => {
                    TRAY_AVAILABLE.store(false, Ordering::Release);
                    eprintln!("[Tray] System tray unavailable (continuing without tray): {e}");
                }
            }
            // Auto-register native messaging manifests for Chrome, Edge, Brave,
            // Chromium, Vivaldi, Opera, and Firefox idempotently on launch.
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                match (active_data_dir(&handle), browser_host_path(&handle)) {
                    (Ok((data_dir, sandboxed)), Ok(raw_host)) => {
                        let appdir = std::env::var_os("APPDIR");
                        let appimage = std::env::var_os("APPIMAGE");
                        let host = match shell_open::stage_persistent_native_host(
                            &raw_host,
                            &data_dir,
                            appdir.as_deref(),
                            appimage.as_deref(),
                        ) {
                            Ok(p) => p,
                            Err(err) => {
                                eprintln!("[BrowserBridge] Failed to stage native host: {err}");
                                return;
                            }
                        };
                        let root = default_registration_root(&data_dir);
                        if let Err(err) = native_host::refresh_registration(&root, &host, !sandboxed) {
                            eprintln!("[BrowserBridge] Auto-registration skipped/failed: {err}");
                        }
                    }
                    (Err(err), _) | (_, Err(err)) => {
                        eprintln!("[BrowserBridge] Auto-registration unavailable: {err}");
                    }
                }
            });
            window.set_title("MossDL").map_err(|e| format!("could not set main window title: {e}"))?;
            // Match persisted material preference immediately on boot to prevent a mica->acrylic flash.
            let _ = apply_window_material(&window, if initial_acrylic { "acrylic" } else { "mica" });
            #[cfg(not(target_os = "windows"))]
            apply_opaque_window_background(&window, initial_dark);
            if let Ok(raw_url) = std::env::var("TRANSFER_DEV_URL") {
                let parsed = Url::parse(&raw_url)
                    .map_err(|_| "TRANSFER_DEV_URL is malformed".to_string())?;
                let host = parsed.host_str().unwrap_or_default();
                if parsed.scheme() != "http" || !matches!(host, "127.0.0.1" | "localhost") {
                    return Err("TRANSFER_DEV_URL must be a local HTTP URL".into());
                }
                window.navigate(parsed).map_err(|e| format!("could not load development frontend: {e}"))?;
            }
            // WebKit can suspend animation frames in a hidden window, so
            // waiting for React's first frame can deadlock visibility.
            #[cfg(any(target_os = "linux", target_os = "macos"))]
            {
                window.show().map_err(|e| format!("could not show main window: {e}"))?;
                MAIN_WINDOW_SHOWN_ONCE.store(true, Ordering::Release);
            }
            // Windows retains the frontend's first-paint reveal.
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            updates::update_check,
            updates::update_install,
            engine_request,
            solve_multipart_captcha,
            pick_directory,
            tray_set_labels,
            tray_available,
            open_path,
            open_with,
            reveal_in_folder,
            engine_restart,
            browser_install,
            browser_status,
            browser_uninstall,
            window_action,
            set_window_material,
            set_window_theme_dark,
            copy_files_to_clipboard,
            reveal_files_in_folder,
            who_locks_file,
            set_taskbar_progress,
            set_keep_awake,
            play_notification_sound,
            is_quiet_mode_active,
            dev_log,
            check_python_environment,
            install_python_winget,
            open_dev_logs_window,
            close_dev_logs_window,
            toggle_dev_logs_window,
            is_dev_logs_window_open
        ])
        .build(tauri::generate_context!())
        .expect("error while building MossDL")
        .run(|app_handle, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                if let Some(cp) = app_handle.try_state::<Arc<RustControlPlane>>() {
                    if let Some(lw) = cp.livewire() {
                        lw.shutdown();
                    }
                    cp.dev_log().flush();
                }
                if let Some(bridge) = app_handle.try_state::<Arc<browser_bridge::RustBrowserBridge>>() {
                    bridge.shutdown();
                }
                if let Some(state) = app_handle.try_state::<EngineState>() {
                    state.shutdown();
                }
                if let Some(cp) = app_handle.try_state::<Arc<RustControlPlane>>() {
                    cp.clear_on_exit();
                    cp.dev_log().flush();
                }
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn idle_task_state_classification_blocks_all_active_states() {
        for idle in ["completed", "canceled", "failed", "paused"] {
            assert!(is_idle_task_state(idle), "expected '{idle}' to be idle");
        }
        for active in [
            "queued",
            "pending_probe",
            "running",
            "resolving",
            "preflight",
            "downloading",
            "verifying",
            "postprocessing",
            "extracting",
            "retrying",
            "hoster_wait_timer",
            "captcha_required",
            "needs_user",
        ] {
            assert!(!is_idle_task_state(active), "expected '{active}' to block Python auto-sleep");
        }
    }

    #[test]
    fn idle_archive_state_classification_blocks_active_jobs() {
        for idle in ["completed", "canceled", "failed", "needs_user"] {
            assert!(is_idle_archive_state(idle), "expected archive '{idle}' to be idle");
        }
        for active in ["queued", "running", "extracting", "verifying", "cleanup_pending"] {
            assert!(!is_idle_archive_state(active), "expected archive '{active}' to block Python auto-sleep");
        }
    }

    #[test]
    fn dev_reload_waits_for_work_and_logs_once_per_wait() {
        let (waiting, lines) = (AtomicU32::new(0), std::cell::RefCell::new(Vec::new()));
        let wait = |pid, work: Option<&str>| {
            dev_reload_must_wait(&waiting, pid, work.map(String::from), |line| lines.borrow_mut().push(line.to_string()))
        };
        assert!(!wait(7, None));
        assert!(lines.borrow().is_empty());
        assert!(wait(7, Some("download a is downloading")));
        assert!(wait(7, Some("extraction b is running")));
        assert_eq!(lines.borrow().len(), 1);
        assert!(!wait(7, None));
        assert!(wait(8, Some("download c is resolving")));
        assert_eq!(lines.borrow().len(), 3);
    }

    #[test]
    fn parse_idle_sleep_secs_defaults_and_disables() {
        assert_eq!(parse_idle_sleep_secs(None), DEFAULT_PYTHON_IDLE_SLEEP_SECS);
        assert_eq!(parse_idle_sleep_secs(Some("")), DEFAULT_PYTHON_IDLE_SLEEP_SECS);
        assert_eq!(parse_idle_sleep_secs(Some("invalid")), DEFAULT_PYTHON_IDLE_SLEEP_SECS);
        assert_eq!(parse_idle_sleep_secs(Some("0")), 0);
        assert_eq!(parse_idle_sleep_secs(Some(" 120 ")), 120);
    }

    #[test]
    fn active_python_rpc_guard_tracks_inflight_count() {
        let base = ACTIVE_PYTHON_RPCS.load(Ordering::Acquire);
        {
            let _g1 = ActivePythonRpcGuard::enter();
            assert_eq!(ACTIVE_PYTHON_RPCS.load(Ordering::Acquire), base + 1);
            {
                let _g2 = ActivePythonRpcGuard::enter();
                assert_eq!(ACTIVE_PYTHON_RPCS.load(Ordering::Acquire), base + 2);
            }
            assert_eq!(ACTIVE_PYTHON_RPCS.load(Ordering::Acquire), base + 1);
        }
        assert_eq!(ACTIVE_PYTHON_RPCS.load(Ordering::Acquire), base);
    }
}
