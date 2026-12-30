//! `browser.solve()` for plugins, on the shared Clearcote browser of `mossdl-stealth-cdp`.
//!
//! What the browser found out is kept beside the plugin's own answer. Plugins catch browser errors and then ask for
//! the user's help, which would hide that the site is down, the route is gone or the user stopped the download.

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

pub use mossdl_stealth_cdp::links::AD_DOMAINS;
pub use mossdl_stealth_cdp::pool::{available, close_shared as close_browser};
pub use mossdl_stealth_cdp::request::{CancelToken, RouteGate, StageSink};
use mossdl_stealth_cdp::request::{SolveRequest, SolveResult};
use mossdl_stealth_cdp::solve::{CANCELLED, ROUTE_DOWN};
use serde::Deserialize;
use serde_json::json;
use url::Url;

use crate::http::PluginHttpClient;
use crate::{PluginOutcome, ResolveContext};

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct BrowserSolveOpts {
    /// Time without a countdown; one that the page shows is added.
    pub timeout_ms: Option<u64>,
    /// How long a page without a check may settle. With `click_selector` the page's own state decides instead.
    pub wait_ms: Option<u64>,
    /// The site's controls, best first, separated by commas. Pressed whenever the page is ready for it.
    pub click_selector: Option<String>,
    /// A regular expression for the address on the page that is the file.
    pub link_pattern: Option<String>,
    pub solve_turnstile: Option<bool>,
    /// Stop with the check's answer.
    pub token_only: bool,
    pub extra_headers: BTreeMap<String, String>,
    pub cookies: BTreeMap<String, String>,
    pub allowed_hosts: Vec<String>,
}

#[derive(Debug, Clone, Default)]
pub struct BrowserReport {
    pub error: Option<String>,
    pub server_status: Option<u16>,
    /// The file server's address and the 4xx status it answered with.
    pub refused: Option<(String, u16)>,
    pub gate: Option<String>,
    pub wait_seconds: Option<u64>,
    pub presses: u32,
    pub notes: Vec<String>,
    /// The file's address and what the browser would send with it.
    pub direct: Option<(String, BTreeMap<String, String>)>,
}

/// The last browser step of one plugin run.
pub type BrowserTrace = Arc<Mutex<Option<BrowserReport>>>;

/// Answers with the JSON the plugin's `browser.solve` returns, or `{"error": ...}`.
pub fn solve_for_plugin(url: &str, opts_json: &str, ctx: &ResolveContext, http: &dyn PluginHttpClient, trace: &BrowserTrace) -> String {
    let answer = serde_json::from_str::<BrowserSolveOpts>(opts_json)
        .map_err(|e| format!("browser_options: {e}"))
        .and_then(|opts| solve(url, opts, ctx));
    let report = match &answer {
        Ok(r) => BrowserReport {
            error: None,
            server_status: r.server_status,
            refused: r.refused_status.map(|status| (r.url.clone(), status)),
            gate: r.gate.clone(),
            wait_seconds: r.timer.as_ref().filter(|_| r.gate.as_deref() == Some("site_wait")).map(|t| t.remaining),
            presses: r.presses,
            notes: r.notes.clone(),
            direct: r.direct_url.clone().map(|url| (url, r.direct_headers.clone())),
        },
        Err(e) => BrowserReport { error: Some(e.clone()), ..BrowserReport::default() },
    };
    if report.direct.is_none() {
        // Plugins swallow this, so it has to be said here.
        eprintln!("[BROWSER_STEP_NO_FILE] {}", json!({ "url": url, "gate": report.gate, "error": report.error, "server_status": report.server_status, "presses": report.presses, "notes": report.notes }));
    }
    *trace.lock().unwrap_or_else(|e| e.into_inner()) = Some(report);
    match answer {
        Ok(mut solved) => {
            // Plugins take the first download; the solver knows best which one is the file.
            if let Some(direct) = solved.direct_url.clone() {
                solved.downloads.retain(|url| *url != direct);
                solved.downloads.insert(0, direct);
            }
            remember_clearance(url, &solved, ctx, http);
            serde_json::to_string(&solved).unwrap_or_else(|e| json!({ "error": e.to_string() }).to_string())
        }
        Err(e) => json!({ "error": e }).to_string(),
    }
}

fn solve(url: &str, opts: BrowserSolveOpts, ctx: &ResolveContext) -> Result<SolveResult, String> {
    let request = SolveRequest {
        url: url.to_owned(),
        task_id: ctx.task_id.clone(),
        timeout: Duration::from_millis(opts.timeout_ms.unwrap_or(30_000).clamp(5_000, 90_000)),
        settle: Duration::from_millis(opts.wait_ms.unwrap_or(1_500)),
        click_selector: opts.click_selector,
        link_pattern: opts.link_pattern,
        solve_turnstile: opts.solve_turnstile.unwrap_or(true),
        token_only: opts.token_only,
        allowed_hosts: if opts.allowed_hosts.is_empty() { ctx.allowed_hosts.clone() } else { opts.allowed_hosts },
        extra_headers: opts.extra_headers,
        cookies: opts.cookies,
        proxy: ctx.proxy_url.clone(),
        gate: ctx.browser.gate.clone(),
        stage: ctx.browser.stage.clone(),
        cancel: ctx.browser.cancel.clone(),
        limit: ctx.browser.limit,
        ..SolveRequest::default()
    };
    let pool = mossdl_stealth_cdp::pool::shared()?;
    // The pool has threads of its own; a caller on a runtime's worker only has to hand over its place.
    match tokio::runtime::Handle::try_current().map(|h| h.runtime_flavor()) {
        Ok(tokio::runtime::RuntimeFlavor::MultiThread) => tokio::task::block_in_place(|| pool.solve_blocking(request)),
        _ => pool.solve_blocking(request),
    }
}

fn remember_clearance(asked: &str, solved: &SolveResult, ctx: &ResolveContext, http: &dyn PluginHttpClient) {
    if solved.cookies.is_empty() {
        return;
    }
    let host = |u: &str| Url::parse(u).ok().and_then(|u| u.host_str().map(str::to_owned));
    let mut hosts: Vec<String> = [host(asked), host(&solved.url)].into_iter().flatten().collect();
    hosts.dedup();
    let ttl = solved.clearance_ttl.map(|s| Duration::from_secs(s.min(7200)));
    for host in hosts {
        http.record_clearance(&host, solved.cookies.clone(), &solved.user_agent, &ctx.route_key, ttl);
    }
}

/// Put what the browser found out into the plugin's answer.
pub(crate) fn explain(plugin: &str, outcome: PluginOutcome, trace: &BrowserTrace) -> PluginOutcome {
    let Some(report) = trace.lock().unwrap_or_else(|e| e.into_inner()).take() else { return outcome };
    if let (PluginOutcome::Items { .. }, Some((url, headers))) = (&outcome, &report.direct) {
        let PluginOutcome::Items { mut items } = outcome else { unreachable!() };
        for item in items.iter_mut().filter(|i| i.direct_url.as_deref() == Some(url)) {
            // A file server that checks the visitor compares these with the visit that got the link.
            item.headers.retain(|name, _| !headers.keys().any(|h| h.eq_ignore_ascii_case(name)));
            item.headers.extend(headers.clone());
        }
        return PluginOutcome::Items { items };
    }
    let failed = |category: &str, status, message: String| PluginOutcome::ProviderMappedError { provider: plugin.into(), category: category.into(), status, message };
    let refused = |status: u16| failed("file_refused", Some(status), format!("The site gave a link, but its file server refused it (error {status}). The file may be gone or over its limit."));
    if let (PluginOutcome::Items { items }, Some((server, status))) = (&outcome, &report.refused) {
        // The browser was just turned away there, so a link to the same server is no result.
        let host = |u: &str| Url::parse(u).ok().and_then(|u| u.host_str().map(str::to_owned));
        if items.iter().any(|i| i.direct_url.as_deref().and_then(host) == host(server)) {
            return refused(*status);
        }
    }
    if matches!(outcome, PluginOutcome::Items { .. } | PluginOutcome::NotFound { .. } | PluginOutcome::Metadata { .. }) {
        return outcome;
    }
    match report.error.as_deref() {
        Some(CANCELLED) => return failed("cancelled", None, "Stopped".into()),
        Some(ROUTE_DOWN) => return failed("route_unavailable", None, "The chosen VPN or proxy is off, so the page was not opened.".into()),
        _ => {}
    }
    if let Some(status) = report.server_status {
        return failed("provider_unavailable", Some(status), format!("The site's file server is not answering (error {status}). Try again later."));
    }
    if let Some((_, status)) = report.refused {
        return refused(status);
    }
    if let Some(wait) = report.wait_seconds {
        return PluginOutcome::RateLimited { provider: plugin.into(), retry_after_secs: Some(wait), message: format!("The site asks to wait {} minutes before the next download.", wait.div_ceil(60)) };
    }
    let story = json!({ "gate": report.gate, "error": report.error, "presses": report.presses, "notes": report.notes });
    match outcome {
        PluginOutcome::NeedsUser { provider, kind, message, mut details } => {
            details.insert("browser".into(), story);
            PluginOutcome::NeedsUser { provider, kind, message, details }
        }
        PluginOutcome::NeedsCaptcha { provider, kind, page_url, site_key, reason } => {
            let why = report.gate.or(report.error).unwrap_or_default();
            PluginOutcome::NeedsCaptcha { provider, kind, page_url, site_key, reason: if why.is_empty() { reason } else { format!("{reason} (browser: {why})") } }
        }
        PluginOutcome::FallbackToPython { provider, reason } => PluginOutcome::FallbackToPython { provider, reason: format!("{reason} browser={story}") },
        other => other,
    }
}
