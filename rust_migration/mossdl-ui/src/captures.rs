//! Links the browser extension sent: the banner over the page, and their way into the Add window.
//!
//! Explore lists the same captures; both read `explore_ui.facts.batches`.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use serde_json::{json, Map, Value};

use crate::add_actions::ADD_DIALOG;
use crate::explore_node::Batch;
use crate::explore_url::host_of;
use crate::i18n::tr;
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, format_bytes, UiPalette};
use crate::widgets::{button, ButtonKind};

/// A captured link in the Add window, and what the engine must hear when it is added.
#[derive(Clone, Debug, PartialEq)]
pub struct Captured {
    pub url: String,
    batch: String,
    context: Value,
    referrer: String,
    headers: Value,
}

impl Captured {
    fn all(batch: &Batch) -> Vec<Self> {
        let links = batch.candidates.iter().filter(|c| !c.url.is_empty());
        links
            .map(|c| Self {
                url: c.url.clone(),
                batch: batch.batch_id.clone(),
                context: json!({
                    "capture_source": "browser", "batch_id": batch.batch_id, "candidate_id": c.candidate_id,
                    "page_url": batch.page_url, "page_origin": batch.page_origin, "session_ref": batch.session_ref,
                }),
                referrer: c.referrer.clone(),
                headers: c.headers.clone(),
            })
            .collect()
    }

    /// The page and its referrer, without which many sites refuse the file.
    pub fn put_into(&self, params: &mut Map<String, Value>) {
        params.insert("capture_batch_id".into(), json!(self.batch));
        params.insert("browser_context".into(), self.context.clone());
        if !self.referrer.is_empty() {
            params.insert("referrer".into(), json!(self.referrer));
        }
        if self.headers.as_object().is_some_and(|h| !h.is_empty()) {
            params.insert("request_headers".into(), self.headers.clone());
        }
    }
}

fn waiting(batches: &[Batch]) -> impl Iterator<Item = &Batch> {
    batches.iter().filter(|b| b.state == "pending" && b.candidates.iter().any(|c| !c.url.is_empty()))
}

impl MossdlAppView {
    pub(crate) fn captures_changed(&mut self) {
        let count = waiting(&self.explore_ui.facts.batches).count();
        self.model.sidebar_badges.insert("explore".into(), count);
    }

    /// Opens the Add window for a single link that just arrived, once, and never over something else.
    /// The newest comes first; older ones wait in the banner, so closing a window does not open the next.
    pub(crate) fn sync_captures(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if !self.model.modal_stack.is_empty() || self.model.wizard_visible || self.model.tour_visible || self.model.active_page == "explore" {
            return;
        }
        let Some(batch) = waiting(&self.explore_ui.facts.batches)
            .find(|b| b.candidates.len() == 1 && !self.captures_offered.contains(&b.batch_id))
        else { return };
        let batch_id = batch.batch_id.clone();
        let all: Vec<String> = waiting(&self.explore_ui.facts.batches).map(|b| b.batch_id.clone()).collect();
        self.captures_offered.extend(all);
        self.review_capture(&batch_id, window, cx);
    }

    fn review_capture(&mut self, batch: &str, window: &mut Window, cx: &mut Context<Self>) {
        let Some(found) = self.explore_ui.facts.batches.iter().find(|b| b.batch_id == batch) else { return };
        let captured = Captured::all(found);
        self.captures_offered.insert(batch.to_string());
        self.dispatch_with_window(UiAction::OpenModal(ADD_DIALOG.into()), Some(window), cx);
        let links: Vec<&str> = captured.iter().map(|c| c.url.as_str()).collect();
        self.set_links(links.join("\n"), window, cx);
        self.add_ui.captured = captured;
    }

    /// The Add window was cancelled: its capture is done with, and so are older copies of the same link.
    /// One with several links stays, and so does one the engine already settled.
    pub(crate) fn dismiss_cancelled_capture(&mut self, cx: &mut Context<Self>) {
        let [captured] = self.add_ui.captured.as_slice() else { return };
        let ids: Vec<String> = waiting(&self.explore_ui.facts.batches)
            .filter(|b| b.candidates.len() == 1 && b.candidates[0].url == captured.url)
            .map(|b| b.batch_id.clone())
            .collect();
        if !ids.is_empty() {
            self.dismiss_captures(ids, cx);
        }
    }

    fn dismiss_captures(&mut self, ids: Vec<String>, cx: &mut Context<Self>) {
        self.call("capture_dismiss", json!({ "batch_ids": ids }), cx, |this, answer, cx| {
            if let Err(error) = answer {
                this.push_toast(error);
            }
            this.read_captures(cx);
        });
    }

    pub(crate) fn render_capture_banner(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        // Explore lists the captures itself.
        let adding = self.model.modal_stack.iter().any(|m| m == ADD_DIALOG);
        if self.model.active_page == "explore" || adding {
            return None;
        }
        let batch = waiting(&self.explore_ui.facts.batches).next()?;
        let first = batch.candidates.iter().find(|c| !c.url.is_empty())?;
        let mut about = vec![if first.filename.is_empty() { first.url.clone() } else { first.filename.clone() }];
        about.extend(first.size.filter(|size| *size > 0).map(format_bytes));
        let page = host_of(if batch.page_url.is_empty() { &batch.page_origin } else { &batch.page_url });
        if !page.is_empty() {
            about.push(tr("shellExt.capturedFromHost").replace("{{host}}", &page));
        }
        if batch.candidates.len() > 1 {
            about.push(tr("shellExt.capturedMoreCount").replace("{{count}}", &(batch.candidates.len() - 1).to_string()));
        }
        let text = format!("{} {}", tr("shellExt.capturedFromBrowser"), about.join(" \u{b7} "));
        let (review, dismiss) = (batch.batch_id.clone(), batch.batch_id.clone());
        let small = |id: &str, label: SharedString, kind| button(id, &label, None, kind, true, p).flex_none();
        Some(
            div()
                .debug_selector(|| "capture-banner".into())
                .flex_none()
                .w_full()
                .px(css(12.0))
                .py(css(7.0))
                .border_b_1()
                .border_color(p.border_subtle)
                .bg(Rgba { a: 0.10, ..p.fg_accent })
                .flex()
                .items_center()
                .gap(css(8.0))
                .text_size(css(12.0))
                .text_color(p.fg_strong)
                .child(icon(ic::INFO, 15.0, p.fg_accent))
                .child(div().id("capture-text").observe().role(Role::Status).aria_label(text.clone()).flex_1().min_w_0().truncate().child(text))
                .child(small("capture-review", tr("shellExt.reviewAndDownload"), ButtonKind::Primary).on_click(cx.listener(move |this, _, window, cx| this.review_capture(&review, window, cx))))
                .child(small("capture-explore", tr("shellExt.openInExplore"), ButtonKind::Secondary).on_click(cx.listener(|this, _, window, cx| {
                    this.dispatch_with_window(UiAction::Navigate("explore".into()), Some(window), cx);
                })))
                .child(small("capture-dismiss", tr("shellExt.dismiss"), ButtonKind::Secondary).on_click(cx.listener(move |this, _, _, cx| this.dismiss_captures(vec![dismiss.clone()], cx)))),
        )
    }
}
