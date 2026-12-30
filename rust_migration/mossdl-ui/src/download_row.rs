//! One row of the Downloads list: a file, a package, or a file inside a package.
//! Cells render in the exact order and pixel widths resolved by `column_layout`.

use gpui_kit::component::input::Input;
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::downloads::{can_perform_transfer_action, package_status, DownloadItem, TransferAction};
use serde_json::Value;

use crate::activity_view::short_time;
use crate::archive_retry::locked;
use crate::column_header::column_cell;
use crate::column_layout::ResolvedColumn;
use crate::download_menu::RowAction;
use crate::downloads_view::{provider_label, Entry, Place};
use crate::file_kind::{kind_named, kind_of, Kind};
use crate::i18n::{fill, in_sentence, t};
use crate::icons::{ic, icon, picture};
use crate::motion::{arrow, count, Fill};
use crate::package_count::PackageCount;
use crate::page_table::{row_facts, RowFacts};
use crate::shell_view::MossdlAppView;
use crate::task_status::{badge, browser_page, file_path, stop_reason, Badge};
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, format_bytes, format_eta, format_speed, host_from_url, UiPalette, MONO_FONT};
use crate::widgets::{host_chip, icon_button, pill, progress_track, Reachable as _};

/// Everything a row shows, worked out before it is drawn.
struct Row {
    id: String,
    /// As it is read out; `title` and `count` are drawn.
    name: String,
    title: String,
    count: Option<PackageCount>,
    subtitle: String,
    alert: bool,
    kind: Kind,
    badge: Badge,
    status: &'static str,
    url: String,
    provider: String,
    folder: String,
    added: Option<f64>,
    done: u64,
    total: u64,
    speed: f64,
    percent: f32,
    selected: bool,
    focused: bool,
    ids: Vec<String>,
    package: Option<(String, bool)>,
    part: bool,
    actions: Vec<(RowAction, &'static str, &'static str)>,
}

const STATES: &[&str] = &[
    "downloading", "resolving", "preflight", "verifying", "postprocessing", "needs_user", "queued", "pending_probe", "paused",
    "retrying", "completed", "failed", "canceled",
];

impl MossdlAppView {
    pub(crate) fn raw_task(&self, id: &str) -> &Value {
        self.live.tasks.get(id).unwrap_or(&Value::Null)
    }

    fn task_row(&self, item: &DownloadItem, part: bool, p: UiPalette) -> Row {
        let task = self.raw_task(&item.id);
        let status = item.normalized_status();
        let reason = stop_reason(item, task);
        let when = task["started_at"].as_f64().or(item.created_at).map(short_time);
        let source = match when {
            Some(when) => format!("{} · {when}", provider_label(item.provider.as_deref())),
            None => provider_label(item.provider.as_deref()),
        };
        let selection = &self.model.selection;
        let mut actions = Vec::new();
        let accepts = |action| can_perform_transfer_action(status, action);
        if locked(task).is_some() {
            actions.push((RowAction::Password, t("native.enterPassword"), ic::KEY));
        }
        if browser_page(item, task).is_some() {
            actions.push((RowAction::Browser, t("routesExt.openInBrowser"), ic::EXTERNAL_LINK));
        }
        if matches!(status, "failed" | "canceled" | "needs_user") {
            actions.push((RowAction::Retry, t("common.retry"), ic::REFRESH_CW));
        } else if accepts(TransferAction::Pause) {
            actions.push((RowAction::Pause, t("downloads.actions.pause"), ic::PAUSE));
        } else if accepts(TransferAction::Resume) {
            actions.push((RowAction::Resume, t("downloads.actions.resume"), ic::PLAY));
        }
        if file_path(item).is_some() {
            actions.push((RowAction::Open, t("common.open"), ic::EXTERNAL_LINK));
            actions.push((RowAction::Folder, t("downloads.actions.revealInFolder"), ic::FOLDER));
        }
        actions.push((RowAction::Remove, t("common.remove"), ic::TRASH));
        Row {
            id: format!("row-{}", item.id),
            name: item.name.clone(),
            title: item.name.clone(),
            count: None,
            alert: reason.is_some(),
            subtitle: reason.map(|reason| format!("{source} · {reason}")).unwrap_or(source),
            kind: match task["category"].as_str() {
                Some(category) if category != "other" => kind_named(category),
                _ => kind_of(&item.name, None),
            },
            badge: badge(item, task, p),
            status: STATES.iter().find(|known| **known == status).copied().unwrap_or("queued"),
            url: item.url.clone(),
            provider: item.provider.clone().unwrap_or_default(),
            folder: item.destination.clone(),
            added: item.created_at.or_else(|| task["started_at"].as_f64()),
            done: item.completed_bytes,
            total: item.size,
            speed: item.speed_bps,
            percent: item.progress(),
            selected: selection.selected_ids.contains(&item.id),
            focused: selection.focused_id.as_ref() == Some(&item.id),
            ids: vec![item.id.clone()],
            package: None,
            part,
            actions,
        }
    }

    fn package_row(&self, key: &str, name: &str, parts: &[usize], expanded: bool, p: UiPalette) -> Option<Row> {
        let parts: Vec<&DownloadItem> = parts.iter().filter_map(|at| self.model.downloads.get(*at)).collect();
        let status = package_status(&parts);
        let speaker = ["needs_user", status]
            .into_iter()
            .find_map(|wanted| parts.iter().find(|d| d.normalized_status() == wanted))
            .or(parts.first())?;
        let mut shown = badge(speaker, self.raw_task(&speaker.id), p);
        let count = |wanted: &str| parts.iter().filter(|d| d.normalized_status() == wanted).count();
        let failed = count("failed") + count("canceled");
        if status == "failed" && failed > 0 {
            shown.label = format!("{failed} {}", in_sentence(t("downloads.status.failed")));
        }
        let accepts = |action| parts.iter().any(|d| can_perform_transfer_action(d.normalized_status(), action));
        let mut actions = Vec::new();
        if parts.iter().any(|d| locked(self.raw_task(&d.id)).is_some()) {
            actions.push((RowAction::Password, t("native.enterPassword"), ic::KEY));
        }
        if accepts(TransferAction::Pause) {
            actions.push((RowAction::Pause, t("shellExt.pauseAllParts"), ic::PAUSE));
        } else if count("paused") + count("needs_user") > 0 {
            actions.push((RowAction::Resume, t("shellExt.resumeAllParts"), ic::PLAY));
        }
        if failed > 0 {
            actions.push((RowAction::Retry, t("shellExt.toolbarRetryFailed"), ic::REFRESH_CW));
        }
        if status == "completed" {
            actions.push((RowAction::Folder, t("common.openFolder"), ic::FOLDER));
        }
        actions.push((RowAction::Remove, t("native.removeAllParts"), ic::TRASH));
        let (done, total) = parts.iter().fold((0, 0), |(done, total), d| (done + d.completed_bytes, total + d.size));
        let reason = parts.iter().find_map(|d| stop_reason(d, self.raw_task(&d.id)));
        let progress = fill("native.partsDone", &[("done", &count("completed").to_string()), ("total", &parts.len().to_string())]);
        let selected = &self.model.selection.selected_ids;
        let chosen = parts.iter().filter(|d| selected.contains(&d.id)).count();
        let count = PackageCount::new(key, parts.iter().map(|d| self.raw_task(&d.id)), parts.len(), chosen);
        // The list model writes the count in English.
        let (title, count_said) = match name.strip_suffix(&format!(" ({} parts)", parts.len())) {
            Some(base) => (base.to_string(), crate::explore_url::plural(parts.len(), "part")),
            None => (name.to_string(), count.label.clone()),
        };
        Some(Row {
            id: format!("package-{key}"),
            name: format!("{title} ({count_said})"),
            title,
            count: Some(count),
            alert: reason.is_some(),
            subtitle: reason.map(|reason| format!("{progress} · {reason}")).unwrap_or(progress),
            kind: kind_of(&speaker.name, None),
            badge: shown,
            status,
            url: speaker.url.clone(),
            provider: speaker.provider.clone().unwrap_or_default(),
            folder: speaker.destination.clone(),
            added: speaker.created_at,
            done,
            total,
            speed: parts.iter().map(|d| d.speed_bps).sum(),
            percent: if total > 0 { (done as f64 / total as f64 * 100.0).min(100.0) as f32 } else { 0.0 },
            selected: chosen == parts.len(),
            focused: false,
            ids: parts.iter().map(|d| d.id.clone()).collect(),
            package: Some((key.to_string(), expanded)),
            part: false,
            actions,
        })
    }

    pub(crate) fn render_download_row(
        &self,
        entry: &Entry,
        place: Place,
        columns: &[ResolvedColumn<'static>],
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> AnyElement {
        let (number, row) = match entry {
            Entry::Task { row, item, part } => (*row, self.model.downloads.get(*item).map(|d| self.task_row(d, *part, p))),
            Entry::Package { row, key, name, parts, expanded } => (*row, self.package_row(key, name, parts, *expanded, p)),
            Entry::Group { .. } => return div().into_any_element(),
        };
        let Some(row) = row else { return div().into_any_element() };
        let compact = row.part || self.model.settings.get_str("appearance", "rowSize") == Some("small");
        let ink = if row.status == "queued" { p.fg_subtle } else { row.badge.tint };
        let group = SharedString::from(row.id.clone());
        let (bg, line) = match (row.selected, row.focused) {
            (true, _) => (p.accent_soft, p.accent_line),
            (_, true) => (Rgba { a: 0.09, ..p.accent }, p.accent_line),
            _ if row.part => (p.bg_surface, p.border_subtle),
            _ => (p.bg_card, p.border_subtle),
        };
        let hover = if row.selected || row.focused { Rgba { a: 0.2, ..p.accent } } else { p.bg_card_hover };
        let selector = format!("dl-row-{number}");
        let click = (row.ids.clone(), row.package.clone().map(|(key, _)| key));
        let menu = (row.ids.clone(), row.package.is_some());

        let mono_look = |ink: Rgba| {
            div().font_family(MONO_FONT).text_size(css(10.5)).whitespace_nowrap().truncate().text_color(ink)
        };
        let mono = |text: String, ink: Rgba| mono_look(ink).child(text);
        let show_speeds = self.model.settings.get_bool("appearance", "showSpeeds").unwrap_or(true);
        let last_ix = columns.len().saturating_sub(1);

        let facts = RowFacts {
            at: place.row,
            count: place.rows,
            depth: row.part.into(),
            selected: row.selected,
            open: row.package.as_ref().map(|(_, expanded)| *expanded),
            current: place.current,
        };
        let mut card = row_facts(div().id(group.clone()).observe().debug_selector(move || selector), facts)
            .group(group.clone())
            .aria_label(format!("{}, {}, {}%", row.name, row.badge.label, row.percent as u32))
            .relative()
            .size_full()
            .rounded(px(if row.part { 5.0 } else { 8.0 }))
            .bg(bg)
            .border_1()
            .border_color(line)
            .overflow_hidden()
            .flex()
            .flex_row()
            .items_center()
            .hover(move |s| s.bg(hover))
            .on_mouse_down(
                MouseButton::Right,
                cx.listener(move |this, event: &MouseDownEvent, window, cx| {
                    this.open_row_menu(menu.0.clone(), menu.1, event.position, window, cx);
                }),
            )
            .on_click(cx.listener(move |this, event: &ClickEvent, window, cx| {
                this.click_row(&click.0, click.1.as_deref(), event, window, cx);
            }))
            .child(div().absolute().left_0().top(rems(0.35)).bottom(rems(0.35)).w(px(3.0)).rounded_r(px(2.0)).bg(ink));

        // Indented package parts shrink the leading select column slightly so all other columns stay pixel-aligned!
        let part_indent_css = if row.part { 14.0 } else { 0.0 };

        for (ix, col) in columns.iter().enumerate() {
            let is_last = ix == last_ix;
            if col.def.id == "select" {
                let adj = (col.width - part_indent_css).max(24.0);
                card = card.child(self.render_tile(&row, adj, compact, p, cx));
                continue;
            }
            let content: AnyElement = match col.def.id {
                "name" => self.render_name(&row, compact, p).into_any_element(),
                "status" => self.render_badge(&row.badge, compact, p).into_any_element(),
                "host" => {
                    let logo = match picture("providers", &row.provider) {
                        Some(logo) => logo.size(css(14.0)).rounded(px(3.0)).into_any_element(),
                        None => host_chip(&row.url, p).into_any_element(),
                    };
                    div()
                        .w_full()
                        .min_w_0()
                        .flex()
                        .flex_row()
                        .items_center()
                        .gap(css(6.0))
                        .child(logo)
                        .child(div().flex_1().min_w_0().truncate().text_size(css(11.0)).text_color(p.fg_muted).child(host_from_url(&row.url)))
                        .into_any_element()
                }
                "speed" => match row.status {
                    _ if row.speed > 1.0 && show_speeds => mono(format_speed(row.speed), p.success).into_any_element(),
                    "paused" => mono(t("shellExt.paused").into(), p.fg_disabled).into_any_element(),
                    _ => mono("—".into(), p.fg_disabled).into_any_element(),
                },
                "eta" => mono(format_eta(row.total, row.done, row.speed), p.fg_subtle).into_any_element(),
                "progress" => div()
                    .w_full()
                    .min_w_0()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(7.0))
                    .child(progress_track(&row.id, row.percent, 6.0, ink, p))
                    .child(count(format!("{}-percent", row.id), row.percent as u64, mono_look(p.fg_muted).flex_none().w(css(30.0)).text_right(), |percent| format!("{percent}%")))
                    .into_any_element(),
                "size" => {
                    if row.total == 0 && row.done == 0 {
                        mono("Unknown".into(), p.fg_disabled).into_any_element()
                    } else if row.status == "completed" || row.total == 0 {
                        mono(format_bytes(row.total.max(row.done)), p.fg_secondary).into_any_element()
                    } else {
                        let total = format_bytes(row.total);
                        // One unit for both numbers when it is the same.
                        let done = {
                            let unit = total.split_once(' ').map(|(_, unit)| format!(" {unit}")).unwrap_or_default();
                            move |bytes: u64| {
                                let text = format_bytes(bytes);
                                text.strip_suffix(&unit).map(str::to_string).unwrap_or(text)
                            }
                        };
                        div()
                            .min_w_0()
                            .flex()
                            .flex_row()
                            .items_center()
                            .child(count(format!("{}-done", row.id), row.done, div().flex_none().font_family(MONO_FONT).text_size(css(10.5)).whitespace_nowrap().text_color(p.fg_strong), done))
                            .child(mono(format!(" / {total}"), p.fg_subtle))
                            .into_any_element()
                    }
                }
                "type" => div()
                    .truncate()
                    .text_size(css(10.5))
                    .text_color(p.fg_muted)
                    .child(row.kind.name())
                    .into_any_element(),
                "added" => mono(row.added.map(short_time).unwrap_or_else(|| "—".into()), p.fg_subtle).into_any_element(),
                "folder" => div()
                    .w_full()
                    .min_w_0()
                    .truncate()
                    .text_size(css(10.5))
                    .text_color(p.fg_muted)
                    .child(if row.folder.is_empty() { "—".into() } else { row.folder.clone() })
                    .into_any_element(),
                "actions" => div()
                    .w_full()
                    .pr(css(4.0))
                    .flex()
                    .items_center()
                    .justify_end()
                    .child(self.render_row_actions(&row, group.clone(), p, cx))
                    .into_any_element(),
                _ => div().into_any_element(),
            };
            card = card.child(column_cell(col, is_last, p, content));
        }

        card = card.when(!row.part && !matches!(row.status, "completed" | "queued"), |s| {
            let done = Fill { id: format!("{}-edge", row.id).into(), percent: row.percent, color: Rgba { a: 0.6, ..ink }, round: false };
            s.child(div().absolute().left_0().right_0().bottom_0().h(px(2.0)).bg(p.bg_surface_2).child(done))
        });

        div()
            .size_full()
            .pb(rems(0.14))
            .when(row.part, |s| s.pl(css(part_indent_css)))
            .child(card)
            .into_any_element()
    }

    fn render_tile(&self, row: &Row, width_css: f32, compact: bool, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let side = if compact { 1.35 } else { 1.6 };
        let (ids, selected) = (row.ids.clone(), row.selected);
        let selector = format!("select-{}", row.id);
        let (glyph, ink, bg) = if selected {
            (ic::CHECK, p.on_accent, p.accent)
        } else {
            (row.kind.icon, row.kind.tint(), Rgba { a: 0.16, ..row.kind.tint() })
        };
        div().flex_none().w(css(width_css)).h_full().pl(css(6.0)).flex().items_center().justify_center().child(
            div()
                .id(SharedString::from(selector.clone()))
                .observe()
                .debug_selector(move || selector)
                .role(Role::CheckBox)
                .reachable(p)
                .aria_label(fill("shellExt.selectItem", &[("name", &row.name)]))
                .aria_toggled(if selected { Toggled::True } else { Toggled::False })
                .size(rems(side))
                .rounded(px(6.0))
                .bg(bg)
                .border_1()
                .border_color(rgba(0))
                .hover(move |s| s.border_color(p.fg_accent))
                .flex()
                .items_center()
                .justify_center()
                .on_click(cx.listener(move |this, _, window, cx| {
                    cx.stop_propagation();
                    this.tick_rows(&ids, !selected, window, cx);
                }))
                .child(icon(glyph, if compact { 12.0 } else { 15.0 }, ink)),
        )
    }

    fn render_name(&self, row: &Row, compact: bool, p: UiPalette) -> Div {
        let name = div().w_full().min_w_0();
        if let Some(rename) = self.downloads_ui.rename.as_ref().filter(|r| row.package.is_none() && row.ids.first() == Some(&r.id)) {
            return name.child(Input::new(&rename.input));
        }
        let mut title = div().w_full().min_w_0().flex().flex_row().items_center().gap(rems(0.35));
        if let Some((_, expanded)) = &row.package {
            title = title.child(arrow(format!("{}-arrow", row.id), *expanded, 11.0, p.fg_muted));
        }
        title = title.child(
            div()
                .min_w_0()
                .truncate()
                // The end tells "part01" from "part85".
                .text_ellipsis_middle()
                .text_size(rems(if compact { 0.8 } else { 0.875 }))
                .line_height(rems(1.2))
                .font_weight(if row.part { FontWeight::NORMAL } else { FontWeight::SEMIBOLD })
                .text_color(p.fg_primary)
                .child(row.title.clone()),
        );
        title = title.children(row.count.as_ref().map(|count| count.render(p)));
        let note = div()
            .w_full()
            .truncate()
            .text_size(rems(0.74))
            .line_height(rems(1.05))
            .text_color(if row.alert { if row.status == "failed" { p.danger } else { p.warning } } else { p.fg_subtle })
            .child(row.subtitle.clone());
        name.child(title).when(!compact, |s| s.child(note))
    }

    fn render_badge(&self, badge: &Badge, compact: bool, p: UiPalette) -> Div {
        let text = div().min_w_0().truncate().child(badge.label.clone());
        let dot = badge.dot.then(|| div().flex_none().mr(rems(0.35)).size(rems(0.4)).rounded_full().bg(badge.tint));
        let shown = pill("", badge.tint)
            .flex_shrink(1.0)
            .min_w_0()
            .max_w_full()
            .flex()
            .items_center()
            .text_size(css(9.5))
            .line_height(rems(1.1))
            .py(rems(0.1))
            .bg(if badge.tint == p.fg_accent { Rgba { a: 0.18, ..p.accent } } else { Rgba { a: 0.16, ..badge.tint } });
        shown.when(compact, |s| s.py(px(0.0))).children(dot).child(text)
    }

    fn render_row_actions(&self, row: &Row, group: SharedString, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let mut bar = div().flex().flex_row().items_center();
        if !row.focused {
            bar = bar.invisible().group_hover(group, |s| s.visible());
        }
        for (action, label, glyph) in &row.actions {
            let (action, ids) = (*action, row.ids.clone());
            let tint = match action {
                RowAction::Remove => p.danger,
                RowAction::Pause => p.warning,
                RowAction::Resume => p.success,
                _ => p.fg_accent,
            };
            let id = format!("{}-{}", action.id(), row.id);
            bar = bar.child(icon_button(&id, &format!("{label}: {}", row.name), glyph, tint, p).on_click(cx.listener(
                move |this, _, window, cx| {
                    cx.stop_propagation();
                    this.run_row_action(action, &ids, window, cx);
                },
            )));
        }
        bar
    }

    fn click_row(&mut self, ids: &[String], package: Option<&str>, event: &ClickEvent, window: &mut Window, cx: &mut Context<Self>) {
        self.refocus_root(window, cx);
        let mods = event.modifiers();
        let toggles = mods.control || mods.platform;
        if let Some(key) = package {
            if toggles {
                let all = ids.iter().all(|id| self.model.selection.selected_ids.contains(id));
                self.tick_rows(ids, !all, window, cx);
            } else {
                self.dispatch_with_window(UiAction::TogglePackage(key.into()), Some(window), cx);
            }
            return;
        }
        let Some(id) = ids.first().cloned() else { return };
        if event.click_count() == 2 && !toggles && !mods.shift {
            let done = self.model.downloads.iter().any(|d| d.id == id && file_path(d).is_some());
            self.run_row_action(if done { RowAction::Open } else { RowAction::Details }, &[id], window, cx);
            return;
        }
        let action = if toggles {
            UiAction::RowCtrlClick(id)
        } else if mods.shift {
            UiAction::RowShiftClick(id)
        } else {
            UiAction::RowClick(id)
        };
        self.dispatch_with_window(action, Some(window), cx);
    }

    fn tick_rows(&mut self, ids: &[String], on: bool, window: &mut Window, cx: &mut Context<Self>) {
        for id in ids {
            if self.model.selection.selected_ids.contains(id) != on {
                self.dispatch_with_window(UiAction::RowCtrlClick(id.clone()), Some(window), cx);
            }
        }
    }
}
