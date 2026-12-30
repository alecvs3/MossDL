//! The card of a tour, the frame around what it explains, and the measuring of those places.

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

use crate::i18n::{fill, t};
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::tour::{Demo, Place, TourId};
use crate::widgets::{button, icon_button, ButtonKind};

/// Between the card and what it explains.
const GAP: f32 = 12.0;
/// Between the frame and what it goes around.
const PAD: f32 = 4.0;

impl MossdlAppView {
    /// An invisible child that notes where its parent is drawn, for the tour.
    pub(crate) fn tour_mark(&mut self, name: &'static str) -> impl IntoElement {
        let place = self.tour_ui.place(name);
        canvas(move |area, _, _| place.set(area), |_, _, _, _| {}).absolute().inset_0()
    }

    pub(crate) fn render_tour(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let step = self.tour_ui.step();
        let card = self.tour_card(p, cx);
        let layer = div().absolute().inset_0();
        let beside = |name: &str| self.tour_ui.placed(name);
        let frame = |at: Bounds<Pixels>| {
            div()
                .absolute()
                .left(at.origin.x - px(PAD))
                .top(at.origin.y - px(PAD))
                .w(at.size.width + px(PAD * 2.0))
                .h(at.size.height + px(PAD * 2.0))
                .rounded(px(8.0))
                .border_2()
                .border_color(p.accent)
        };
        let beside = match step.place {
            Place::Center => return layer.occlude().bg(p.bg_backdrop).flex().items_center().justify_center().child(card),
            Place::Corner => None,
            Place::Below(name) => beside(name).map(|at| (at, point(at.origin.x + px(GAP), at.origin.y + at.size.height + px(GAP)))),
            Place::RightOf(name) => beside(name).map(|at| (at, point(at.origin.x + at.size.width + px(GAP), at.origin.y))),
        };
        match beside {
            Some((at, corner)) => layer.child(frame(at)).child(anchored().position(corner).snap_to_window_with_margin(px(GAP)).child(card)),
            None => div().absolute().right(rems(1.0)).bottom(rems(3.1)).child(card),
        }
    }

    fn tour_card(&self, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let ui = &self.tour_ui;
        let step = ui.step();
        let total = ui.tour.steps().len();
        let (first, last) = (ui.at == 0, ui.at + 1 == total);
        let small = |text: String, ink: Rgba| div().text_size(rems(0.68)).text_color(ink).child(text);
        let count = fill("tours.common.stepOf", &[("current", &(ui.at + 1).to_string()), ("total", &total.to_string())]);
        let badge = if step.demo.is_some() { t("tours.onboarding.liveDemoBadge") } else { ui.tour.badge() };
        let title = crate::i18n::tr(&format!("{}.title", step.text));
        let body = crate::i18n::tr(&format!("{}.body", step.text));
        let skip = icon_button("tour-skip", t("tours.common.skip"), ic::CLOSE, p.fg_muted, p).on_click(cx.listener(|this, _, _, cx| {
            this.model.tour_visible = false;
            cx.notify();
        }));
        let head = div()
            .flex()
            .items_center()
            .gap(rems(0.5))
            .child(div().px(rems(0.4)).py(rems(0.1)).rounded(px(4.0)).bg(p.accent_soft).text_size(rems(0.64)).text_color(p.fg_accent).child(badge.to_string()))
            .child(small(count, p.fg_subtle).flex_1())
            .child(skip);
        let demo = step.demo.map(|demo| {
            let part = if demo == Demo::Download { "multipart" } else { "explore" };
            let which = if ui.busy { "runningBtn" } else if ui.ran.contains(&demo) { "replayBtn" } else { "runBtn" };
            let label = crate::i18n::tr(&format!("tours.onboarding.{part}.{which}"));
            div().flex().items_center().gap(rems(0.5)).child(
                button("tour-demo", &label, Some(ic::PLAY), ButtonKind::Secondary, !ui.busy, p)
                    .when(!ui.busy, |b| b.on_click(cx.listener(move |this, _, _, cx| this.run_demo(demo, cx)))),
            )
            .child(small(t("tours.common.autoCleaned").into(), p.fg_subtle))
        });
        let more = (last && ui.tour == TourId::Quickstart).then(|| {
            button("tour-advanced", t("tours.onboarding.advancedBtn"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| this.tour_chain(cx)))
        });
        let back = (!first).then(|| {
            button("tour-back", t("tours.common.back"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, window, cx| this.tour_go(false, window, cx)))
        });
        let onward = if last { t("tours.common.done") } else { t("tours.common.next") };
        let next = button("tour-next", onward, None, ButtonKind::Primary, true, p).on_click(cx.listener(|this, _, window, cx| this.tour_go(true, window, cx)));
        div()
            .id("tour-card")
            .observe()
            .debug_selector(|| "tour-card".into())
            .role(Role::Dialog)
            .aria_label(title.to_string())
            .occlude()
            .w(rems(23.5))
            .p(rems(0.9))
            .rounded(px(10.0))
            .bg(p.bg_tour)
            .border_1()
            .border_color(p.accent_line)
            .shadow_lg()
            .flex()
            .flex_col()
            .gap(rems(0.55))
            .child(head)
            .child(div().text_size(rems(0.92)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(title.to_string()))
            .child(div().text_size(rems(0.75)).line_height(relative(1.5)).text_color(p.fg_secondary).child(body.to_string()))
            .children(demo)
            .children(ui.said.map(|text| small(text.into(), p.fg_accent)))
            .children(ui.error.clone().map(|text| {
                div().flex().gap(rems(0.35)).child(icon(ic::ALERT_TRIANGLE, 12.0, p.danger)).child(small(text, p.danger))
            }))
            .child(div().w_full().flex().justify_end().gap(rems(0.5)).children(more).children(back).child(next))
    }

    /// From the end of the first tour straight into the second. The samples of the first are cleared as usual.
    fn tour_chain(&mut self, cx: &mut Context<Self>) {
        self.end_tour(cx);
        self.start_tour(TourId::Advanced, cx);
    }
}
