//! What the engine reports besides the list itself: a VPN that went off, links another program sent.
//!
//! The engine keeps these in its database until the window confirms them, so nothing is lost while
//! the window is closed. Same events as `src/App.tsx`. Progress of a page in Explore is read in `explore_events`.

use std::time::{Duration, Instant};

use gpui_kit::Context;
use serde_json::{json, Value};

use mossdl_ui_model::actions::UiAction;

use crate::i18n::tr;
use crate::shell_view::MossdlAppView;
use crate::toast::ToastAction;

const PAGE: usize = 500;
/// One refresh reads at most this many pages; the next one goes on from there.
const PAGES: usize = 10;
/// A page can send links again and again; the window comes to the front for the first of them only.
const LINKS_PAUSE: Duration = Duration::from_secs(60);

#[derive(Default)]
pub struct EventsUi {
    last: i64,
    reading: bool,
    failed: bool,
    /// Off for the off-screen window of the checks.
    pub(crate) to_front: bool,
    /// When links last came from Click'N'Load.
    links_at: Option<Instant>,
}

#[derive(Debug, PartialEq)]
struct News {
    text: String,
    at_least: Duration,
    /// The links are on the Explore page.
    links: bool,
}

/// What to tell about events nobody has confirmed yet, the most serious first.
fn news(events: &[Value]) -> Vec<News> {
    let of = |kind: &'static str| events.iter().filter(move |e| e["event_type"] == kind && e["published_at"].is_null()).map(|e| &e["payload"]);
    let sum = |kind, field: &str| of(kind).map(|p| p[field].as_u64().unwrap_or(0)).sum::<u64>();
    let say = |text: String, seconds, links| News { text, at_least: Duration::from_secs(seconds), links };
    let mut found = Vec::new();
    if of("DatabaseRescued").next().is_some() {
        found.push(say(tr("notices.databaseRescued").to_string(), 20, false));
    }
    for (kind, key) in [("SettingsCarriedOver", "notices.settingsCarriedOver"), ("SettingsNotCarriedOver", "notices.settingsNotCarriedOver")] {
        if let Some(about) = of(kind).last() {
            found.push(say(tr(key).replace("{{reason}}", about["reason"].as_str().unwrap_or_default()), 15, false));
        }
    }
    if let Some(off) = of("VpnOffUsingDirect").last() {
        let vpn = off["vpn"].as_str().filter(|name| !name.is_empty()).unwrap_or("VPN");
        found.push(say(tr("notices.vpnOffUsingDirect").replace("{{vpn}}", vpn), 6, false));
    }
    for (kind, field, key, links) in [
        ("CnlBatchReceived", "count", "notices.clickNLoadCaptured", true),
        ("CaptureBatchReceived", "candidate_count", "notices.browserCaptured", false),
    ] {
        if of(kind).next().is_some() {
            found.push(say(tr(key).replace("{{count}}", &sum(kind, field).to_string()), 6, links));
        }
    }
    for (kind, key, field) in [("DownloadNotMoved", "native.notMoved", "reason"), ("DownloadMoved", "native.moved", "folder")] {
        for about in of(kind) {
            let word = |field: &str| about[field].as_str().unwrap_or_default().to_string();
            found.push(say(tr(key).replace("{{name}}", &word("name")).replace(&format!("{{{{{field}}}}}"), &word(field)), if field == "reason" { 12 } else { 5 }, false));
        }
    }
    for login in of("BrowserSessionSynced") {
        if let Some(domain) = login["domain"].as_str().filter(|d| !d.is_empty()) {
            let count = login["cookie_count"].as_u64().unwrap_or(0).to_string();
            found.push(say(tr("notices.loginShared").replace("{{domain}}", domain).replace("{{count}}", &count), 5, false));
        }
    }
    found
}

impl MossdlAppView {
    pub(crate) fn read_engine_events(&mut self, cx: &mut Context<Self>) {
        if std::mem::replace(&mut self.live.events.reading, true) {
            return;
        }
        let mut last = self.live.events.last;
        self.work(
            cx,
            move |engine| {
                let mut unseen = Vec::new();
                for _ in 0..PAGES {
                    let page = engine.request("list_events", json!({ "after_id": last, "limit": PAGE }))?;
                    let page = page.as_array().cloned().unwrap_or_default();
                    let full = page.len() == PAGE;
                    last = page.iter().filter_map(|e| e["id"].as_i64()).fold(last, i64::max);
                    unseen.extend(page.into_iter().filter(|e| e["published_at"].is_null()));
                    if !full {
                        break;
                    }
                }
                Ok((last, unseen))
            },
            |this, answer, cx| {
                this.live.events.reading = false;
                match answer {
                    Ok((last, unseen)) => {
                        this.live.events.last = last;
                        this.live.events.failed = false;
                        this.tell(&unseen, cx);
                    }
                    // Said once, not twice a second; the next refresh reads the same events again.
                    Err(error) if !std::mem::replace(&mut this.live.events.failed, true) => {
                        eprintln!("[mossdl-ui] [ENGINE_EVENTS] unavailable: {error}");
                    }
                    Err(_) => {}
                }
            },
        );
    }

    fn tell(&mut self, unseen: &[Value], cx: &mut Context<Self>) {
        if unseen.iter().any(|e| e["event_type"] == "CaptureBatchReceived") {
            self.read_captures(cx);
        }
        self.note_archive_choices(unseen);
        if unseen.iter().any(|e| e["event_type"] == "CnlBatchReceived") {
            let before = self.live.events.links_at.replace(Instant::now());
            if before.is_none_or(|at| at.elapsed() > LINKS_PAUSE) {
                self.dispatch(UiAction::Navigate("explore".into()), cx);
                let (hwnd, to_front) = (self.hwnd, self.live.events.to_front);
                // Not inside `update`: Windows calls back into the window while it is being shown.
                cx.spawn(async move |_, _| Self::show_again(hwnd, to_front)).detach();
            }
        }
        let news = news(unseen);
        if let Some(at_least) = news.iter().map(|n| n.at_least).max() {
            let text = news.iter().map(|n| n.text.as_str()).collect::<Vec<_>>().join(" \u{b7} ");
            let show = news.iter().any(|n| n.links).then(|| {
                ToastAction::new(tr("nav.explore"), |this, window, cx| {
                    this.dispatch_with_window(UiAction::Navigate("explore".into()), Some(window), cx);
                })
            });
            self.push_toast_for(at_least, text, show.into_iter().collect());
        }
        let ids: Vec<_> = unseen.iter().filter_map(|e| e["id"].as_i64()).collect();
        if !ids.is_empty() {
            self.call("ack_event", json!({ "event_ids": ids }), cx, |_, answer, _| {
                if let Err(error) = answer {
                    eprintln!("[mossdl-ui] [ENGINE_EVENTS] not confirmed, so they come back at the next start: {error}");
                }
            });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::news;
    use serde_json::{json, Value};

    fn event(kind: &str, payload: Value, seen: Option<f64>) -> Value {
        json!({ "id": 1, "event_type": kind, "payload": payload, "published_at": seen })
    }

    #[test]
    fn links_are_counted_together_and_the_worst_news_comes_first() {
        let found = news(&[
            event("CnlBatchReceived", json!({ "count": 2 }), None),
            event("CnlBatchReceived", json!({ "count": 3 }), None),
            event("VpnOffUsingDirect", json!({ "vpn": "Proton" }), None),
            event("DatabaseRescued", json!({}), None),
            event("TaskQueued", json!({}), None),
        ]);
        let texts: Vec<_> = found.iter().map(|n| n.text.as_str()).collect();
        assert!(texts[0].contains("damaged"), "{texts:?}");
        assert_eq!(texts[1..], ["Proton is off, so downloads use your normal connection", "Click'N'Load links captured: 5"]);
        assert_eq!(found.iter().map(|n| n.links).collect::<Vec<_>>(), [false, false, true]);
    }

    #[test]
    fn news_from_an_earlier_run_is_not_told_again() {
        assert!(news(&[event("VpnOffUsingDirect", json!({ "vpn": "Proton" }), Some(1.0))]).is_empty());
    }
}
