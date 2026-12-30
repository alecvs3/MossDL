//! What a solve is asked, what it reports on the way, and what it answers.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::Value;
use tokio::sync::Notify;

/// Stage name and details, in the words of `stage_detail.solver_step`.
pub type StageSink = Arc<dyn Fn(&str, Value) + Send + Sync>;

/// Whether the chosen route may still be used. Asked while a page sends requests, so that nothing leaves over the
/// normal connection after a VPN went down.
#[derive(Clone)]
pub struct RouteGate {
    check: Arc<dyn Fn() -> bool + Send + Sync>,
    last: Arc<Mutex<Option<(Instant, bool)>>>,
}

impl std::fmt::Debug for RouteGate {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("RouteGate")
    }
}

impl RouteGate {
    const FRESH: Duration = Duration::from_millis(500);

    pub fn new(check: impl Fn() -> bool + Send + Sync + 'static) -> Self {
        Self { check: Arc::new(check), last: Arc::default() }
    }

    fn remembered(&self) -> Option<bool> {
        let last = self.last.lock().unwrap_or_else(|e| e.into_inner());
        last.filter(|(at, _)| at.elapsed() < Self::FRESH).map(|(_, open)| open)
    }

    /// Reads the network adapters, hence off the event loop. A check that fails counts as closed.
    pub async fn is_open(&self) -> bool {
        if let Some(open) = self.remembered() {
            return open;
        }
        let check = Arc::clone(&self.check);
        let open = tokio::task::spawn_blocking(move || check()).await.unwrap_or(false);
        *self.last.lock().unwrap_or_else(|e| e.into_inner()) = Some((Instant::now(), open));
        open
    }
}

/// Stops a solve from another thread.
#[derive(Clone, Default)]
pub struct CancelToken(Arc<(AtomicBool, Notify)>);

impl CancelToken {
    pub fn cancel(&self) {
        self.0 .0.store(true, Ordering::Release);
        self.0 .1.notify_waiters();
    }

    pub fn is_cancelled(&self) -> bool {
        self.0 .0.load(Ordering::Acquire)
    }

    pub async fn cancelled(&self) {
        loop {
            let notified = self.0 .1.notified();
            tokio::pin!(notified);
            notified.as_mut().enable(); // before the check, so that a cancel in between is not missed
            if self.is_cancelled() {
                return;
            }
            notified.await;
        }
    }
}

#[derive(Clone, Default)]
pub struct SolveRequest {
    pub url: String,
    pub task_id: Option<String>,
    /// The time without a countdown. A countdown the page shows is added to it.
    pub timeout: Duration,
    /// The longest the whole solve may take, countdowns included. Three minutes when not given.
    pub limit: Option<Duration>,
    /// How long a page without a check may settle.
    pub settle: Duration,
    /// The provider's own controls, best first. Without them nothing is pressed.
    pub click_selector: Option<String>,
    /// A link on the page that ends the solve, as a regular expression.
    pub link_pattern: Option<String>,
    pub solve_turnstile: bool,
    /// End with the check's answer; the caller submits it.
    pub token_only: bool,
    pub allowed_hosts: Vec<String>,
    pub extra_headers: BTreeMap<String, String>,
    pub cookies: BTreeMap<String, String>,
    pub proxy: Option<String>,
    pub gate: Option<RouteGate>,
    pub stage: Option<StageSink>,
    pub cancel: CancelToken,
    /// Save what the tab looks like at the end, for debugging.
    pub picture: Option<std::path::PathBuf>,
}

impl SolveRequest {
    pub fn notify(&self, stage: &str, details: Value) {
        if let Some(sink) = &self.stage {
            sink(stage, details);
        }
    }
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct SolvedTimer {
    pub seconds: u64,
    pub remaining: u64,
    pub source: String,
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct SolveResult {
    pub engine: String,
    pub url: String,
    pub title: String,
    pub html: String,
    pub user_agent: String,
    /// Cookies the final page's host would be sent.
    pub cookies: BTreeMap<String, String>,
    /// Seconds until `cf_clearance` ends, when there is one.
    pub clearance_ttl: Option<u64>,
    /// The file's address, and how it was found.
    pub direct_url: Option<String>,
    pub direct_source: Option<&'static str>,
    pub filename: Option<String>,
    /// What the browser itself would send with a request for `direct_url`.
    pub direct_headers: BTreeMap<String, String>,
    pub downloads: Vec<String>,
    pub json_urls: Vec<String>,
    pub redirects: Vec<String>,
    pub turnstile_token: Option<String>,
    pub turnstile_clicked: bool,
    pub timer: Option<SolvedTimer>,
    /// A 5xx status of the page behind the check: the site is down, no CAPTCHA matter.
    pub server_status: Option<u16>,
    /// The 4xx status with which the file server refused what the site itself had linked.
    pub refused_status: Option<u16>,
    /// Why the solve ended without a file: "site_wait", "recaptcha", "hcaptcha", "timeout", "nothing_to_press" and so on.
    pub gate: Option<String>,
    pub presses: u32,
    /// Everything passed over or refused on the way, for the log.
    pub notes: Vec<String>,
    pub elapsed_ms: u64,
}
