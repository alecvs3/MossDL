//! Pieces of the History page: cells, packages, the selection bar and the right-click menu.

use gpui_kit::*;
use serde_json::{Map, Value};

use crate::column_header::column_cell;
use crate::column_layout::ResolvedColumn;
use crate::form_parts::{hint, mono};
use crate::history_data::Entry;
use crate::i18n::{fill, t, tn};
use crate::icons::{ic, icon, picture};
use crate::page_table::{card, card_row};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, format_bytes, host_from_url, UiPalette};
use crate::widgets::{badge, button, host_chip, icon_button, menu_panel, menu_row, menu_separator, ButtonKind};

const VIOLET: u32 = 0xc084fc;

pub(crate) fn status_ink(status: &str, p: UiPalette) -> Rgba {
    match status {
        "completed" => p.success,
        "failed" => p.danger,
        "all" => p.fg_accent,
        _ => rgb(0x94a3b8),
    }
}

pub(crate) fn size_text(size: u64) -> String {
    if size == 0 { "—".into() } else { format_bytes(size) }
}

fn kind_tile(kind: crate::file_kind::Kind) -> Div {
    div()
        .flex_none()
        .size(css(20.0))
        .rounded(px(5.0))
        .bg(Rgba { a: 0.16, ..kind.tint() })
        .flex()
        .items_center()
        .justify_center()
        .child(icon(kind.icon, 14.5, kind.tint()))
}

pub(crate) fn name_cell(e: &Entry, nested: bool, p: UiPalette) -> Div {
    let error = e.error.as_ref().filter(|_| e.status == "failed");
    let place = e.extracted.as_ref().unwrap_or(&e.folder);
    let below = error.unwrap_or(place).clone();
    let below = if below.is_empty() { "—".to_string() } else { below };
    div()
        .w_full()
        .min_w_0()
        .pl(css(if nested { 16.0 } else { 0.0 }))
        .flex()
        .flex_row()
        .items_center()
        .gap(css(8.0))
        .child(kind_tile(e.kind))
        .child(
            div()
                .id("name")
                .flex_1()
                .min_w_0()
                .flex()
                .flex_col()
                .tooltip(hint(format!("{}\n{below}", e.name)))
                .child(
                    div()
                        .truncate()
                        .text_ellipsis_middle()
                        .text_size(css(11.5))
                        .line_height(css(14.5))
                        .font_weight(FontWeight::MEDIUM)
                        .text_color(p.fg_strong)
                        .child(e.name.clone()),
                )
                .child(
                    div()
                        .truncate()
                        .text_size(css(10.0))
                        .line_height(css(14.5))
                        .text_color(if error.is_some() { p.danger } else { p.fg_muted })
                        .child(below),
                ),
        )
}

pub(crate) fn host_cell(provider: &str, url: &str, p: UiPalette) -> Div {
    let host = host_from_url(url);
    let mark = if picture("providers", provider).is_some() { badge("providers", provider, &host, 15.0) } else { host_chip(url, p) };
    div()
        .min_w_0()
        .flex()
        .flex_row()
        .items_center()
        .gap(css(6.0))
        .child(mark)
        .child(div().min_w_0().truncate().text_size(css(11.0)).text_color(p.fg_muted).child(host))
}

pub(crate) fn activity_cell(counts: &Map<String, Value>, id: &str, p: UiPalette) -> Div {
    let of = |key: &str| counts.get(id).and_then(|c| c[key].as_u64()).unwrap_or(0);
    let (captchas, failed, hops) = (of("captchas"), of("captchas_failed"), of("hops"));
    let row = div().flex().flex_row().gap(css(4.0));
    if captchas + hops == 0 {
        return row.child(mono("—", 9.5, p.fg_faint));
    }
    let chip = |key: &'static str, glyph, n: u64, ink: Rgba, text: String| {
        (n > 0).then(|| {
            div()
                .id(key)
                .px(css(6.0))
                .rounded(px(4.0))
                .bg(Rgba { a: 0.13, ..ink })
                .flex()
                .flex_row()
                .items_center()
                .gap(css(2.0))
                .tooltip(hint(text))
                .child(icon(glyph, 10.5, ink))
                .child(mono(n.to_string(), 9.5, ink))
        })
    };
    let mut text = tn("exploreExt.historyCaptchaCount", captchas as usize);
    if failed > 0 {
        text += &fill("exploreExt.historyCaptchaFailedSuffix", &[("count", &failed.to_string())]);
    }
    row.children(chip("captchas", ic::CAPTCHAS, captchas, if failed > 0 { p.warning } else { p.success }, text))
        .children(chip("hops", ic::LINK, hops, p.fg_accent, tn("exploreExt.historyShortlinkStepCount", hops as usize)))
}

impl MossdlAppView {
    pub(crate) fn select_history(&mut self, ids: &[String], keys: Modifiers, cx: &App) {
        let ui = &mut self.pages_ui.history;
        let order = ui.order();
        let (Some(first), Some(last)) = (ids.first(), ids.last()) else { return };
        let chosen = &mut ui.selection;
        if keys.shift {
            chosen.shift_click(last, &order);
        } else if keys.secondary(cx) {
            for id in ids {
                chosen.ctrl_click(id);
            }
        } else {
            chosen.click(first);
            chosen.selected_ids = ids.to_vec();
        }
    }

    /// Keys that act on this page instead of on the downloads. True when handled.
    pub(crate) fn history_command(&mut self, command: &str, window: &mut Window, cx: &mut Context<Self>) -> bool {
        if self.model.active_page != "history" || !self.model.modal_stack.is_empty() {
            return false;
        }
        let ui = &mut self.pages_ui.history;
        match command {
            "select-all" => ui.selection.selected_ids = ui.order(),
            "escape" if ui.menu.take().is_some() => {}
            "escape" if !ui.selection.selected_ids.is_empty() => ui.selection.clear(),
            "delete" => {
                let ids = ui.selection.selected_ids.clone();
                if !ids.is_empty() {
                    self.remove_from_history(&ids, cx);
                }
            }
            "search" => {
                if let Some(input) = ui.search.clone() {
                    input.update(cx, |input, cx| input.focus(window, cx));
                }
            }
            _ => return false,
        }
        cx.notify();
        true
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn history_package(
        &self,
        key: &str,
        name: &str,
        items: &[usize],
        archive: bool,
        row: usize,
        columns: &[ResolvedColumn<'static>],
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> Div {
        let ui = &self.pages_ui.history;
        let parts: Vec<&Entry> = items.iter().map(|ix| &ui.entries[*ix]).collect();
        let ids: Vec<String> = parts.iter().map(|e| e.id.clone()).collect();
        let selected = ids.iter().all(|id| ui.selection.selected_ids.contains(id));
        let open = ui.open_packages.contains(key);
        let failed = parts.iter().any(|e| e.status == "failed");
        let done = parts.iter().filter(|e| e.status == "completed").count();
        let group = SharedString::from(format!("hist-{row}"));
        let (toggle_key, folder_id) = (key.to_string(), ids[0].clone());
        let toggle = move |this: &mut Self, cx: &mut Context<Self>| {
            let open = &mut this.pages_ui.history.open_packages;
            if !open.remove(&toggle_key) {
                open.insert(toggle_key.clone());
            }
            this.pages_ui.history.arrange();
            cx.notify();
        };
        let toggle_row = toggle.clone();
        let mut toggle = Some(toggle);
        let last_ix = columns.len().saturating_sub(1);
        let mut line = card_row();
        for (ix, col) in columns.iter().enumerate() {
            let content = match col.def.id {
                "expand" => {
                    let label = fill(if open { "exploreExt.historyCollapsePackageAria" } else { "exploreExt.historyExpandPackageAria" }, &[("name", name)]);
                    let mut arrow =
                        icon_button(&format!("hist-expand-{row}"), &label, if open { ic::CHEVRON_DOWN } else { ic::CHEVRON_RIGHT }, p.fg_primary, p)
                            .aria_expanded(open);
                    if let Some(toggle) = toggle.take() {
                        arrow = arrow.on_click(cx.listener(move |this, _, _, cx| {
                            cx.stop_propagation();
                            toggle(this, cx);
                        }));
                    }
                    arrow.into_any_element()
                }
                "name" => div()
                    .w_full()
                    .min_w_0()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(8.0))
                    .child(kind_tile(parts[0].kind))
                    .child(
                        div()
                            .flex_none()
                            .px(css(6.0))
                            .rounded(px(4.0))
                            .bg(Rgba { a: 0.15, ..rgb(VIOLET) })
                            .text_size(css(9.0))
                            .font_weight(FontWeight::BOLD)
                            .text_color(p.archive_accent)
                            .child(format!("{} {}", ids.len(), if archive { "PARTS" } else { t("shellExt.mediaItemsNoun") })),
                    )
                    .child(div().min_w_0().truncate().text_ellipsis_middle().text_size(css(12.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_strong).child(name.to_string()))
                    .into_any_element(),
                "activity" => div().text_size(css(9.5)).text_color(p.fg_muted).child(fill("exploreExt.historyPackageDone", &[("done", &done.to_string()), ("total", &ids.len().to_string())])).into_any_element(),
                "size" => mono(size_text(parts.iter().map(|e| e.size).sum()), 9.5, p.fg_muted).into_any_element(),
                "folder" => div()
                    .w_full()
                    .min_w_0()
                    .truncate()
                    .text_size(css(10.5))
                    .text_color(p.fg_muted)
                    .child(if parts[0].folder.is_empty() { "—".into() } else { parts[0].folder.clone() })
                    .into_any_element(),
                "actions" => {
                    let id = folder_id.clone();
                    div()
                        .opacity(0.0)
                        .group_hover(group.clone(), |s| s.opacity(1.0))
                        .child(
                            icon_button(&format!("hist-folder-{row}"), &fill("shellExt.openFolderForItem", &[("name", &name)]), ic::FOLDER, p.fg_accent, p)
                                .tooltip(hint(t("exploreExt.historyOpenPackageFolder")))
                                .on_click(cx.listener(move |this, _, _, cx| {
                                    cx.stop_propagation();
                                    this.open_from_history(&id, true, cx);
                                })),
                        )
                        .into_any_element()
                }
                _ => div().into_any_element(),
            };
            line = line.child(column_cell(col, ix == last_ix, p, content));
        }
        let line = line
            .id(SharedString::from(format!("hist-row-{row}")))
            .observe()
            .debug_selector(move || format!("hist-row-{row}"))
            .role(Role::TreeItem)
            .aria_label(name.to_string())
            .aria_selected(selected)
            .on_click(cx.listener(move |this, event: &ClickEvent, window, cx| {
                cx.stop_propagation();
                if event.click_count() == 2 {
                    toggle_row(this, cx);
                    return;
                }
                this.select_history(&ids, event.modifiers(), cx);
                this.refocus_root(window, cx);
                cx.notify();
            }));
        let accent = if failed { p.danger } else { p.success };
        div().pb(px(4.0)).group(group.clone()).child(card(accent, selected, group, p, div().child(line)))
    }

    pub(crate) fn history_selection_bar(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let ids = self.pages_ui.history.selection.selected_ids.clone();
        let failed: Vec<String> =
            self.pages_ui.history.entries.iter().filter(|e| e.status == "failed" && ids.contains(&e.id)).map(|e| e.id.clone()).collect();
        let completed = self.pages_ui.history.entries.iter().any(|e| e.recorded && e.status == "completed");
        let small = |id: &str, label: &str, kind, on| button(id, label, None, kind, on, p).h(css(25.0)).text_size(css(10.5));
        let bar = div()
            .id("history-bar")
            .occlude()
            .px(css(12.0))
            .py(css(7.0))
            .rounded(px(10.0))
            .bg(p.bg_menu)
            .border_1()
            .border_color(p.border_strong)
            .shadow_xl()
            .flex()
            .flex_row()
            .items_center()
            .gap(css(6.0))
            .child(div().text_size(css(10.5)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_secondary).child(fill("common.selectedCount", &[("count", &ids.len().to_string())])))
            .child(small("history-delete", t("common.delete"), ButtonKind::Danger, true).on_click(cx.listener(move |this, _, _, cx| this.remove_from_history(&ids, cx))))
            .child(small("history-retry-failed", t("exploreExt.historyRetryFailed"), ButtonKind::Secondary, !failed.is_empty()).on_click(cx.listener(move |this, _, _, cx| {
                if !failed.is_empty() {
                    this.retry_history(&failed, cx);
                }
            })))
            .child(small("history-clear-completed", t("exploreExt.historyClearCompleted"), ButtonKind::Secondary, completed).on_click(cx.listener(|this, _, _, cx| this.clear_completed_history(cx))))
            .child(icon_button("history-unselect", t("exploreExt.historyClearSelectionAria"), ic::CLOSE, p.fg_primary, p).on_click(cx.listener(|this, _, _, cx| {
                this.pages_ui.history.selection.clear();
                cx.notify();
            })));
        div().absolute().left_0().right_0().bottom(css(12.0)).flex().justify_center().child(bar)
    }

    pub(crate) fn history_menu(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<Deferred> {
        let ui = &self.pages_ui.history;
        let (id, at) = ui.menu.clone()?;
        let e = ui.entry(&id)?;
        let ids = ui.selection.selected_ids.clone();
        let file = e.status == "completed" && e.extracted.is_none() && !e.folder.is_empty();
        let place = !e.folder.is_empty() || e.extracted.is_some();
        let mut menu = menu_panel(p).id("history-menu").occlude().role(Role::Menu).w(rems(13.0)).on_mouse_down_out(cx.listener(|this, _, _, cx| {
            this.pages_ui.history.menu = None;
            cx.notify();
        }));
        for (what, glyph, label, on) in [
            ("open", ic::EXTERNAL_LINK, t("exploreExt.historyOpenFile"), file),
            ("folder", ic::FOLDER, t("exploreExt.historyShowInFolder"), place),
            ("retry", ic::REFRESH_CW, if e.status == "completed" { t("shellExt.dupDownloadAgain") } else { t("exploreExt.historyRetry") }, true),
            ("copy", ic::COPY, t("downloads.actions.copyUrl"), true),
            ("delete", ic::TRASH, t("common.delete"), true),
        ] {
            let (id, ids) = (id.clone(), ids.clone());
            if what == "delete" {
                menu = menu.child(menu_separator(p));
            }
            menu = menu.child(menu_row(&format!("hist-menu-{what}"), Some(glyph), false, label.into(), None, on, p).on_click(cx.listener(
                move |this, _, _, cx| {
                    cx.stop_propagation();
                    if !on {
                        return;
                    }
                    this.pages_ui.history.menu = None;
                    match what {
                        "open" => this.open_from_history(&id, false, cx),
                        "folder" => this.open_from_history(&id, true, cx),
                        "retry" => this.retry_history(&ids, cx),
                        "copy" => this.copy_history_links(&ids, cx),
                        _ => this.remove_from_history(&ids, cx),
                    }
                    cx.notify();
                },
            )));
        }
        Some(deferred(anchored().position(at).snap_to_window().child(menu)).with_priority(1))
    }
}
