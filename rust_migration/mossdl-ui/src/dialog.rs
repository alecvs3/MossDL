//! The frame of a dialog window and the pieces drawn in it. Sizes are those of `.dlg-*` in `src/figma/index.css`.

use std::time::Duration;

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;

use crate::explore_parts::press;
use crate::form_parts::hint;
use crate::i18n::t;
use crate::icons::{ic, icon};
use crate::motion::arrive;
use crate::shell_view::MossdlAppView;
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::theme::{css, UiPalette};
use crate::widgets::{button, ButtonKind};

/// A length from the design in the scale of dialogs, which are drawn a little smaller than pages.
pub fn dlg(pixels: f32) -> Rems {
    rems(pixels * 1.08 / 16.0)
}

#[derive(Clone, Copy, PartialEq)]
pub enum Tone {
    Info,
    Warn,
    Error,
}

/// A line about what was found, or what went wrong.
pub fn notice(id: &'static str, tone: Tone, text: impl Into<SharedString>, p: UiPalette) -> Div {
    notice_inner(id, tone, text.into(), p)
}

fn notice_inner(id: &'static str, tone: Tone, text: SharedString, p: UiPalette) -> Div {
    let (ink, glyph) = match tone {
        Tone::Info => (p.fg_accent, ic::LINK),
        Tone::Warn => (p.warning, ic::ALERT_TRIANGLE),
        Tone::Error => (p.danger, ic::ALERT_TRIANGLE),
    };
    div()
        .debug_selector(move || id.into())
        .w_full()
        .flex_none()
        .px(dlg(12.0))
        .py(dlg(8.0))
        .rounded(px(8.0))
        .bg(Rgba { a: 0.08, ..ink })
        .border_1()
        .border_color(Rgba { a: 0.28, ..ink })
        .flex()
        .flex_row()
        .items_start()
        .gap(dlg(8.0))
        .text_size(dlg(11.0))
        .text_color(ink)
        .child(div().flex_none().pt(px(2.0)).child(icon(glyph, 12.5, ink)))
        .child(div().flex_1().min_w_0().child(text))
}

/// Turns while something is being looked up.
pub fn spinner(id: impl Into<ElementId>, size: f32, ink: Rgba) -> impl IntoElement {
    icon(ic::REFRESH_CW, size, ink).with_animation(id, Animation::new(Duration::from_millis(900)).repeat(), |glyph, t| {
        glyph.with_transformation(Transformation::rotate(percentage(t)))
    })
}

impl MossdlAppView {
    /// A dialog: title, a body that scrolls when the window is low, and a footer that stays in view.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn dialog(
        &self,
        tone: Tone,
        glyph: &'static str,
        title: impl Into<SharedString>,
        subtitle: impl Into<SharedString>,
        width: f32,
        body: Div,
        footer: Div,
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> ObservedStatefulDiv {
        self.dialog_inner(tone, glyph, title.into(), subtitle.into(), width, body, footer, p, cx)
    }

    #[allow(clippy::too_many_arguments)]
    fn dialog_inner(
        &self,
        tone: Tone,
        glyph: &'static str,
        title: SharedString,
        subtitle: SharedString,
        width: f32,
        body: Div,
        footer: Div,
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> ObservedStatefulDiv {
        let (ink, soft, line) = match tone {
            Tone::Info => (p.fg_accent, p.accent_soft, p.accent_line),
            Tone::Warn => (p.warning, Rgba { a: 0.16, ..p.warning }, Rgba { a: 0.3, ..p.warning }),
            Tone::Error => (p.danger, Rgba { a: 0.15, ..p.danger }, Rgba { a: 0.3, ..p.danger }),
        };
        let badge = div()
            .flex_none()
            .size(dlg(30.0))
            .rounded(px(5.0))
            .bg(soft)
            .border_1()
            .border_color(line)
            .flex()
            .items_center()
            .justify_center()
            .child(icon(glyph, 16.0, ink));
        let words = div()
            .flex_1()
            .min_w_0()
            .flex()
            .flex_col()
            .child(div().text_size(dlg(13.5)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(title.clone()))
            .child(div().truncate().text_size(dlg(10.5)).text_color(p.fg_muted).child(subtitle));
        let close = press("modal-x", Role::Button, t("common.close"))
            .flex_none()
            .size(dlg(28.0))
            .rounded(px(5.0))
            .flex()
            .items_center()
            .justify_center()
            .hover(move |s| s.bg(p.bg_surface_3))
            .tooltip(hint(t("shellExt.closeEsc")))
            .child(icon(ic::CLOSE, 15.0, p.fg_muted))
            .on_click(cx.listener(|this, _, window, cx| {
                this.dispatch_with_window(UiAction::PressEscape, Some(window), cx);
            }));
        let card = div()
            .w_full()
            .min_h_0()
            .rounded(px(10.0))
            .bg(p.bg_modal)
            .border_1()
            .border_color(p.border_strong)
            .shadow_xl()
            .overflow_hidden()
            .flex()
            .flex_col()
            .child(
                div()
                    .flex_none()
                    .px(dlg(20.0))
                    .py(dlg(14.0))
                    .border_b_1()
                    .border_color(p.border_subtle)
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(dlg(10.0))
                    .child(badge)
                    .child(words)
                    .child(close),
            )
            // Not flex_1: the body is as high as its content until the window is too low.
            .child(div().id("modal-body").min_h_0().flex_shrink(1.0).overflow_y_scroll().child(body.px(dlg(20.0)).py(dlg(14.0))))
            .child(
                footer
                    .flex_none()
                    .px(dlg(20.0))
                    .py(dlg(12.0))
                    .border_t_1()
                    .border_color(p.border)
                    .bg(p.bg_surface),
            );
        div()
            .id("active-modal")
            .observe()
            .debug_selector(|| "active-modal".into())
            .role(Role::Dialog)
            .aria_label(title)
            .w(dlg(width))
            .max_w(relative(0.96))
            .max_h(relative(0.94))
            .flex()
            .flex_col()
            .on_click(|_, _, cx| cx.stop_propagation())
            .child(arrive(card, "dialog-arriving", 180, css(8.0)))
    }

    pub(crate) fn dialog_cancel(&self, p: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        button("modal-cancel", t("common.cancel"), None, ButtonKind::Secondary, true, p).min_w(dlg(90.0)).on_click(cx.listener(|this, _, window, cx| {
            this.dispatch_with_window(UiAction::PressEscape, Some(window), cx);
        }))
    }
}
