//! Multiplexed JSON-RPC 2.0 stdio transport and graceful lifecycle manager for the Python engine.
//!
//! Design goals:
//! - Lock-free `is_running()` check so native Rust Control Plane RPCs never stall behind Python I/O.
//! - Dedicated stdout reader thread routing replies by JSON-RPC `id`, so slow RPCs (Explore crawls,
//!   VPN health probes, CAPTCHA solves) never block `ui_snapshot` or `list_events`.
//! - Stray non-JSON lines on stdout are logged and skipped instead of permanently desynchronizing
//!   the RPC pipe.
//! - Bounded per-RPC timeouts prevent hung subprocesses from deadlocking the UI.
//! - Graceful EOF-on-stdin shutdown runs Python's `finally:` block (`clearOnExit`, SQLite WAL
//!   checkpoint, `bridge_server.close()`) before escalating to `kill()`.
//! - Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) guarantees zero orphaned child
//!   processes (`transfer-core`, `archive-worker`, WireGuard, stealth browsers) even on hard crash.

use mossdl_control_plane::control_plane::dev_log::DevLogSink;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, ChildStdout};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant, SystemTime};

/// Answers what the running engine asks of the app, such as the address of a tunnel (`engine/host_link.py`).
pub type HostCalls = Arc<dyn Fn(&str, &Value) -> Result<Value, String> + Send + Sync>;
type SharedStdin = Arc<Mutex<Option<ChildStdin>>>;
type PendingMap = Arc<Mutex<HashMap<u64, mpsc::Sender<Result<Value, String>>>>>;

const DEFAULT_RPC_TIMEOUT: Duration = Duration::from_secs(30);
const LONG_RPC_TIMEOUT: Duration = Duration::from_secs(180);
const GRACEFUL_EXIT_WAIT: Duration = Duration::from_millis(2500);

pub fn rpc_timeout_for(method: &str) -> Duration {
    match method {
        "crawl_page_matrix"
        | "explore_fetch"
        | "follow_download"
        | "solve_multipart_captcha"
        | "captcha_solve"
        | "captcha_submit"
        | "clearcote_install"
        | "camoufox_install"
        | "node_driver_install"
        | "media_components"
        | "media_inspect"
        | "media_assemble"
        | "verify_download"
        | "expressvpn_status"
        | "expressvpn_connect"
        | "vpn_connect"
        | "vpn_disconnect"
        | "check_route_health"
        | "test_proxy_download"
        | "intake_analyze"
        | "archive_preview"
        | "resolve_shortlinks" => LONG_RPC_TIMEOUT,
        _ => DEFAULT_RPC_TIMEOUT,
    }
}

#[cfg(windows)]
struct ProcessJobGuard(windows_sys::Win32::Foundation::HANDLE);

#[cfg(windows)]
unsafe impl Send for ProcessJobGuard {}
#[cfg(windows)]
unsafe impl Sync for ProcessJobGuard {}

#[cfg(windows)]
impl Drop for ProcessJobGuard {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe {
                windows_sys::Win32::Foundation::CloseHandle(self.0);
            }
        }
    }
}

#[cfg(windows)]
fn attach_kill_on_close_job(child: &Child) -> Option<ProcessJobGuard> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    unsafe {
        let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if job.is_null() {
            return None;
        }
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let ok_set = SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const core::ffi::c_void,
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        );
        if ok_set == 0 {
            CloseHandle(job);
            return None;
        }
        let ok_assign = AssignProcessToJobObject(job, child.as_raw_handle() as _);
        if ok_assign == 0 {
            CloseHandle(job);
            return None;
        }
        Some(ProcessJobGuard(job))
    }
}

/// On a thread of its own: the call may take seconds, and the reader has other answers to pass on.
/// The reply starts with `{"host_reply"`, by which the engine tells it from a request.
fn answer_host_call(call: Value, host_calls: &HostCalls, stdin: &SharedStdin) {
    let (host_calls, stdin) = (Arc::clone(host_calls), Arc::clone(stdin));
    std::thread::spawn(move || {
        let method = call["method"].as_str().unwrap_or_default();
        let outcome = match host_calls(method, &call["params"]) {
            Ok(result) => json!({ "result": result }),
            Err(message) => json!({ "error": message }),
        };
        let line = format!("{{\"host_reply\":{},\"outcome\":{outcome}}}\n", call["host_call"]);
        // A closed pipe means that the engine is ending, and nobody waits any more.
        if let Some(pipe) = stdin.lock().unwrap_or_else(|e| e.into_inner()).as_mut() {
            if let Err(err) = pipe.write_all(line.as_bytes()).and_then(|_| pipe.flush()) {
                eprintln!("[Engine] The answer to '{method}' could not be sent: {err}");
            }
        }
    });
}

pub struct EngineProcess {
    child: Mutex<Child>,
    stdin: SharedStdin,
    pending: PendingMap,
    alive: Arc<AtomicBool>,
    in_flight: Arc<AtomicUsize>,
    next_id: AtomicU64,
    pid: u32,
    started_at: SystemTime,
    #[cfg(windows)]
    _job: Option<ProcessJobGuard>,
}

impl EngineProcess {
    pub fn new(
        child: Child,
        stdin: ChildStdin,
        stdout: ChildStdout,
        dev_log: Option<Arc<DevLogSink>>,
        host_calls: HostCalls,
    ) -> Arc<Self> {
        let pid = child.id();
        #[cfg(windows)]
        let job = attach_kill_on_close_job(&child);
        let pending: PendingMap = Arc::new(Mutex::new(HashMap::new()));
        let alive = Arc::new(AtomicBool::new(true));

        let stdin: SharedStdin = Arc::new(Mutex::new(Some(stdin)));
        let reader_stdin = Arc::clone(&stdin);
        let reader_pending = Arc::clone(&pending);
        let reader_alive = Arc::clone(&alive);
        let _ = std::thread::Builder::new()
            .name("engine-stdout-reader".into())
            .spawn(move || {
                let mut reader = BufReader::new(stdout);
                let mut line = String::new();
                loop {
                    line.clear();
                    match reader.read_line(&mut line) {
                        Ok(0) => break,
                        Ok(_) => {
                            let trimmed = line.trim();
                            if trimmed.is_empty() {
                                continue;
                            }
                            let response: Value = match serde_json::from_str(trimmed) {
                                Ok(v) => v,
                                Err(err) => {
                                    // A call to the app may carry the key of a tunnel.
                                    let shown = if trimmed.contains("host_call") { "(a call to the app)" } else { trimmed };
                                    let preview: String = shown.chars().take(300).collect();
                                    eprintln!("[Engine] Skipping stray non-JSON stdout line ({err}): {preview:?}");
                                    if let Some(ref sink) = dev_log {
                                        sink.record(
                                            "WARN",
                                            "shell",
                                            "shell:ipc",
                                            &format!("Skipped non-JSON stdout line from engine: {preview}"),
                                            None,
                                            None,
                                            None,
                                            None,
                                            None,
                                        );
                                    }
                                    continue;
                                }
                            };
                            if response.get("host_call").is_some() {
                                answer_host_call(response, &host_calls, &reader_stdin);
                                continue;
                            }
                            let Some(id) = response.get("id").and_then(Value::as_u64) else {
                                continue;
                            };
                            let waiter = reader_pending
                                .lock()
                                .unwrap_or_else(|e| e.into_inner())
                                .remove(&id);
                            if let Some(tx) = waiter {
                                let _ = tx.send(Ok(response));
                            }
                        }
                        Err(err) => {
                            eprintln!("[Engine] Stdout reader error (pid={pid}): {err}");
                            break;
                        }
                    }
                }
                reader_alive.store(false, Ordering::Release);
                let mut map = reader_pending.lock().unwrap_or_else(|e| e.into_inner());
                for (_, tx) in map.drain() {
                    let _ = tx.send(Err(format!(
                        "engine exited unexpectedly (pid={pid}); will respawn on next request"
                    )));
                }
            });

        Arc::new(Self {
            child: Mutex::new(child),
            stdin,
            pending,
            alive,
            in_flight: Arc::new(AtomicUsize::new(0)),
            next_id: AtomicU64::new(1),
            pid,
            started_at: SystemTime::now(),
            #[cfg(windows)]
            _job: job,
        })
    }

    pub fn pid(&self) -> u32 {
        self.pid
    }

    pub fn started_at(&self) -> SystemTime {
        self.started_at
    }

    pub fn uptime_secs(&self) -> u64 {
        self.started_at.elapsed().map(|d| d.as_secs()).unwrap_or(0)
    }

    pub fn is_alive(&self) -> bool {
        self.alive.load(Ordering::Acquire)
    }

    pub fn in_flight_count(&self) -> usize {
        self.in_flight.load(Ordering::Acquire)
    }

    pub fn enter_in_flight(&self) -> InFlightRpcGuard {
        self.in_flight.fetch_add(1, Ordering::AcqRel);
        InFlightRpcGuard(Arc::clone(&self.in_flight))
    }

    pub fn call(
        &self,
        method: &str,
        params: &Value,
        corr_id: &str,
        interaction_id: Option<&str>,
    ) -> Result<(u64, Value), String> {
        if !self.is_alive() {
            return Err(format!(
                "engine process is no longer running (pid={}, method={method})",
                self.pid
            ));
        }
        let req_id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let mut request = json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "req_id": corr_id,
            "method": method,
            "params": params,
        });
        if let Some(ix) = interaction_id.filter(|s| !s.is_empty()) {
            if let Some(obj) = request.as_object_mut() {
                obj.insert("interaction_id".into(), Value::String(ix.to_string()));
            }
        }
        let (tx, rx) = mpsc::channel();
        self.pending
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .insert(req_id, tx);

        let write_result = {
            let mut stdin_guard = self.stdin.lock().unwrap_or_else(|e| e.into_inner());
            match stdin_guard.as_mut() {
                Some(stdin) => writeln!(stdin, "{request}").and_then(|_| stdin.flush()),
                None => Err(std::io::Error::new(
                    std::io::ErrorKind::BrokenPipe,
                    "engine stdin closed",
                )),
            }
        };
        if let Err(err) = write_result {
            self.pending
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .remove(&req_id);
            self.alive.store(false, Ordering::Release);
            return Err(format!(
                "engine communication failed: {err} (pid={}, uptime={}s, method={method}); will respawn on next request",
                self.pid,
                self.uptime_secs()
            ));
        }

        let timeout = rpc_timeout_for(method);
        match rx.recv_timeout(timeout) {
            Ok(Ok(response)) => Ok((req_id, response)),
            Ok(Err(err)) => Err(err),
            Err(mpsc::RecvTimeoutError::Timeout) => {
                self.pending
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .remove(&req_id);
                Err(format!(
                    "engine RPC '{method}' timed out after {}s (pid={})",
                    timeout.as_secs(),
                    self.pid
                ))
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                self.alive.store(false, Ordering::Release);
                Err(format!(
                    "engine exited unexpectedly while awaiting '{method}' (pid={})",
                    self.pid
                ))
            }
        }
    }

    pub fn shutdown_gracefully(&self) {
        self.alive.store(false, Ordering::Release);
        // 1. Close stdin so Python's `for line in input_stream:` exits cleanly and runs `finally:`.
        if let Ok(mut stdin_guard) = self.stdin.lock() {
            let _ = stdin_guard.take();
        }
        // 2. Wait briefly for clean exit before escalating to kill().
        if let Ok(mut child) = self.child.lock() {
            let deadline = Instant::now() + GRACEFUL_EXIT_WAIT;
            loop {
                match child.try_wait() {
                    Ok(Some(_)) => return,
                    Ok(None) if Instant::now() < deadline => {
                        std::thread::sleep(Duration::from_millis(25));
                    }
                    _ => break,
                }
            }
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

impl Drop for EngineProcess {
    fn drop(&mut self) {
        self.shutdown_gracefully();
    }
}

pub struct InFlightRpcGuard(Arc<AtomicUsize>);

impl Drop for InFlightRpcGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
}

pub struct EngineState {
    inner: Mutex<Option<Arc<EngineProcess>>>,
    running: AtomicBool,
}

impl EngineState {
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(None),
            running: AtomicBool::new(false),
        }
    }

    /// Lock-free check for native Rust Control Plane routing.
    pub fn current(&self) -> Option<Arc<EngineProcess>> {
        self.inner.lock().ok()?.clone()
    }

    pub fn is_running(&self) -> bool {
        self.running.load(Ordering::Acquire)
    }

    pub fn get_or_spawn<F, R>(
        &self,
        spawn_fn: F,
        reload_check: R,
    ) -> Result<(Arc<EngineProcess>, InFlightRpcGuard, bool), String>
    where
        F: FnOnce() -> Result<Arc<EngineProcess>, String>,
        R: Fn(&EngineProcess) -> bool,
    {
        let mut guard = self
            .inner
            .lock()
            .map_err(|e| format!("engine lock poisoned: {e}"))?;
        let needs_spawn = match guard.as_ref() {
            None => true,
            Some(proc) => !proc.is_alive() || (proc.in_flight_count() == 0 && reload_check(proc)),
        };
        if needs_spawn {
            // Drop old process BEFORE spawning replacement so two Python processes never overlap.
            // Explicitly, because a request in flight keeps another reference to it.
            self.running.store(false, Ordering::Release);
            if let Some(old) = guard.take() {
                old.shutdown_gracefully();
            }
            let proc = spawn_fn()?;
            let in_flight_guard = proc.enter_in_flight();
            *guard = Some(Arc::clone(&proc));
            self.running.store(true, Ordering::Release);
            return Ok((proc, in_flight_guard, true));
        }
        let proc = Arc::clone(guard.as_ref().unwrap());
        let in_flight_guard = proc.enter_in_flight();
        Ok((proc, in_flight_guard, false))
    }

    pub fn replace_with<F>(&self, spawn_fn: F) -> Result<Arc<EngineProcess>, String>
    where
        F: FnOnce() -> Result<Arc<EngineProcess>, String>,
    {
        let mut guard = self
            .inner
            .lock()
            .map_err(|e| format!("engine lock poisoned: {e}"))?;
        self.running.store(false, Ordering::Release);
        if let Some(old) = guard.take() {
            old.shutdown_gracefully();
        }
        let proc = spawn_fn()?;
        *guard = Some(Arc::clone(&proc));
        self.running.store(true, Ordering::Release);
        Ok(proc)
    }

    /// Forget a dead engine. `on_dead` runs before any replacement can start.
    pub fn clear_if_dead(&self, pid: u32, on_dead: impl FnOnce()) {
        if let Ok(mut guard) = self.inner.lock() {
            if guard.as_ref().is_some_and(|p| p.pid() == pid && !p.is_alive()) {
                self.running.store(false, Ordering::Release);
                if let Some(old) = guard.take() {
                    old.shutdown_gracefully();
                }
                on_dead();
            }
        }
    }

    /// Whether an engine is there right now. Notices one that died since the last call, so that a mere
    /// status request is answered without it instead of starting another. Never waits: while an engine
    /// is being started or changed, the last known answer counts.
    pub fn is_running_now(&self, on_dead: impl FnOnce()) -> bool {
        let dead = match self.inner.try_lock() {
            Ok(guard) => guard.as_ref().filter(|engine| !engine.is_alive()).map(|engine| engine.pid()),
            Err(_) => None,
        };
        if let Some(pid) = dead {
            self.clear_if_dead(pid, on_dead);
        }
        self.is_running()
    }

    pub fn shutdown(&self) {
        if let Ok(mut guard) = self.inner.lock() {
            self.running.store(false, Ordering::Release);
            if let Some(old) = guard.take() {
                old.shutdown_gracefully();
            }
        }
    }
}
