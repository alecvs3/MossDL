//! What a found address means for its download: the name and size in the list, and a new address when it ends.
//! The rules are the native path's (`direct_link.rs`).

use crate::control_plane::direct_transfer::direct_names as names;
use crate::control_plane::direct_transfer::link::{wanted_name, MOST_FINDS};
use crate::control_plane::direct_url::DirectProbeMeta;
use crate::orchestrator::db_actor::AcquiredLease;
use crate::orchestrator::link_cache::EphemeralResolvedLink;
use crate::orchestrator::route_gate::{log, still_leased, End};
use crate::orchestrator::runner::RunnerContext;
use serde_json::json;
use std::path::Path;

/// A list of media pieces: the engine's media tools make one film of it.
pub(super) fn is_playlist(name: &str, url: &str) -> bool {
    names::is_playlist(name) || names::is_playlist(url.split(['?', '#']).next().unwrap_or_default())
}

/// The page itself is wanted, under a name such as "My page.html". Without its ending the page would pass for an error.
fn saved_page<'a>(lease: &'a AcquiredLease, link: &EphemeralResolvedLink) -> Option<&'a str> {
    let asked = lease.display_name.as_deref()?;
    let lower = asked.to_ascii_lowercase();
    let page = link.provider == "generic" && link.direct_url == lease.source_url && [".html", ".htm", ".xhtml"].iter().any(|end| lower.ends_with(end));
    (page && mossdl_file_types::name_category(&link.filename).is_none()).then_some(asked)
}

/// Fix name and size in the list. A name that is taken goes to the engine, which knows the user's rule for that.
pub(super) fn settle(ctx: &RunnerContext, task_id: &str, lease: &AcquiredLease, link: &EphemeralResolvedLink) -> Result<String, End> {
    let hand_over = |why: &str| Err(End::HandOver(why.to_owned()));
    let filename = match &lease.known_name {
        Some(known) => known.clone(),
        None => match saved_page(lease, link) {
            Some(page) => page.to_owned(),
            None => wanted_name(lease.display_name.as_deref(), &link.filename),
        },
    };
    if is_playlist(&link.filename, &link.direct_url) {
        return hand_over("the link is a list of media pieces");
    }
    if !names::safe(&filename) {
        return hand_over("the file's name cannot be used as it is");
    }
    let dir = Path::new(&lease.destination);
    let taken = |suffix: &str| dir.join(format!("{filename}{suffix}")).symlink_metadata().is_ok();
    if taken("") || (lease.known_name.is_none() && (taken(".part") || taken(".part.ranges.json"))) {
        return hand_over("a file with this name exists");
    }
    let meta = DirectProbeMeta {
        final_url: link.direct_url.clone(),
        filename,
        size: link.size.or(lease.size),
        accept_ranges: link.accept_ranges,
        content_type: None,
    };
    match ctx.db.store().link_found(task_id, lease.attempt_count, &link.provider, &meta) {
        Ok(true) => Ok(meta.filename),
        Ok(false) => hand_over("another download has this name"),
        // Paused, canceled or removed while the address was looked up.
        Err(_) if !still_leased(ctx, task_id, lease) => Err(End::Stopped),
        Err(e) => Err(End::Failed(e)),
    }
}

/// The site refuses the address. Queues the download for a new one, or says who has to take it.
pub(super) fn expired(
    ctx: &RunnerContext, task_id: &str, lease: &AcquiredLease, just_found: bool, bytes: u64, total: Option<u64>, error: &str,
) -> Option<End> {
    ctx.link_cache.evict(task_id);
    let finds = {
        let mut retries = ctx.retries.lock().unwrap_or_else(|p| p.into_inner());
        let (finds, had) = retries.link_finds.entry(task_id.to_owned()).or_insert((0, lease.completed_bytes));
        let (so_far, useless) = (*finds, just_found && bytes <= *had);
        if so_far >= MOST_FINDS || useless {
            retries.link_finds.remove(task_id);
            log(ctx, "WARN", "[ORCH_LINK_REFUSED] The site refuses its own link", task_id, json!({ "error": error, "finds": so_far }));
            return Some(End::HandOver(format!("the site refuses its own link: {error}")));
        }
        (*finds, *had) = (so_far + 1, bytes);
        so_far + 1
    };
    log(ctx, "INFO", "[ORCH_LINK_EXPIRED] Finding a new link", task_id, json!({ "error": error, "bytes": bytes, "finds": finds }));
    if let Err(e) = ctx.db.complete_or_fail(task_id, &lease.lease_id, "queued", Some(bytes), total, None, None, false, None) {
        log(ctx, "ERROR", "[ORCH_END_NOT_SAVED] The download's state could not be saved", task_id, json!({ "error": e }));
    }
    None
}
