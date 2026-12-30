//! One solve: open the page, pass its check, sit out its countdown, press through to the file. Ports
//! `BrowserSolverDaemon._async_execute_solve`, and presses more than two steps.

use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::browser::{StealthBrowser, StealthContext};
use crate::challenge::{press_check, Check};
use crate::guard::{GuardConfig, PageGuard};
use crate::links::{host_of, is_direct_file_url, reject_reason, same_site};
use crate::page::StealthPage;
use crate::proxy::browser_proxy;
use crate::request::{SolveRequest, SolveResult, SolvedTimer};
use crate::solve_step::{is_interstitial, may_press, Countdown, PageState, Presses};
use crate::timer;
use crate::transport::BROWSER_GONE;

pub const CANCELLED: &str = "cancelled";
pub const ROUTE_DOWN: &str = "route_down";
const TICK: Duration = Duration::from_millis(300);
/// The longest countdown that is sat out. Longer ones are reported.
const LONGEST_WAIT: u64 = 120;
/// How long a page may do nothing, with nothing left to press.
const IDLE: Duration = Duration::from_secs(6);
/// How long a switched-off button may stay so without a countdown.
/// Ranks below this belong to controls the provider named.
const NAMED: u32 = 50;
const LOOK: Duration = Duration::from_secs(5);
/// Looks in a row that may fail before the page counts as frozen.
const BLIND_LOOKS: u32 = 4;
const PER_PAGE: Duration = Duration::from_secs(30);
const LONGEST_SOLVE: Duration = Duration::from_secs(180);
const HELD_BACK: Duration = Duration::from_secs(12);
const PAGE_STATE: &str = include_str!("page_state.js");
const AGREE: &str = include_str!("agree.js");

/// Opens a private cookie jar on the request's route and always closes it.
pub(crate) async fn run(browser: &StealthBrowser, engine: &str, req: &SolveRequest) -> Result<SolveResult, String> {
    let proxy = browser_proxy(req.proxy.as_deref())?;
    if let Some(gate) = &req.gate {
        if !gate.is_open().await {
            return Err(ROUTE_DOWN.into());
        }
    }
    req.notify("browser_context", json!({ "engine": engine }));
    let context = browser.new_context(proxy.as_ref().map(|p| p.server.as_str())).await?;
    let result = tokio::select! {
        result = in_context(&context, browser, engine, req, proxy.and_then(|p| p.auth)) => result,
        () = req.cancel.cancelled() => Err(CANCELLED.to_owned()),
    };
    // Closes its tabs as well.
    if let Err(e) = context.close().await {
        if result.is_ok() && e != BROWSER_GONE {
            eprintln!("[STEALTH_CONTEXT_LEFT_OPEN] {e}");
        }
    }
    result
}

async fn in_context(context: &StealthContext, browser: &StealthBrowser, engine: &str, req: &SolveRequest, auth: Option<crate::intercept::ProxyAuth>) -> Result<SolveResult, String> {
    let started = Instant::now();
    let host = host_of(&req.url);
    if !req.cookies.is_empty() {
        let secure = req.url.starts_with("https");
        let jar = req.cookies.iter().map(|(k, v)| json!({ "name": k, "value": v, "domain": host, "path": "/", "secure": secure })).collect();
        context.set_cookies(jar).await?;
    }
    let page = context.new_page(1280, 720).await?;
    let config = GuardConfig { page_url: req.url.clone(), allowed_hosts: req.allowed_hosts.clone(), proxy_auth: auth, gate: req.gate.clone(), disable_adblock: false };
    let guard = PageGuard::start(browser.transport(), page.target_id(), page.session_id(), context.id(), config).await?;
    if !req.extra_headers.is_empty() {
        page.set_extra_http_headers(req.extra_headers.clone().into_iter().collect()).await?;
    }
    req.notify("navigating", json!({ "engine": engine }));
    let mut solve = Solve { req, page: &page, guard: &guard, result: SolveResult { engine: engine.into(), ..SolveResult::default() }, direct: None };
    solve.open(&req.url, req.timeout).await?;
    req.notify("browser_check", json!({ "engine": engine }));
    let state = solve.work().await?;
    solve.finish(context, state, started).await
}

pub(crate) struct Solve<'a> {
    pub(crate) req: &'a SolveRequest,
    pub(crate) page: &'a StealthPage,
    pub(crate) guard: &'a PageGuard,
    pub(crate) result: SolveResult,
    pub(crate) direct: Option<(String, &'static str)>,
}

impl Solve<'_> {
    /// Navigate and wait for the document. An address that is the file itself aborts the navigation and is found.
    async fn open(&mut self, url: &str, timeout: Duration) -> Result<(), String> {
        let documents = self.guard.shared.seen().documents;
        let answer = self.page.navigate(url).await?;
        let until = Instant::now() + timeout.clamp(Duration::from_secs(5), Duration::from_secs(45));
        loop {
            self.check_alive().await?;
            {
                let seen = self.guard.shared.seen();
                if !seen.downloads.is_empty() || (seen.documents > documents && seen.dom_ready) {
                    return Ok(());
                }
            }
            if let (Some(error), true) = (&answer, Instant::now() + timeout > until + Duration::from_secs(1)) {
                return Err(format!("navigation failed: {error}"));
            }
            if Instant::now() >= until {
                // A page that streams for ever is still worth a look.
                return if self.guard.shared.seen().documents > documents { Ok(()) } else { Err("navigation timed out".into()) };
            }
            self.pause(Duration::from_millis(100)).await;
        }
    }

    async fn check_alive(&self) -> Result<(), String> {
        if let Some(gate) = &self.req.gate {
            if !gate.is_open().await {
                return Err(ROUTE_DOWN.into());
            }
        }
        let seen = self.guard.shared.seen();
        if seen.route_down {
            return Err(ROUTE_DOWN.into());
        }
        if seen.crashed {
            return Err(BROWSER_GONE.into());
        }
        Ok(())
    }

    /// Sleep, but wake up for news from the page.
    async fn pause(&self, time: Duration) {
        let _ = tokio::time::timeout(time, self.guard.shared.changed.notified()).await;
    }

    async fn look(&self, presses: &Presses) -> Option<PageState> {
        let arg = |v: &Option<String>| serde_json::to_string(v).unwrap_or_else(|_| "null".into());
        let script = format!("{}({}, {})", PAGE_STATE.trim_end(), arg(&self.req.click_selector), arg(&self.req.link_pattern));
        // Fails while the page is being replaced; the next look sees the new one.
        let mut state: PageState = serde_json::from_value(tokio::time::timeout(LOOK, self.page.evaluate_isolated(&script)).await.ok()?.ok()?).ok()?;
        // A link to another site is an advert, however much it says "Download".
        if let Some(c) = state.controls.iter().find(|c| c.rank < NAMED && c.visible && c.href.starts_with("http") && presses.changed(c)) {
            // The site's own button got its address by being pressed.
            state.link.get_or_insert(c.href.clone());
        }
        state.site_wait = state.controls.iter().filter_map(|c| timer::from_label(&c.text)).map(|t| t.seconds).max().unwrap_or(state.site_wait);
        state.controls.retain(|c| timer::from_label(&c.text).is_none());
        state.controls.retain(|c| {
            let foreign = c.href.starts_with("http") && !self.guard.shared.trusts(&host_of(&c.href)) && !is_direct_file_url(&c.href);
            if foreign {
                self.guard.shared.seen().note(format!("not a control: link to {}", host_of(&c.href)));
            }
            !foreign
        });
        Some(state)
    }

    fn found(&mut self) -> bool {
        if self.direct.is_none() {
            let seen = self.guard.shared.seen();
            if let Some(d) = seen.downloads.first() {
                self.result.filename = Some(d.suggested_filename.clone()).filter(|n| !n.is_empty());
                self.direct = Some((d.url.clone(), "download"));
            } else if let Some(url) = seen.json_urls.first() {
                self.direct = Some((url.clone(), "answer"));
            }
        }
        self.direct.is_some()
    }

    fn end(&mut self, gate: &str) {
        self.result.gate = Some(gate.to_owned());
    }

    async fn work(&mut self) -> Result<PageState, String> {
        let begun = Instant::now();
        let limit = self.req.limit.unwrap_or(LONGEST_SOLVE);
        let mut deadline = begun + self.req.timeout.min(limit);
        let (mut state, mut countdown) = (PageState::default(), None::<Countdown>);
        let (mut presses, mut document, mut progress, mut sig) = (Presses::default(), u32::MAX, 0, String::new());
        let (mut quiet_since, mut check_since) = (begun, None::<Instant>);
        let (mut check_pressed_at, mut token_at, mut said) = (None::<Instant>, None::<Instant>, None::<u64>);
        let (mut was_interstitial, mut agreed, mut follows, mut popups) = (false, false, 0, 0);

        let (mut second_try, mut read_wait) = (false, false);
        let (mut blind, mut blind_since) = (0, Instant::now());
        loop {
            self.check_alive().await?;
            if self.found() {
                self.req.notify("primed", json!({}));
                return Ok(state);
            }
            let now = Instant::now();
            if now >= deadline {
                self.end("timeout");
                return Ok(state);
            }
            let Some(seen_now) = self.look(&presses).await else {
                blind += 1;
                if blind >= BLIND_LOOKS && blind_since.elapsed() >= LOOK * 3 {
                    return Err("the page stopped answering".into());
                }
                self.pause(TICK).await;
                continue;
            };
            (blind, blind_since) = (0, Instant::now());
            state = seen_now;

            // What happened since the last look.
            let (doc, made_progress, popups_closed, popup_page, server) = {
                let seen = self.guard.shared.seen();
                (seen.documents, seen.progress(), seen.adverts_opened, seen.popup_pages.get(follows).cloned(), (!seen.challenged).then_some(seen.status).flatten())
            };
            if doc != document {
                (document, countdown, said, agreed, check_since, read_wait) = (doc, None, None, false, None, false);
                // Every step gets time of its own, within reason.
                deadline = deadline.max(now + PER_PAGE).min(begun + limit);
                quiet_since = now;
                presses.on_document(doc);
                if self.req.click_selector.is_some() && !is_interstitial(&state.title) {
                    let html = self.page.content().await.unwrap_or_default();
                    countdown = timer::from_html(&html).map(|t| Countdown::from_timer(t, now));
                }
            }
            if made_progress != progress {
                (progress, quiet_since) = (made_progress, now);
                presses.last_worked();
            }
            if state.sig != sig {
                (sig, quiet_since) = (state.sig.clone(), now);
            }
            if popups_closed != popups {
                popups = popups_closed;
                presses.last_was_advert(now);
            }
            if let Some(url) = popup_page.filter(|_| follows < 2) {
                follows += 1; // the next step opened in its own tab; take it in this one
                self.guard.shared.seen().note(format!("followed a tab to {}", host_of(&url)));
                self.open(&url, self.req.timeout).await?;
                continue;
            }

            let interstitial = is_interstitial(&state.title);
            was_interstitial |= interstitial;
            if let Some(status) = server.filter(|s| (500..600).contains(s) && !interstitial && !state.widget) {
                self.result.server_status = Some(status);
                self.end("site_down");
                return Ok(state);
            }
            // The site sent the tab on to its file server, and that said no.
            if let Some(status) = server.filter(|s| (400..500).contains(s) && presses.total > 0 && !interstitial && !state.widget && !same_site(&host_of(&state.url), &host_of(&self.req.url)) && state.controls.is_empty()) {
                self.guard.shared.seen().note(format!("{} answered {status}", host_of(&state.url)));
                self.result.refused_status = Some(status);
                self.end("file_refused");
                return Ok(state);
            }
            if let Some(link) = state.link.clone() {
                match reject_reason(&self.req.url, &link).or_else(|| reject_reason(&state.url, &link)) {
                    None => {
                        self.direct = Some((link, "page"));
                        continue;
                    }
                    Some(reason) => self.guard.shared.seen().note(format!("page's link refused: {reason} ({})", host_of(&link))),
                }
            }

            // The check.
            if let Some(token) = state.token.clone() {
                if self.result.turnstile_token.as_ref() != Some(&token) {
                    self.result.turnstile_token = Some(token);
                    (token_at, quiet_since) = (Some(now), now);
                    self.req.notify("turnstile_solved", json!({}));
                }
                if self.req.token_only {
                    return Ok(state);
                }
            }
            if (state.widget || interstitial) && state.token.is_none() {
                let since = *check_since.get_or_insert_with(|| {
                    self.req.notify("turnstile_detected", json!({}));
                    now
                });
                quiet_since = now;
                let rested = check_pressed_at.is_none_or(|at| now.duration_since(at) >= Duration::from_millis(3500));
                if self.req.solve_turnstile && rested && now.duration_since(since) >= Duration::from_millis(700) {
                    let patient = now.duration_since(check_pressed_at.unwrap_or(since)) >= Duration::from_secs(6);
                    match press_check(self.page, &self.guard.shared, patient).await {
                        Ok(Check::Pressed) => (check_pressed_at, self.result.turnstile_clicked) = (Some(Instant::now()), true),
                        Ok(_) => {}
                        Err(e) if e == BROWSER_GONE => return Err(e),
                        Err(e) => self.guard.shared.seen().note(format!("check not readable: {e}")),
                    }
                }
                self.pause(TICK).await;
                continue;
            }

            if self.req.click_selector.is_none() {
                let settled = state.ready == "complete" && now.duration_since(quiet_since) >= self.req.settle.min(Duration::from_secs(5));
                let answered = token_at.is_none_or(|at| now.duration_since(at) >= Duration::from_millis(3500));
                if settled && answered && !state.title.to_lowercase().starts_with("loading ") {
                    return Ok(state);
                }
                self.pause(TICK).await;
                continue;
            }

            if state.site_wait > LONGEST_WAIT {
                self.result.timer = Some(SolvedTimer { seconds: state.site_wait, remaining: state.site_wait, source: "site_wait".into() });
                self.end("site_wait");
                return Ok(state);
            }

            // The countdown. The page's own display is better than anything found in the markup.
            if let Some(shown) = &state.timer {
                match &mut countdown {
                    Some(c) if c.strong && shown.seconds <= c.initial => c.observe(shown.seconds),
                    _ => countdown = Some(Countdown::new(shown.seconds, shown.source.clone(), true, now)),
                }
            }
            let mut remaining = countdown.as_ref().map(|c| c.remaining(now));
            if remaining.unwrap_or(0) == 0 {
                if let Some(wait) = timer::from_visible_text(&state.text).filter(|w| w.seconds > LONGEST_WAIT || !read_wait) {
                    if !state.controls.iter().any(|c| may_press(&state, None, false, c).is_ok()) {
                        // A short one once per page: the same words may be a rule that stays on it.
                        read_wait = true;
                        countdown = Some(Countdown::from_timer(wait, now));
                        remaining = countdown.as_ref().map(|c| c.remaining(now));
                    }
                }
            }
            if let (Some(c), Some(left)) = (&countdown, remaining) {
                self.result.timer = Some(SolvedTimer { seconds: c.initial, remaining: left, source: c.source.clone() });
                if c.strong && left > LONGEST_WAIT {
                    self.end("site_wait");
                    return Ok(state);
                }
                if c.strong && left > 0 {
                    quiet_since = now;
                    deadline = deadline.max(now + Duration::from_secs(left + 20)).min(begun + limit);
                    if now + Duration::from_secs(left) > begun + limit {
                        self.end("longer_than_allowed");
                        return Ok(state);
                    }
                }
                if c.strong && said != Some(left) {
                    said = Some(left);
                    self.req.notify("countdown", json!({ "countdown_seconds": left }));
                }
            }

            // The next step.
            let strong = countdown.as_ref().is_some_and(|c| c.strong);
            let next = state.controls.iter().find(|c| may_press(&state, remaining, strong, c).is_ok() && presses.allows(&c.key(), now)).cloned();
            if let Some(control) = next.filter(|_| !presses.waiting(now)) {
                presses.made(control.key(), now);
                self.press(&control, presses.total).await?;
                self.pause(Duration::from_millis(600)).await;
                continue;
            }
            let held = state.controls.iter().any(|c| c.visible && c.disabled);
            if held && !agreed && now.duration_since(quiet_since) >= Duration::from_millis(1500) {
                agreed = true;
                if let Ok(Value::String(label)) = self.page.evaluate_isolated(AGREE).await {
                    self.guard.shared.seen().note(format!("ticked: {label}"));
                    continue;
                }
            }
            if let Some(kind) = state.other_captcha.clone() {
                if now.duration_since(quiet_since) >= Duration::from_secs(2) {
                    self.end(&kind);
                    return Ok(state);
                }
            } else if now.duration_since(quiet_since) >= if held || state.busy { HELD_BACK } else { IDLE } && !presses.waiting(now) {
                // The press may have gone to an advert, or to a script that was not ready.
                if !second_try && !held && presses.total > 0 && state.controls.iter().any(|c| may_press(&state, remaining, strong, c).is_ok()) {
                    second_try = true;
                    presses.forget();
                    self.guard.shared.seen().note("nothing came of the press; trying once more".into());
                    continue;
                }
                let gate = if held { "button_held_back" } else if presses.total > 0 { "no_file_after_press" } else if was_interstitial { "nothing_after_check" } else { "nothing_to_press" };
                self.end(gate);
                return Ok(state);
            }
            self.pause(TICK).await;
        }
    }
}
