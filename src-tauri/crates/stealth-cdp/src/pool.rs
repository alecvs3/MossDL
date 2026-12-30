//! The one browser all solves share: started when needed, a private context per solve, closed when idle.
//! Ports the lanes, stagger, reuse, idle end and cancellation of `BrowserSolverDaemon`.
//!
//! It runs on threads of its own. Callers come from plugin threads and short-lived runtimes, and a browser
//! connection must outlive them.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use serde_json::json;
use tokio::runtime::{Builder, Runtime};

use crate::browser::{sweep_old_profiles, LaunchOptions, StealthBrowser};
use crate::daemon::{DaemonConfig, LaneGuard, StealthDaemon};
use crate::manager::{find_clearcote_executable, system_chrome_candidates};
use crate::request::{CancelToken, SolveRequest, SolveResult, StageSink};
use crate::solve::{self, CANCELLED};
use crate::transport::BROWSER_GONE;

const LANES: usize = 3;
/// Spacing between tabs: several at once look like a bot.
const STAGGER: Duration = Duration::from_millis(1200);
const IDLE: Duration = Duration::from_secs(30);

struct Running {
    browser: Arc<StealthBrowser>,
    engine: &'static str,
}

/// Borrowed lease on the shared Clearcote browser (holds a daemon lane until dropped).
pub struct PooledBrowser {
    _lane: LaneGuard,
    pub browser: Arc<StealthBrowser>,
    pub engine: &'static str,
}

pub struct SolverPool {
    runtime: Runtime,
    daemon: StealthDaemon,
    /// Held while starting, so that lanes wait for one browser instead of starting several.
    running: tokio::sync::Mutex<Option<Arc<Running>>>,
    jobs: Mutex<HashMap<String, Vec<(u64, CancelToken)>>>,
}

/// Whether any browser can solve.
pub fn available() -> bool {
    find_clearcote_executable().is_some() || !system_chrome_candidates().is_empty()
}

static POOL: OnceLock<Result<Arc<SolverPool>, String>> = OnceLock::new();

pub fn shared() -> Result<&'static Arc<SolverPool>, String> {
    POOL.get_or_init(SolverPool::start).as_ref().map_err(Clone::clone)
}

/// Close the browser, if one runs. For the end of a program.
pub fn close_shared() {
    if let Some(Ok(pool)) = POOL.get() {
        pool.close_blocking();
    }
}

/// Stop the browser work of a paused, cancelled or removed download. Starts nothing.
pub fn cancel_task(task_id: &str) -> usize {
    POOL.get().and_then(|pool| pool.as_ref().ok()).map_or(0, |pool| pool.cancel(task_id))
}

impl SolverPool {
    fn start() -> Result<Arc<Self>, String> {
        let runtime = Builder::new_multi_thread()
            .worker_threads(2)
            .thread_name("clearcote")
            .enable_all()
            .build()
            .map_err(|e| format!("browser runtime: {e}"))?;
        let config = DaemonConfig { max_lanes: LANES, launch_stagger: STAGGER, idle_timeout: IDLE, ..DaemonConfig::default() };
        let pool = Arc::new(Self { runtime, daemon: StealthDaemon::new(config), running: tokio::sync::Mutex::new(None), jobs: Mutex::default() });
        let watched = Arc::downgrade(&pool);
        pool.runtime.spawn(async move {
            loop {
                tokio::time::sleep(Duration::from_secs(5)).await;
                let Some(pool) = watched.upgrade() else { return };
                if pool.daemon.is_idle_expired().await {
                    pool.close().await;
                }
            }
        });
        pool.runtime.spawn_blocking(sweep_old_profiles);
        Ok(pool)
    }

    pub fn cancel(&self, task_id: &str) -> usize {
        let jobs = self.jobs.lock().unwrap_or_else(|e| e.into_inner());
        let tokens = jobs.get(task_id).map(Vec::as_slice).unwrap_or_default();
        tokens.iter().for_each(|(_, token)| token.cancel());
        tokens.len()
    }

    /// Solve and wait for the result. For threads that may block.
    pub fn solve_blocking(self: &Arc<Self>, req: SolveRequest) -> Result<SolveResult, String> {
        let (tx, rx) = std::sync::mpsc::channel();
        let pool = Arc::clone(self);
        self.runtime.spawn(async move {
            let _ = tx.send(pool.solve(req).await);
        });
        rx.recv().map_err(|_| "the browser solver stopped unexpectedly".to_owned())?
    }

    pub async fn solve(&self, req: SolveRequest) -> Result<SolveResult, String> {
        let _job = req.task_id.as_ref().map(|id| Job::enter(&self.jobs, id, &req.cancel));
        req.notify("solver_queued", json!({}));
        let lane = tokio::select! {
            lane = self.daemon.acquire_lane() => lane?,
            () = req.cancel.cancelled() => return Err(CANCELLED.into()),
        };
        let mut retried = false;
        let result = loop {
            let running = tokio::select! {
                running = self.browser(&req) => running?,
                () = req.cancel.cancelled() => break Err(CANCELLED.to_owned()),
            };
            match solve::run(&running.browser, running.engine, &req).await {
                Err(e) if e == BROWSER_GONE && !retried => {
                    retried = true;
                    eprintln!("[SOLVER_BROWSER_LOST] {} went away during a solve; starting over once", running.engine);
                    // A crashed tab leaves the browser usable, a lost connection does not.
                }
                other => break other,
            }
        };
        self.daemon.record_activity().await;
        drop(lane);
        result
    }

    pub fn runtime_handle(&self) -> tokio::runtime::Handle {
        self.runtime.handle().clone()
    }

    /// Borrow the shared Clearcote browser under a daemon lane (used by Explore follower & Page Window).
    pub async fn acquire_browser(
        &self,
        cancel: &CancelToken,
        stage: Option<&StageSink>,
    ) -> Result<PooledBrowser, String> {
        let lane = tokio::select! {
            lane = self.daemon.acquire_lane() => lane?,
            () = cancel.cancelled() => return Err(CANCELLED.into()),
        };
        let running = tokio::select! {
            running = self.browser_with_sink(stage) => running?,
            () = cancel.cancelled() => return Err(CANCELLED.into()),
        };
        self.daemon.record_activity().await;
        Ok(PooledBrowser {
            _lane: lane,
            browser: Arc::clone(&running.browser),
            engine: running.engine,
        })
    }

    async fn browser(&self, req: &SolveRequest) -> Result<Arc<Running>, String> {
        self.browser_with_sink(req.stage.as_ref()).await
    }

    async fn browser_with_sink(&self, stage: Option<&StageSink>) -> Result<Arc<Running>, String> {
        let notify = |step: &str, data: serde_json::Value| {
            if let Some(sink) = stage {
                sink(step, data);
            }
        };
        let mut slot = self.running.lock().await;
        if let Some(running) = slot.as_ref().filter(|r| r.browser.is_alive()) {
            notify("browser_reuse", json!({ "engine": running.engine }));
            return Ok(Arc::clone(running));
        }
        *slot = None;
        let mut failures = Vec::new();
        let clearcote = find_clearcote_executable().map(|path| (path, "clearcote"));
        if clearcote.is_none() {
            failures.push("clearcote: not installed".to_owned());
        }
        for (path, engine) in clearcote.into_iter().chain(system_chrome_candidates().into_iter().map(|p| (p, "system_chrome"))) {
            notify(if engine == "clearcote" { "browser_start" } else { "browser_fallback" }, json!({ "engine": engine }));
            match launch(path, engine).await {
                Ok(browser) => {
                    if !failures.is_empty() {
                        eprintln!("[SOLVER_FALLBACK] using {engine}; {}", failures.join("; "));
                    }
                    let running = Arc::new(Running { browser: Arc::new(browser), engine });
                    *slot = Some(Arc::clone(&running));
                    return Ok(running);
                }
                Err(e) => failures.push(format!("{engine}: {e}")),
            }
        }
        Err(format!("no browser for this check could be started ({})", failures.join("; ")))
    }

    /// Close the browser. A solve that still holds it ends it when done.
    pub async fn close(&self) {
        let running = self.running.lock().await.take();
        if let Some(running) = running.and_then(Arc::into_inner) {
            if let Some(browser) = Arc::into_inner(running.browser) {
                if let Err(e) = browser.close().await {
                    eprintln!("[SOLVER_CLOSE] {e}");
                }
            }
        }
    }

    pub fn close_blocking(self: &Arc<Self>) {
        let (tx, rx) = std::sync::mpsc::channel();
        let pool = Arc::clone(self);
        self.runtime.spawn(async move {
            pool.close().await;
            let _ = tx.send(());
        });
        let _ = rx.recv_timeout(Duration::from_secs(6));
    }
}

async fn launch(path: PathBuf, engine: &str) -> Result<StealthBrowser, String> {
    let browser = StealthBrowser::launch(LaunchOptions::new(path.clone())).await?;
    if engine == "clearcote" {
        return Ok(browser);
    }
    // Plain Chrome names itself "HeadlessChrome" when it has no window, which every check refuses.
    let version = browser.transport().send("Browser.getVersion", json!({}), None).await?;
    let agent = version["userAgent"].as_str().unwrap_or_default();
    if !agent.contains("Headless") {
        return Ok(browser);
    }
    let mut options = LaunchOptions::new(path);
    options.extra_args.push(format!("--user-agent={}", agent.replace("HeadlessChrome", "Chrome")));
    let _ = browser.close().await;
    StealthBrowser::launch(options).await
}

/// A task's running solve, listed while it lasts.
struct Job<'a> {
    jobs: &'a Mutex<HashMap<String, Vec<(u64, CancelToken)>>>,
    task: String,
    number: u64,
}

impl<'a> Job<'a> {
    fn enter(jobs: &'a Mutex<HashMap<String, Vec<(u64, CancelToken)>>>, task: &str, token: &CancelToken) -> Self {
        static NEXT: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
        let number = NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        jobs.lock().unwrap_or_else(|e| e.into_inner()).entry(task.to_owned()).or_default().push((number, token.clone()));
        Self { jobs, task: task.to_owned(), number }
    }
}

impl Drop for Job<'_> {
    fn drop(&mut self) {
        let mut jobs = self.jobs.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(list) = jobs.get_mut(&self.task) {
            list.retain(|(n, _)| *n != self.number);
            if list.is_empty() {
                jobs.remove(&self.task);
            }
        }
    }
}
