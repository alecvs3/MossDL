//! The list above the bottom bar: every download that runs or waits, to choose which one the bar shows.

use std::time::Duration;

use gpui_kit::base::{transition, Easing, Transition};
use gpui_kit::*;
use mossdl_ui_model::downloads::DownloadItem;

use crate::icons::{ic, icon};
use crate::motion::{arrive, count};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{format_eta, format_speed, UiPalette, MONO_FONT};
use crate::widgets::{host_chip, menu_panel, progress_track};

/// Height of the bottom bar, and where its first button stands.
pub(crate) const BAR: f32 = 2.625;
pub(crate) const EDGE: f32 = 0.875;
pub(crate) const TITLE: f32 = 15.5;

/// The arrow beside the title. It points up while the list above is open.
#[derive(IntoElement)]
pub(crate) struct Chevron {
    pub open: bool,
    pub ink: Rgba,
}

impl RenderOnce for Chevron {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        let turn = Transition::new(Duration::from_millis(180)).easing(Easing::EaseInOut);
        let half = transition("dock-chevron", if self.open { 0.5 } else { 0.0 }, turn, window, cx);
        icon(ic::CHEVRON_DOWN, 10.0, self.ink).with_transformation(Transformation::rotate(percentage(half)))
    }
}

pub(crate) fn number(ink: Rgba) -> Div {
    div().flex_none().font_family(MONO_FONT).text_size(rems(0.625)).line_height(rems(0.8)).whitespace_nowrap().text_color(ink)
}

impl MossdlAppView {
    pub(crate) fn render_dock_list(&self, items: &[&DownloadItem], shown: &str, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let mut panel = menu_panel(p)
            .id("dock-list")
            .debug_selector(|| "dock-list".into())
            .absolute()
            .left_0()
            .bottom(rems(2.45))
            .w(rems(22.0))
            .max_h(rems(19.0))
            .p(px(5.0))
            .rounded(px(10.0))
            .flex()
            .flex_col()
            .overflow_y_scroll()
            .occlude()
            .on_mouse_down_out(cx.listener(|this, event: &MouseDownEvent, window, cx| {
                // The title closes the list itself; closing it here too would let that click open it again.
                let rem = window.rem_size();
                let across = event.position.x - rem * EDGE;
                let on_title = event.position.y > window.viewport_size().height - rem * BAR && across >= px(0.0) && across <= rem * TITLE;
                if !on_title {
                    this.dock_open = false;
                    cx.notify();
                }
            }));
        for item in items {
            panel = panel.child(self.render_dock_choice(item, item.id == shown, p, cx));
        }
        deferred(arrive(panel, "dock-list-arrive", 160, rems(0.4))).with_priority(3)
    }

    fn render_dock_choice(&self, item: &DownloadItem, chosen: bool, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement + use<> {
        let id = item.id.clone();
        let paused = item.normalized_status() == "paused";
        let tint = if paused { p.warning } else { p.fg_accent };
        let line = if chosen { tint } else { Rgba { a: 0.65, ..tint } };
        let name = div()
            .flex_1()
            .min_w_0()
            .truncate()
            .text_ellipsis_middle()
            .text_size(rems(0.69))
            .line_height(rems(0.9))
            .font_weight(FontWeight::SEMIBOLD)
            .text_color(p.ink(85))
            .child(item.name.clone());
        let percent = count(format!("dock-pick-percent-{}", item.id), item.percent() as u64, number(p.ink(50)), |percent| format!("{percent}%"));
        let state = if paused { crate::i18n::t("downloads.status.paused").into() } else { format_speed(item.speed_bps) };
        let row = div()
            .id(SharedString::from(format!("dock-pick-{}", item.id)))
            .observe()
            .debug_selector({
                let id = item.id.clone();
                move || format!("dock-pick-{id}")
            })
            .role(Role::MenuItem)
            .aria_label(item.name.clone())
            .flex_none()
            .px(rems(0.625))
            .py(rems(0.5))
            .rounded(px(6.0))
            .flex()
            .flex_row()
            .items_start()
            .gap(rems(0.56))
            .bg(if chosen { p.accent_soft } else { rgba(0) })
            .hover(move |s| if chosen { s } else { s.bg(p.surface(6.0)) })
            .on_click(cx.listener(move |this, _, _, cx| {
                this.dock_choice = Some(id.clone());
                this.dock_open = false;
                cx.stop_propagation();
                cx.notify();
            }))
            .child(host_chip(&item.url, p))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .flex()
                    .flex_col()
                    .gap(rems(0.28))
                    .child(div().flex().flex_row().items_center().gap(rems(0.5)).child(name).child(percent))
                    .child(div().w_full().flex().child(progress_track(&format!("dock-pick-{}", item.id), item.progress(), 2.0, line, p)))
                    .child(
                        div()
                            .flex()
                            .flex_row()
                            .gap(rems(0.5))
                            .child(number(tint).child(state))
                            .child(number(p.ink(45)).child(format_eta(item.size, item.completed_bytes, item.speed_bps))),
                    ),
            );
        crate::menu::menu_stop(row, item.name.clone(), p)
    }
}
