//! The Proxies tab: every proxy in one table, with multiple selection and checks by the engine.

use std::collections::BTreeMap;
use std::rc::Rc;

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use mossdl_ui_model::selection::SelectionMachine;

use crate::column_header::{column_cell, css_scale, HeaderSpec, SortBadge};
use crate::column_layout::ResolvedColumn;
use crate::column_store::{compute_fit_widths, record_fit, TableId};
use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::page_table::page_width;
use crate::routes_actions::{run, RouteCommand};
use crate::routes_connections::sort_routes;
use crate::routes_data::{Health, Route, UNKNOWN};
use crate::routes_menus::{addresses, group_name, ids_of};
use crate::routes_parts::{btn, checkbox, chip, dot, glyph, health_dot, link, mini_switch, ok_dot, s, Tick};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{UiPalette, MONO_FONT};
use crate::widgets::{icon_button, ButtonKind, Reachable as _};

impl MossdlAppView {
    /// What an action on `id` covers: the whole selection when `id` is part of it.
    fn proxy_targets(&self, rows: &[Route], id: &str) -> Vec<Route> {
        let selected = &self.routes_ui.selection.selected_ids;
        let whole = selected.iter().any(|s| s == id);
        rows.iter().filter(|r| if whole { selected.contains(&r.id) } else { r.id == id }).cloned().collect()
    }

    pub(crate) fn render_proxies_tab(&mut self, routes: &[Route], p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let mut rows: Vec<Route> = routes.iter().filter(|r| r.is_proxy()).cloned().collect();
        sort_routes(&mut rows, self.routes_ui.proxy_sort, &self.routes_ui.health);
        self.routes_ui.selection.prune(&ids_of(&rows));
        let selected: Vec<Route> = rows.iter().filter(|r| self.routes_ui.selection.selected_ids.contains(&r.id)).cloned().collect();
        let sheet = self.render_proxy_sheet(p, window, cx);

        let busy = rows.iter().any(|r| self.is_checking(&r.id) || self.routes_ui.check_queue.contains(&r.id));
        let can_check = !rows.is_empty() && !busy;
        let health_of = |r: &Route| self.routes_ui.health.get(&r.id).filter(|h| h.checked_at > 0.0);
        let working = rows.iter().filter(|r| health_of(r).is_some_and(|h| h.healthy)).count();
        let failing = rows.iter().filter(|r| health_of(r).is_some_and(|h| !h.healthy)).count();
        let count = |dot: Div, number: usize, key: &'static str| {
            (number > 0).then(|| div().flex().items_center().gap(s(5.0)).child(dot).child(fill(key, &[("count", &number.to_string())])))
        };
        let toolbar = div()
            .id("proxy-toolbar")
            .role(Role::Toolbar)
            .aria_label(t("routesExt.proxyActions"))
            .flex_none()
            .px(s(16.0))
            .py(s(10.0))
            .border_b_1()
            .border_color(p.border_subtle)
            .flex()
            .items_center()
            .gap(s(8.0))
            .child(
                btn("proxy-add", t("routesExt.addProxies"), Some(ic::PLUS), ButtonKind::Primary, true, p)
                    .on_click(cx.listener(|this, _, window, cx| this.open_proxy_sheet(window, cx))),
            )
            .child(
                btn("proxy-check-all", if busy { t("routesExt.checking") } else { t("routesExt.checkAll") }, Some(ic::REFRESH_CW), ButtonKind::Secondary, can_check, p)
                    .when(can_check, |b| b.on_click(run(RouteCommand::Check(ids_of(&rows)), cx))),
            )
            .child(div().flex_1())
            .child(
                div()
                    .flex()
                    .gap(s(12.0))
                    .text_size(s(11.0))
                    .whitespace_nowrap()
                    .text_color(p.fg_muted)
                    .children(count(ok_dot(p), working, "routesExt.countWorking"))
                    .children(count(dot(p.danger), failing, "routesExt.countFailing"))
                    .children(count(dot(p.fg_faint), rows.len() - working - failing, "routesExt.countNotChecked")),
            );

        let bulk = (!selected.is_empty()).then(|| {
            let ids = ids_of(&selected);
            let ghost = |id: &str, title: &str, path, ink: Rgba, command: RouteCommand, cx: &mut Context<Self>| {
                btn(id, title, path, ButtonKind::Secondary, true, p)
                    .h(s(26.0))
                    .bg(rgba(0))
                    .border_color(rgba(0))
                    .text_color(ink)
                    .on_click(run(command, cx))
            };
            let ink = p.fg_secondary;
            let remove = RouteCommand::Remove(ids.clone(), group_name(&selected));
            let copy = RouteCommand::Copy(addresses(&selected), "native.copiedAddresses");
            div()
                .id("proxy-bulk")
                .role(Role::Toolbar)
                .aria_label(t("routesExt.selectedProxies"))
                .flex_none()
                .px(s(16.0))
                .py(s(4.0))
                .border_b_1()
                .border_color(p.accent_line)
                .bg(p.accent_soft)
                .flex()
                .items_center()
                .gap(s(4.0))
                .text_size(s(11.0))
                .text_color(p.fg_secondary)
                .child(div().font_weight(FontWeight::BOLD).text_color(p.fg_primary).child(selected.len().to_string()))
                .child("selected")
                .child(ghost("proxy-bulk-check", t("routesExt.check"), Some(ic::REFRESH_CW), ink, RouteCommand::Check(ids.clone()), cx))
                .child(ghost("proxy-bulk-enable", t("routesExt.enable"), None, ink, RouteCommand::SetEnabled(ids.clone(), true), cx))
                .child(ghost("proxy-bulk-disable", t("routesExt.disable"), None, ink, RouteCommand::SetEnabled(ids, false), cx))
                .child(ghost("proxy-bulk-copy", t("routesExt.copy"), Some(ic::COPY), ink, copy, cx))
                .child(ghost("proxy-bulk-remove", t("routesExt.remove"), Some(ic::TRASH), p.danger, remove, cx))
                .child(
                    btn("proxy-bulk-clear", t("routesExt.clear"), None, ButtonKind::Secondary, true, p)
                        .h(s(26.0))
                        .bg(rgba(0))
                        .border_color(rgba(0))
                        .on_click(cx.listener(|this, _, _, cx| {
                            this.routes_ui.selection.clear();
                            cx.notify();
                        })),
                )
        });

        let tick = match selected.len() {
            0 => Tick::Off,
            n if n == rows.len() => Tick::On,
            _ => Tick::Mixed,
        };
        let all_ids = ids_of(&rows);
        let select_all = div()
            .id("proxy-select-all")
            .observe()
            .debug_selector(|| "proxy-select-all".into())
            .role(Role::CheckBox)
            .reachable(p)
            .aria_label(t("routesExt.selectAllProxies"))
            .child(checkbox(tick, p))
            .on_click(cx.listener(move |this, _, _, cx| {
                if tick == Tick::On {
                    this.routes_ui.selection.clear();
                } else {
                    this.routes_ui.selection.select_all(&all_ids);
                }
                cx.notify();
            }));
        let mut max_w = BTreeMap::new();
        for r in rows.iter().take(120) {
            let h = self.routes_ui.health.get(&r.id);
            record_fit(&mut max_w, "address", &r.address(), 11.0, true, 32.0);
            record_fit(&mut max_w, "type", if r.kind == "http_proxy" { "HTTP" } else { "SOCKS5" }, 10.0, true, 4.0);
            record_fit(&mut max_w, "latency", &Health::latency_text(h), 11.0, true, 4.0);
            record_fit(&mut max_w, "ip", &Health::ip_text(h), 11.0, true, 4.0);
            record_fit(&mut max_w, "checked", &Health::ago(h, UNKNOWN), 11.0, false, 4.0);
        }
        let fit = compute_fit_widths(TableId::RoutesProxies.defs(), &max_w);
        self.columns_ui.set_fit_widths(TableId::RoutesProxies, fit);

        let scale = css_scale(window);
        let sheet_w = if self.routes_ui.sheet.is_some() { 340.0 } else { 0.0 };
        let fallback_css = (page_width(window) - sheet_w - 54.0).max(260.0);
        let avail_css = self.columns_ui.measured_width_css(TableId::RoutesProxies, scale, fallback_css);
        let columns = Rc::new(self.columns_ui.resolve(TableId::RoutesProxies, avail_css));
        let sort_badge = (!self.routes_ui.proxy_sort.key.is_empty())
            .then_some(SortBadge { key: self.routes_ui.proxy_sort.key, desc: self.routes_ui.proxy_sort.desc });
        let header = self.render_explorer_header(
            HeaderSpec {
                table: TableId::RoutesProxies,
                columns: &columns,
                sort: sort_badge,
                sort_prefix: "proxies-sort",
                header_selector: "proxies-header",
                leading: Some(select_all.into_any_element()),
                trailing: None,
                pad_left_css: 31.0,
                pad_right_css: 23.0,
                border_top: true,
            },
            p,
            window,
            cx,
            |this, key, _, cx| {
                this.routes_ui.proxy_sort = this.routes_ui.proxy_sort.toggled(key);
                cx.notify();
            },
        );
        let rows = Rc::new(rows);
        let list = if rows.is_empty() {
            div()
                .p(s(40.0))
                .flex()
                .flex_col()
                .items_center()
                .gap(s(6.0))
                .text_size(s(12.0))
                .text_color(p.fg_subtle)
                .child(t("routesExt.noProxiesYet"))
                .child(link("proxy-paste", t("routesExt.pasteAList"), p).on_click(cx.listener(|this, _, window, cx| this.open_proxy_sheet(window, cx))))
                .into_any_element()
        } else {
            let shown = rows.clone();
            let list_cols = columns.clone();
            uniform_list(
                "proxies-scroll",
                rows.len(),
                cx.processor(move |this, range: std::ops::Range<usize>, _, cx| {
                    range.map(|at| this.render_proxy(at, &shown, &list_cols, p, cx)).collect::<Vec<_>>()
                }),
            )
            .track_scroll(&self.routes_ui.table_scroll)
            .flex_1()
            .min_h_0()
            .pt(s(4.0))
            .into_any_element()
        };
        let mut table = div()
            .id("proxies-table")
            .observe()
            .debug_selector(|| "proxies-table".into())
            .role(Role::Grid)
            .aria_label(t("routesExt.proxies"))
            .aria_row_count(rows.len())
            .flex_1()
            .min_w_0()
            .min_h_0()
            .flex()
            .flex_col()
            .on_key_down(cx.listener(move |this, event: &KeyDownEvent, _, cx| this.proxy_key(event, &rows, cx)))
            .child(header)
            .child(list);
        if let Some(focus) = &self.routes_ui.table_focus {
            table = table.track_focus(focus);
        }
        div()
            .flex_1()
            .min_h_0()
            .flex()
            .flex_col()
            .child(toolbar)
            .children(bulk)
            .child(div().flex_1().min_h_0().flex().child(table).children(sheet))
    }

    fn proxy_key(&mut self, event: &KeyDownEvent, rows: &[Route], cx: &mut Context<Self>) {
        if self.handle_column_grip_key(&event.keystroke, cx)
            || (event.keystroke.key == "escape" && self.columns_ui.cancel_interactions())
        {
            cx.stop_propagation();
            cx.notify();
            return;
        }
        let order = ids_of(rows);
        let mods = event.keystroke.modifiers;
        let focused = self.routes_ui.selection.focused_id.clone();
        let at = order.iter().position(|id| Some(id) == focused.as_ref());
        let targets = match (&focused, at) {
            (Some(id), Some(_)) => self.proxy_targets(rows, id),
            _ => rows.iter().filter(|r| self.routes_ui.selection.selected_ids.contains(&r.id)).cloned().collect(),
        };
        let last = order.len().saturating_sub(1);
        let selection = &mut self.routes_ui.selection;
        let to = match event.keystroke.key.as_str() {
            "down" => at.map_or(0, |i| (i + 1).min(last)),
            "up" => at.map_or(0, |i| i.saturating_sub(1)),
            "home" => 0,
            "end" => last,
            key => {
                match key {
                    "a" if mods.secondary(cx) => selection.select_all(&order),
                    "escape" if !selection.selected_ids.is_empty() => selection.clear(),
                    "space" => {
                        if let Some(id) = &focused {
                            selection.ctrl_click(id);
                        }
                    }
                    // Never let Delete through: the window would offer to delete downloads.
                    "delete" | "backspace" if targets.is_empty() => {}
                    "delete" | "backspace" => {
                        self.run_route_command(RouteCommand::Remove(ids_of(&targets), group_name(&targets)), cx);
                    }
                    "enter" if !targets.is_empty() => self.run_route_command(RouteCommand::Check(ids_of(&targets)), cx),
                    "c" if mods.secondary(cx) && !targets.is_empty() => {
                        self.run_route_command(RouteCommand::Copy(addresses(&targets), "native.copiedAddresses"), cx);
                    }
                    _ => return,
                }
                cx.stop_propagation();
                return cx.notify();
            }
        };
        if let Some(id) = order.get(to) {
            if mods.shift {
                selection.shift_click(id, &order);
            } else {
                selection.focused_id = Some(id.clone());
                selection.anchor_id = Some(id.clone());
            }
            self.routes_ui.table_scroll.scroll_to_item(to, ScrollStrategy::Nearest);
        }
        cx.stop_propagation();
        cx.notify();
    }

    fn render_proxy(
        &self,
        at: usize,
        rows: &Rc<Vec<Route>>,
        columns: &[ResolvedColumn<'static>],
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let route = &rows[at];
        let health = self.routes_ui.health.get(&route.id);
        let SelectionMachine { selected_ids, focused_id, .. } = &self.routes_ui.selection;
        let selected = selected_ids.contains(&route.id);
        let focused = focused_id.as_ref() == Some(&route.id);
        let in_use = route.id == self.active_route_id();
        let id = route.id.clone();
        let faded = if route.enabled { 1.0 } else { 0.55 };
        let mono = || div().truncate().font_family(MONO_FONT).text_size(s(11.0));
        let error = health.filter(|h| !h.healthy && !h.checking).and_then(|h| h.error.clone());
        let name = div()
            .min_w_0()
            .flex()
            .items_center()
            .gap(s(8.0))
            .opacity(faded)
            .child(mono().flex_none().text_color(p.fg_strong).child(route.address()))
            .when(route.raw["credential_ref"].is_string(), |d| d.child(glyph(ic::KEY, 11.0, p.fg_secondary)))
            .when(in_use, |d| d.child(chip(t("routesExt.inUseLower"), true, p)))
            .children(error.map(|error| div().min_w_0().truncate().text_size(s(10.5)).text_color(p.danger).child(error)));
        let checked = match health {
            Some(h) if h.checking => "checking…".into(),
            _ => Health::ago(health, UNKNOWN),
        };
        let enabled = route.enabled;
        let (tick_id, switch_id, check_id) = (id.clone(), id.clone(), id.clone());
        let (menu_rows, dots_rows, click_rows) = (rows.clone(), rows.clone(), rows.clone());
        let tick = div()
            .id(SharedString::from(format!("proxy-tick-{id}")))
            .observe()
            .debug_selector({
                let id = id.clone();
                move || format!("proxy-tick-{id}")
            })
            .role(Role::CheckBox)
            .reachable(p)
            .aria_label(fill("shellExt.selectItem", &[("name", &route.address())]))
            .on_mouse_down(MouseButton::Left, |_, _, cx| cx.stop_propagation())
            .child(checkbox(if selected { Tick::On } else { Tick::Off }, p))
            .on_click(cx.listener(move |this, _, _, cx| {
                this.routes_ui.selection.ctrl_click(&tick_id);
                cx.notify();
            }));
        let group = SharedString::from(format!("proxy-row-{id}"));
        let selector = group.clone();
        let dots = icon_button(&format!("proxy-more-{id}"), t("routesExt.moreActions"), ic::DOTS, p.fg_primary, p)
            .invisible()
            .group_hover(group.clone(), |s| s.visible())
            .on_click(cx.listener(move |this, event: &ClickEvent, _, cx| {
                let targets = this.proxy_targets(&dots_rows, &dots_rows[at].id);
                this.open_route_menu(event.position(), this.proxy_menu(&targets), cx);
            }));
        let bg = if selected {
            p.accent_soft
        } else if in_use {
            Rgba { a: 0.07, ..p.success }
        } else {
            rgba(0)
        };
        let light = health_dot(SharedString::from(format!("dot-{id}")), health, p);
        let kind = 
                mono().text_size(s(10.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_secondary)
                    .child(if route.kind == "http_proxy" { "HTTP" } else { "SOCKS5" });
        let latency = mono().text_color(Health::latency_ink(health, p)).child(Health::latency_text(health));
        let ip = mono().text_color(p.fg_muted).child(Health::ip_text(health));
        let ago = div().truncate().text_size(s(11.0)).text_color(p.fg_muted).child(checked);
        let switch = 
                mini_switch(&format!("proxy-on-{id}"), &fill("routesExt.useItem", &[("name", &route.address())]), enabled, p).on_click(cx.listener(
                    move |this, _, _, cx| {
                        cx.stop_propagation();
                        this.run_route_command(RouteCommand::SetEnabled(vec![switch_id.clone()], !enabled), cx)
                    },
                ));
        let last_ix = columns.len().saturating_sub(1);
        let mut tick_opt = Some(tick.into_any_element());
        let mut light_opt = Some(light);
        let mut name_opt = Some(name.into_any_element());
        let mut kind_opt = Some(kind.into_any_element());
        let mut latency_opt = Some(latency.into_any_element());
        let mut ip_opt = Some(ip.into_any_element());
        let mut ago_opt = Some(ago.into_any_element());
        let mut switch_opt = Some(switch.into_any_element());
        let mut dots_opt = Some(dots.into_any_element());
        let cells: Vec<Div> = columns
            .iter()
            .enumerate()
            .map(|(ci, col)| {
                let content = match col.def.id {
                    "select" => tick_opt.take().unwrap_or_else(|| div().into_any_element()),
                    "status" => light_opt.take().unwrap_or_else(|| div().into_any_element()),
                    "address" => name_opt.take().unwrap_or_else(|| div().into_any_element()),
                    "type" => kind_opt.take().unwrap_or_else(|| div().into_any_element()),
                    "latency" => latency_opt.take().unwrap_or_else(|| div().into_any_element()),
                    "ip" => ip_opt.take().unwrap_or_else(|| div().into_any_element()),
                    "checked" => ago_opt.take().unwrap_or_else(|| div().into_any_element()),
                    "enabled" => switch_opt.take().unwrap_or_else(|| div().into_any_element()),
                    "actions" => dots_opt.take().unwrap_or_else(|| div().into_any_element()),
                    _ => div().into_any_element(),
                };
                column_cell(col, ci == last_ix, p, content)
            })
            .collect();
        let row = div()
            .id(group.clone())
            .observe()
            .debug_selector(move || selector.to_string())
            .group(group)
            .role(Role::Row)
            .aria_label(route.address())
            .aria_selected(selected)
            .h(s(30.0))
            .pl(s(14.0))
            .pr(s(10.0))
            .rounded(px(6.0))
            .border_1()
            .border_color(if focused { p.accent_line } else { rgba(0) })
            .bg(bg)
            .hover(move |s| s.bg(if selected { Rgba { a: 0.20, ..p.accent } } else { p.bg_surface_2 }))
            .flex()
            .items_center()
            .on_click(cx.listener(move |this, event: &ClickEvent, _, cx| {
                let selection = &mut this.routes_ui.selection;
                let mods = event.modifiers();
                if event.click_count() == 2 {
                    return this.run_route_command(RouteCommand::Check(vec![check_id.clone()]), cx);
                }
                if mods.shift {
                    selection.shift_click(&check_id, &ids_of(&click_rows));
                } else if mods.secondary(cx) {
                    selection.ctrl_click(&check_id);
                } else {
                    selection.focused_id = Some(check_id.clone());
                    selection.anchor_id = Some(check_id.clone());
                }
                cx.notify();
            }))
            .on_mouse_down(
                MouseButton::Right,
                cx.listener(move |this, event: &MouseDownEvent, _, cx| {
                    let id = menu_rows[at].id.clone();
                    let targets = this.proxy_targets(&menu_rows, &id);
                    this.routes_ui.selection.focused_id = Some(id);
                    this.open_route_menu(event.position, this.proxy_menu(&targets), cx);
                }),
            )
            .children(cells);
        div().pl(s(16.0)).pr(s(12.0)).child(row)
    }
}
