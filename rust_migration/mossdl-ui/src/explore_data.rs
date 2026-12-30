//! Engine work behind Explore: looking up pages and following links further. Answers are kept as
//! the engine gave them; the list is worked out from them.

use std::collections::HashSet;
use std::sync::Arc;

use gpui_kit::*;
use serde_json::{json, Value};

use crate::explore_node::*;
use crate::explore_node::Element;
use crate::explore_requests::*;
use crate::explore_state::*;
use crate::i18n::{fill, t};
use crate::shell_view::MossdlAppView;

/// A page to look at.
#[derive(Clone, Default)]
pub struct Ask {
    pub url: String,
    pub parent: Option<String>,
    pub source_url: Option<String>,
    pub headless: bool,
    pub auth: Option<Value>,
    pub request: Option<String>,
}

/// What to do once a page was looked at.
#[derive(Clone)]
pub enum Then {
    Nothing,
    /// The page stands for this link: when it holds nothing, the link is the end.
    Ends(Arc<Node>),
    /// The page asked for a check: when the browser did not get past it, the user must.
    Verify(Arc<Node>, bool),
}

fn belongs_to(row: &str, crawl: &str) -> bool {
    row == format!("crawl:{crawl}") || row.starts_with(&format!("m:{crawl}:")) || row.starts_with(&format!("{crawl}/"))
}

impl MossdlAppView {
    pub(crate) fn explore_notice(&mut self, text: impl Into<String>) {
        self.explore_ui.banner = Some(Banner { text: text.into(), ..Default::default() });
    }

    /// Looks at a page. The same address from the same place is refreshed where it stands.
    pub(crate) fn explore_page(&mut self, ask: Ask, then: Then, cx: &mut Context<Self>) {
        let ui = &mut self.explore_ui;
        let same = |c: &&mut Crawl| c.url == ask.url && c.parent == ask.parent;
        let existing = ui.facts.crawls.iter_mut().find(same).map(|c| (c.id.clone(), c.loading && c.headless == ask.headless && c.request == ask.request));
        if matches!(existing, Some((_, true))) {
            return; // It is being looked at already.
        }
        ui.turn += 1;
        let turn = ui.turn;
        if ask.parent.is_none() {
            ui.banner = None;
        }
        let id = existing.map(|(id, _)| id).unwrap_or_else(|| {
            let last = ui.facts.crawls.iter().filter_map(|c| c.id.strip_prefix('x')?.parse::<u64>().ok()).max().unwrap_or(0);
            // Never an id used before: rows of a removed page may still be marked as removed.
            ui.last_crawl = ui.last_crawl.max(last) + 1;
            let id = format!("x{}", ui.last_crawl);
            ui.facts.crawls.push(Crawl { id: id.clone(), url: ask.url.clone(), parent: ask.parent.clone(), started_at: now_ms(), ..Default::default() });
            id
        });
        let gone = self.crawls_under(&id);
        self.forget_rows_of(&gone);
        let ui = &mut self.explore_ui;
        ui.facts.crawls.retain(|c| c.id == id || !gone.contains(&c.id));
        let Some(crawl) = ui.facts.crawls.iter_mut().find(|c| c.id == id) else { return };
        if crawl.request != ask.request {
            crawl.page = None; // An answer to a different question must not stay on screen.
        }
        crawl.source_url = ask.source_url.or(crawl.source_url.take());
        (crawl.loading, crawl.headless, crawl.request, crawl.error, crawl.turn) = (true, ask.headless, ask.request, None, turn);
        self.run_crawl(&id, ask.auth, then, cx);
    }

    fn run_crawl(&mut self, id: &str, auth: Option<Value>, then: Then, cx: &mut Context<Self>) {
        let request = new_id();
        let id = id.to_string();
        let Some(crawl) = self.explore_ui.facts.crawls.iter().find(|c| c.id == id) else { return };
        let (params, turn) = (crawl_params(crawl, &request, auth.as_ref()), crawl.turn);
        self.explore_started(&request, &id, cx);
        self.call("crawl_page_matrix", params, cx, move |this, answer, cx| {
            this.explore_ended(&request);
            let answer = answer.and_then(|page| serde_json::from_value::<Page>(page).map_err(|e| fill("native.unreadableAnswer", &[("error", &e.to_string())])));
            // Removed or asked again meanwhile: this answer is for nobody.
            let Some(crawl) = this.explore_ui.facts.crawls.iter_mut().find(|c| c.id == id && c.turn == turn) else { return };
            crawl.loading = false;
            match answer {
                Ok(page) => {
                    let page = Arc::new(page);
                    (crawl.page, crawl.error) = (Some(page.clone()), None);
                    let (url, wanted) = (crawl.url.clone(), crawl.request.is_some());
                    this.crawl_notice(&id, &url, &page, wanted, cx);
                    this.after_page(&id, &page, then, cx);
                }
                Err(error) => crawl.error = Some(error),
            }
            this.explore_ui.tree_changed();
            this.name_new_links(cx);
            this.save_explore(cx);
        });
    }

    fn crawl_notice(&mut self, id: &str, url: &str, page: &Page, wanted: bool, cx: &mut Context<Self>) {
        if page.gated && !page.terminal_reason.is_empty() {
            let site = [&page.verification_url, &page.url].into_iter().find(|u| !u.is_empty()).map_or(url, |u| u);
            let gate = if page.gate_type.is_empty() { "verification_gate" } else { &page.gate_type };
            self.explore_ui.banner = Some(Banner {
                text: page.terminal_reason.clone(), warn: true, url: site.into(), gate: gate.into(), retry: Some(Retry::Crawl(id.into())),
            });
            self.check_solver(cx);
            return;
        }
        if matches!(&self.explore_ui.banner, Some(Banner { retry: Some(Retry::Crawl(of)), .. }) if of == id) {
            self.explore_ui.banner = None;
        }
        if let Some(notice) = search_notice(page).filter(|_| wanted) {
            self.explore_ui.banner = Some(notice);
        }
    }

    fn after_page(&mut self, id: &str, page: &Page, then: Then, cx: &mut Context<Self>) {
        match then {
            Then::Nothing => {}
            Then::Ends(node) => {
                let useful = |e: &Arc<Element>| e.followable != Some(false) || (!e.file_kind.is_empty() && e.file_kind != "other");
                if !page.gated && (page.terminal || !page.elements.iter().any(useful)) {
                    self.remove_crawl(id);
                    let reason = if page.terminal_reason.is_empty() { t("native.nothingFurther") } else { &page.terminal_reason };
                    self.mark_end(&node, reason);
                }
            }
            Then::Verify(node, open_page) => {
                if page.terminal && !page.gated {
                    let url = page.url.clone();
                    self.ask_user_to_verify(node, open_page, url, cx);
                }
            }
        }
    }

    fn ask_user_to_verify(&mut self, node: Arc<Node>, open_page: bool, url: String, cx: &mut Context<Self>) {
        self.explore_ui.banner = Some(Banner {
            text: t("native.verifyThenRetry").into(),
            warn: true, url, gate: String::new(), retry: Some(Retry::Follow { node, open_page, no_adblock: false }),
        });
        self.check_solver(cx);
    }

    fn mark_end(&mut self, n: &Node, reason: &str) {
        self.explore_ui.facts.ended.insert(n.id.clone(), reason.into());
        self.explore_notice(fill("exploreExt.exploreTerminalNotice", &[("label", &n.label), ("reason", &reason)]));
        self.explore_ui.tree_changed();
    }

    /// Follows a row one step further. `open_page` also looks at the page it ends on.
    pub(crate) fn explore_follow(&mut self, n: Arc<Node>, headless: bool, auth: Option<Value>, open_page: bool, no_adblock: bool, cx: &mut Context<Self>) {
        if let Some(reason) = self.explore_ui.facts.ended.get(&n.id) {
            return self.explore_notice(fill("exploreExt.exploreTerminalNotice", &[("label", &n.label), ("reason", &reason)]));
        }
        let request = new_id();
        match plan_follow(&n, &self.explore_ui.facts.crawls, headless, auth.as_ref(), no_adblock, &request) {
            Follow::Nowhere => self.mark_end(&n, t("native.noDestination")),
            Follow::Explore { url, source_url } => {
                let ask = Ask { url, parent: Some(n.id.clone()), source_url, headless, auth, request: None };
                self.explore_page(ask, Then::Ends(n), cx);
            }
            Follow::Ask(plan) => {
                self.explore_started(&request, &n.id, cx);
                self.explore_ui.facts.following.insert(n.id.clone());
                self.explore_ui.tree_changed();
                self.call(plan.method, plan.params.clone(), cx, move |this, answer, cx| {
                    this.explore_ended(&request);
                    this.settle_follow(&n, &plan, answer, auth, open_page, cx);
                });
            }
        }
    }

    /// Takes in where a followed row led.
    pub(crate) fn settle_follow(&mut self, n: &Arc<Node>, plan: &FollowPlan, answer: Result<Value, String>, auth: Option<Value>, open_page: bool, cx: &mut Context<Self>) {
        self.explore_ui.facts.following.remove(&n.id);
        self.explore_ui.tree_changed();
        let result: Followed = match answer.and_then(|a| serde_json::from_value(a).map_err(|e| fill("native.unreadableAnswer", &[("error", &e.to_string())]))) {
            Ok(result) => result,
            Err(error) => {
                self.explore_notice(fill("native.couldNotFollow", &[("name", &n.label), ("error", &error)]));
                self.explore_ui.facts.follow_errors.insert(n.id.clone(), error);
                return;
            }
        };
        match outcome(plan, &result) {
            Outcome::Captcha => {
                let url = if result.final_url.is_empty() { plan.target.clone() } else { result.final_url.clone() };
                if plan.via_browser {
                    return self.ask_user_to_verify(n.clone(), open_page, url, cx);
                }
                let ask = Ask { url, parent: Some(n.id.clone()), headless: true, auth, ..Default::default() };
                self.explore_page(ask, Then::Verify(n.clone(), open_page), cx);
            }
            Outcome::Failed(error) => {
                let locked = result.outcome == "adblock_locked";
                let gate = match () {
                    _ if locked || (result.gated && !result.outcome.is_empty()) => result.outcome.clone(),
                    _ if result.gated => "monetized_ad_gate".into(),
                    _ => String::new(),
                };
                self.explore_ui.banner = Some(Banner {
                    text: fill("native.couldNotFollow", &[("name", &n.label), ("error", &error)]), warn: true, gate,
                    url: if result.gated { result.final_url.clone() } else { String::new() },
                    retry: locked.then(|| Retry::Follow { node: n.clone(), open_page, no_adblock: true }),
                });
                self.explore_ui.facts.follow_errors.insert(n.id.clone(), error);
            }
            Outcome::DeadEnd => self.mark_end(n, t("native.nothingFurther")),
            Outcome::Found => {
                let final_id = format!("{}/final", n.id);
                let open: Vec<&str> = self.explore_ui.facts.crawls.iter().filter(|c| c.parent.as_ref() != Some(&final_id)).map(|c| c.url.as_str()).collect();
                let next = page_after(plan, &result, &open).filter(|_| open_page);
                self.explore_ui.facts.follow_errors.remove(&n.id);
                self.explore_ui.facts.followed.insert(n.id.clone(), Arc::new(result));
                if let Some((url, source)) = next {
                    self.explore_page(Ask { url, parent: Some(final_id), source_url: Some(source), ..Default::default() }, Then::Nothing, cx);
                }
                self.save_explore(cx);
            }
        }
    }

    /// "Try again" on the notice, with the access saved for that site.
    pub(crate) fn explore_retry(&mut self, cx: &mut Context<Self>) {
        let Some(banner) = self.explore_ui.banner.take() else { return };
        let saved = Some(json!({ "use_saved": true }));
        match banner.retry {
            Some(Retry::Follow { node, open_page, no_adblock }) => self.explore_follow(node, true, saved, open_page, no_adblock, cx),
            Some(Retry::Crawl(id)) => {
                self.explore_ui.turn += 1;
                let turn = self.explore_ui.turn;
                let Some(crawl) = self.explore_ui.facts.crawls.iter_mut().find(|c| c.id == id) else {
                    return self.explore_notice(t("native.pageRemoved"));
                };
                (crawl.loading, crawl.headless, crawl.error, crawl.turn) = (true, true, None, turn);
                self.explore_ui.tree_changed();
                self.run_crawl(&id, saved, Then::Nothing, cx);
            }
            None if !banner.url.is_empty() => {
                self.explore_page(Ask { url: banner.url, headless: true, ..Default::default() }, Then::Nothing, cx);
            }
            None => {}
        }
    }

    /// Asks the engine to stop; the running request then returns what it had found. The engine can
    /// only stop a search for a described file, so any other look-up is dropped here.
    pub(crate) fn explore_stop(&mut self, cx: &mut Context<Self>) {
        let ui = &self.explore_ui;
        let running: Vec<(String, String, u64)> = ui.facts.crawls.iter().filter(|c| c.loading)
            .filter_map(|c| Some((ui.pending.iter().find(|(_, row)| **row == c.id)?.0.clone(), c.id.clone(), c.turn)))
            .collect();
        for (request, id, turn) in running {
            self.call("explore_search_cancel", json!({ "explore_progress_id": request }), cx, move |this, answer, _| match answer {
                Ok(answer) if answer["cancelled"] == true => {}
                Ok(_) => this.drop_crawl(&request, &id, turn),
                Err(error) => {
                    this.explore_ui.banner = Some(Banner { text: fill("native.couldNotStop", &[("error", &error.to_string())]), warn: true, ..Default::default() });
                }
            });
        }
    }

    pub(crate) fn drop_crawl(&mut self, request: &str, id: &str, turn: u64) {
        self.explore_ended(request);
        self.explore_ui.turn += 1;
        let next = self.explore_ui.turn;
        if let Some(crawl) = self.explore_ui.facts.crawls.iter_mut().find(|c| c.id == id && c.turn == turn && c.loading) {
            (crawl.loading, crawl.turn) = (false, next);
            crawl.error = crawl.page.is_none().then(|| t("downloads.status.cancelled").into());
        }
        self.explore_ui.tree_changed();
    }

    /// A look-up and everything opened from its rows.
    fn crawls_under(&self, id: &str) -> HashSet<String> {
        let mut found = HashSet::from([id.to_string()]);
        loop {
            let more: Vec<String> = self.explore_ui.facts.crawls.iter()
                .filter(|c| !found.contains(&c.id) && c.parent.as_ref().is_some_and(|p| found.iter().any(|f| belongs_to(p, f))))
                .map(|c| c.id.clone())
                .collect();
            if more.is_empty() {
                return found;
            }
            found.extend(more);
        }
    }

    fn forget_rows_of(&mut self, crawls: &HashSet<String>) {
        let keep = |row: &String| !crawls.iter().any(|c| belongs_to(row, c));
        let facts = &mut self.explore_ui.facts;
        facts.followed.retain(|row, _| keep(row));
        facts.follow_errors.retain(|row, _| keep(row));
        facts.ended.retain(|row, _| keep(row));
        self.explore_ui.tree_changed();
    }

    pub(crate) fn remove_crawl(&mut self, id: &str) {
        let gone = self.crawls_under(id);
        self.forget_rows_of(&gone);
        self.explore_ui.facts.crawls.retain(|c| !gone.contains(&c.id));
        let about_gone = |b: &Banner| match &b.retry {
            Some(Retry::Crawl(id)) => gone.contains(id),
            Some(Retry::Follow { node, .. }) => gone.iter().any(|c| belongs_to(&node.id, c)),
            None => false,
        };
        if self.explore_ui.banner.as_ref().is_some_and(about_gone) {
            self.explore_ui.banner = None;
        }
    }
}

/// What to say after a search for one file, or None when the list speaks for itself.
fn search_notice(page: &Page) -> Option<Banner> {
    let say = |text: String, warn: bool| Some(Banner { text, warn, ..Default::default() });
    if !page.pick_unavailable.is_empty() {
        return say(t("native.requestNotCompared").into(), true);
    }
    let pick = page.pick.as_ref()?;
    let rated: Vec<&Arc<Element>> = page.elements.iter().filter(|e| e.chance.is_some()).collect();
    let top = rated.first();
    let pages = plural(pick.pages.len(), "page");
    let (found_on, chance) = top.map_or(("", 0.0), |t| (t.found_on.as_str(), t.chance.unwrap_or(0.0)));
    if let Some(gate) = pick.gates.iter().find(|g| g.page_url != found_on && g.chance > chance) {
        let mut text = t(if gate.gate_type == "login_gate" { "native.gateNeedsSignIn" } else { "native.gateNeedsCheck" }).to_string();
        if top.is_some() {
            text = format!("{text} {}", t("native.bestOpenBelow"));
        }
        let kind = if gate.gate_type.is_empty() { "verification_gate" } else { &gate.gate_type };
        return Some(Banner { text, warn: true, url: gate.url.clone(), gate: kind.into(), retry: None });
    }
    let has = |e: &Element, code: &str| e.chance_reasons.iter().any(|r| r == code);
    match top {
        None if !pick.buttons.is_empty() => say(fill("native.onlyButton", &[("pages", &pages)]), false),
        None => say(fill("native.noFileFound", &[("pages", &pages)]), false),
        Some(top) if has(top, "version_other") && !rated.iter().any(|e| has(e, "version_match")) => {
            say(t("native.versionNotFound").into(), true)
        }
        _ if pick.stopped == "cancelled" => say(fill("native.searchStopped", &[("pages", &pages)]), false),
        _ => None,
    }
}
