//! How the log panel looks: always dark, like a terminal. Layout of `DevLogConsole.tsx` and `DevLogRow.tsx`.

use std::rc::Rc;

use gpui_kit::component::scroll::ScrollableElement as _;
use gpui_kit::*;
use serde_json::Value;

use crate::explore_parts::press;
use crate::form_parts::{hint, text_field};
use crate::i18n::{fill, t};
use crate::icons::{ic, icon};
use crate::log_console::LogConsole;
use crate::log_lines::{Level, Line, CATEGORIES};
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::theme::{css, UiPalette, MONO_FONT};
use crate::widgets::{menu_panel, menu_row};

/// A closed line, in the current app's CSS pixels.
const LINE: f32 = 26.0;

fn ink(level: Level, p: UiPalette) -> Rgba {
    match level {
        Level::Error => p.danger,
        Level::Warn => p.warning,
        Level::Info => p.fg_accent,
        Level::Debug => p.fg_muted,
    }
}

/// The current app's labels begin with a picture character; here the icon is drawn.
fn words(label: &'static str) -> &'static str {
    label.trim_start_matches(|c: char| !c.is_alphanumeric())
}

/// A small button of the panel's own; `on` paints it in `tint`.
fn chip(id: impl Into<String>, label: impl Into<SharedString>, on: bool, tint: Rgba, p: UiPalette) -> ObservedStatefulDiv {
    press(id, Role::Button, label)
        .aria_selected(on)
        .flex_none()
        .h(css(23.0))
        .px(css(8.0))
        .rounded(px(4.0))
        .border_1()
        .border_color(if on { Rgba { a: 0.6, ..tint } } else { p.border })
        .bg(if on { Rgba { a: 0.18, ..tint } } else { p.bg_surface_2 })
        .hover(move |s| s.bg(p.bg_surface_3))
        .flex()
        .items_center()
        .gap(css(5.0))
        .whitespace_nowrap()
        .text_size(css(11.0))
        .text_color(if on { tint } else { p.fg_muted })
}

fn action(id: &str, label: &'static str, about: &'static str, glyph: &'static str, p: UiPalette) -> ObservedStatefulDiv {
    chip(id, about, false, p.fg_accent, p).tooltip(hint(about)).child(icon(glyph, 11.0, p.fg_muted)).children((!label.is_empty()).then(|| words(label)))
}

impl LogConsole {
    fn render_tools(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let levels = std::iter::once(None).chain(Level::ALL.map(Some)).map(|level| {
            let name = level.map_or("ALL", Level::name);
            let count = self.count(level);
            let red = level == Some(Level::Error) && count > 0;
            chip(format!("log-{}", name.to_lowercase()), format!("{name} {count}"), self.filter.level == level, p.fg_accent, p)
                .font_weight(FontWeight::SEMIBOLD)
                .child(name)
                .child(div().px(css(4.0)).rounded(px(3.0)).bg(rgba(0x0000004d)).text_size(css(10.0)).text_color(if red { p.danger } else { p.fg_muted }).child(count.to_string()))
                .on_click(cx.listener(move |this, _, _, cx| this.show_level(level, cx)))
        });
        let follow = if self.following { t("exploreExt.devLogAutoScrollOn") } else { t("exploreExt.devLogAutoScrollOff") };
        div()
            .flex_none()
            .px(css(12.0))
            .py(css(7.0))
            .bg(p.bg_toolbar)
            .border_b_1()
            .border_color(p.border)
            .flex()
            .flex_wrap()
            .items_center()
            .gap(css(6.0))
            .children(levels)
            .child(self.render_subsystem(p, cx))
            .child(div().flex_1().min_w(css(150.0)).child(text_field("log-search", t("exploreExt.devLogSearchPlaceholder"), &self.search, Some(ic::SEARCH), p)))
            .child(
                chip("log-follow", follow, self.following, p.success, p)
                    .tooltip(hint(t("exploreExt.devLogAutoScrollTitle")))
                    .child(follow)
                    .on_click(cx.listener(|this, _, _, cx| this.follow(!this.following, cx))),
            )
            .child(action("log-copy", t("exploreExt.devLogCopyFiltered"), t("exploreExt.devLogCopyFilteredTitle"), ic::COPY, p).on_click(cx.listener(|this, _, _, cx| this.copy_shown(cx))))
            .child(action("log-report", t("exploreExt.devLogReport"), t("exploreExt.devLogCopyReportTitle"), ic::CLIPBOARD_LIST, p).on_click(cx.listener(|this, _, _, cx| this.copy_report(cx))))
            .child(action("log-clear", t("exploreExt.devLogClear"), t("exploreExt.devLogClearTitle"), ic::TRASH, p).on_click(cx.listener(|this, _, _, cx| this.clear(cx))))
            .children((!self.alone).then(|| {
                action("log-pop-out", t("exploreExt.devLogPopOut"), t("exploreExt.devLogPopOutTitle"), ic::EXTERNAL_LINK, p).on_click(cx.listener(|this, _, window, cx| {
                    let app = this.app.clone();
                    window.defer(cx, move |window, cx| {
                        if app.update(cx, |app, cx| app.pop_out_logs(window, cx)).is_err() {
                            eprintln!("[mossdl-ui] [LOGS] no window for them: the main window is closed");
                        }
                    });
                }))
            }))
            .children((!self.alone).then(|| {
                action("log-close", "", t("exploreExt.devLogCloseTitle"), ic::CLOSE, p).on_click(cx.listener(|this, _, window, cx| {
                    let app = this.app.clone();
                    window.defer(cx, move |window, cx| {
                        if app.update(cx, |app, cx| app.close_logs(window, cx)).is_err() {
                            eprintln!("[mossdl-ui] [LOGS] the main window is closed");
                        }
                    });
                }))
            }))
    }

    fn render_subsystem(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let all = t("exploreExt.devLogAllSubsystems");
        let chosen = self.filter.subsystem.clone().unwrap_or_else(|| all.into());
        let button = chip("log-subsystem", chosen.clone(), self.filter.subsystem.is_some(), p.fg_accent, p)
            .max_w(css(190.0))
            .child(div().truncate().child(chosen))
            .child(icon(ic::CHEVRON_DOWN, 9.0, p.fg_subtle))
            .on_click(cx.listener(|this, _, _, cx| {
                this.picking = !this.picking;
                cx.notify();
            }));
        let mut place = div().relative().flex_none().child(button);
        if self.picking {
            let mut panel = menu_panel(p)
                .id("log-subsystems")
                .observe()
                .debug_selector(|| "log-subsystems".into())
                .role(Role::Menu)
                .min_w(css(180.0))
                .max_h(css(240.0))
                .overflow_y_scroll()
                .occlude()
                .on_mouse_down_out(cx.listener(|this, _, _, cx| {
                    this.picking = false;
                    cx.notify();
                }));
            for (at, name) in std::iter::once(None).chain(self.subsystems().into_iter().map(Some)).enumerate() {
                let checked = self.filter.subsystem == name;
                let label = name.clone().unwrap_or_else(|| all.into());
                panel = panel.child(menu_row(&format!("log-sub-{at}"), checked.then_some(ic::CHECK), checked, label, None, true, p).on_click(cx.listener(move |this, _, _, cx| {
                    this.filter.subsystem = name.clone();
                    this.picking = false;
                    this.pick(cx);
                })));
            }
            place = place.child(deferred(anchored().snap_to_window_with_margin(px(8.0)).child(panel)).with_priority(4));
        }
        place
    }

    fn render_categories(&self, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let chips = CATEGORIES.iter().enumerate().map(|(at, (id, label, _))| {
            chip(format!("log-cat-{id}"), t(label), self.filter.category == at, p.success, p).h(css(21.0)).text_size(css(10.5)).child(t(label)).on_click(cx.listener(move |this, _, _, cx| {
                this.filter.category = at;
                this.pick(cx);
            }))
        });
        div()
            .id("log-categories")
            .flex_none()
            .px(css(12.0))
            .py(css(5.0))
            .bg(p.bg_deep)
            .border_b_1()
            .border_color(p.border_subtle)
            .overflow_x_scroll()
            .flex()
            .items_center()
            .gap(css(6.0))
            .child(
                div()
                    .flex_none()
                    .text_size(css(10.0))
                    .font_weight(FontWeight::BOLD)
                    .text_color(p.fg_faint)
                    .child(t("exploreExt.devLogProcessDiagnostics").to_uppercase()),
            )
            .children(chips)
    }

    fn render_line(&self, at: usize, line: &Rc<Line>, p: UiPalette, cx: &mut Context<Self>) -> AnyElement {
        let open = self.unfolded.as_ref() == Some(&line.key);
        let ink = ink(line.level, p);
        let small = |text: String, color: Rgba| div().flex_none().text_size(css(10.0)).text_color(color).child(text);
        let head = press(format!("log-line-{at}"), Role::Row, format!("{} {} {}", line.word, line.subsystem, line.message))
            .aria_expanded(open)
            .h(css(LINE))
            .px(css(12.0))
            .flex()
            .items_center()
            .gap(css(8.0))
            .hover(move |s| s.bg(p.bg_surface_2))
            .on_click(cx.listener(move |this, _, _, cx| this.unfold(at, cx)))
            .child(icon(if open { ic::CHEVRON_DOWN } else { ic::CHEVRON_RIGHT }, 9.0, p.fg_faint))
            .child(small(line.time.clone(), p.fg_subtle).text_size(css(11.0)))
            .child(
                small(line.word.clone(), ink)
                    .px(css(6.0))
                    .rounded(px(3.0))
                    .border_1()
                    .border_color(Rgba { a: 0.4, ..ink })
                    .bg(Rgba { a: 0.18, ..ink })
                    .font_weight(FontWeight::BOLD),
            )
            .child(small(line.tier.clone(), p.fg_muted))
            .child(small(format!("[{}]", line.subsystem), p.fg_accent).text_size(css(11.0)))
            // One line; the whole text is in the unfolded part.
            .child(div().flex_1().min_w_0().truncate().text_color(if line.level == Level::Error { p.danger } else { p.fg_strong }).child(line.message.replace(['\r', '\n'], " ")))
            .children(line.duration().map(|ms| small(fill("exploreExt.devLogDurationMs", &[("ms", &format!("{}", (ms * 10.0).round() / 10.0))]), p.fg_muted)));
        let mut row = div().border_b_1().border_color(p.border_subtle).child(head);
        if open {
            row = row.bg(p.bg_surface_2).child(self.render_details(line, p, cx));
        }
        row.into_any_element()
    }

    fn render_details(&self, line: &Rc<Line>, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let copy = |id: &str, label: &'static str, what: &'static str, text: String, cx: &mut Context<Self>| {
            chip(id, label, false, p.fg_accent, p).h(css(20.0)).text_size(css(10.0)).child(label).on_click(cx.listener(move |this, _, _, cx| this.copy(text.clone(), what, cx)))
        };
        let boxed = |ink: Rgba, title: String, button: Option<ObservedStatefulDiv>, text: String| {
            div()
                .p(css(9.0))
                .rounded(px(4.0))
                .bg(Rgba { a: 0.06, ..ink })
                .border_1()
                .border_color(Rgba { a: 0.28, ..ink })
                .text_size(css(11.0))
                .text_color(ink)
                .child(div().flex().items_center().justify_between().gap(css(8.0)).child(div().min_w_0().font_weight(FontWeight::SEMIBOLD).child(title)).children(button))
                .children((!text.is_empty()).then(|| div().mt(css(4.0)).child(text)))
        };
        let mut details = div().px(css(16.0)).pl(css(36.0)).py(css(8.0)).bg(rgba(0x00000040)).flex().flex_col().gap(css(8.0));
        if line.message.contains('\n') {
            details = details.child(div().text_size(css(11.0)).text_color(p.fg_strong).child(line.message.clone()));
        }
        let error = &line.event["error"];
        if error.is_object() {
            let part = |name: &str| error[name].as_str().unwrap_or_default().to_string();
            let trace = part("traceback");
            let button = (!trace.is_empty()).then(|| copy("log-copy-trace", t("exploreExt.devLogCopyTraceback"), t("exploreExt.devLogTracebackLabel"), trace.clone(), cx));
            details = details.child(boxed(p.danger, format!("{}: {}", part("type"), part("message")), button, trace));
        }
        if line.event["context"].as_object().is_some_and(|context| !context.is_empty()) {
            let text = pretty(&line.event["context"]);
            let button = copy("log-copy-context", t("exploreExt.devLogCopyJson"), t("exploreExt.devLogContextJsonLabel"), text.clone(), cx);
            details = details.child(boxed(p.fg_accent, t("exploreExt.devLogContextMetadata").into(), Some(button), text));
        }
        details.child(div().flex().child(copy("log-copy-event", t("exploreExt.devLogCopyRawEventJson"), t("exploreExt.devLogRawEventLabel"), pretty(&line.event), cx)))
    }
}

fn pretty(value: &Value) -> String {
    format!("{value:#}")
}

impl Render for LogConsole {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let p = UiPalette::for_theme("midnight");
        let strip = |id: &'static str, text: String, ink: Rgba| {
            div().id(id).observe().role(Role::Status).aria_label(text.clone()).flex_none().w_full().py(css(3.0)).bg(Rgba { a: 0.25, ..ink }).text_center().text_size(css(11.0)).text_color(p.fg_primary).child(text)
        };
        let view = cx.entity();
        let rows = list(self.list.clone(), move |at, _, cx| {
            view.update(cx, |this, cx| match this.shown.get(at).cloned() {
                Some(line) => this.render_line(at, &line, p, cx),
                None => div().into_any_element(),
            })
        });
        let empty = self.shown.is_empty();
        div()
            .id("log-console")
            .observe()
            .debug_selector(|| "log-console".into())
            .size_full()
            .bg(p.bg_base)
            .text_color(p.fg_strong)
            .font_family(MONO_FONT)
            .text_size(css(12.0))
            .flex()
            .flex_col()
            .overflow_hidden()
            .child(self.render_tools(p, cx))
            .child(self.render_categories(p, cx))
            .children(self.note.clone().map(|note| strip("log-note", note, p.success)))
            .children(self.failed.clone().map(|error| strip("log-failed", error, p.danger)))
            .child(match empty {
                true => div().flex_1().flex().items_center().justify_center().text_color(p.fg_subtle).child(t("exploreExt.devLogEmpty")),
                false => div().relative().flex_1().min_h_0().child(rows.size_full()).vertical_scrollbar(&self.list),
            })
    }
}
