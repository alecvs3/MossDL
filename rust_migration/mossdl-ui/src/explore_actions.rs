//! What the buttons, menus and keys of the Explore page do.

use std::collections::HashSet;
use std::sync::Arc;
use std::time::Duration;

use gpui_kit::*;
use serde_json::{json, Value};

use crate::clipboard::copy_text;
use crate::explore_data::{Ask, Then};
use crate::explore_download::How;
use crate::explore_filter::{cleared_ids, View};
use crate::explore_node::*;
use crate::explore_state::*;
use crate::i18n::{fill, t, tn};
use crate::shell_view::MossdlAppView;

const UNDO_MS: f64 = 8_000.0;
const MAX_RECENT: usize = 12;
/// `probe_links` checks a page of links at most.
const MAX_CHECKED: usize = 20;

impl MossdlAppView {
    /// The Explore button. One page is looked at; several links, or a link to a file, are listed.
    pub(crate) fn explore_submit(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(inputs) = &self.explore_ui.inputs else { return };
        let (input, window) = (inputs.address.clone(), window.window_handle());
        let text = input.read(cx).value().trim().to_string();
        if text.is_empty() {
            return;
        }
        let job = move |engine: &dyn crate::live::EngineApi| {
            if is_http(&text) && !text.contains(char::is_whitespace) {
                return Ok(vec![text]);
            }
            let found = engine.request("urls_extract", json!({ "text": text })).map_err(|e| fill("exploreExt.exploreCouldNotRead", &[("error", &e.to_string())]))?;
            let urls: Vec<String> = found["urls"].as_array().into_iter().flatten().filter_map(|u| Some(u.as_str()?.to_string())).collect();
            if urls.is_empty() { Err(t("exploreExt.exploreNoLinkFound").to_string()) } else { Ok(urls) }
        };
        self.work(cx, job, move |this, answer, cx| {
            let urls = match answer {
                Ok(urls) => urls,
                Err(error) => return this.push_toast(error),
            };
            let cleared = window.update(cx, |_, window, cx| input.update(cx, |s, cx| s.set_value("", window, cx)));
            if let Err(error) = cleared {
                eprintln!("[mossdl-ui] address box not cleared: {error}");
            }
            if urls.len() == 1 && !looks_like_file(&urls[0]) {
                return this.explore_address(&urls[0], cx);
            }
            let message = tn("exploreExt.exploreAddedLinks", urls.len());
            this.command("linkgrabber_add", json!({ "text": urls.join("\n"), "source": "manual" }), message, cx);
        });
    }

    /// Looks at a new page. Earlier sites leave the list, with an offer to bring them back.
    pub(crate) fn explore_address(&mut self, target: &str, cx: &mut Context<Self>) {
        if !self.live.connected() {
            return self.push_toast(crate::live::NO_ENGINE);
        }
        self.explore_update();
        let ui = &mut self.explore_ui;
        ui.recent.retain(|u| u != target);
        ui.recent.insert(0, target.to_string());
        ui.recent.truncate(MAX_RECENT);
        let (same, others): (Vec<_>, Vec<_>) = ui.full_tree.iter().cloned().partition(|n| n.url == target);
        let listed = ui.listing.tree.iter().any(|n| n.url == target);
        for id in cleared_ids(&same).into_iter().chain(same.iter().map(|n| n.id.clone())) {
            ui.view.removed.remove(&id);
        }
        let hidden: HashSet<String> = cleared_ids(&others).into_iter().filter(|id| !ui.view.removed.contains(id)).collect();
        let before = ui.view.clone();
        if !listed || !hidden.is_empty() {
            ui.view.clear_filters();
            ui.view.query.clear();
        }
        if !hidden.is_empty() {
            let shown = &ui.listing.tree;
            let sites: HashSet<String> = shown.iter().filter(|n| n.url != target).map(|n| if n.url.is_empty() { n.id.clone() } else { site_of(&n.url) }).collect();
            let dropped = shown.iter().filter(|n| n.url != target && matches!(n.origin, Origin::Crawl(_))).cloned().collect();
            let text = tn("exploreExt.exploreClearedSites", sites.len());
            self.hide_rows(text, hidden, dropped, Some(before), cx);
        }
        let ui = &self.explore_ui;
        let wants = self.model.settings.get_bool("general", "exploreRequest") == Some(true);
        let request = ui.inputs.as_ref().filter(|_| wants).map(|i| i.request.read(cx).value().trim().to_string()).filter(|r| !r.is_empty());
        let ask = Ask { url: target.into(), headless: ui.use_browser, auth: ui.auth.payload(), request, ..Default::default() };
        self.explore_page(ask, Then::Nothing, cx);
    }

    fn hide_rows(&mut self, text: String, hidden: HashSet<String>, dropped: Vec<Arc<Node>>, filters: Option<View>, cx: &mut Context<Self>) {
        self.commit_removal(cx); // Only the last removal can be undone.
        self.explore_ui.view.removed.extend(hidden.iter().cloned());
        let until = now_ms() + UNDO_MS;
        self.explore_ui.undo = Some(Undo { text, hidden, dropped, filters, until });
        self.explore_ui.rows_changed();
        cx.spawn(async move |this, cx| {
            cx.background_executor().timer(Duration::from_millis(UNDO_MS as u64)).await;
            // The window can close first; then nothing is deleted.
            let _ = this.update(cx, |this, cx| {
                if this.explore_ui.undo.as_ref().is_some_and(|u| u.until == until) {
                    this.commit_removal(cx);
                    cx.notify();
                }
            });
        })
        .detach();
    }

    pub(crate) fn explore_remove(&mut self, picked: Vec<Arc<Node>>, cx: &mut Context<Self>) {
        // A site heading stands for all of its pages.
        let nodes: Vec<Arc<Node>> = picked.iter().flat_map(|n| if n.is(NodeType::Site) { n.children.clone() } else { vec![n.clone()] }).collect();
        let text = match nodes.as_slice() {
            [] => return,
            [one] => fill("exploreExt.exploreRemovedItem", &[("label", &one.label)]),
            more => tn("exploreExt.exploreRemovedRows", more.len()),
        };
        self.explore_ui.set_checked(&nodes, false);
        let hidden = cleared_ids(&nodes).into_iter().collect();
        self.hide_rows(text, hidden, nodes, None, cx);
    }

    pub(crate) fn explore_undo(&mut self) {
        let Some(undo) = self.explore_ui.undo.take() else { return };
        let view = &mut self.explore_ui.view;
        view.removed.retain(|id| !undo.hidden.contains(id));
        if let Some(before) = undo.filters.filter(|_| !view.faceted() && view.query.is_empty()) {
            (view.kind, view.hosts, view.size, view.query) = (before.kind, before.hosts, before.size, before.query);
            self.explore_ui.sync_query();
        }
        self.explore_ui.rows_changed();
    }

    /// The offer to undo ended: look-ups are dropped, captures dismissed, pasted links deleted.
    pub(crate) fn commit_removal(&mut self, cx: &mut Context<Self>) {
        let Some(undo) = self.explore_ui.undo.take() else { return };
        let (mut crawls, mut batches, mut entries) = (vec![], vec![], vec![]);
        walk(&undo.dropped, &mut |n, _| match &n.origin {
            Origin::Crawl(id) => crawls.push(id.clone()),
            Origin::Entry { id } => entries.push(id.clone()),
            _ => batches.extend(n.batch_ids.iter().cloned()),
        });
        for id in crawls {
            self.remove_crawl(&id);
        }
        if !batches.is_empty() {
            self.command("capture_dismiss", json!({ "batch_ids": batches }), "", cx);
        }
        if !entries.is_empty() {
            self.command("linkgrabber_bulk_delete", json!({ "ids": entries }), "", cx);
        }
        self.save_explore(cx);
    }

    /// A row's own button, a double click, or Enter.
    pub(crate) fn explore_primary(&mut self, n: &Arc<Node>, cx: &mut Context<Self>) {
        let all = How { links_too: true, ..Default::default() };
        if n.is_downloadable() {
            return self.explore_download(vec![n.clone()], How::default(), cx);
        }
        if n.is_header() || n.is(NodeType::Folder) {
            let targets = self.explore_ui.with_shown(|shown, _| match n.is_header() {
                true => shown.best_under(n),
                false => Some(shown.files_under(n)).filter(|f| !f.is_empty()).unwrap_or_else(|| shown.links_under(n)),
            });
            if !targets.is_empty() {
                return self.explore_download(targets, all, cx);
            }
        } else if n.followable {
            return self.explore_follow(n.clone(), false, self.explore_ui.auth.payload(), true, false, cx);
        }
        if !n.children.is_empty() {
            let open = !self.explore_ui.is_open(n);
            self.explore_ui.set_open(std::slice::from_ref(n), open);
        } else if !n.is(NodeType::Group) {
            let reason = n.terminal_reason.as_deref().unwrap_or(t("exploreExt.exploreNoFurtherLinks"));
            self.explore_notice(fill("exploreExt.exploreTerminalNotice", &[("label", &n.label), ("reason", &reason_text(reason))]));
        }
    }

    pub(crate) fn explore_follow_all(&mut self, nodes: Vec<Arc<Node>>, headless: bool, cx: &mut Context<Self>) {
        let auth = self.explore_ui.auth.payload();
        for n in nodes.into_iter().filter(|n| n.is_follow_target()) {
            self.explore_follow(n, headless, auth.clone(), true, false, cx);
        }
    }

    pub(crate) fn explore_copy(&mut self, texts: Vec<String>, said: &'static str, cx: &mut Context<Self>) {
        if !texts.is_empty() {
            copy_text(texts.join("\n"), cx);
            self.push_toast(t(said));
        }
    }

    pub(crate) fn explore_open_external(&mut self, url: String, cx: &mut Context<Self>) {
        self.work(
            cx,
            move |_| crate::opener::open(url),
            |this, answer, _| {
                if let Err(error) = answer {
                    this.push_toast(fill("exploreExt.exploreCouldNotOpen", &[("error", &error.to_string())]));
                }
            },
        );
    }

    /// Asks each link on the list whether its file is still there.
    pub(crate) fn explore_check_links(&mut self, cx: &mut Context<Self>) {
        let mut urls: Vec<String> = Vec::new();
        for n in self.explore_ui.listing.rows.iter().map(|r| &r.node) {
            if matches!(n.kind_of_row, NodeType::File | NodeType::Link) && is_http(&n.url) && !urls.contains(&n.url) && urls.len() < MAX_CHECKED {
                urls.push(n.url.clone());
            }
        }
        if urls.is_empty() || std::mem::replace(&mut self.explore_ui.checking, true) {
            return;
        }
        let count = urls.len();
        self.call("probe_links", json!({ "urls": urls }), cx, move |this, answer, _| {
            this.explore_ui.checking = false;
            let answer = match answer {
                Ok(answer) => answer,
                Err(error) => return this.push_toast(fill("native.linkCheckFailed", &[("error", &error.to_string())])),
            };
            let (mut live, mut dead, mut traps) = (0, 0, 0);
            for one in answer["outcomes"].as_array().into_iter().flatten() {
                let checked = Checked {
                    alive: one["alive"] == true, trap: one["is_trap_exe"] == true,
                    size: one["size_bytes"].as_u64(), latency_ms: one["latency_ms"].as_f64().unwrap_or(0.0).round() as u64,
                };
                *if checked.trap { &mut traps } else if checked.alive { &mut live } else { &mut dead } += 1;
                this.explore_ui.checked.insert(one["url"].as_str().unwrap_or("").into(), checked);
            }
            let trap = if traps > 0 { fill("native.trapCount", &[("count", &traps.to_string())]) } else { String::new() };
            let said = fill("native.linksChecked", &[("count", &count.to_string()), ("live", &live.to_string()), ("dead", &dead.to_string())]);
            this.push_toast(format!("{said}{trap}"));
        });
    }

    pub(crate) fn explore_describe(&mut self, on: bool, cx: &mut Context<Self>) {
        let value = Value::Bool(on);
        if let Err(error) = self.model.set_setting("general", "exploreRequest", value.clone()) {
            return self.push_toast(fill("exploreExt.requestSwitchFailed", &[("error", &error.to_string())]));
        }
        self.save_setting("general", "exploreRequest", &value, cx);
    }

    /// Clears whatever hides the starred row and moves to it.
    pub(crate) fn explore_show_missed(&mut self, id: &str) {
        let ui = &mut self.explore_ui;
        ui.view.clear_filters();
        ui.set_query(String::new());
        ui.sync_query();
        ui.focus_row(id);
        self.explore_update();
        self.explore_scroll_to(id);
    }

    pub(crate) fn explore_scroll_to(&mut self, id: &str) {
        if let Some(at) = self.explore_ui.listing.position(id) {
            self.explore_ui.scroll.scroll_to_item(at, ScrollStrategy::Nearest);
        }
    }
}

/// What a site asks for before it sends a file, in the app's words.
pub fn reason_text(reason: &str) -> String {
    if reason.starts_with("The site wants access to your Google Drive ") {
        return t("exploreExt.asksForDrive").into();
    }
    let field = reason.strip_prefix("The site asks for “").and_then(|rest| rest.split_once("” before it sends this file."));
    field.map_or_else(|| reason.to_string(), |(field, _)| fill("exploreExt.asksForField", &[("field", field)]))
}
