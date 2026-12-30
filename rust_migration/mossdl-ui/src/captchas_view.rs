//! The Captchas page: what waits for you, what happened before, shortlinks and the solvers.
//! Everything shown comes from the engine.

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::component::input::InputState;
use gpui_kit::component::scroll::ScrollableElement as _;
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use serde_json::Value;

use crate::activity_view::{now, vendor_mark};
use crate::captchas_data::{is_click_picture, seconds_left, state_words, text_of, vendor_of, CaptchasUi};
use crate::form_parts::{chip, empty_note, error_note, head_switch, hint, mono, text_field};
use crate::history_data::HistoryUi;
use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::page_table::page_width;
use crate::shell_view::MossdlAppView;
use crate::tabs::{tab_state, TabStrip, TabsLie};
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};
use crate::widgets::{button, ButtonKind};

/// State only the Captchas and History pages use.
#[derive(Default)]
pub struct PagesUi {
    pub(crate) captchas: CaptchasUi,
    pub(crate) history: HistoryUi,
    page: String,
}

const TABS: [(&str, &str); 4] =
    [("waiting", "routesExt.tabWaiting"), ("history", "routesExt.tabHistory"), ("shortlinks", "routesExt.tabShortlinks"), ("solvers", "routesExt.solvers")];

impl MossdlAppView {
    /// Load what the open page needs. Runs before every frame, so it must be cheap when nothing changed.
    pub(crate) fn sync_pages(&mut self, cx: &mut Context<Self>) {
        let opened = self.pages_ui.page != self.model.active_page;
        if opened {
            self.pages_ui.page = self.model.active_page.clone();
        }
        match self.model.active_page.as_str() {
            "history" => self.sync_history(opened, cx),
            "captchas" => self.sync_captchas(opened, cx),
            _ => {}
        }
    }

    pub(crate) fn render_captchas_page(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let tab = self.pages_ui.captchas.tab;
        let page = div().flex_1().min_w_0().min_h_0().flex().flex_col().child(self.captchas_head(tab, page_width(window) > 600.0, p, cx));
        if tab == "history" {
            return page.child(self.captcha_history_tab(p, window, cx));
        }
        let body = match tab {
            "waiting" => self.captcha_queue(p, window, cx),
            "shortlinks" => self.shortlinks_tab(p, window, cx),
            _ => self.solvers_tab(p, window, cx),
        };
        let scroll = &self.pages_ui.captchas.scroll;
        let area = div()
            .id("captchas-scroll")
            .size_full()
            .overflow_y_scroll()
            .track_scroll(scroll)
            .child(body.px(css(16.0)).pt(css(14.0)).pb(css(20.0)));
        page.child(div().relative().flex_1().min_h_0().child(area).vertical_scrollbar(scroll))
    }

    fn captchas_head(&self, tab: &'static str, roomy: bool, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let waiting = self.waiting_captchas().len();
        let mut tabs = div().h_full().flex().flex_row().gap(css(22.0));
        for (at, (id, label)) in TABS.into_iter().enumerate() {
            let label = t(label);
            let on = tab == id;
            let mut tile = div()
                .id(SharedString::from(format!("captab-{id}")))
                .observe()
                .debug_selector(move || format!("captab-{id}"))
                .map(|tile| tab_state(tile, at, TABS.len(), on))
                .aria_label(if id == "waiting" { format!("{label}, {waiting}") } else { label.into() })
                .relative()
                .h_full()
                .flex()
                .flex_row()
                .items_center()
                .gap(css(6.0))
                .text_size(css(13.5))
                .font_weight(FontWeight::SEMIBOLD)
                .text_color(if on { p.fg_primary } else { p.fg_subtle })
                .hover(move |s| s.text_color(if on { p.fg_primary } else { p.fg_secondary }))
                .on_click(cx.listener(move |this, _, window, cx| {
                    this.show_captcha_tab(id, cx);
                    this.refocus_root(window, cx);
                }))
                .child(label);
            if id == "waiting" && waiting > 0 {
                tile = tile.child(
                    div()
                        .min_w(css(16.0))
                        .h(css(16.0))
                        .px(css(5.0))
                        .rounded_full()
                        .bg(p.warning)
                        .flex()
                        .items_center()
                        .justify_center()
                        .text_size(css(10.5))
                        .font_weight(FontWeight::BOLD)
                        .text_color(if p.is_dark { rgb(0x1a1300) } else { rgb(0xffffff) })
                        .child(waiting.to_string()),
                );
            }
            if on {
                tile = tile.child(div().absolute().left_0().right_0().bottom_0().h(px(2.0)).rounded_full().bg(p.fg_accent));
            }
            tabs = tabs.child(tile);
        }
        let mut head = div()
            .flex_none()
            .w_full()
            .h(css(44.0))
            .px(css(16.0))
            .border_b_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_row()
            .items_center()
            .gap(css(18.0))
            .child(TabStrip {
                id: "captcha-tabs",
                label: t("nav.captchas").into(),
                lie: TabsLie::Across,
                tabs,
                at: TABS.iter().position(|(id, _)| *id == tab).unwrap_or(0),
                count: TABS.len(),
                pick: Box::new(cx.listener(|this, at: &usize, _, cx| this.show_captcha_tab(TABS[*at].0, cx))),
                palette: p,
            })
            .child(div().flex_1());
        for (id, key, label, help) in [
            ("cap-auto-solve", "captchaAutoSolve", t("routesExt.solveAutomatically"), t("routesExt.solveAutomaticallyTitle")),
            ("cap-open-browser", "captchaAutoOpenManual", t("routesExt.openInBrowser"), t("routesExt.openInBrowserTitle")),
        ] {
            let on = self.model.settings.get_bool("captcha", key).unwrap_or(false);
            head = head.child(head_switch(id, if roomy { label } else { "" }, label, on, p).tooltip(hint(help)).on_click(cx.listener(move |this, _, window, cx| {
                let set = UiAction::SetSetting { section: "captcha".into(), key: key.into(), value: Value::Bool(!on) };
                this.dispatch_with_window(set, Some(window), cx);
            })));
        }
        head
    }

    fn captcha_queue(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let waiting = self.waiting_captchas().to_vec();
        let error = self.pages_ui.captchas.error.clone();
        let mut body = div().flex().flex_col().gap(css(8.0));
        if waiting.is_empty() {
            let detail = t("routesExt.nothingWaitingDesc");
            return body.child(empty_note(Some(ic::SHIELD), t("routesExt.nothingWaiting"), Some(detail), p));
        }
        if let Some(error) = error {
            body = body.child(error_note(error, p).child(button("captcha-dismiss", t("routesExt.dismiss"), None, ButtonKind::Secondary, true, p).h(css(24.0)).on_click(
                cx.listener(|this, _, _, cx| {
                    this.pages_ui.captchas.error = None;
                    cx.notify();
                }),
            )));
        }
        for (ix, captcha) in waiting.iter().enumerate() {
            let input = self.captcha_answer_box(captcha, window, cx);
            body = body.child(self.captcha_card(ix, captcha, input, p, cx));
        }
        body
    }

    fn captcha_card(&mut self, ix: usize, c: &Value, input: Entity<InputState>, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let kind = text_of(c, "captcha_type").unwrap_or("unknown").to_string();
        let title = fill("routesExt.siteWantsCaptcha", &[("site", text_of(c, "provider_id").unwrap_or(t("routesExt.aSiteFallback")))]);
        let picture = self.captcha_picture(c);
        let content = if is_click_picture(c) {
            self.click_picture(&format!("captcha-{ix}"), c, p, cx).into_any_element()
        } else {
            let image = picture.filter(|_| kind == "image_text").map(|image| {
                div()
                    .p(css(8.0))
                    .rounded(px(6.0))
                    .bg(p.bg_surface_2)
                    .border_1()
                    .border_color(p.border_subtle)
                    .flex()
                    .flex_col()
                    .items_center()
                    .gap(css(6.0))
                    .text_size(css(11.0))
                    .text_color(p.fg_subtle)
                    .child(img(image).id("captcha-image").max_h(css(90.0)).max_w_full().bg(rgb(0xffffff)))
                    .child(t("routesExt.typeCharactersShown"))
            });
            div().flex().flex_col().gap(css(10.0)).children(image).child(self.captcha_actions(ix, c, &kind, input, p, cx)).into_any_element()
        };
        div()
            .id(SharedString::from(format!("captcha-card-{ix}")))
            .observe()
            .debug_selector(move || format!("captcha-card-{ix}"))
            .role(Role::Article)
            .aria_label(title.clone())
            .relative()
            .w_full()
            .rounded(px(8.0))
            .border_1()
            .border_color(p.border)
            .bg(p.bg_card)
            .pl(css(14.0))
            .pr(css(12.0))
            .py(css(10.0))
            .flex()
            .flex_col()
            .gap(css(10.0))
            .child(div().absolute().left_0().top_0().bottom_0().w(px(3.0)).rounded_l(px(8.0)).bg(p.warning))
            .child(
                div()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(10.0))
                    .child(
                        div()
                            .flex_none()
                            .size(css(30.0))
                            .rounded(px(7.0))
                            .bg(p.bg_surface_2)
                            .border_1()
                            .border_color(p.border)
                            .flex()
                            .items_center()
                            .justify_center()
                            .child(vendor_mark(vendor_of(&kind), 18.0)),
                    )
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .child(
                                div()
                                    .flex()
                                    .flex_row()
                                    .items_center()
                                    .gap(css(6.0))
                                    .text_size(css(12.5))
                                    .font_weight(FontWeight::SEMIBOLD)
                                    .text_color(p.fg_primary)
                                    .child(div().min_w_0().truncate().child(title))
                                    .child(chip(kind, p.fg_secondary, p).font_weight(FontWeight::NORMAL)),
                            )
                            .child(div().truncate().text_size(css(11.0)).text_color(p.fg_subtle).child(state_words(c))),
                    )
                    .child(
                        div()
                            .flex_none()
                            .flex()
                            .flex_col()
                            .items_end()
                            .text_size(css(10.5))
                            .text_color(p.fg_subtle)
                            .child(t("routesExt.timeLeft"))
                            .child(mono(seconds_left(c, now()), 12.5, p.warning).font_weight(FontWeight::SEMIBOLD)),
                    ),
            )
            .child(content)
    }

    fn captcha_actions(&self, ix: usize, c: &Value, kind: &str, input: Entity<InputState>, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let ui = &self.pages_ui.captchas;
        let sending = ui.busy.as_deref() == c["id"].as_str();
        let busy = sending || c["lifecycle"]["next_action"] == "wait";
        let typed = !input.read(cx).value().trim().is_empty();
        let mut row = div()
            .flex()
            .flex_row()
            .flex_wrap()
            .items_center()
            .gap(css(6.0))
            .child(text_field("captcha-answer", t("routesExt.answer"), &input, None, p).h(css(28.0)).flex_1().min_w(css(200.0)));
        let helper = text_of(c, "loopback_url").is_some();
        for (what, glyph, label, primary, on, shown, help) in [
            ("submit", None, if sending { t("routesExt.sending") } else if busy { t("routesExt.working") } else { t("routesExt.submit") }, true, !busy && typed, true, t("routesExt.submit")),
            ("auto", Some(ic::ZAP), t("routesExt.solveAutomatically"), false, !busy, kind != "image_text", t("routesExt.handToClearcoteTitle")),
            (
                "browser",
                Some(ic::EXTERNAL_LINK),
                t("routesExt.solveInBrowser"),
                false,
                !sending,
                true,
                t("routesExt.solveInBrowserTitle"),
            ),
            ("helper", None, t("routesExt.helperPage"), false, true, helper, t("routesExt.helperPageTitle")),
            ("skip", None, t("captchas.skip"), false, !busy, true, t("captchas.skip")),
        ] {
            if !shown {
                continue;
            }
            let c = c.clone();
            let look = if primary { ButtonKind::Primary } else { ButtonKind::Secondary };
            row = row.child(button(&format!("captcha-{what}-{ix}"), label, glyph, look, on, p).tooltip(hint(help)).on_click(cx.listener(
                move |this, _, _, cx| {
                    if on {
                        this.captcha_action(what, &c, cx);
                    }
                },
            )));
        }
        row
    }
}
