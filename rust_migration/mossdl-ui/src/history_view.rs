//! The History page: every finished, failed and cancelled download the engine remembers.

use std::collections::BTreeMap;

use gpui_kit::component::input::{InputEvent, InputState};
use gpui_kit::component::scroll::ScrollableElement as _;
use gpui_kit::*;

use crate::activity_view::{fmt_duration, fmt_when, local_time, now, timeline_view};
use crate::column_header::{column_cell, css_scale, HeaderSpec, SortBadge};
use crate::column_layout::ResolvedColumn;
use crate::column_store::{compute_fit_widths, record_fit, TableId};
use crate::form_parts::{empty_note, error_note, hint, mono, text_field};
use crate::history_data::{Entry, Row};
use crate::history_parts::{activity_cell, host_cell, name_cell, size_text, status_ink};
use crate::i18n::{fill, in_sentence, t, tn};
use crate::icons::ic;
use crate::page_table::{card, card_row, page_width};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, format_bytes, host_from_url, UiPalette};
use crate::widgets::{button, icon_button, pill, ButtonKind, Reachable as _};

pub(crate) const FILTERS: [(&str, &str); 4] =
    [("all", "history.filters.all"), ("completed", "history.filters.completed"), ("failed", "history.filters.failed"), ("cancelled", "history.filters.cancelled")];

impl MossdlAppView {
    fn update_history_fit_cache(&mut self) {
        let mut max_w = BTreeMap::new();
        let now_ts = now();
        for e in self.pages_ui.history.entries.iter().take(120) {
            record_fit(&mut max_w, "name", &e.name, 11.5, false, 34.0);
            record_fit(&mut max_w, "activity", "12 12", 9.5, true, 36.0);
            record_fit(&mut max_w, "size", &size_text(e.size), 9.5, true, 4.0);
            record_fit(&mut max_w, "took", &fmt_duration(e.duration), 9.5, true, 4.0);
            record_fit(&mut max_w, "status", e.status, 10.0, false, 24.0);
            record_fit(&mut max_w, "host", &host_from_url(&e.url), 11.0, false, 24.0);
            let place = e.extracted.as_deref().unwrap_or(&e.folder);
            record_fit(&mut max_w, "folder", place, 10.5, false, 8.0);
            record_fit(&mut max_w, "finished", &fmt_when(e.finished_at, now_ts), 9.5, false, 4.0);
        }
        let fit = compute_fit_widths(TableId::History.defs(), &max_w);
        self.columns_ui.set_fit_widths(TableId::History, fit);
    }

    pub(crate) fn render_history_page(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let rem = window.rem_size();
        let width = page_width(window);
        let search = self.history_search(window, cx);
        self.update_history_fit_cache();
        let ui = &mut self.pages_ui.history;
        if ui.rem != rem {
            ui.rem = rem;
            ui.list.remeasure();
        }
        let scale = css_scale(window);
        let avail_css = self.columns_ui.measured_width_css(TableId::History, scale, (width - 50.0).max(260.0));
        let columns = self.columns_ui.resolve(TableId::History, avail_css);
        let sort = self.pages_ui.history.sort.map(|(key, desc)| SortBadge { key, desc });
        let col_header = self.render_explorer_header(
            HeaderSpec {
                table: TableId::History,
                columns: &columns,
                sort,
                sort_prefix: "history-sort",
                header_selector: "history-header",
                leading: None,
                trailing: None,
                pad_left_css: 27.0,
                pad_right_css: 23.0,
                border_top: true,
            },
            p,
            window,
            cx,
            |this, col_id, _, cx| {
                let ui = &mut this.pages_ui.history;
                ui.sort = match ui.sort {
                    Some((cur, desc)) if cur == col_id => Some((col_id, !desc)),
                    _ => Some((col_id, matches!(col_id, "finished" | "size" | "took"))),
                };
                ui.arrange();
                cx.notify();
            },
        );

        let ui = &self.pages_ui.history;
        let body = if ui.rows.is_empty() {
            let text = match (&ui.error, ui.loaded, ui.entries.is_empty()) {
                (Some(_), ..) => "",
                (None, false, _) => t("exploreExt.historyLoading"),
                (None, true, true) => t("exploreExt.historyEmptyAll"),
                (None, true, false) => t("exploreExt.historyEmptyFiltered"),
            };
            div().flex_1().child(empty_note(Some(ic::HISTORY), text, None, p).pt(css(64.0)))
        } else {
            let state = ui.list.clone();
            let rows = list(state.clone(), cx.processor(move |this: &mut Self, ix, window, cx| this.history_row(ix, p, window, cx)));
            div().relative().flex_1().min_h_0().px(css(12.0)).child(rows.size_full()).vertical_scrollbar(&state)
        };
        let error = ui.error.as_ref().map(|e| div().p(css(12.0)).child(error_note(fill("exploreExt.historyLoadError", &[("error", &e.to_string())]), p)));
        let selecting = !ui.selection.selected_ids.is_empty();
        div()
            .relative()
            .flex_1()
            .min_w_0()
            .min_h_0()
            .flex()
            .flex_col()
            .child(self.history_header(search, width, p, cx))
            .child(col_header.mb(css(4.0)))
            .children(error)
            .child(
                div()
                    .id("history-list")
                    .observe()
                    .debug_selector(|| "history-list".into())
                    .role(Role::Tree)
                    .aria_label(t("exploreExt.historyGridAria"))
                    .flex_1()
                    .min_h_0()
                    .flex()
                    .flex_col()
                    .on_click(cx.listener(|this, _, _, cx| {
                        this.pages_ui.history.selection.clear();
                        cx.notify();
                    }))
                    .child(body)
                    .children(selecting.then(|| div().flex_none().h(css(50.0)))),
            )
            .children(selecting.then(|| self.history_selection_bar(p, cx)))
            .children(self.history_menu(p, cx))
    }

    fn history_search(&mut self, window: &mut Window, cx: &mut Context<Self>) -> Entity<InputState> {
        if let Some(input) = &self.pages_ui.history.search {
            return input.clone();
        }
        let input = cx.new(|cx| InputState::new(window, cx).placeholder(t("history.searchPlaceholder")));
        cx.subscribe(&input, |this, input, event: &InputEvent, cx| {
            if matches!(event, InputEvent::Change) {
                this.pages_ui.history.query = input.read(cx).value().to_string();
                this.pages_ui.history.arrange();
                cx.notify();
            }
        })
        .detach();
        self.pages_ui.history.search = Some(input.clone());
        input
    }

    fn history_header(&self, search: Entity<InputState>, width: f32, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let ui = &self.pages_ui.history;
        let count = |status: &str| ui.entries.iter().filter(|e| status == "all" || e.status == status).count();
        let bytes: u64 = ui.entries.iter().filter(|e| e.status == "completed").map(|e| e.size).sum();
        let mut filters = div().flex().flex_row().items_center().gap(css(4.0));
        for (id, label) in FILTERS {
            let label = t(label);
            let (on, ink) = (ui.filter == id, status_ink(id, p));
            filters = filters.child(
                div()
                    .id(SharedString::from(format!("hfilt-{id}")))
                    .observe()
                    .debug_selector(move || format!("hfilt-{id}"))
                    .role(Role::Button)
                    .reachable(p)
                    .aria_label(format!("{label}, {}", count(id)))
                    .aria_selected(on)
                    .px(css(8.0))
                    .py(css(2.5))
                    .rounded(px(6.0))
                    .border_1()
                    .border_color(if on { Rgba { a: 0.32, ..ink } } else { rgba(0) })
                    .bg(if on { p.bg_surface_3 } else { rgba(0) })
                    .hover(move |s| s.bg(p.bg_surface_2))
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(4.0))
                    .text_size(css(10.5))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(if on { p.fg_primary } else { p.fg_muted })
                    .on_click(cx.listener(move |this, _, window, cx| {
                        this.pages_ui.history.filter = id;
                        this.pages_ui.history.arrange();
                        this.refocus_root(window, cx);
                        cx.notify();
                    }))
                    .children((id != "all").then(|| div().size(css(6.0)).rounded_full().bg(ink)))
                    .child(label)
                    .child(mono(count(id).to_string(), 9.5, p.fg_subtle)),
            );
        }
        div()
            .flex_none()
            .w_full()
            .h(css(47.0))
            .pl(css(20.0))
            .pr(css(16.0))
            .flex()
            .flex_row()
            .items_center()
            .gap(css(10.0))
            .child(div().text_size(css(12.5)).font_weight(FontWeight::BOLD).text_color(p.fg_primary).child(t("history.title")))
            .child(filters)
            .child(div().flex_1())
            .children((width > 780.0).then(|| mono(fill("exploreExt.historyFinishedSummary", &[("count", &count("completed").to_string()), ("size", &format_bytes(bytes))]), 10.0, p.fg_subtle)))
            .child(text_field("history-search", t("history.searchPlaceholder").trim_end_matches('…'), &search, Some(ic::SEARCH), p).flex_none().w(css(168.0)))
    }

    fn history_row(&mut self, row: usize, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let scale = css_scale(window);
        let avail_css = self.columns_ui.measured_width_css(TableId::History, scale, (page_width(window) - 50.0).max(260.0));
        let columns = self.columns_ui.resolve(TableId::History, avail_css);
        let ui = &self.pages_ui.history;
        match ui.rows.get(row) {
            Some(Row::Item { ix, nested }) => self.history_item(&ui.entries[*ix], row, *nested, &columns, p, cx).into_any_element(),
            Some(Row::Package { key, name, items, archive }) => {
                self.history_package(key, name, items, *archive, row, &columns, p, cx).into_any_element()
            }
            None => div().into_any_element(),
        }
    }

    fn history_item(
        &self,
        e: &Entry,
        row: usize,
        nested: bool,
        columns: &[ResolvedColumn<'static>],
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> Div {
        let ui = &self.pages_ui.history;
        let (open, selected) = (ui.expanded.contains(&e.id), ui.selection.selected_ids.contains(&e.id));
        let group = SharedString::from(format!("hist-{row}"));
        let faint = |text: String| mono(text, 9.5, p.fg_muted);
        let last_ix = columns.len().saturating_sub(1);
        let mut line = card_row();
        for (ix, col) in columns.iter().enumerate() {
            let content = match col.def.id {
                "expand" => {
                    let id = e.id.clone();
                    let label = if open { t("exploreExt.historyHideDetailsAria") } else { t("exploreExt.historyShowDetailsAria") };
                    icon_button(&format!("hist-expand-{row}"), label, if open { ic::CHEVRON_DOWN } else { ic::CHEVRON_RIGHT }, p.fg_primary, p)
                        .aria_expanded(open)
                        .on_click(cx.listener(move |this, _, _, cx| {
                            cx.stop_propagation();
                            this.toggle_history_details(&id, row, cx);
                        }))
                        .into_any_element()
                }
                "name" => name_cell(e, nested, p).into_any_element(),
                "activity" => activity_cell(&ui.counts, &e.id, p).into_any_element(),
                "size" => faint(size_text(e.size)).into_any_element(),
                "took" => faint(fmt_duration(e.duration)).into_any_element(),
                "status" => {
                    let label = FILTERS.iter().find(|(id, _)| *id == e.status).map_or("", |(_, key)| t(key));
                    pill(label, if e.status == "cancelled" { p.fg_muted } else { status_ink(e.status, p) }).into_any_element()
                }
                "host" => host_cell(&e.provider, &e.url, p).into_any_element(),
                "folder" => {
                    let place = e.extracted.as_deref().unwrap_or(&e.folder);
                    div()
                        .w_full()
                        .min_w_0()
                        .truncate()
                        .text_size(css(10.5))
                        .text_color(p.fg_muted)
                        .child(if place.is_empty() { "—".into() } else { place.to_string() })
                        .into_any_element()
                }
                "finished" => div()
                    .id("when")
                    .text_size(css(9.5))
                    .text_color(p.fg_subtle)
                    .whitespace_nowrap()
                    .child(fmt_when(e.finished_at, now()))
                    .tooltip(hint(e.finished_at.map_or(t("native.notKnown").into(), |at| local_time(at, "%Y-%m-%d %H:%M:%S"))))
                    .into_any_element(),
                _ => self.history_row_actions(e, row, group.clone(), p, cx).into_any_element(),
            };
            line = line.child(column_cell(col, ix == last_ix, p, content));
        }
        let (id, menu_id, completed) = (e.id.clone(), e.id.clone(), e.status == "completed");
        let details = open.then(|| {
            let (summary, content) = match ui.timelines.get(&e.id) {
                Some(Ok(timeline)) => {
                    let steps = timeline["events"].as_array().map_or(0, Vec::len);
                    (tn("exploreExt.activityShortlinkSteps", steps).to_string(), timeline_view(&e.id, timeline, p))
                }
                Some(Err(error)) => {
                    let text = fill("exploreExt.historyLoadError", &[("error", &error.to_string())]);
                    (text.clone(), div().text_color(p.danger).child(text))
                }
                None => (t("exploreExt.historyLoading").into(), div().text_color(p.fg_subtle).child(t("exploreExt.historyLoading"))),
            };
            div().px(css(8.0)).pb(css(8.0)).child(
                div()
                    .id(SharedString::from(format!("hist-details-{row}")))
                    .observe()
                    .role(Role::Group)
                    .aria_label(summary)
                    .p(css(12.0))
                    .rounded(px(8.0))
                    .bg(p.bg_surface)
                    .border_1()
                    .border_color(p.border_subtle)
                    .text_size(css(11.0))
                    .flex()
                    .flex_col()
                    .gap(css(8.0))
                    .child(mono(e.url.clone(), 10.0, p.fg_muted).truncate())
                    .child(content),
            )
        });
        let clickable = line
            .id(SharedString::from(format!("hist-row-{row}")))
            .observe()
            .debug_selector(move || format!("hist-row-{row}"))
            .role(Role::TreeItem)
            .aria_label(format!("{}, {}", e.name, in_sentence(FILTERS.iter().find(|(id, _)| *id == e.status).map_or(e.status, |(_, key)| t(key)))))
            .aria_selected(selected)
            .on_click(cx.listener(move |this, event: &ClickEvent, window, cx| {
                cx.stop_propagation();
                if event.click_count() == 2 {
                    if completed { this.open_from_history(&id, false, cx) } else { this.toggle_history_details(&id, row, cx) }
                    return;
                }
                this.select_history(std::slice::from_ref(&id), event.modifiers(), cx);
                this.refocus_root(window, cx);
                cx.notify();
            }))
            .on_mouse_down(
                MouseButton::Right,
                cx.listener(move |this, event: &MouseDownEvent, _, cx| {
                    let ui = &mut this.pages_ui.history;
                    if !ui.selection.selected_ids.contains(&menu_id) {
                        ui.selection.selected_ids = vec![menu_id.clone()];
                    }
                    ui.menu = Some((menu_id.clone(), event.position));
                    cx.notify();
                }),
            );
        let inner = div().child(clickable).children(details);
        div().pb(px(4.0)).group(group.clone()).child(card(status_ink(e.status, p), selected, group, p, inner))
    }

    fn history_row_actions(&self, e: &Entry, row: usize, group: SharedString, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let actions = div().flex().flex_row().items_center();
        let (open_id, folder_id) = (e.id.clone(), e.id.clone());
        match e.status {
            // The column has room for a short word; a longer translation shows as an icon.
            "failed" => actions.child({
                let (id, label) = (format!("hist-retry-{row}"), t("exploreExt.historyRetry"));
                let retry = if label.chars().count() > 6 {
                    icon_button(&id, label, ic::REFRESH_CW, p.fg_primary, p).tooltip(hint(label))
                } else {
                    button(&id, label, None, ButtonKind::Secondary, true, p).h(css(18.0)).px(css(6.0)).text_size(css(9.5))
                };
                retry.on_click(cx.listener(move |this, _, _, cx| {
                    cx.stop_propagation();
                    this.retry_history(std::slice::from_ref(&open_id), cx);
                }))
            }),
            "completed" => actions
                .opacity(0.0)
                .group_hover(group, |s| s.opacity(1.0))
                .children(e.extracted.is_none().then(|| {
                    icon_button(&format!("hist-open-{row}"), &fill("shellExt.openItem", &[("name", &e.name)]), ic::EXTERNAL_LINK, p.fg_accent, p)
                        .tooltip(hint(t("exploreExt.historyOpenFile")))
                        .on_click(cx.listener(move |this, _, _, cx| {
                            cx.stop_propagation();
                            this.open_from_history(&open_id, false, cx);
                        }))
                }))
                .child(
                    icon_button(&format!("hist-folder-{row}"), &fill("shellExt.showItemInFolder", &[("name", &e.name)]), ic::FOLDER, p.fg_accent, p)
                        .tooltip(hint(t("exploreExt.historyShowInFolder")))
                        .on_click(cx.listener(move |this, _, _, cx| {
                            cx.stop_propagation();
                            this.open_from_history(&folder_id, true, cx);
                        })),
                ),
            _ => actions,
        }
    }
}
