//! Keeping Explore current: progress of running requests, file names that arrive later, browser
//! captures, hosts that refuse downloads, and the solver download.

use std::collections::hash_map::DefaultHasher;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::hash::{Hash, Hasher};
use std::sync::Arc;
use std::time::Duration;

use gpui_kit::*;
use serde::Deserialize;
use serde_json::{json, Map, Value};

use crate::explore_node::*;
use crate::explore_state::*;
use crate::i18n::{fill, in_sentence, t};
use crate::shell_view::MossdlAppView;

const POLL: Duration = Duration::from_millis(400);
/// How long names may take to arrive after a look-up.
const NAMING_MS: f64 = 90_000.0;

/// Engine steps and the keys of their words.
const STEPS: &[(&str, &str)] = &[
    ("solver_retry", "native.stepRetry"),
    ("solver_queued", "routesExt.captchaStateParked"),
    ("code_needed", "native.stepCode"),
    ("click_needed", "native.stepClick"),
    ("answer_checking", "native.stepAnswer"),
    ("browser_wait", "native.stepBrowserWait"),
    ("browser_start", "native.stepBrowserStart"),
    ("browser_reuse", "native.stepBrowserReuse"),
    ("browser_fallback", "native.stepBrowserFallback"),
    ("browser_context", "native.stepContext"),
    ("browser_check", "native.stepCheckPage"),
    ("navigating", "native.stepOpenPage"),
    ("step_advance", "native.stepAdvance"),
    ("step2_clicked", "native.stepAdvance"),
    ("turnstile_detected", "native.stepWidget"),
    ("turnstile_solved", "native.stepVerifyToken"),
];

/// What a progress event says, in words. Unknown steps say nothing.
fn progress_text(event: &Value) -> Option<String> {
    let step = event["step"].as_str()?;
    if step == "search" {
        let pages = plural(event["pages"].as_u64().unwrap_or(0) as usize, "page");
        let best = event["best"].as_f64().unwrap_or(0.0);
        return Some(if best > 0.0 { fill("native.checkedBest", &[("pages", &pages), ("percent", &(best * 100.0).round().to_string())]) } else { fill("native.checkedPages", &[("pages", &pages)]) });
    }
    let label = in_sentence(t(STEPS.iter().find(|(id, _)| *id == step)?.1));
    let engine = event["engine"].as_str().filter(|e| !e.is_empty()).unwrap_or_else(|| t("native.solvingCaptcha"));
    Some(format!("{engine} — {label}"))
}

/// Links a plugin may be able to name, by look-up: not adverts, pictures or archive parts.
fn links_to_name(tree: &[Arc<Node>]) -> BTreeMap<String, Vec<String>> {
    fn visit(nodes: &[Arc<Node>], out: &mut BTreeMap<String, Vec<String>>) {
        for n in nodes.iter().filter(|n| !n.low) {
            if let (Origin::Matrix { element: e, crawl }, NodeType::File | NodeType::Link) = (&n.origin, n.kind_of_row) {
                let plain = e.tag == "a" && e.method != "POST" && e.file_kind != "pictures" && e.media_options.is_null() && e.item_id.is_empty() && !e.is_multipart;
                if plain && is_http(&e.target_url) {
                    let urls = out.entry(crawl.clone()).or_default();
                    if !urls.contains(&e.target_url) {
                        urls.push(e.target_url.clone());
                    }
                }
            }
            visit(&n.children, out);
        }
    }
    let mut out = BTreeMap::new();
    visit(tree, &mut out);
    out
}

impl MossdlAppView {
    pub(crate) fn explore_started(&mut self, request: &str, row: &str, cx: &mut Context<Self>) {
        self.explore_ui.pending.insert(request.into(), row.into());
        self.explore_ui.tree_changed();
        self.poll_explore(cx);
    }

    pub(crate) fn explore_ended(&mut self, request: &str) {
        if let Some(row) = self.explore_ui.pending.remove(request) {
            self.explore_ui.facts.progress.remove(&row);
        }
    }

    /// Reads the engine's events while something is running, and stops with it.
    fn poll_explore(&mut self, cx: &mut Context<Self>) {
        if !self.live.connected() || std::mem::replace(&mut self.explore_ui.polling, true) {
            return;
        }
        cx.spawn(async move |this, cx| loop {
            cx.background_executor().timer(POLL).await;
            let more = this.update(cx, |this, cx| {
                let ui = &mut this.explore_ui;
                ui.polling = !ui.pending.is_empty() || now_ms() < ui.naming_until || ui.install.running;
                if ui.polling {
                    this.read_explore_events(cx);
                    this.read_solver_install(cx);
                }
                this.explore_ui.polling
            });
            if !matches!(more, Ok(true)) {
                return;
            }
        })
        .detach();
    }

    fn read_explore_events(&mut self, cx: &mut Context<Self>) {
        let params = json!({ "after_id": self.explore_ui.last_event, "limit": 2000 });
        self.call("list_events", params, cx, |this, answer, _| match answer {
            Ok(events) => events.as_array().into_iter().flatten().for_each(|event| this.take_explore_event(event)),
            Err(error) => eprintln!("[mossdl-ui] explore: events unavailable: {error}"),
        });
    }

    fn take_explore_event(&mut self, event: &Value) {
        let ui = &mut self.explore_ui;
        ui.last_event = ui.last_event.max(event["id"].as_i64().unwrap_or(0));
        let payload = &event["payload"];
        match event["event_type"].as_str() {
            // Only a running request may change its row; late events can arrive after a retry.
            Some("ExploreSolverProgress") => {
                let row = payload["request_id"].as_str().and_then(|id| ui.pending.get(id));
                if let (Some(row), Some(text)) = (row, progress_text(payload)) {
                    ui.facts.progress.insert(row.clone(), text);
                    ui.tree_changed();
                }
            }
            Some("ExploreFileDetails") => {
                if let Some(url) = payload["url"].as_str() {
                    self.take_details(url, payload);
                }
            }
            _ => {}
        }
    }

    fn take_details(&mut self, url: &str, value: &Value) {
        match Details::deserialize(value) {
            Ok(mut found) if found.dead || !found.name.is_empty() => {
                let all = &mut self.explore_ui.facts.details;
                if let Some(before) = all.get(url) {
                    let known = before.scores.iter().filter(|(page, _)| !found.scores.contains_key(*page)).map(|(p, s)| (p.clone(), *s)).collect::<Vec<_>>();
                    found.scores.extend(known);
                }
                all.insert(url.into(), found);
                self.explore_ui.tree_changed();
            }
            Ok(_) => {}
            Err(error) => eprintln!("[mossdl-ui] explore: unreadable file details: {error}"),
        }
    }

    /// Asks for the real names and sizes of links that are new on the list.
    pub(crate) fn name_new_links(&mut self, cx: &mut Context<Self>) {
        self.explore_update();
        let ui = &mut self.explore_ui;
        let (mut urls, mut pages) = (Vec::new(), Map::new());
        for (id, links) in links_to_name(&ui.full_tree) {
            let Some(crawl) = ui.facts.crawls.iter().find(|c| c.id == id && !c.loading && c.turn > 0) else { continue };
            let new: Vec<String> = links.into_iter().filter(|url| ui.named.insert(format!("{id}|{}|{url}", crawl.turn))).collect();
            if !new.is_empty() {
                let title = crawl.page.as_ref().map_or("", |p| &p.title);
                pages.insert(crawl.page_url().into(), json!({ "title": title, "urls": new }));
                urls.extend(new.into_iter().filter(|url| !urls.contains(url)).collect::<Vec<_>>());
            }
        }
        if urls.is_empty() {
            return;
        }
        self.call("explore_file_details", json!({ "urls": urls, "pages": pages }), cx, |this, answer, cx| match answer {
            Ok(found) => {
                for (url, details) in found["known"].as_object().into_iter().flatten() {
                    this.take_details(url, details);
                }
                if found["pending"].as_array().is_some_and(|p| !p.is_empty()) {
                    this.explore_ui.naming_until = now_ms() + NAMING_MS;
                    this.poll_explore(cx);
                }
            }
            Err(error) => eprintln!("[mossdl-ui] explore: file names unavailable: {error}"),
        });
    }

    /// Takes over what the app's own refresh brought. Runs before each frame, so it only compares.
    pub(crate) fn take_engine_state(&mut self) {
        let entries = self.live.section("linkgrabber");
        if self.live.connected() && *entries != self.explore_ui.entries_seen {
            self.explore_ui.entries_seen = entries.clone();
            self.explore_ui.facts.entries = records(entries);
            self.explore_ui.tree_changed();
        }
        // Order does not matter: the tasks sit in a map.
        let key = |task: &Value| {
            let mut hash = DefaultHasher::new();
            task["source_url"].as_str().hash(&mut hash);
            task["selected_item_ids"].as_array().into_iter().flatten().for_each(|id| id.as_str().hash(&mut hash));
            hash.finish()
        };
        let tasks = self.live.tasks.values().map(key).fold(0u64, u64::wrapping_add);
        let other_tasks = std::mem::replace(&mut self.explore_ui.tasks_key, tasks) != tasks;
        if self.explore_ui.fade_fresh() || other_tasks {
            self.explore_ui.rows_changed();
        }
    }

    /// Reads captures and refusing hosts while the page is open.
    pub(crate) fn sync_explore(&mut self, cx: &mut Context<Self>) {
        const EVERY: Duration = Duration::from_millis(1500);
        if !self.live.connected() || std::mem::replace(&mut self.explore_ui.syncing, true) {
            return;
        }
        cx.spawn(async move |this, cx| loop {
            let open = this.update(cx, |this, cx| {
                this.explore_ui.syncing = this.model.active_page == "explore";
                if this.explore_ui.syncing {
                    this.read_captures(cx);
                    this.ask_refusing_hosts(cx);
                }
                this.explore_ui.syncing
            });
            if !matches!(open, Ok(true)) {
                return;
            }
            cx.background_executor().timer(EVERY).await;
        })
        .detach();
    }

    pub(crate) fn read_captures(&mut self, cx: &mut Context<Self>) {
        self.call("capture_review_list", json!({ "limit": 50 }), cx, |this, answer, _| match answer {
            Ok(found) => {
                let batches: Vec<Batch> = records(&found["batches"]);
                let key = |list: &[Batch]| list.iter().map(|b| (b.batch_id.clone(), b.state.clone(), b.candidates.len())).collect::<Vec<_>>();
                if key(&batches) != key(&this.explore_ui.facts.batches) {
                    this.explore_ui.facts.batches = batches;
                    this.captures_changed();
                    this.explore_ui.tree_changed();
                }
            }
            Err(error) => eprintln!("[mossdl-ui] explore: captures unavailable: {error}"),
        });
    }

    /// Mirror hosts that want a check or a pause right now.
    fn ask_refusing_hosts(&mut self, cx: &mut Context<Self>) {
        const AGAIN_MS: f64 = 15_000.0;
        let mut hosts = HashSet::new();
        walk(&self.explore_ui.listing.tree, &mut |n, _| {
            if is_mirror(n) {
                hosts.insert(n.host.clone());
            }
        });
        let mut hosts: Vec<String> = hosts.into_iter().collect();
        hosts.sort();
        let (asked, at) = &self.explore_ui.refusing_asked;
        let key = hosts.join(" ");
        if hosts.is_empty() || (*asked == key && now_ms() - at < AGAIN_MS) {
            return;
        }
        self.explore_ui.refusing_asked = (key, now_ms());
        self.call("hosts_refusing", json!({ "hosts": hosts }), cx, |this, answer, _| match answer {
            Ok(found) => {
                let why = |(host, about): (&String, &Value)| Some((host.clone(), about["why"].as_str()?.to_string()));
                this.explore_ui.refusing = found.as_object().into_iter().flatten().filter_map(why).collect::<HashMap<_, _>>();
            }
            Err(error) => eprintln!("[mossdl-ui] explore: refusing hosts unavailable: {error}"),
        });
    }

    /// Whether the fallback browser is installed, asked only when a page is blocked.
    pub(crate) fn check_solver(&mut self, cx: &mut Context<Self>) {
        if self.explore_ui.solver_ready.is_some() {
            return;
        }
        self.call("camoufox_status", json!({}), cx, |this, answer, _| match answer {
            Ok(status) => this.explore_ui.solver_ready = status["installed"].as_bool(),
            Err(error) => eprintln!("[mossdl-ui] explore: solver status unavailable: {error}"),
        });
    }

    pub(crate) fn install_solver(&mut self, cx: &mut Context<Self>) {
        self.explore_ui.install = Install { running: true, ..Default::default() };
        self.call("camoufox_install_start", json!({}), cx, |this, answer, cx| {
            this.take_install(answer, cx);
            this.poll_explore(cx);
        });
    }

    fn read_solver_install(&mut self, cx: &mut Context<Self>) {
        if self.explore_ui.install.running {
            self.call("camoufox_install_progress", json!({}), cx, |this, answer, cx| this.take_install(answer, cx));
        }
    }

    fn take_install(&mut self, answer: Result<Value, String>, cx: &mut Context<Self>) {
        let was_running = self.explore_ui.install.running;
        self.explore_ui.install = match answer {
            Ok(state) => Install {
                running: state["running"].as_bool().unwrap_or(false),
                percent: state["percent"].as_f64().unwrap_or(0.0).round() as u64,
                message: state["message"].as_str().unwrap_or("").into(),
                error: state["error"].as_str().unwrap_or("").into(),
            },
            Err(error) => Install { error, ..Default::default() },
        };
        let install = &self.explore_ui.install;
        if was_running && !install.running && install.error.is_empty() {
            self.explore_ui.solver_ready = Some(true);
            self.push_toast(t("exploreExt.exploreCamoufoxInstalledToast"));
            self.explore_retry(cx);
        }
    }
}

pub fn is_mirror(n: &Node) -> bool {
    !n.host.is_empty() && n.element().is_some_and(|e| !e.mirrors.is_empty())
}

#[cfg(test)]
mod tests {
    use gpui_kit::{AppContext as _, TestAppContext};
    use serde_json::json;

    use super::progress_text;
    use crate::explore_node::Crawl;
    use crate::shell_view::MossdlAppView;

    #[gpui_kit::test]
    fn progress_reaches_the_running_row_only(cx: &mut TestAppContext) {
        let view = cx.new(|cx| MossdlAppView::new(Default::default(), cx));
        view.update(cx, |view, _| {
            view.explore_update(); // The samples.
            let ui = &mut view.explore_ui;
            ui.facts.crawls = vec![Crawl { id: "x1".into(), url: "https://a.test/p".into(), loading: true, turn: 3, ..Default::default() }];
            ui.pending.insert("r1".into(), "x1".into());
            for (id, request) in [(4, "r1"), (5, "gone")] {
                let payload = json!({ "request_id": request, "step": "browser_start", "engine": request });
                view.take_explore_event(&json!({ "id": id, "event_type": "ExploreSolverProgress", "payload": payload }));
            }
            view.explore_ui.tree_changed();
            view.explore_update();
            let busy = |view: &MossdlAppView| view.explore_ui.listing.rows[0].node.busy.clone();
            assert_eq!(busy(view).as_deref(), Some("r1 — starting browser"));
            assert_eq!(view.explore_ui.last_event, 5);

            // Stopped by the user: the row ends, and an answer to turn 3 would find no look-up.
            view.drop_crawl("r1", "x1", 3);
            view.explore_update();
            assert_eq!(busy(view), None);
            assert_ne!(view.explore_ui.facts.crawls[0].turn, 3);
        });
    }

    #[test]
    fn progress_reads_like_the_current_app() {
        for (event, text) in [
            (json!({ "step": "turnstile_detected", "engine": "Clearcote" }), Some("Clearcote — widget found")),
            (json!({ "step": "browser_start" }), Some("Solving CAPTCHA — starting browser")),
            (json!({ "step": "search", "pages": 3, "best": 0.5 }), Some("Checked 3 pages, best so far 50%")),
            (json!({ "step": "search", "pages": 1, "best": 0 }), Some("Checked 1 page…")),
            (json!({ "step": "unheard_of" }), None),
        ] {
            assert_eq!(progress_text(&event).as_deref(), text);
        }
    }
}
