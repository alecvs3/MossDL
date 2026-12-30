//! What is seen of a crash: the window that opens in place of the dead one, and the line at the next start.

use std::path::Path;

use gpui_kit::component::scroll::ScrollableElement as _;
use gpui_kit::*;
use serde_json::json;

use crate::clipboard::copy_text;
use crate::crash::{Crashed, LastCrash};
use crate::i18n::{t, tr};
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette, MONO_FONT};
use crate::widgets::{button, ButtonKind};

pub const CRASH_WINDOW: (f32, f32) = (640.0, 520.0);

/// The only view of a program started with `--crash-report`. There is no engine behind it.
pub struct CrashView {
    crashed: Crashed,
    report: Result<String, String>,
    /// The first line under the title: what went wrong.
    message: String,
    copied: bool,
    failed: Option<String>,
    palette: UiPalette,
    scroll: ScrollHandle,
}

impl CrashView {
    pub fn new(crashed: Crashed, theme: &str) -> Self {
        let report = crashed.take();
        let message = report.as_deref().ok().and_then(|text| text.lines().find_map(|line| line.strip_prefix("Message: "))).unwrap_or_default().to_string();
        Self { crashed, report, message, copied: false, failed: None, palette: UiPalette::for_theme(theme), scroll: ScrollHandle::new() }
    }

    fn copy(&mut self, cx: &mut Context<Self>) {
        let Ok(report) = &self.report else { return };
        copy_text(report.clone(), cx);
        self.copied = true;
        cx.notify();
    }

    fn restart(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        match self.crashed.start_again() {
            Ok(()) => window.remove_window(),
            Err(error) => {
                self.failed = Some(error);
                cx.notify();
            }
        }
    }
}

impl Render for CrashView {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        crate::crash::crash_if_asked("crash");
        let p = self.palette;
        let shown = match &self.report {
            Ok(report) => report.clone(),
            Err(error) => error.clone(),
        };
        let copy = if self.copied { t("common.copied") } else { t("native.copyReport") };
        div()
            .id("crash")
            .observe()
            .size_full()
            .p(css(20.0))
            .bg(p.bg_base)
            .text_color(p.fg_primary)
            .flex()
            .flex_col()
            .gap(css(10.0))
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap(css(10.0))
                    .child(icon(ic::ALERT_TRIANGLE, 24.0, p.danger))
                    .child(div().text_size(css(16.0)).font_weight(FontWeight::SEMIBOLD).child(t("exploreExt.errorBoundaryTitle"))),
            )
            .child(div().text_size(css(12.0)).text_color(p.fg_secondary).child(t("exploreExt.errorBoundaryMessage")))
            .children((!self.message.is_empty()).then(|| {
                let message = div().id("crash-message").observe().role(Role::Alert).aria_label(self.message.clone());
                message.text_size(css(12.0)).text_color(p.danger).child(self.message.clone())
            }))
            .child(
                div()
                    .relative()
                    .flex_1()
                    .min_h_0()
                    .rounded(px(6.0))
                    .bg(p.bg_surface)
                    .border_1()
                    .border_color(p.border)
                    .child(
                        div()
                            .id("crash-report")
                            .size_full()
                            .track_scroll(&self.scroll)
                            .overflow_y_scroll()
                            .p(css(10.0))
                            .font_family(MONO_FONT)
                            .text_size(css(10.5))
                            .text_color(p.fg_muted)
                            .child(shown),
                    )
                    .vertical_scrollbar(&self.scroll),
            )
            .children(self.failed.clone().map(|error| div().text_size(css(11.0)).text_color(p.danger).child(error)))
            .child(
                div()
                    .flex()
                    .justify_end()
                    .gap(css(8.0))
                    .child(button("crash-close", t("common.close"), None, ButtonKind::Secondary, true, p).on_click(|_, window, _| window.remove_window()))
                    .child(
                        button("crash-copy", copy, Some(ic::COPY), ButtonKind::Secondary, self.report.is_ok(), p)
                            .on_click(cx.listener(|this, _, _, cx| this.copy(cx))),
                    )
                    .child(
                        button("crash-restart", t("native.restartApp"), Some(ic::REFRESH_CW), ButtonKind::Primary, true, p)
                            .on_click(cx.listener(|this, _, window, cx| this.restart(window, cx))),
                    ),
            )
    }
}

impl MossdlAppView {
    /// Tells the log about a crash of the last run, and the user if no crash window could.
    pub fn report_last_crash(&mut self, data_dir: &Path, cx: &mut Context<Self>) {
        let Some(LastCrash { report, offered }) = crate::crash::last_crash(data_dir) else { return };
        let message = report.lines().find_map(|line| line.strip_prefix("Message: ")).unwrap_or("no message");
        let event = json!({
            "level": "ERROR", "tier": "ui", "subsystem": "ui:crash", "message": format!("MossDL crashed in its last run: {message}"),
            "context": { "report": report },
        });
        self.call("log_event", event, cx, |_, answer, _| {
            if let Err(error) = answer {
                eprintln!("[mossdl-ui] [CRASH] not logged: {error}");
            }
        });
        if !offered {
            self.last_crash = Some(report);
        }
    }

    pub(crate) fn render_crash_banner(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        let report = self.last_crash.clone()?;
        let text = tr("native.crashedLast");
        Some(
            div()
                .debug_selector(|| "crash-banner".into())
                .flex_none()
                .w_full()
                .px(css(12.0))
                .py(css(7.0))
                .border_b_1()
                .border_color(p.border_subtle)
                .bg(Rgba { a: 0.10, ..p.danger })
                .flex()
                .items_center()
                .gap(css(8.0))
                .text_size(css(12.0))
                .text_color(p.fg_strong)
                .child(icon(ic::ALERT_TRIANGLE, 15.0, p.danger))
                .child(div().id("crash-text").observe().role(Role::Status).aria_label(text.clone()).flex_1().min_w_0().truncate().child(text))
                .child(button("crash-banner-copy", t("native.copyReport"), None, ButtonKind::Primary, true, p).on_click(cx.listener(move |this, _, _, cx| {
                    copy_text(report.clone(), cx);
                    this.push_toast(t("exploreExt.devLogReportCopied"));
                    cx.notify();
                })))
                .child(button("crash-banner-dismiss", t("shellExt.dismiss"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| {
                    this.last_crash = None;
                    cx.notify();
                }))),
        )
    }
}
