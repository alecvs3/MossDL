//! The details of one download, sliding up from the bottom of the page.

use std::time::Duration;

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::downloads::DownloadItem;
use serde_json::{json, Value};

use crate::activity_view::short_time;
use crate::archive_retry::locked;
use crate::download_menu::RowAction;
use crate::downloads_view::provider_label;
use crate::file_kind::kind_of;
use crate::i18n::{fill, t};
use crate::icons::{ic, icon};
use crate::other_hosts::explorable_page;
use crate::shell_view::MossdlAppView;
use crate::speed_chart::{peak_and_average, sample_at, SpeedChart};
use crate::task_status::{Failure, badge, browser_page, failure_of, file_path, stop_reason, waits_for_user, Fix};
use crate::test_hook::ObserveExt as _;
use crate::theme::{format_bytes, format_eta, format_speed, UiPalette, MONO_FONT};
use crate::widgets::{button, icon_button, pill, ButtonKind, Reachable as _};

/// A file check: running, answered or not possible.
pub(crate) enum Check {
    Running,
    Done(Value),
    Failed(String),
}

impl MossdlAppView {
    pub(crate) fn render_details_sheet(&self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Option<AnyElement> {
        let id = self.model.details_sheet_id.as_ref()?;
        let item = self.model.downloads.iter().find(|d| &d.id == id)?;
        let body = div()
            .id("details-body")
            .flex_1()
            .min_h_0()
            .overflow_y_scroll()
            .children(self.render_sheet_notice(item, p, cx))
            .child(
                div()
                    .flex()
                    .flex_row()
                    .min_h(rems(11.5))
                    .child(self.render_sheet_facts(item, p, cx))
                    .child(self.render_sheet_chart(item, p, cx)),
            )
            .children(self.render_sheet_check(item, p, cx))
            .child(self.render_sheet_link(item, p, cx));
        let sheet = div()
            .id("details-sheet")
            .observe()
            .debug_selector(|| "details-sheet".into())
            .role(Role::Dialog)
            .aria_label(format!("{}: {}", t("downloads.actions.details"), item.name))
            .occlude()
            .absolute()
            .left_0()
            .right_0()
            .bottom_0()
            .max_h(window.viewport_size().height * 0.54)
            .rounded_t(px(12.0))
            .bg(p.bg_menu)
            .border_1()
            .border_color(p.border_strong)
            .shadow_xl()
            .flex()
            .flex_col()
            .child(self.render_sheet_header(item, p, cx))
            .child(body);
        let slide = Animation::new(Duration::from_millis(220)).with_easing(ease_out_quint());
        let moved = div().absolute().inset_0().child(sheet).with_animation("details-slide", slide, |sheet, t| {
            sheet.top(rems(3.0 * (1.0 - t))).opacity(t)
        });
        Some(moved.into_any_element())
    }

    fn render_sheet_header(&self, item: &DownloadItem, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let kind = kind_of(&item.name, None);
        let mut bar = div()
            .flex_none()
            .px(rems(1.0))
            .py(rems(0.65))
            .border_b_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_row()
            .items_center()
            .gap(rems(0.45))
            .child(icon(kind.icon, 16.0, kind.tint()))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .truncate()
                    .text_ellipsis_middle()
                    .text_size(rems(0.86))
                    .font_weight(FontWeight::BOLD)
                    .text_color(p.fg_primary)
                    .child(item.name.clone()),
            );
        if file_path(item).is_some() {
            for (action, label, glyph, kind) in [
                (RowAction::Open, t("common.open"), ic::EXTERNAL_LINK, ButtonKind::Primary),
                (RowAction::OpenWith, t("shellExt.openWith"), ic::LAYERS, ButtonKind::Secondary),
                (RowAction::Folder, t("downloads.actions.revealInFolder"), ic::FOLDER, ButtonKind::Secondary),
            ] {
                bar = bar.child(self.sheet_button(action, label, Some(glyph), kind, &item.id, p, cx));
            }
        }
        bar.child(icon_button("sheet-close", t("common.close"), ic::CLOSE, p.fg_primary, p).on_click(cx.listener(
            |this, _, window, cx| {
                this.model.details_sheet_id = None;
                this.refocus_root(window, cx);
                cx.notify();
            },
        )))
    }

    #[allow(clippy::too_many_arguments)]
    fn sheet_button(
        &self,
        action: RowAction,
        label: &str,
        glyph: Option<&'static str>,
        kind: ButtonKind,
        id: &str,
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> impl IntoElement + use<> {
        let ids = [id.to_string()];
        button(&format!("sheet-{}", action.id()), label, glyph, kind, true, p)
            .on_click(cx.listener(move |this, _, window, cx| this.run_row_action(action, &ids, window, cx)))
    }

    /// Why the download stands still and the one or two things that help.
    fn render_sheet_notice(&self, item: &DownloadItem, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        let task = self.raw_task(&item.id);
        let failed = item.normalized_status() == "failed";
        let known = failure_of(item, task);
        let title = match known {
            Some(failure) => failure.title(),
            None if failed => t("settings.rows.notifFailed").into(),
            None => badge(item, task, p).label,
        };
        let reason = if known.is_some() { item.error.clone() } else { stop_reason(item, task) };
        let archive = locked(task);
        if !failed && !waits_for_user(item, task) && reason.is_none() && archive.is_none() {
            return None;
        }
        let ink = if failed { p.danger } else { p.warning };
        let mut words = div()
            .flex_1()
            .min_w_0()
            .child(div().text_size(rems(0.8)).font_weight(FontWeight::SEMIBOLD).text_color(ink).child(title));
        for text in known.map(Failure::help).into_iter().chain(reason) {
            words = words.child(div().text_size(rems(0.75)).text_color(p.fg_secondary).child(text));
        }
        if task["user_action"] == "quota" {
            words = words.child(self.render_quota_ways(&item.id, task["user_challenge"]["scope"] != "account", p, cx));
        }
        let mut notice = div()
            .mx(rems(1.0))
            .mt(rems(0.75))
            .p(rems(0.75))
            .rounded(px(7.0))
            .bg(Rgba { a: 0.08, ..ink })
            .border_1()
            .border_color(Rgba { a: 0.25, ..ink })
            .flex()
            .flex_row()
            .items_center()
            .gap(rems(0.6))
            .child(icon(ic::ALERT_TRIANGLE, 16.0, ink))
            .child(words);
        let account = matches!(task["user_action"].as_str(), Some("login" | "account" | "session_required" | "quota"));
        let fix = known.map_or(if account { Fix::Account } else { Fix::Retry }, |f| f.fix);
        let place = match fix {
            Fix::Account => Some((t("settingsExt.addAccountBtn"), "settings", Some("accounts"))),
            Fix::MediaSettings => Some((t("shellExt.mediaSettingsLink"), "settings", Some("media"))),
            Fix::Connections => Some((t("nav.connections"), "routes", None)),
            Fix::Retry | Fix::None => None,
        };
        if let Some((label, page, tab)) = place {
            notice = notice.child(button("sheet-fix", label, None, ButtonKind::Secondary, true, p).on_click(cx.listener(
                move |this, _, window, cx| {
                    this.model.details_sheet_id = None;
                    match tab {
                        Some(tab) => this.open_settings_tab(tab, (tab == "media").then_some("mediaFfmpegPath"), window, cx),
                        None => drop(this.dispatch_with_window(UiAction::Navigate(page.into()), Some(window), cx)),
                    }
                },
            )));
        }
        if let Some(host) = self.shared_hosts(&[item]).first() {
            let label = fill("shellExt.useHostInstead", &[("host", host)]);
            notice = notice.child(self.sheet_button(RowAction::UseHost(0), &label, None, ButtonKind::Secondary, &item.id, p, cx));
        }
        if explorable_page(item, task).is_some() {
            notice = notice.child(self.sheet_button(RowAction::Explore, t("shellExt.openInExplore"), None, ButtonKind::Secondary, &item.id, p, cx));
        }
        if browser_page(item, task).is_some() {
            notice = notice.child(self.sheet_button(RowAction::Browser, t("routesExt.openInBrowser"), None, ButtonKind::Secondary, &item.id, p, cx));
        }
        if archive.is_some() {
            notice = notice.child(self.sheet_button(RowAction::Password, t("native.enterPassword"), Some(ic::KEY), ButtonKind::Secondary, &item.id, p, cx));
        } else if fix != Fix::None {
            let (action, label) =
                if item.normalized_status() == "paused" { (RowAction::Resume, t("downloads.actions.resume")) } else { (RowAction::Retry, t("common.retry")) };
            notice = notice.child(self.sheet_button(action, label, None, ButtonKind::Secondary, &item.id, p, cx));
        }
        Some(notice)
    }

    fn render_sheet_facts(&self, item: &DownloadItem, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let task = self.raw_task(&item.id);
        let status = badge(item, task, p);
        let unknown = || t("common.unknown").to_string();
        let added = item.created_at.or(task["started_at"].as_f64()).map_or_else(unknown, short_time);
        let line = |name: &'static str, value: AnyElement| {
            div()
                .flex()
                .flex_row()
                .items_center()
                .min_h(rems(1.45))
                .child(div().w(rems(4.4)).flex_none().text_size(rems(0.74)).text_color(p.fg_subtle).child(name))
                .child(div().flex_1().min_w_0().truncate().text_size(rems(0.74)).text_color(p.fg_secondary).child(value))
        };
        let mono = |text: String| div().font_family(MONO_FONT).truncate().child(text).into_any_element();
        let size = if item.size > 0 { format_bytes(item.size) } else { unknown() };
        let folder = item.destination.clone();
        let id = item.id.clone();
        div()
            .w(rems(20.0))
            .flex_none()
            .px(rems(1.0))
            .py(rems(0.7))
            .child(line(t("downloads.columns.status"), div().flex().child(pill(status.label, status.tint)).into_any_element()))
            .child(line(t("shellExt.detailSource"), provider_label(item.provider.as_deref()).into_any_element()))
            .child(line(t("shellExt.detailAdded"), added.into_any_element()))
            .child(line(t("shellExt.detailSize"), mono(size)))
            .child(line(t("shellExt.detailDone"), mono(format!("{} ({}%)", format_bytes(item.completed_bytes), item.percent()))))
            .child(line(t("routesExt.timeLeft"), mono(format_eta(item.size, item.completed_bytes, item.speed_bps))))
            .child(line(
                t("native.savedTo"),
                div()
                    .id("sheet-path")
                    .observe()
                    .role(Role::Button)
                    .reachable(p)
                    .aria_label(t("common.openFolder"))
                    .cursor_pointer()
                    .truncate()
                    .hover(move |s| s.text_color(p.fg_accent))
                    .on_click(cx.listener(move |this, _, window, cx| {
                        this.run_row_action(RowAction::Folder, std::slice::from_ref(&id), window, cx)
                    }))
                    .child(if folder.is_empty() { unknown() } else { folder })
                    .into_any_element(),
            ))
    }

    fn render_sheet_chart(&self, item: &DownloadItem, p: UiPalette, cx: &mut Context<Self>) -> AnyElement {
        let chart = div().flex_1().min_w_0().border_l_1().border_color(p.border);
        let running = item.normalized_status() == "downloading";
        let log = self.live.speeds.get(&item.id).filter(|log| log.speeds.len() > 1 && log.speeds.iter().any(|speed| *speed > 0.0));
        let Some(log) = log else {
            let text = if running { t("native.measuringSpeed") } else { t("native.noSpeedYet") };
            return chart.flex().items_center().justify_center().text_size(rems(0.75)).text_color(p.ink(40)).child(text).into_any_element();
        };
        let speeds: Vec<f32> = log.speeds.iter().copied().collect();
        let (peak, average) = peak_and_average(&speeds);
        let (area, count) = (self.downloads_ui.chart_area.clone(), speeds.len());
        let marked = self.downloads_ui.chart_marked.filter(|index| *index < count);
        // Under the pointer the speed of that moment takes the place of the current one.
        let (when, speed) = match marked {
            Some(index) => (log.when(index), speeds[index] as f64),
            None => (t("shellExt.chartNow").into(), item.speed_bps),
        };
        let now = format!("{when} {}", format_speed(speed));
        let mono = |size: f32, ink: Rgba| div().flex_none().font_family(MONO_FONT).text_size(rems(size / 16.0)).whitespace_nowrap().text_color(ink);
        let fact = |label: &'static str, speed: f32| {
            mono(10.0, p.ink(40)).flex().gap(rems(0.3)).child(t(label)).child(div().text_color(p.ink(70)).child(format_speed(speed as f64)))
        };
        let title = div()
            .min_w_0()
            .truncate()
            .text_size(rems(0.625))
            .font_weight(FontWeight::SEMIBOLD)
            .text_color(p.ink(40))
            .child(t("shellExt.transferSpeed").to_uppercase());
        let heading = div()
            .flex_none()
            .px(rems(0.75))
            .pt(rems(0.6))
            .pb(rems(0.35))
            .flex()
            .flex_row()
            .items_center()
            .gap(rems(0.65))
            .child(title)
            .child(fact("shellExt.chartPeak", peak))
            .child(fact("shellExt.chartAvg", average))
            .child(div().flex_1())
            .children(marked.map(|_| mono(9.5, p.ink(60)).px(rems(0.35)).rounded(px(4.0)).bg(p.surface(8.0)).child(when)))
            .child(mono(12.0, p.fg_accent).font_weight(FontWeight::SEMIBOLD).debug_selector(|| "sheet-chart-speed".into()).child(format_speed(speed)));
        let stage = div()
            .id("sheet-chart")
            .observe()
            .role(Role::Image)
            .aria_label(format!("{}: {now}", t("shellExt.transferSpeed")))
            .debug_selector(|| "sheet-chart".into())
            .flex_1()
            .min_h(rems(6.0))
            .cursor(CursorStyle::Crosshair)
            .on_mouse_move(cx.listener(move |this, event: &MouseMoveEvent, _, cx| {
                let marked = sample_at(this.downloads_ui.chart_area.get(), event.position.x, count);
                if std::mem::replace(&mut this.downloads_ui.chart_marked, marked) != marked {
                    cx.notify();
                }
            }))
            .on_hover(cx.listener(|this, inside: &bool, _, cx| {
                if !inside {
                    this.downloads_ui.chart_marked = None;
                    cx.notify();
                }
            }))
            .child(SpeedChart::new(&item.id, log, marked, area, running, p));
        chart.flex().flex_col().child(heading).child(stage).into_any_element()
    }

    /// SHA-512 of the finished file, worked out by the engine on request.
    fn render_sheet_check(&self, item: &DownloadItem, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        let path = file_path(item)?;
        let state = self.downloads_ui.checks.get(&item.id);
        let running = matches!(state, Some(Check::Running));
        let id = item.id.clone();
        let start = cx.listener(move |this, _, _, cx| {
            this.downloads_ui.checks.insert(id.clone(), Check::Running);
            let params = json!({ "path": path, "algorithm": "sha512", "task_id": id });
            let id = id.clone();
            this.call("verify_download", params, cx, move |this, answer, _| {
                this.downloads_ui.checks.insert(id, answer.map_or_else(Check::Failed, Check::Done));
            });
            cx.notify();
        });
        let mut check = button("sheet-verify", if running { t("common.checking") } else { t("shellExt.verifySha512") }, Some(ic::CHECK), ButtonKind::Secondary, !running, p);
        if !running {
            check = check.on_click(start);
        }
        let (text, ink) = match state {
            Some(Check::Done(answer)) => {
                let wrong = answer["state"] == "corrupt" || answer["size_ok"] == false;
                let hash = answer["observed_checksum"].as_str().unwrap_or(t("shellExt.noChecksumReturned"));
                let note = answer["reason"].as_str().map(|r| format!(" · {r}")).unwrap_or_default();
                (format!("{hash}{note}"), if wrong { p.warning } else if answer["state"] == "verified" { p.success } else { p.fg_muted })
            }
            Some(Check::Failed(error)) => (error.clone(), p.danger),
            _ => (t("shellExt.computeSha512Title").into(), p.fg_subtle),
        };
        Some(self.sheet_strip(ic::SHIELD, text, ink, p).child(check))
    }

    fn render_sheet_link(&self, item: &DownloadItem, p: UiPalette, cx: &mut Context<Self>) -> Div {
        self.sheet_strip(ic::LINK, item.url.clone(), p.fg_subtle, p).child(self.sheet_button(
            RowAction::Copy,
            t("common.copy"),
            Some(ic::COPY),
            ButtonKind::Secondary,
            &item.id,
            p,
            cx,
        ))
    }

    fn sheet_strip(&self, glyph: &'static str, text: String, ink: Rgba, p: UiPalette) -> Div {
        div()
            .px(rems(1.0))
            .py(rems(0.5))
            .border_t_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_row()
            .items_center()
            .gap(rems(0.6))
            .child(icon(glyph, 13.0, p.fg_subtle))
            .child(div().flex_1().min_w_0().truncate().font_family(MONO_FONT).text_size(rems(0.7)).text_color(ink).child(text))
    }
}
