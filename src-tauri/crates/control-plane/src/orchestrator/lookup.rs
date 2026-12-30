//! Step 6B resolve-and-handback: the address behind a page, on the download's own route.
//!
//! Native `mossdl-plugins` first (no Python wake), then Python's `resolve_task_for_rust`.
//! Signed URLs, cookies and headers stay in memory (ORCH-G2), never in SQLite.

use crate::control_plane::direct_transfer::link::{show_steps, FIND_LIMIT};
use crate::control_plane::direct_transfer::{browser_hooks, ResolvedRoute, Stop};
use crate::control_plane::plugin_intake::{try_resolve_for_orchestrator, NativeResolveOutcome};
use crate::orchestrator::db_actor::AcquiredLease;
use crate::orchestrator::link_cache::EphemeralResolvedLink;
use crate::orchestrator::route_gate::End;
use crate::orchestrator::runner::RunnerContext;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::{Arc, Mutex};
use std::time::Instant;

pub(super) enum Looked {
    Found(EphemeralResolvedLink),
    End(End),
}

fn text_map(value: &Value) -> HashMap<String, String> {
    value
        .as_object()
        .map(|m| m.iter().filter_map(|(k, v)| v.as_str().map(|s| (k.clone(), s.to_string()))).collect())
        .unwrap_or_default()
}

/// Look the address up, or stop waiting for it as soon as the user pauses or cancels.
pub(super) fn look_up(ctx: &Arc<RunnerContext>, task_id: &str, lease: &AcquiredLease, route: &ResolvedRoute, stop: &Arc<Stop>) -> Looked {
    // A plugin or the engine in the middle of a web request cannot be interrupted, so it gets its own
    // thread. An answer that comes after a pause is still cached for Resume.
    let answer: Arc<Mutex<Option<Looked>>> = Arc::default();
    {
        let (ctx, task_id, lease, route) = (Arc::clone(ctx), task_id.to_owned(), lease.clone(), route.clone());
        let (answer, stop) = (Arc::clone(&answer), Arc::clone(stop));
        std::thread::spawn(move || {
            let looked = catch_unwind(AssertUnwindSafe(|| find(&ctx, &task_id, &lease, &route, &stop)))
                .unwrap_or_else(|_| Looked::End(End::Failed("The link lookup stopped unexpectedly".into())));
            *answer.lock().unwrap_or_else(|p| p.into_inner()) = Some(looked);
            // Taken so that the waiting side is either before its check or already asleep.
            drop(stop.asked.lock());
            stop.changed.notify_all();
        });
    }
    let asked = stop.asked.lock().unwrap_or_else(|p| p.into_inner());
    let asked = stop.changed
        .wait_while(asked, |asked| asked.is_none() && answer.lock().unwrap_or_else(|p| p.into_inner()).is_none())
        .unwrap_or_else(|p| p.into_inner());
    if asked.is_some() {
        return Looked::End(End::Stopped);
    }
    let looked = answer.lock().unwrap_or_else(|p| p.into_inner()).take();
    looked.unwrap_or(Looked::End(End::Stopped))
}

fn find(ctx: &RunnerContext, task_id: &str, lease: &AcquiredLease, route: &ResolvedRoute, stop: &Stop) -> Looked {
    if let Some(hit) = ctx.link_cache.get(task_id, &route.profile_id) {
        return Looked::Found(hit);
    }
    let store = ctx.db.store();
    if let Err(e) = store.link_stage(task_id, lease.attempt_count, "resolving_metadata", &json!({})) {
        return Looked::End(End::Failed(e));
    }
    let show = show_steps(store, task_id, lease.attempt_count);
    let mut hooks = browser_hooks(route, &ctx.vpn.up, ctx.dev_log.clone(), Some(show));
    hooks.limit = Some(FIND_LIMIT);
    hooks.cancel = stop.browser.clone();
    let reason = match try_resolve_for_orchestrator(
        ctx.db.store(),
        task_id,
        &lease.source_url,
        route.proxy_url.as_deref(),
        &route.profile_id,
        hooks,
    ) {
        NativeResolveOutcome::Resolved(entry) => {
            ctx.link_cache.put(task_id, &route.profile_id, entry.clone());
            return Looked::Found(entry);
        }
        NativeResolveOutcome::Failed(message) => return Looked::End(End::Failed(message)),
        NativeResolveOutcome::FallbackToPython(reason) => reason,
    };
    if let Some(sink) = &ctx.dev_log {
        sink.record(
            "INFO",
            "control_plane",
            "orch:resolve",
            &format!("[ORCH_PLUGIN_FALLBACK] Deferring resolution to Python ({reason})"),
            None,
            Some(task_id.to_owned()),
            None,
            Some(json!({ "provider": lease.provider, "reason": reason })),
            None,
        );
    }
    // Not after a pause or cancel: the caller ends the run.
    let asked = stop.asked.lock().unwrap_or_else(|p| p.into_inner()).is_some();
    if asked {
        return Looked::End(End::Stopped);
    }
    // Never the page itself: it would be saved under the file's name.
    let Some(engine_call) = ctx.engine_caller.get() else {
        return Looked::End(End::HandOver(reason));
    };
    let request = json!({ "id": task_id, "url": lease.source_url, "route_profile_id": route.profile_id });
    let reply = match engine_call("resolve_task_for_rust", request) {
        Ok(reply) => reply,
        Err(err) => return Looked::End(End::Failed(err)),
    };
    let message = |fallback: &str| reply["message"].as_str().unwrap_or(fallback).to_owned();
    match reply["outcome"].as_str().unwrap_or("") {
        "resolved" => {
            if reply["hand_back_to_python"].as_bool().unwrap_or(false) {
                return Looked::End(End::HandOver("multi-item or media transfer".into()));
            }
            let first = &reply["items"][0];
            let direct_url = first["direct_url"].as_str().unwrap_or("").to_string();
            let provider = reply["provider"].as_str().unwrap_or(&lease.provider).to_string();
            if direct_url.is_empty() {
                return Looked::End(End::HandOver("the lookup found no address for the file".into()));
            }
            if direct_url == lease.source_url && provider != "generic" {
                return Looked::End(End::HandOver("the lookup answered with the page itself".into()));
            }
            let entry = EphemeralResolvedLink {
                direct_url,
                filename: first["relative_path"]
                    .as_str()
                    .or_else(|| first["display_name"].as_str())
                    .unwrap_or("")
                    .to_string(),
                size: first["size"].as_u64(),
                accept_ranges: first["accept_ranges"].as_bool().unwrap_or(true),
                headers: text_map(&first["headers"]),
                cookies: text_map(&first["cookies"]),
                provider,
                checksum: first["checksum"].as_str().filter(|sum| !sum.is_empty()).map(String::from),
                cached_at: Instant::now(),
            };
            ctx.link_cache.put(task_id, &route.profile_id, entry.clone());
            Looked::Found(entry)
        }
        "held" => Looked::End(End::Held(message("The route is not available"))),
        "needs_user" => Looked::End(End::NeedsUser(message("User action required"))),
        "retry_later" => Looked::End(End::RetryLater(
            message("Host rate-limited resolution"),
            reply["retry_after_seconds"].as_f64(),
        )),
        _ => Looked::End(End::Failed(message("Resolution failed"))),
    }
}
