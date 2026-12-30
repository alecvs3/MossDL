//! Decides on each request of a watched tab: the route must be up, adverts stay out, and the tab stays on its site.

use std::sync::Arc;

use serde_json::{json, Value};

use crate::guard::Shared;
use crate::intercept::is_protected_challenge_url;
use crate::links::{host_of, is_ad_url, is_blocked_embed, is_direct_file_url};

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Verdict {
    Send,
    Advert,
    /// The tab would leave the site for something that looks like the file.
    File,
    LeavesSite,
}

/// `redirected`: the site's own server sent the tab there, as hosts do with their file servers. A script that does so is an advert.
#[allow(dead_code)]
pub(crate) fn judge(url: &str, top_document: bool, redirected: bool, trusted: bool) -> Verdict {
    judge_with_options(url, top_document, redirected, trusted, false)
}

pub(crate) fn judge_with_options(
    url: &str,
    top_document: bool,
    redirected: bool,
    trusted: bool,
    disable_adblock: bool,
) -> Verdict {
    if !url.starts_with("http") || is_protected_challenge_url(url) {
        return Verdict::Send;
    }
    if !disable_adblock && (is_ad_url(url) || is_blocked_embed(url)) {
        return Verdict::Advert;
    }
    if !top_document || trusted || redirected {
        return Verdict::Send;
    }
    if is_direct_file_url(url) { Verdict::File } else { Verdict::LeavesSite }
}

pub(crate) fn on_request(shared: &Arc<Shared>, session: &str, p: &Value) {
    let id = p["requestId"].as_str().unwrap_or_default().to_owned();
    let url = p.pointer("/request/url").and_then(Value::as_str).unwrap_or_default().to_owned();
    let top = p["resourceType"] == "Document" && p["frameId"] == shared.target.as_str();
    let verdict = judge_with_options(
        &url,
        top,
        p["redirectedRequestId"].is_string(),
        shared.trusts(&host_of(&url)),
        shared.config.disable_adblock,
    );
    match verdict {
        Verdict::Send => {}
        Verdict::Advert => shared.seen().adverts_blocked += 1,
        Verdict::File => shared.add_download(&url, "", "navigation"),
        Verdict::LeavesSite => {
            let mut seen = shared.seen();
            seen.adverts_opened += 1;
            seen.note(format!("kept the tab from leaving for {}", host_of(&url)));
        }
    }
    if verdict != Verdict::Send {
        // "Aborted" keeps the page as it is; "blocked" would replace it with an error page.
        let reason = if top { "Aborted" } else { "BlockedByClient" };
        shared.transport.post("Fetch.failRequest", json!({ "requestId": id, "errorReason": reason }), Some(session));
        return;
    }
    let Some(gate) = shared.config.gate.clone() else {
        shared.transport.post("Fetch.continueRequest", json!({ "requestId": id }), Some(session));
        return;
    };
    let (shared, session) = (Arc::clone(shared), session.to_owned());
    tokio::spawn(async move {
        if gate.is_open().await {
            shared.transport.post("Fetch.continueRequest", json!({ "requestId": id }), Some(&session));
        } else {
            shared.transport.post("Fetch.failRequest", json!({ "requestId": id, "errorReason": "Aborted" }), Some(&session));
            shared.seen().route_down = true;
            shared.changed.notify_waiters();
        }
    });
}
