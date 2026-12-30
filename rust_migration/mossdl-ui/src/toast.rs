//! The message at the bottom right: one at a time, with up to two things to do about it.

use std::rc::Rc;
use std::time::Duration;

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

use crate::explore_parts::press;
use crate::form_parts::hint;
use crate::i18n::t;
use crate::icons::{ic, icon};
use crate::motion::{arrive, leave};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};

/// How long a message fades out, in milliseconds: `.toast.leaving`.
const LEAVING: u64 = 250;

type Run = Rc<dyn Fn(&mut MossdlAppView, &mut Window, &mut Context<MossdlAppView>)>;

#[derive(Clone)]
pub struct ToastAction {
    label: SharedString,
    run: Run,
}

impl ToastAction {
    pub fn new(label: impl Into<SharedString>, run: impl Fn(&mut MossdlAppView, &mut Window, &mut Context<MossdlAppView>) + 'static) -> Self {
        Self { label: label.into(), run: Rc::new(run) }
    }
}

#[derive(Default)]
pub struct ToastUi {
    actions: Vec<ToastAction>,
    /// Kept on screen at least this long, for news that matters.
    at_least: Duration,
    /// Counts messages; `timed` is the last one with a timer.
    serial: u64,
    timed: u64,
    /// It is fading out.
    leaving: bool,
}

impl MossdlAppView {
    pub fn push_toast(&mut self, msg: impl Into<String>) {
        self.push_toast_with(msg, Vec::new());
    }

    pub(crate) fn push_toast_with(&mut self, msg: impl Into<String>, actions: Vec<ToastAction>) {
        self.model.toasts = vec![msg.into()];
        self.toast_ui.actions = actions;
        self.toast_ui.at_least = Duration::ZERO;
        self.toast_ui.serial += 1;
        self.toast_ui.leaving = false;
    }

    pub(crate) fn push_toast_for(&mut self, at_least: Duration, msg: impl Into<String>, actions: Vec<ToastAction>) {
        self.push_toast_with(msg, actions);
        self.toast_ui.at_least = at_least;
    }

    /// Called while a message is on screen: takes it away once there was time to read it.
    pub(crate) fn expire_toast(&mut self, msg: &str, cx: &mut Context<Self>) {
        let serial = self.toast_ui.serial;
        if std::mem::replace(&mut self.toast_ui.timed, serial) == serial {
            return;
        }
        let shortest = if self.toast_ui.actions.is_empty() { 3000 } else { 8000 };
        let shown = Duration::from_millis((60 * msg.chars().count() as u64).max(shortest)).max(self.toast_ui.at_least);
        let timer = cx.background_executor().timer(shown);
        cx.spawn(async move |this, cx| {
            timer.await;
            // The window can close first.
            let _ = this.update(cx, |this, cx| {
                if this.toast_ui.serial == serial {
                    this.dismiss_toast(cx);
                }
            });
        })
        .detach();
    }

    fn dismiss_toast(&mut self, cx: &mut Context<Self>) {
        cx.notify();
        if cx.reduce_motion() {
            return self.model.toasts.clear();
        }
        if std::mem::replace(&mut self.toast_ui.leaving, true) {
            return;
        }
        let serial = self.toast_ui.serial;
        let faded = cx.background_executor().timer(Duration::from_millis(LEAVING));
        cx.spawn(async move |this, cx| {
            faded.await;
            // The window can close first.
            let _ = this.update(cx, |this, cx| {
                // A newer message stays.
                if this.toast_ui.serial == serial {
                    this.model.toasts.clear();
                    cx.notify();
                }
            });
        })
        .detach();
    }

    pub(crate) fn render_toast_pill(&self, msg: &str, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let mut pill = div()
            .id("toast-pill")
            .occlude()
            .observe()
            .debug_selector(|| "toast-pill".into())
            .role(Role::Status)
            .aria_label(msg.to_string())
            .absolute()
            // The buttons of an open dialog are on the right.
            .map(|pill| if self.model.modal_stack.is_empty() { pill.right(rems(1.0)) } else { pill.left(rems(1.0)) })
            // Explore has "Add to Downloads" at the bottom right; the message stays above it.
            .bottom(rems(if self.model.active_page == "explore" { 5.9 } else { 3.1 }))
            .max_w(rems(34.0))
            .pl(css(14.0))
            .pr(css(6.0))
            .py(css(6.0))
            .rounded(px(8.0))
            .bg(p.bg_modal)
            .border_1()
            .border_color(p.border_strong)
            .shadow_md()
            .flex()
            .flex_row()
            .items_center()
            .gap(css(6.0))
            .child(div().min_w_0().mr(css(6.0)).text_size(css(12.0)).text_color(p.fg_primary).child(msg.to_string()));
        for (n, action) in self.toast_ui.actions.iter().enumerate() {
            let run = action.run.clone();
            pill = pill.child(
                press(format!("toast-action-{n}"), Role::Button, action.label.clone())
                    .flex_none()
                    .h(css(26.0))
                    .px(css(9.0))
                    .rounded(px(5.0))
                    .flex()
                    .items_center()
                    .whitespace_nowrap()
                    .text_size(css(12.0))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(p.fg_accent)
                    .hover(move |s| s.bg(p.accent_soft))
                    .child(action.label.clone())
                    .on_click(cx.listener(move |this, _, window, cx| {
                        cx.stop_propagation();
                        if this.toast_ui.leaving {
                            return;
                        }
                        this.dismiss_toast(cx);
                        run(this, window, cx);
                        cx.notify();
                    })),
            );
        }
        let pill = pill.child(
            press("toast-dismiss", Role::Button, t("shellExt.dismiss"))
                .flex_none()
                .size(css(26.0))
                .rounded(px(5.0))
                .flex()
                .items_center()
                .justify_center()
                .hover(move |s| s.bg(p.bg_surface_3))
                .tooltip(hint(t("shellExt.dismiss")))
                .child(icon(ic::CLOSE, 13.0, p.fg_muted))
                .on_click(cx.listener(|this, _, window, cx| {
                    cx.stop_propagation();
                    this.dismiss_toast(cx);
                    this.refocus_root(window, cx);
                })),
        );
        let serial = self.toast_ui.serial;
        if self.toast_ui.leaving {
            leave(pill, ("toast-leaving", serial), LEAVING, css(6.0))
        } else {
            arrive(pill, ("toast-arriving", serial), 160, css(6.0))
        }
    }
}
