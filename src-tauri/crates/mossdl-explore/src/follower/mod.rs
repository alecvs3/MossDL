//! Wave 7 Rust button follower (`follow_download`) on the shared `mossdl_stealth_cdp::pool`.
//!
//! Never launches a dedicated browser per solve; acquires a lane from `SolverPool::shared()`,
//! opens an isolated `StealthContext` with route proxy + `PageGuard` (`disable_adblock` aware),
//! and enforces RAII context cleanup on every exit or cancellation path.

pub mod guards;
pub mod state;

use std::collections::BTreeMap;
use std::time::{Duration, Instant};

use mossdl_stealth_cdp::guard::{GuardConfig, PageGuard};
use mossdl_stealth_cdp::pool;
use mossdl_stealth_cdp::proxy::browser_proxy;
use mossdl_stealth_cdp::request::CancelToken;
use serde_json::{json, Value};

use crate::host_deps::{ExploreOutcome, ExploreRoute};
use crate::session::ExploreAuth;
use crate::ExploreRuntime;

use self::state::{attach_followed_parts, match_button_hint, pick_best_candidate, DomCandidate, FollowState, FollowStep};

const MAX_STEPS: usize = 6;

#[derive(Debug, Clone)]
pub struct FollowOptions {
    pub url: String,
    pub source_url: String,
    pub timeout_secs: f64,
    pub button_hint: Option<Value>,
    pub disable_adblock: bool,
    pub auth: Option<Value>,
}

impl FollowOptions {
    pub fn from_value(params: &Value) -> Result<Self, String> {
        let url = params
            .get("url")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| "Missing 'url' parameter".to_string())?
            .to_string();
        Ok(Self {
            url,
            source_url: params.get("source_url").and_then(Value::as_str).unwrap_or("").to_string(),
            timeout_secs: params.get("timeout").and_then(Value::as_f64).unwrap_or(60.0).clamp(5.0, 180.0),
            button_hint: params.get("button_hint").filter(|v| v.is_object()).cloned(),
            disable_adblock: params.get("disable_adblock").and_then(Value::as_bool).unwrap_or(false),
            auth: params.get("auth").cloned(),
        })
    }
}

pub async fn follow_download(runtime: &ExploreRuntime, opts: FollowOptions) -> ExploreOutcome {
    let route = runtime.deps.resolve_route();
    let proxy_url = match route {
        ExploreRoute::FallbackToPython { reason } => {
            return ExploreOutcome::fallback(format!("follow_route:{reason}"));
        }
        ExploreRoute::Blocked { reason } => {
            return ExploreOutcome::Handled(json!({
                "final_url": opts.url,
                "direct_url": null,
                "outcome": "route_blocked",
                "error": format!("route blocked: {reason}"),
                "hops": [],
            }));
        }
        ExploreRoute::Direct => None,
        ExploreRoute::Proxy { proxy_url, .. } => Some(proxy_url),
    };

    let pool = match pool::shared() {
        Ok(p) => p,
        Err(err) => return ExploreOutcome::fallback(format!("clearcote_pool_unavailable:{err}")),
    };

    let cancel = CancelToken::default();
    let pooled = match pool.acquire_browser(&cancel, None).await {
        Ok(b) => b,
        Err(err) => return ExploreOutcome::fallback(format!("clearcote_browser_unavailable:{err}")),
    };

    let (proxy_server, proxy_auth) = match browser_proxy(proxy_url.as_deref()) {
        Ok(Some(bp)) => (Some(bp.server), bp.auth),
        Ok(None) => (None, None),
        Err(e) => return ExploreOutcome::fallback(format!("invalid_proxy:{e}")),
    };

    let ctx = match pooled.browser.new_context(proxy_server.as_deref()).await {
        Ok(c) => c,
        Err(e) => return ExploreOutcome::fallback(format!("context_init:{e}")),
    };

    let res = run_follow_in_context(runtime, &ctx, &opts, proxy_auth).await;
    let _ = ctx.close().await;
    match res {
        Ok(val) => ExploreOutcome::Handled(attach_followed_parts(val)),
        Err(reason) => ExploreOutcome::fallback(reason),
    }
}

async fn run_follow_in_context(
    runtime: &ExploreRuntime,
    ctx: &mossdl_stealth_cdp::StealthContext,
    opts: &FollowOptions,
    proxy_auth: Option<mossdl_stealth_cdp::ProxyAuth>,
) -> Result<Value, String> {
    let deadline = Instant::now() + Duration::from_secs_f64(opts.timeout_secs);
    let page = ctx.new_page(1280, 720).await?;

    // Inject saved/cleared cookies into this isolated context (never written to disk).
    let auth = ExploreAuth::resolve(&opts.url, opts.auth.as_ref(), runtime.deps.as_ref());
    let mut initial_cookies: BTreeMap<String, String> = auth.parse_cookies();
    if let Some(clearance) = runtime.session.get_clearance(&opts.url) {
        for (k, v) in clearance.cookies {
            initial_cookies.entry(k).or_insert(v);
        }
    }
    if let Some(visit) = runtime.session.visit_for(&opts.url) {
        for (k, v) in visit.cookies_for(&opts.url) {
            initial_cookies.entry(k).or_insert(v);
        }
    }
    if !initial_cookies.is_empty() {
        let cdp_cookies: Vec<Value> = initial_cookies
            .iter()
            .map(|(name, value)| json!({ "name": name, "value": value, "url": opts.url }))
            .collect();
        let _ = ctx.set_cookies(cdp_cookies).await;
    }

    let guard = PageGuard::start(
        page.transport(),
        page.target_id(),
        page.session_id(),
        ctx.id(),
        GuardConfig {
            page_url: opts.url.clone(),
            allowed_hosts: Vec::new(),
            proxy_auth,
            gate: None,
            disable_adblock: opts.disable_adblock,
        },
    )
    .await?;

    let referer = if !opts.source_url.is_empty() && opts.source_url != opts.url {
        Some(opts.source_url.as_str())
    } else {
        None
    };
    if let Some(nav_err) = page.navigate_with_referer(&opts.url, referer).await? {
        return Ok(json!({
            "final_url": opts.url,
            "direct_url": null,
            "outcome": "navigation_error",
            "error": nav_err,
            "hops": [],
        }));
    }
    page.wait_for_link_stability(Duration::from_secs(6), Duration::from_millis(450), Duration::from_millis(150)).await;

    let mut state = FollowState::default();
    let user_agent = page.user_agent().await.unwrap_or_default();

    for step_idx in 0..MAX_STEPS {
        if Instant::now() >= deadline {
            break;
        }
        state.step = step_idx;

        // 1. Check captured downloads, JSON direct URLs, and redirects first.
        if let Some(hit) = check_captured_hit(&guard, &page, ctx, &user_agent, &state, runtime).await {
            return Ok(hit);
        }

        let current_url = page.url().await.unwrap_or_else(|_| opts.url.clone());
        let html = page.content().await.unwrap_or_default();
        let status = guard.shared.seen().status;

        if guards::is_server_refusal(status) {
            return Ok(json!({
                "final_url": current_url,
                "direct_url": null,
                "outcome": "server_refusal",
                "server_status": status,
                "error": format!("server returned HTTP {}", status.unwrap_or(0)),
                "hops": state.hops,
            }));
        }

        if let Some(provider) = runtime.deps.match_dedicated_plugin(&current_url) {
            if current_url.split('#').next() != opts.url.split('#').next() {
                return Ok(json!({
                    "final_url": current_url,
                    "direct_url": null,
                    "plugin_provider": provider,
                    "outcome": "plugin_handoff",
                    "user_agent": user_agent,
                    "hops": state.hops,
                }));
            }
        }

        if let Some(gate) = guards::detect_monetized_ad_gate(&current_url, &html) {
            state.hops.push(FollowStep {
                from_url: current_url.clone(),
                to_url: current_url.clone(),
                strategy: gate.to_string(),
                label: None,
            });
            return Ok(json!({
                "final_url": current_url,
                "direct_url": null,
                "outcome": gate,
                "gated": true,
                "gate_type": gate,
                "hops": state.hops,
            }));
        }

        if let Some(gate) = guards::detect_redirect_to_gate(&opts.url, &current_url, &html) {
            state.hops.push(FollowStep {
                from_url: current_url.clone(),
                to_url: current_url.clone(),
                strategy: "redirect_to_gate".to_string(),
                label: Some(gate.to_string()),
            });
            return Ok(json!({
                "final_url": current_url,
                "direct_url": null,
                "outcome": "redirect_to_gate",
                "gated": true,
                "gate_type": gate,
                "verification_url": current_url,
                "captcha": gate.contains("captcha") || gate.contains("verification"),
                "hops": state.hops,
            }));
        }

        if !opts.disable_adblock && guards::detect_adblock_locked(&html) {
            return Ok(json!({
                "final_url": current_url,
                "direct_url": null,
                "outcome": "adblock_locked",
                "adblock_locked": true,
                "hops": state.hops,
            }));
        }

        // Countdown wait (bounded by remaining deadline).
        if let Some(secs) = guards::detect_countdown_seconds(&html) {
            let rem = deadline.saturating_duration_since(Instant::now());
            let wait = Duration::from_secs(secs.min(35) + 1).min(rem);
            if !wait.is_zero() {
                tokio::time::sleep(wait).await;
                if let Some(hit) = check_captured_hit(&guard, &page, ctx, &user_agent, &state, runtime).await {
                    return Ok(hit);
                }
            }
        }

        // Extract interactive controls (including open shadow DOM & expanded GitHub Assets).
        let raw_cands = page.evaluate_isolated(guards::EXTRACT_CANDIDATES_JS).await.unwrap_or(Value::Null);
        let candidates: Vec<DomCandidate> = serde_json::from_value(raw_cands).unwrap_or_default();

        // If a previous click revealed a collection of >= 2 files, report `collection_revealed`.
        if step_idx > 0 {
            let col = guards::detect_collection_links(&candidates, &current_url);
            if col.len() >= 2 {
                return Ok(json!({
                    "final_url": col[0],
                    "direct_url": null,
                    "links": col,
                    "outcome": "collection_revealed",
                    "collection_revealed": true,
                    "user_agent": user_agent,
                    "hops": state.hops,
                }));
            }
        }

        state.record_visit(&current_url, &candidates);

        // Step-0 `button_hint` targeting (stop on drift rather than clicking an unrelated button).
        let chosen = if step_idx == 0 {
            if let Some(hint) = opts.button_hint.as_ref() {
                match match_button_hint(hint, &candidates) {
                    Some(c) => Some(c.clone()),
                    None => {
                        return Ok(json!({
                            "final_url": current_url,
                            "direct_url": null,
                            "outcome": "button_hint_missing",
                            "error": "hinted download control not found on page",
                            "hops": state.hops,
                        }));
                    }
                }
            } else {
                pick_best_candidate(&candidates, &state, &current_url).cloned()
            }
        } else {
            pick_best_candidate(&candidates, &state, &current_url).cloned()
        };

        let Some(target) = chosen else {
            break;
        };

        // Check terms/agree checkboxes before pressing the control.
        let _ = page.evaluate_isolated(guards::AGREE_CHECKBOX_JS).await;
        let progress_before = guard.shared.seen().progress();
        let adverts_before = guard.shared.seen().adverts_opened;
        state.mark_clicked(&target);
        let _ = page.click_point(target.x, target.y).await;

        state.hops.push(FollowStep {
            from_url: current_url.clone(),
            to_url: if !target.href.is_empty() { target.href.clone() } else { current_url.clone() },
            strategy: if step_idx == 0 && opts.button_hint.is_some() { "button_hint_click" } else { "candidate_click" }.to_string(),
            label: Some(target.text.clone()),
        });

        // Wait for either download capture, navigation/POST, or settle.
        let wait_end = Instant::now() + Duration::from_secs(4).min(deadline.saturating_duration_since(Instant::now()));
        while Instant::now() < wait_end {
            if guard.shared.seen().progress() > progress_before {
                break;
            }
            tokio::time::sleep(Duration::from_millis(120)).await;
        }
        page.wait_for_link_stability(Duration::from_secs(3), Duration::from_millis(350), Duration::from_millis(120)).await;

        // Popunder absorption retry: if click only opened an advert popup and nothing progressed, allow re-click once.
        let adverts_after = guard.shared.seen().adverts_opened;
        let progress_after = guard.shared.seen().progress();
        if adverts_after > adverts_before && progress_after == progress_before && state.popunder_retries < 2 {
            state.popunder_retries += 1;
            state.clicked.remove(&target.fingerprint());
        }
    }

    if let Some(hit) = check_captured_hit(&guard, &page, ctx, &user_agent, &state, runtime).await {
        return Ok(hit);
    }

    let final_url = page.url().await.unwrap_or_else(|_| opts.url.clone());
    Ok(json!({
        "final_url": final_url,
        "direct_url": null,
        "outcome": "no_download_found",
        "user_agent": user_agent,
        "hops": state.hops,
    }))
}

async fn check_captured_hit(
    guard: &PageGuard,
    page: &mossdl_stealth_cdp::StealthPage,
    ctx: &mossdl_stealth_cdp::StealthContext,
    user_agent: &str,
    state: &FollowState,
    runtime: &ExploreRuntime,
) -> Option<Value> {
    let (dl_url, filename, source) = {
        let seen = guard.shared.seen();
        if let Some(dl) = seen.downloads.first() {
            (dl.url.clone(), dl.suggested_filename.clone(), "browser_download")
        } else if let Some(u) = seen.json_urls.first() {
            (u.clone(), String::new(), "json_response")
        } else if let Some(u) = seen.redirects.iter().find(|r| mossdl_file_types::is_file_link(r)) {
            (u.clone(), String::new(), "redirect")
        } else {
            return None;
        }
    };
    let page_url = page.url().await.unwrap_or_default();
    let cookies = extract_context_cookies(ctx).await;
    if !cookies.is_empty() {
        runtime.session.set_clearance(&dl_url, cookies.clone(), user_agent.to_string());
    }
    Some(json!({
        "direct_url": dl_url,
        "final_url": dl_url,
        "source_page": page_url,
        "filename": if filename.is_empty() { Value::Null } else { json!(filename) },
        "source": source,
        "outcome": "download_captured",
        "user_agent": user_agent,
        "cookies": cookies,
        "headers": { "Referer": page_url, "User-Agent": user_agent },
        "hops": state.hops,
    }))
}

async fn extract_context_cookies(ctx: &mossdl_stealth_cdp::StealthContext) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    if let Ok(list) = ctx.cookies().await {
        for c in list {
            if let (Some(n), Some(v)) = (
                c.get("name").and_then(Value::as_str),
                c.get("value").and_then(Value::as_str),
            ) {
                if !n.is_empty() {
                    out.insert(n.to_string(), v.to_string());
                }
            }
        }
    }
    out
}
