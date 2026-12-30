//! Which way an orchestrated download may go, and how it ends when that way is closed.
//!
//! The rules are the native path's (`direct_route.rs`): a proxy is never replaced by a direct socket,
//! a VPN app that is off only when `routes.allowDirectFallback` is on, and what Rust cannot serve goes
//! to the Python engine.

use crate::control_plane::direct_transfer::{
    may_go_direct, off_reason, resolve_route_unthrottled, verify_system_vpn_egress, ResolvedRoute,
    RouteCheck, Stop,
};
use crate::orchestrator::db_actor::AcquiredLease;
use crate::orchestrator::runner::{core_request_with_bw, now_ms, RunnerContext};
use mossdl_scheduler_core::LocalFaultKind;
use serde_json::{json, Value};

/// How a run ends without (or instead of) a transfer. A pause or cancel the user asked for wins.
pub(super) enum End {
    /// The user paused or cancelled; `finish` reads which.
    Stopped,
    /// Only the Python engine can do this; why.
    HandOver(String),
    Failed(String),
    /// Waits until the user acts, with the reason shown.
    Held(String),
    NeedsUser(String),
    /// The host asked to come back later, perhaps after so many seconds.
    RetryLater(String, Option<f64>),
}

impl End {
    pub(super) fn vpn_off(route: &ResolvedRoute) -> Self {
        Self::Held(off_reason(&route.vpn_name))
    }
}

pub(super) enum Gate {
    Go(ResolvedRoute),
    End(End),
}

pub(super) fn log(ctx: &RunnerContext, level: &str, message: &str, task_id: &str, context: Value) {
    if let Some(sink) = &ctx.dev_log {
        sink.record(level, "control_plane", "orch:route", message, None, Some(task_id.to_owned()), None, Some(context), None);
    }
}

/// The route the download may use right now, leak-checked when it is a VPN.
pub(super) fn admit(ctx: &RunnerContext, settings: &Value, task_id: &str, requested: Option<&str>) -> Gate {
    let profile_id = requested
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .or_else(|| settings["routes"]["activeLocation"].as_str().filter(|s| !s.is_empty()))
        .unwrap_or("direct");
    let failed = |why: String| Gate::End(End::Failed(why));
    let held = |reason: String, detail: &str| {
        log(ctx, "WARN", "[VPN_OFF_HELD] Not started: the VPN may not be replaced by the normal connection",
            task_id, json!({ "route_id": profile_id, "message": reason, "reason": detail }));
        Gate::End(End::Held(reason))
    };
    let store = ctx.db.store();
    match store.get_route_profile(profile_id) {
        Err(e) => return failed(e),
        Ok(None) => return failed(format!("Route profile '{profile_id}' not found")),
        Ok(Some(profile)) if profile["kind"].as_str().is_none() => {
            return failed(format!("Route profile '{profile_id}' is missing kind"));
        }
        Ok(Some(_)) => {}
    }
    let route = match resolve_route_unthrottled(store, settings, Some(profile_id), &ctx.vpn) {
        Ok(RouteCheck::Ready(route)) => route,
        Ok(RouteCheck::Fallback(why)) => return Gate::End(End::HandOver(why.to_owned())),
        Ok(RouteCheck::Blocked(why)) | Err(why) => return failed(why),
        Ok(RouteCheck::Held { reason, detail }) => return held(reason, &detail),
    };
    let check = verify_system_vpn_egress(&route, |method, params| {
        core_request_with_bw(&ctx.session, &ctx.core_path, ctx.dev_log.clone(), &ctx.limits, method, params)
    });
    if let Err(problem) = check {
        if !may_go_direct(settings) {
            return held(problem, "leak check");
        }
        log(ctx, "WARN", "[VPN_CHECK_FAILED] Starting anyway: the normal connection is allowed",
            task_id, json!({ "route_id": route.profile_id, "vpn": route.vpn_name, "reason": problem }));
    }
    Gate::Go(route)
}

/// The VPN went away and the setting does not allow going on without it.
pub(super) fn vpn_lost(ctx: &RunnerContext, settings: &Value, route: &ResolvedRoute) -> bool {
    if route.kind != "system_vpn" || (ctx.vpn.up)(&route.profile_id) {
        return false;
    }
    let now = ctx.db.store().get_settings();
    !may_go_direct(now.as_ref().unwrap_or(settings))
}

/// False once the download was paused, canceled or deleted behind this run.
pub(super) fn still_leased(ctx: &RunnerContext, task_id: &str, lease: &AcquiredLease) -> bool {
    ctx.db
        .store()
        .get_task(task_id)
        .is_ok_and(|task| task.is_some_and(|task| task["lease_id"] == lease.lease_id.as_str()))
}

fn asked(stop: &Stop) -> Option<&'static str> {
    stop.asked
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .as_deref()
        .map(|method| if method == "cancel" { "canceled" } else { "paused" })
}

/// Give up the lease. All writes are fenced by it, so a deleted or already stopped task is left alone.
pub(super) fn finish(
    ctx: &RunnerContext,
    task_id: &str,
    lease: &AcquiredLease,
    host: &str,
    route_id: &str,
    stop: &Stop,
    end: End,
) {
    let write = |state: &str, error: Option<&str>, paused: Option<&str>, retry: bool| {
        ctx.db
            .complete_or_fail(task_id, &lease.lease_id, state, None, None, error, paused, retry, None)
            .unwrap_or_else(|e| {
                log(ctx, "ERROR", "[ORCH_END_NOT_SAVED] The download's state could not be saved", task_id, json!({ "error": e }));
                false
            })
    };
    let fault = |kind| {
        if let Ok(mut engine) = ctx.engine.lock() {
            engine.record_local_fault(host, route_id, kind);
        }
    };
    if let Some(state) = asked(stop) {
        fault(if state == "canceled" { LocalFaultKind::CanceledByUser } else { LocalFaultKind::PausedByUser });
        write(state, None, (state == "paused").then_some("Paused by user"), false);
        return;
    }
    match end {
        End::Stopped => {}
        End::Failed(why) => {
            write("failed", Some(&why), None, false);
        }
        End::Held(why) => {
            fault(LocalFaultKind::VpnDisconnected);
            write("paused", Some(&why), Some(&why), false);
        }
        End::NeedsUser(why) => {
            fault(LocalFaultKind::NeedsUser);
            write("needs_user", Some(&why), Some(&why), false);
        }
        End::RetryLater(why, after) => {
            let now = now_ms();
            let delay_ms = match ctx.engine.lock() {
                Ok(mut engine) => engine.record_host_refusal(host, route_id, now, after, 0.25),
                Err(_) => 5_000,
            };
            if let Ok(mut retries) = ctx.retries.lock() {
                retries.not_before_ms.insert(task_id.to_owned(), now.saturating_add(delay_ms));
            }
            write("queued", Some(&why), None, true);
        }
        End::HandOver(why) => hand_over(ctx, task_id, lease, stop, &why),
    }
}

/// Give the download to the Python engine, which runs it to its end.
fn hand_over(ctx: &RunnerContext, task_id: &str, lease: &AcquiredLease, stop: &Stop, why: &str) {
    let pause = |message: &str| {
        if let Err(e) = ctx.db.pause_or_cancel(task_id, "paused", Some(message)) {
            log(ctx, "ERROR", "[ORCH_END_NOT_SAVED] The download's state could not be saved", task_id, json!({ "error": e }));
        }
    };
    let release = |error: Option<&str>, reason: &str| {
        ctx.db
            .complete_or_fail(task_id, &lease.lease_id, "paused", None, None, error, Some(reason), false, None)
            .unwrap_or_else(|e| {
                log(ctx, "ERROR", "[ORCH_END_NOT_SAVED] The download's state could not be saved", task_id, json!({ "error": e }));
                false
            })
    };
    let Some(engine) = ctx.engine_caller.get() else {
        let message = format!("This download needs the Python engine, which is not available ({why})");
        log(ctx, "WARN", "[ORCH_NO_ENGINE] The download waits: only the Python engine can do it", task_id, json!({ "reason": why }));
        release(Some(&message), &message);
        return;
    };
    // Listed before the lease is given up, so the pump never takes back what the engine is starting.
    ctx.engine_runs.asked(task_id);
    if !release(None, "Handing the download to the Python engine") {
        // It was paused, canceled or removed in the meantime.
        ctx.engine_runs.remove(task_id);
        return;
    }
    log(ctx, "INFO", "[ORCH_TO_ENGINE] The Python engine takes this download", task_id, json!({ "reason": why }));
    // The route goes along: a task without one of its own must not turn direct.
    let settings = ctx.db.store().get_settings().unwrap_or_default();
    let route = lease.route_profile_id.as_deref()
        .or_else(|| settings["routes"]["activeLocation"].as_str());
    let request = json!({ "id": task_id, "_rust_handed_off": true, "route_profile_id": route });
    let refused = match engine("download_task", request) {
        Err(e) => Some(e),
        Ok(task) => task["state"].as_str()
            .filter(|state| matches!(*state, "paused" | "failed" | "canceled"))
            .map(|state| format!("the download is still {state}")),
    };
    if let Some(e) = refused {
        ctx.engine_runs.remove(task_id);
        log(ctx, "ERROR", "[ORCH_ENGINE_REFUSED] The Python engine did not take the download", task_id, json!({ "error": e }));
        pause("The Python engine did not take this download. Press Resume to try again");
        return;
    }
    ctx.engine_runs.taken(task_id);
    // From here on a pause or cancel goes to the engine; one that came before is passed on.
    ctx.active.lock().unwrap_or_else(|p| p.into_inner()).remove(task_id);
    if let Some(state) = asked(stop) {
        let method = if state == "canceled" { "cancel_task" } else { "pause_task" };
        if let Err(e) = engine(method, json!({ "id": task_id, "_rust_handed_off": true })) {
            log(ctx, "ERROR", "[ORCH_ENGINE_STOP] The engine did not stop the download", task_id, json!({ "error": e }));
        }
    }
}
