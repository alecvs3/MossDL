pub use mossdl_control_plane::{cnl, control_plane};
use mossdl_control_plane::control_plane::events::EventEmitter;
use mossdl_control_plane::control_plane::router::{RouteDecision, RustControlPlane};
use mossdl_native_host as native_host;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::SystemTime;
use tauri::{path::BaseDirectory, Emitter, Manager, WebviewUrl, WebviewWindowBuilder};
use url::Url;

mod tray;
mod updates;

#[cfg(windows)]
use std::sync::OnceLock;

#[cfg(windows)]
use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS};
#[cfg(windows)]
use windows_sys::Win32::System::Threading::CreateMutexW;
#[cfg(windows)]
use windows_sys::Win32::UI::WindowsAndMessaging::{FindWindowW, SetForegroundWindow, ShowWindow, SW_RESTORE};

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

#[cfg(windows)]
static INSTANCE_MUTEX: OnceLock<usize> = OnceLock::new();

#[cfg(windows)]
fn ensure_single_instance() -> bool {
    let name: Vec<u16> = "Local\\TransferManager.MainWindow\0".encode_utf16().collect();
    let handle = unsafe { CreateMutexW(std::ptr::null(), 0, name.as_ptr()) };
    if handle.is_null() {
        return true;
    }
    if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
        unsafe { CloseHandle(handle) };
        let title: Vec<u16> = "MossDL\0".encode_utf16().collect();
        let window = unsafe { FindWindowW(std::ptr::null(), title.as_ptr()) };
        if !window.is_null() {
            unsafe {
                ShowWindow(window, SW_RESTORE);
                SetForegroundWindow(window);
            }
        }
        return false;
    }
    let _ = INSTANCE_MUTEX.set(handle as usize);
    true
}

#[cfg(not(windows))]
fn ensure_single_instance() -> bool { true }

struct EngineProcess {
    _child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
    request_id: u64,
    started_at: SystemTime,
}

impl Drop for EngineProcess {
    fn drop(&mut self) {
        if self._child.try_wait().ok().flatten().is_none() {
            let _ = self._child.kill();
            let _ = self._child.wait();
        }
    }
}

struct EngineState(Mutex<Option<EngineProcess>>);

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

fn start_engine(app: &tauri::AppHandle) -> Result<EngineProcess, String> {
    let (data_dir, sandboxed) = active_data_dir(app)?;
    if cfg!(debug_assertions) && sandboxed {
        eprintln!("[Engine] Dev isolated data_dir: {}", data_dir.display());
    }
    std::fs::create_dir_all(&data_dir).map_err(|e| e.to_string())?;
    let resource_dir = app.path().resource_dir().ok();
    let exe_dir = std::env::current_exe().ok().and_then(|p| p.parent().map(|p| p.to_path_buf()));
    let manifest_workspace = Path::new(env!("CARGO_MANIFEST_DIR")).parent().map(|p| p.to_path_buf());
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
            command.args(["-m", "engine.service", data_dir.to_string_lossy().as_ref()]);
            command.current_dir(&workspace);
            command.env("TRANSFER_DEV_RELOAD", "1");
            // Ensure python can import engine even if working directory is outside workspace
            let mut python_paths = Vec::new();
            python_paths.push(workspace.to_string_lossy().to_string());
            if let Some(r) = resource_dir.as_ref() {
                python_paths.push(r.to_string_lossy().to_string());
                let engine_sub = r.join("engine");
                if engine_sub.is_dir() {
                    python_paths.push(r.to_string_lossy().to_string());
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
                for line in reader.lines().flatten() {
                    eprintln!("[engine:stderr] {}", line);
                    if let Some(ref sink) = stderr_sink {
                        let lvl = if line.contains("Traceback") || line.contains("ERROR") || line.contains("FATAL") {
                            "ERROR"
                        } else if line.contains("WARN") {
                            "WARN"
                        } else {
                            "INFO"
                        };
                        sink.record(lvl, "engine_stderr", "engine:stderr", &line, None, None, None, None, None);
                    }
                }
            })
            .ok();
    }
    Ok(EngineProcess {
        _child: child,
        stdin,
        stdout: BufReader::new(stdout),
        request_id: 0,
        started_at: SystemTime::now(),
    })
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

fn dev_engine_reload_required(engine: &EngineProcess) -> bool {
    if !cfg!(debug_assertions) && std::env::var("TRANSFER_DEV_RELOAD").ok().as_deref() != Some("1") {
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
    [workspace.join("engine"), workspace.join("plugins")]
        .iter()
        .filter_map(|path| newest_dev_source_mtime(path))
        .any(|modified| modified > engine.started_at)
}

#[tauri::command]
async fn engine_request(
    app: tauri::AppHandle,
    method: String,
    params: Value,
    req_id: Option<String>,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        engine_request_sync(app.state::<EngineState>(), app.clone(), method, params, req_id)
    }).await.map_err(|error| format!("engine request worker failed: {error}"))?
}

fn engine_request_sync(
    state: tauri::State<'_, EngineState>,
    app: tauri::AppHandle,
    method: String,
    params: Value,
    req_id_opt: Option<String>,
) -> Result<Value, String> {
    let call_start = std::time::Instant::now();
    let corr_id = req_id_opt.filter(|s| !s.is_empty()).unwrap_or_else(next_shell_req_id);
    let task_id = extract_task_id(&params);
    let mut params = params;
    if method == "clipboard_set_autostart" || method == "app_set_autostart" {
        if let Some(object) = params.as_object_mut() {
            if !object.contains_key("command") {
                if let Ok(executable) = std::env::current_exe() {
                    object.insert(
                        "command".into(),
                        json!(format!("\"{}\"", executable.display())),
                    );
                }
            }
        }
    }
    let python_running = state.0.lock().map(|g| g.is_some()).unwrap_or(false);
    if let Some(cp) = app.try_state::<Arc<RustControlPlane>>() {
        match cp.try_handle_native(&method, &params, python_running) {
            Ok(RouteDecision::Handled(val)) => {
                let dur_ms = call_start.elapsed().as_secs_f64() * 1000.0;
                if (!is_noisy_poll_method(&method) && method != "log_event") || dur_ms > 250.0 {
                    shell_log(
                        &app,
                        if dur_ms > 250.0 { "WARN" } else { "INFO" },
                        "shell",
                        "shell:ipc",
                        &format!("IPC '{method}' handled natively"),
                        Some(corr_id),
                        task_id,
                        Some(dur_ms),
                        Some(json!({ "method": method, "route": "native" })),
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
                        Some(json!({ "method": method, "reason": reason })),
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
                    Some(json!({ "method": method, "route": "native" })),
                    Some(json!({ "type": "NativeControlPlaneError", "message": err })),
                );
                return Err(err);
            }
        }
    }
    let mut guard = state
        .0
        .lock()
        .map_err(|e| {
            let msg = format!("engine lock poisoned: {e}");
            eprintln!("============================================================");
            eprintln!(" [FATAL] [Engine::{}] {}", method, msg);
            eprintln!("============================================================");
            msg
        })?;
    if guard.is_none() {
        eprintln!("[Engine] No engine process — spawning for method '{}'", method);
        *guard = Some(start_engine(&app)?);
    }
    if guard.as_ref().is_some_and(dev_engine_reload_required) {
        eprintln!("[Engine] Dev source change detected — reloading engine for method '{}'", method);
        *guard = Some(start_engine(&app)?);
    }
    let engine = guard.as_mut().ok_or_else(|| {
        let msg = "engine unavailable after spawn attempt".to_string();
        eprintln!("============================================================");
        eprintln!(" [FATAL] [Engine::{}] {}", method, msg);
        eprintln!("============================================================");
        msg
    })?;
    let engine_pid = engine._child.id();
    let engine_uptime_secs = engine.started_at.elapsed().map(|d| d.as_secs()).unwrap_or(0);
    engine.request_id += 1;
    let req_id = engine.request_id;
    let request = json!({
        "jsonrpc": "2.0",
        "id": req_id,
        "req_id": corr_id,
        "method": method,
        "params": params
    });

    // --- Write request to engine stdin ---
    if let Err(e) = writeln!(engine.stdin, "{}", request).and_then(|_| engine.stdin.flush()) {
        let elapsed = call_start.elapsed();
        let exit_status = engine._child.try_wait().ok().flatten();
        eprintln!("============================================================");
        eprintln!(" [ENGINE PIPE FAILURE] method: '{}' (request #{})", method, req_id);
        eprintln!(" Error:          {}", e);
        eprintln!(" Error Kind:     {:?}", e.kind());
        eprintln!(" Engine PID:     {}", engine_pid);
        eprintln!(" Engine Uptime:  {}s", engine_uptime_secs);
        eprintln!(" Elapsed:        {:.1}ms", elapsed.as_secs_f64() * 1000.0);
        if let Some(status) = exit_status {
            eprintln!(" Process Exited: {}", status);
        } else {
            eprintln!(" Process Status: still running (pipe broken despite live process)");
        }
        eprintln!(" Params:         {}", serde_json::to_string(&params).unwrap_or_default());
        eprintln!("============================================================");
        shell_log(
            &app,
            "ERROR",
            "shell",
            "shell:ipc",
            &format!("Engine pipe failure on '{method}': {e}"),
            Some(corr_id),
            task_id,
            Some(elapsed.as_secs_f64() * 1000.0),
            Some(json!({ "method": method, "rpc_id": req_id, "engine_pid": engine_pid, "uptime_s": engine_uptime_secs })),
            Some(json!({ "type": "EnginePipeFailure", "message": e.to_string() })),
        );
        *guard = None;
        return Err(format!(
            "engine communication failed: {e} (pid={engine_pid}, uptime={engine_uptime_secs}s, method={method}); will respawn on next request"
        ));
    }

    // --- Read response from engine stdout ---
    let mut line = String::new();
    if let Err(e) = engine.stdout.read_line(&mut line) {
        let elapsed = call_start.elapsed();
        let exit_status = engine._child.try_wait().ok().flatten();
        eprintln!("============================================================");
        eprintln!(" [ENGINE READ FAILURE] method: '{}' (request #{})", method, req_id);
        eprintln!(" Error:          {}", e);
        eprintln!(" Error Kind:     {:?}", e.kind());
        eprintln!(" Engine PID:     {}", engine_pid);
        eprintln!(" Engine Uptime:  {}s", engine_uptime_secs);
        eprintln!(" Elapsed:        {:.1}ms", elapsed.as_secs_f64() * 1000.0);
        if let Some(status) = exit_status {
            eprintln!(" Process Exited: {}", status);
        } else {
            eprintln!(" Process Status: still running");
        }
        eprintln!(" Partial Read:   {:?}", if line.is_empty() { "(empty)" } else { &line });
        eprintln!("============================================================");
        shell_log(
            &app,
            "ERROR",
            "shell",
            "shell:ipc",
            &format!("Engine read failure on '{method}': {e}"),
            Some(corr_id),
            task_id,
            Some(elapsed.as_secs_f64() * 1000.0),
            Some(json!({ "method": method, "rpc_id": req_id, "engine_pid": engine_pid, "uptime_s": engine_uptime_secs })),
            Some(json!({ "type": "EngineReadFailure", "message": e.to_string() })),
        );
        *guard = None;
        return Err(format!(
            "failed reading engine response: {e} (pid={engine_pid}, method={method}); will respawn on next request"
        ));
    }
    if line.is_empty() {
        let elapsed = call_start.elapsed();
        let exit_status = engine._child.try_wait().ok().flatten();
        eprintln!("============================================================");
        eprintln!(" [ENGINE UNEXPECTED EXIT] method: '{}' (request #{})", method, req_id);
        eprintln!(" Engine PID:     {}", engine_pid);
        eprintln!(" Engine Uptime:  {}s", engine_uptime_secs);
        eprintln!(" Elapsed:        {:.1}ms", elapsed.as_secs_f64() * 1000.0);
        if let Some(status) = exit_status {
            eprintln!(" Exit Status:    {}", status);
        } else {
            eprintln!(" Exit Status:    unknown (process vanished)");
        }
        eprintln!(" Params:         {}", serde_json::to_string(&params).unwrap_or_default());
        eprintln!("============================================================");
        shell_log(
            &app,
            "ERROR",
            "shell",
            "shell:ipc",
            &format!("Engine exited unexpectedly on '{method}' (pid={engine_pid})"),
            Some(corr_id),
            task_id,
            Some(elapsed.as_secs_f64() * 1000.0),
            Some(json!({ "method": method, "rpc_id": req_id, "engine_pid": engine_pid, "uptime_s": engine_uptime_secs, "exit_status": exit_status.map(|s| s.to_string()) })),
            Some(json!({ "type": "EngineUnexpectedExit", "message": "empty stdout line" })),
        );
        *guard = None;
        return Err(format!(
            "engine exited unexpectedly (pid={engine_pid}, uptime={engine_uptime_secs}s, method={method}); will respawn on next request"
        ));
    }

    // --- Parse JSON response ---
    let response: Value = match serde_json::from_str(&line) {
        Ok(v) => v,
        Err(e) => {
            let elapsed = call_start.elapsed();
            let preview = if line.len() > 500 { &line[..500] } else { &line };
            eprintln!("============================================================");
            eprintln!(" [ENGINE JSON PARSE FAILURE] method: '{}' (request #{})", method, req_id);
            eprintln!(" Parse Error:    {}", e);
            eprintln!(" Engine PID:     {}", engine_pid);
            eprintln!(" Elapsed:        {:.1}ms", elapsed.as_secs_f64() * 1000.0);
            eprintln!(" Raw Response:   {:?}", preview);
            eprintln!(" Response Len:   {} bytes", line.len());
            eprintln!("============================================================");
            return Err(format!("engine returned invalid JSON for {method}: {e}"));
        }
    };

    // --- Handle RPC error response ---
    if let Some(error) = response.get("error") {
        let elapsed = call_start.elapsed();
        let err_msg = error
            .get("message")
            .and_then(Value::as_str)
            .unwrap_or("engine error");
        let err_code = error.get("code").and_then(Value::as_i64);
        let err_type = error.get("type").and_then(Value::as_str);
        let err_data = error.get("data");
        let traceback = error.get("traceback").and_then(Value::as_str);

        eprintln!("============================================================");
        eprintln!(" [ENGINE RPC ERROR] method: '{}' (request #{})", method, req_id);
        eprintln!(" Error:          {}", err_msg);
        if let Some(code) = err_code {
            eprintln!(" Code:           {}", code);
        }
        if let Some(t) = err_type {
            eprintln!(" Type:           {}", t);
        }
        if let Some(data) = err_data {
            if let Ok(pretty) = serde_json::to_string_pretty(data) {
                eprintln!(" Data:           {}", pretty);
            }
        }
        eprintln!(" Engine PID:     {}", engine_pid);
        eprintln!(" Elapsed:        {:.1}ms", elapsed.as_secs_f64() * 1000.0);
        eprintln!(" Params:         {}", serde_json::to_string(&params).unwrap_or_default());
        if let Some(tb) = traceback {
            eprintln!("--- Traceback ---");
            eprintln!("{}", tb);
            eprintln!("--- End Traceback ---");
        }
        eprintln!("============================================================");
        shell_log(
            &app,
            "ERROR",
            "shell",
            "shell:ipc",
            &format!("Engine RPC error on '{method}': {err_msg}"),
            Some(corr_id),
            task_id,
            Some(elapsed.as_secs_f64() * 1000.0),
            Some(json!({ "method": method, "rpc_id": req_id, "engine_pid": engine_pid, "code": err_code })),
            Some(json!({ "type": err_type.unwrap_or("RpcError"), "message": err_msg, "traceback": traceback })),
        );
        return Err(err_msg.into());
    }
    let dur_ms = call_start.elapsed().as_secs_f64() * 1000.0;
    if (!is_noisy_poll_method(&method) && method != "log_event") || dur_ms > 250.0 {
        shell_log(
            &app,
            if dur_ms > 250.0 { "WARN" } else { "INFO" },
            "shell",
            "shell:ipc",
            &format!("IPC '{method}' completed via Python"),
            Some(corr_id),
            task_id,
            Some(dur_ms),
            Some(json!({ "method": method, "route": "python", "rpc_id": req_id })),
            None,
        );
    }
    Ok(response.get("result").cloned().unwrap_or(Value::Null))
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
fn engine_restart(
    state: tauri::State<'_, EngineState>,
    app: tauri::AppHandle,
) -> Result<bool, String> {
    let mut guard = state
        .0
        .lock()
        .map_err(|_| "engine lock poisoned".to_string())?;
    *guard = Some(start_engine(&app)?);
    Ok(true)
}

fn resolve_workspace_root(app: &tauri::AppHandle) -> PathBuf {
    let resource_dir = app.path().resource_dir().ok();
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|p| p.to_path_buf()));
    let manifest_workspace = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .map(|p| p.to_path_buf());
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
    let host = browser_host_path(&app)?;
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
    let expected_host = browser_host_path(&app).ok();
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

/// Applies a Windows backdrop material, falling back through the materials the
/// running Windows build supports. Returns the material that actually applied,
/// or "none" when the window stays opaque.
fn apply_window_material(window: &tauri::WebviewWindow, material: &str) -> Result<String, String> {
    #[cfg(target_os = "windows")]
    {
        use tauri::utils::WindowEffect;
        use tauri::window::EffectsBuilder;
        if material == "none" {
            window
                .set_effects(EffectsBuilder::new().build())
                .map_err(|error| error.to_string())?;
            return Ok("none".into());
        }
        // Preferred material first, then the ones older Windows builds support.
        let order: [&str; 3] = match material {
            "acrylic" => ["acrylic", "mica", "blur"],
            _ => ["mica", "acrylic", "blur"],
        };
        let mut last_error = String::from("no supported window material");
        for name in order {
            let effect = match name {
                "acrylic" => WindowEffect::Acrylic,
                "blur" => WindowEffect::Blur,
                _ => WindowEffect::Mica,
            };
            match window.set_effects(EffectsBuilder::new().effect(effect).build()) {
                Ok(()) => return Ok(name.into()),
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

#[tauri::command]
fn window_action(window: tauri::WebviewWindow, action: String) -> Result<(), String> {
    match action.as_str() {
        "minimize" => window.minimize(),
        "toggle_maximize" => {
            if window.is_maximized().map_err(|error| error.to_string())? {
                window.unmaximize()
            } else {
                window.maximize()
            }
        }
        "close" => window.close(),
        "destroy" => window.destroy(),
        "start_dragging" => window.start_dragging(),
        "show" => {
            window.show().and_then(|_| window.unminimize()).and_then(|_| window.set_focus())
        }
        _ => return Err(format!("unknown window action: {action}")),
    }
    .map_err(|error: tauri::Error| error.to_string())
}

#[tauri::command]
fn pick_directory(title: Option<String>) -> Result<Option<String>, String> {
    let dialog_title = title
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("Choose download directory");
    Ok(rfd::FileDialog::new()
        .set_title(dialog_title)
        .pick_folder()
        .map(|path| path.to_string_lossy().into_owned()))
}

#[tauri::command]
fn tray_set_labels(
    state: tauri::State<'_, tray::TrayState>,
    labels: std::collections::HashMap<String, String>,
) -> Result<(), String> {
    state.set_labels(&labels)
}

#[tauri::command]
fn open_path(path: String) -> Result<(), String> {
    if path.starts_with("http://") || path.starts_with("https://") {
        // URLs come from remote pages, so they must never pass through a shell:
        // `cmd /C start` treats `&`, `|` and `^` in a URL as command syntax.
        #[cfg(target_os = "windows")]
        let mut command = {
            let mut command = Command::new("rundll32.exe");
            command.args(["url.dll,FileProtocolHandler", &path]);
            command
        };
        #[cfg(target_os = "macos")]
        let mut command = {
            let mut command = Command::new("open");
            command.arg(&path);
            command
        };
        #[cfg(all(unix, not(target_os = "macos")))]
        let mut command = {
            let mut command = Command::new("xdg-open");
            command.arg(&path);
            command
        };
        return command
            .spawn()
            .map(|_| ())
            .map_err(|error| {
                eprintln!("[DesktopShell] Failed to open URL '{}': {}", path, error);
                error.to_string()
            });
    }

    let path = std::path::PathBuf::from(path);
    if !path.exists() {
        return Err("path does not exist".into());
    }
    #[cfg(target_os = "windows")]
    let mut command = {
        let mut command = Command::new("explorer");
        command.arg(path);
        command
    };
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut command = Command::new("open");
        command.arg(path);
        command
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut command = {
        let mut command = Command::new("xdg-open");
        command.arg(path);
        command
    };
    command.spawn().map(|_| ()).map_err(|error| error.to_string())
}

/// Trigger the OS "Open with…" application picker for a downloaded file.
#[tauri::command]
fn open_with(path: String) -> Result<(), String> {
    if path.starts_with("http://") || path.starts_with("https://") {
        return Err("cannot open a URL with Open With".into());
    }
    let path_buf = std::path::PathBuf::from(&path);
    if !path_buf.exists() {
        return Err("file does not exist on disk".into());
    }
    if !path_buf.is_file() {
        return Err("path is not a file".into());
    }
    #[cfg(target_os = "windows")]
    let mut command = {
        let win_path = path.replace('/', "\\");
        let mut command = Command::new("rundll32.exe");
        command.args(["shell32.dll,OpenAs_RunDLL", &win_path]);
        command
    };
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut command = Command::new("open");
        command.arg(&path_buf);
        command
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut command = {
        let mut command = Command::new("xdg-open");
        command.arg(&path_buf);
        command
    };
    command.spawn().map(|_| ()).map_err(|error| error.to_string())
}

/// Open the containing folder in the OS file manager, highlighting the file when possible.
#[tauri::command]
fn reveal_in_folder(path: String) -> Result<(), String> {
    let path_buf = std::path::PathBuf::from(&path);
    if !path_buf.exists() {
        return Err("path does not exist".into());
    }
    if path_buf.is_dir() {
        return open_path(path);
    }
    #[cfg(target_os = "windows")]
    let mut command = {
        let win_path = path.replace('/', "\\");
        let mut command = Command::new("explorer.exe");
        command.arg("/select,").arg(&win_path);
        command
    };
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut command = Command::new("open");
        command.arg("-R").arg(&path_buf);
        command
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut command = {
        let target = path_buf.parent().unwrap_or(path_buf.as_path());
        let mut command = Command::new("xdg-open");
        command.arg(target);
        command
    };
    command.spawn().map(|_| ()).map_err(|error| error.to_string())
}

#[tauri::command]
fn check_python_environment(app: tauri::AppHandle) -> Result<Value, String> {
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
fn solve_multipart_captcha(
    state: tauri::State<'_, EngineState>,
    app: tauri::AppHandle,
    group_id: String,
    host: String,
    page_url: String,
) -> Result<Value, String> {
    engine_request_sync(
        state,
        app,
        "solve_multipart_captcha".into(),
        json!({
            "group_id": group_id,
            "host": host,
            "page_url": page_url,
        }),
        None,
    )
}

pub fn run() {
    if !ensure_single_instance() {
        return;
    }
    tauri::Builder::default()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(EngineState(Mutex::new(None)))
        .manage(tray::TrayState::default())
        .setup(|app| {
            // Initialize native Rust Control Plane immediately (<50ms boot).
            // Python is NOT spawned eagerly when SQLite schema v8 is ready; it
            // spawns lazily on the first ForwardToPython RPC.
            let (cp_data_dir, _) = active_data_dir(app.handle())
                .map_err(|e| format!("could not resolve data_dir: {e}"))?;
            std::fs::create_dir_all(&cp_data_dir)
                .map_err(|e| format!("could not create data_dir: {e}"))?;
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
                if let Ok(payload) = serde_json::to_value(&batch) {
                    let _ = cnl_handle.emit("transfer:cnl_batch", payload);
                }
            });
            let control_plane = Arc::new(RustControlPlane::new(cp_data_dir, emitter, on_cnl_batch));
            let needs_eager_python = control_plane.needs_eager_python();
            app.manage(control_plane);
            if needs_eager_python {
                eprintln!("[ControlPlane] Store not ready — spawning Python engine eagerly for bootstrap/migration");
                let boot_handle = app.handle().clone();
                std::thread::spawn(move || {
                    let state = boot_handle.state::<EngineState>();
                    let lock_res = state.0.lock();
                    if let Ok(mut guard) = lock_res {
                        if guard.is_none() {
                            match start_engine(&boot_handle) {
                                Ok(proc) => *guard = Some(proc),
                                Err(err) => eprintln!("[ControlPlane] Eager Python bootstrap failed: {err}"),
                            }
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
                #[cfg(not(target_os = "macos"))]
                let builder = builder.transparent(true);
                builder
                    .build()
                    .map_err(|e| format!("could not create main window: {e}"))?
            };
            if let Err(e) = tray::create(app) {
                eprintln!("[Tray] System tray unavailable (continuing without tray): {e}");
            }
            // Auto-register native messaging manifests for Chrome, Edge, Brave,
            // Chromium, Vivaldi, Opera, and Firefox idempotently on launch.
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                match (active_data_dir(&handle), browser_host_path(&handle)) {
                    (Ok((data_dir, sandboxed)), Ok(host)) => {
                        let root = default_registration_root(&data_dir);
                        if let Err(err) = native_host::install(&root, &host, &[], !sandboxed) {
                            eprintln!("[BrowserBridge] Auto-registration skipped/failed: {err}");
                        }
                    }
                    (Err(err), _) | (_, Err(err)) => {
                        eprintln!("[BrowserBridge] Auto-registration unavailable: {err}");
                    }
                }
            });
            window.set_title("MossDL").map_err(|e| format!("could not set main window title: {e}"))?;
            // Windows draws its own material behind the transparent window; the
            // UI then tints it. Failure is never fatal: the app simply stays opaque.
            let _ = apply_window_material(&window, "mica");
            if let Ok(raw_url) = std::env::var("TRANSFER_DEV_URL") {
                let parsed = Url::parse(&raw_url)
                    .map_err(|_| "TRANSFER_DEV_URL is malformed".to_string())?;
                let host = parsed.host_str().unwrap_or_default();
                if parsed.scheme() != "http" || !matches!(host, "127.0.0.1" | "localhost") {
                    return Err("TRANSFER_DEV_URL must be a local HTTP URL".into());
                }
                window.navigate(parsed).map_err(|e| format!("could not load development frontend: {e}"))?;
            }
            // Window starts hidden (tauri.conf.json visible: false). The React
            // frontend calls window_action("show") after the first engine
            // snapshot arrives, so users never see a frozen blank window.
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            updates::update_check,
            updates::update_install,
            engine_request,
            solve_multipart_captcha,
            pick_directory,
            tray_set_labels,
            open_path,
            open_with,
            reveal_in_folder,
            engine_restart,
            browser_install,
            browser_status,
            browser_uninstall,
            window_action,
            set_window_material,
            dev_log,
            check_python_environment,
            install_python_winget,
            open_dev_logs_window,
            close_dev_logs_window,
            toggle_dev_logs_window,
            is_dev_logs_window_open
        ])
        .run(tauri::generate_context!())
        .expect("error while running MossDL");
}
