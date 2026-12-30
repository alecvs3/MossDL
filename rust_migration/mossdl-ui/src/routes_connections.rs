//! The Connections tab: the provider list and the chosen provider's locations.

use std::collections::BTreeMap;
use std::rc::Rc;

use gpui_kit::component::input::Input;
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

use crate::column_header::{column_cell, css_scale, HeaderSpec, SortBadge};
use crate::column_layout::ResolvedColumn;
use crate::column_store::{compute_fit_widths, record_fit, TableId};
use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::page_table::page_width;
use crate::routes_actions::RouteCommand;
use crate::routes_data::{count_text, custom_entry, entries, Entry, Health, Route, UNKNOWN};
use crate::routes_parts::{btn, chip, field, glyph, health_dot, ok_dot, provider_tile, s, Sort};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{UiPalette, MONO_FONT};
use crate::widgets::{icon_button, ButtonKind, Reachable as _};

pub fn sort_routes(rows: &mut [Route], sort: Sort, health: &std::collections::HashMap<String, Health>) {
    match sort.key {
        "latency" => {
            let ms = |r: &Route| health.get(&r.id).and_then(|h| h.latency_ms).unwrap_or(f64::MAX);
            rows.sort_by(|a, b| ms(a).total_cmp(&ms(b)));
        }
        "type" => rows.sort_by(|a, b| a.kind.cmp(&b.kind)),
        "address" | "endpoint" => rows.sort_by_cached_key(Route::address),
        "ip" => {
            let ip = |r: &Route| Health::ip_text(health.get(&r.id));
            rows.sort_by_cached_key(ip);
        }
        "checked" => {
            let at = |r: &Route| health.get(&r.id).map_or(0.0, |h| h.checked_at);
            rows.sort_by(|a, b| at(a).total_cmp(&at(b)));
        }
        "enabled" => rows.sort_by(|a, b| b.enabled.cmp(&a.enabled)),
        _ => rows.sort_by_cached_key(|r| r.name().to_lowercase()),
    }
    if sort.desc {
        rows.reverse();
    }
}

impl MossdlAppView {
    /// The provider whose page is open: the picked one, or the one in use.
    fn open_provider(&self, routes: &[Route]) -> String {
        let active = self.active_route_id();
        let in_use = || routes.iter().find(|r| r.id == active)?.provider_id().map(str::to_string);
        self.routes_ui.provider.clone().or_else(in_use).unwrap_or_else(|| "direct".into())
    }

    pub(crate) fn render_connections_tab(
        &mut self,
        routes: &[Route],
        stacked: bool,
        p: UiPalette,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let (mine, rest) = entries(routes, &self.routes_ui.query);
        let open = self.open_provider(routes);
        let list = self.render_provider_list(&mine, &rest, &open, p, cx);
        // The open page stays while the search hides its row.
        let (all_mine, all_rest) = entries(routes, "");
        let current = all_mine.into_iter().chain(all_rest).find(|e| e.id == open).unwrap_or_else(custom_entry);
        let detail = if current.routes.is_empty() && current.id != "direct" || self.routes_ui.guide {
            self.render_provider_setup(&current, stacked, p, window, cx).into_any_element()
        } else {
            self.render_locations(&current, routes, stacked, p, window, cx).into_any_element()
        };
        div().flex_1().min_h_0().flex().child(list).child(detail)
    }

    fn select_provider(&mut self, id: &str, cx: &mut Context<Self>) {
        self.routes_ui.provider = Some(id.into());
        self.routes_ui.guide = false;
        self.routes_ui.picked = None;
        cx.notify();
    }

    fn render_provider_list(&self, mine: &[Entry], rest: &[Entry], open: &str, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let section = |title: String| {
            div()
                .px(s(8.0))
                .pt(s(8.0))
                .pb(s(4.0))
                .text_size(s(9.5))
                .font_weight(FontWeight::BOLD)
                .text_color(p.fg_faint)
                .child(title.to_uppercase())
        };
        let order: Vec<&'static str> = mine.iter().chain(rest).map(|e| e.id).collect();
        let at = order.iter().position(|id| *id == open);
        let mut list = div()
            .id("routes-provider-list")
            .observe()
            .debug_selector(|| "routes-provider-list".into())
            .role(Role::ListBox)
            .aria_label(t("routesExt.connections"))
            .flex_1()
            .min_h_0()
            .overflow_y_scroll()
            .flex()
            .flex_col()
            .gap(px(1.0))
            .on_key_down(cx.listener(move |this, event: &KeyDownEvent, _, cx| {
                let last = order.len().saturating_sub(1);
                let to = match event.keystroke.key.as_str() {
                    "down" => at.map_or(0, |i| (i + 1).min(last)),
                    "up" => at.map_or(0, |i| i.saturating_sub(1)),
                    "home" => 0,
                    "end" => last,
                    _ => return,
                };
                if let Some(id) = order.get(to) {
                    this.select_provider(id, cx);
                }
                cx.stop_propagation();
            }));
        if let Some(focus) = &self.routes_ui.list_focus {
            list = list.track_focus(focus);
        }
        if !mine.is_empty() {
            list = list.child(section(t("routesExt.yourConnections").into()));
        }
        for entry in mine {
            list = list.child(self.render_provider_row(entry, entry.id == open, p, cx));
        }
        if !rest.is_empty() {
            list = list.child(section(fill("routesExt.allProvidersCount", &[("count", &rest.len().to_string())])));
        }
        for entry in rest {
            list = list.child(self.render_provider_row(entry, entry.id == open, p, cx));
        }
        if mine.is_empty() && rest.is_empty() {
            let text = t("routesExt.noProviderMatches");
            list = list.child(div().p(s(8.0)).text_size(s(11.0)).text_color(p.fg_subtle).child(text));
        }

        let search = field("vpn-search", p)
            .flex_none()
            .mb(s(6.0))
            .pl(s(8.0))
            .child(glyph(ic::SEARCH, 12.0, p.fg_subtle))
            .children(self.routes_ui.query_input.as_ref().map(|input| {
                Input::new(input).appearance(false).aria_label(t("routesExt.findProvider")).text_size(s(11.5))
            }));
        let import = div().flex_none().mt(s(6.0)).pt(s(4.0)).border_t_1().border_color(p.border_subtle).child(
            provider_row("vpn-import", "import", t("routesExt.importWireGuardConf"), t("routesExt.anyProvider"), false, p)
                .role(Role::Button)
                .reachable(p)
                .on_click(cx.listener(|this, _, _, cx| this.run_route_command(RouteCommand::ShowSetup("custom".into()), cx))),
        );
        div()
            .flex_none()
            .w(s(236.0))
            .min_h_0()
            .px(s(8.0))
            .pt(s(10.0))
            .pb(s(8.0))
            .border_r_1()
            .border_color(p.border_subtle)
            .bg(p.bg_card)
            .flex()
            .flex_col()
            .child(search)
            .child(list)
            .child(import)
    }

    fn render_provider_row(&self, entry: &Entry, on: bool, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let active = self.active_route_id();
        let in_use = entry.routes.iter().any(|r| r.id == active) || (entry.id == "direct" && active == "direct");
        let set_up = !entry.routes.is_empty() || entry.provider.is_none();
        let id = entry.id;
        let items = self.provider_menu(entry);
        provider_row(&format!("vpn-prov-{id}"), id, entry.name, &entry.sub, !set_up, p)
            .role(Role::ListBoxOption)
            .aria_selected(on)
            .when(on, |row| row.bg(p.bg_surface_3))
            .when(in_use, |row| row.child(ok_dot(p)))
            .on_click(cx.listener(move |this, _, _, cx| this.select_provider(id, cx)))
            .on_mouse_down(
                MouseButton::Right,
                cx.listener(move |this, event: &MouseDownEvent, _, cx| {
                    this.select_provider(id, cx);
                    this.open_route_menu(event.position, items(), cx);
                }),
            )
    }

    fn render_locations(
        &mut self,
        entry: &Entry,
        all: &[Route],
        stacked: bool,
        p: UiPalette,
        window: &Window,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let active_id = self.active_route_id();
        let mut rows = entry.routes.clone();
        sort_routes(&mut rows, self.routes_ui.sort, &self.routes_ui.health);
        let mut max_w = BTreeMap::new();
        for r in rows.iter().take(120) {
            let h = self.routes_ui.health.get(&r.id);
            record_fit(&mut max_w, "name", &r.name(), 12.0, false, 36.0);
            record_fit(&mut max_w, "endpoint", &r.address(), 11.0, true, 4.0);
            record_fit(&mut max_w, "ip", &Health::ip_text(h), 11.0, true, 4.0);
            record_fit(&mut max_w, "latency", &Health::latency_text(h), 11.0, true, 4.0);
            record_fit(&mut max_w, "checked", &Health::ago(h, UNKNOWN), 11.0, false, 4.0);
        }
        let fit = compute_fit_widths(TableId::RoutesLocations.defs(), &max_w);
        self.columns_ui.set_fit_widths(TableId::RoutesLocations, fit);

        let scale = css_scale(window);
        let fallback_css = (page_width(window) - 236.0 - if stacked { 0.0 } else { 272.0 } - 54.0).max(240.0);
        let avail_css = self.columns_ui.measured_width_css(TableId::RoutesLocations, scale, fallback_css);
        let columns = Rc::new(self.columns_ui.resolve(TableId::RoutesLocations, avail_css));

        let find = |id: Option<&String>| rows.iter().position(|r| Some(&r.id) == id);
        let picked_at = find(self.routes_ui.picked.as_ref()).or_else(|| find(Some(&active_id))).or((!rows.is_empty()).then_some(0));
        let picked = picked_at.map(|at| rows[at].clone());
        let panel = self.render_connection_panel(picked.as_ref(), all, &entry.routes, stacked, p, cx);

        let (id, name) = (entry.id, entry.name);
        let top = div()
            .flex_none()
            .px(s(20.0))
            .pt(s(16.0))
            .pb(s(12.0))
            .flex()
            .items_center()
            .gap(s(12.0))
            .child(provider_tile(id, name, 40.0, p))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .child(div().truncate().text_size(s(19.0)).line_height(relative(1.3)).font_weight(FontWeight::BOLD).child(name))
                    .children(entry.provider.map(|known| {
                        let one_key = known.mode == crate::routes_providers::Mode::Any;
                        div().flex().mt(s(4.0)).child(chip(known.mode.text(), one_key, p))
                    })),
            )
            // In a narrow window the provider list still says how many there are.
            .when(!stacked || id == "direct", |top| top.child(
                div()
                    .flex_none()
                    .h(s(26.0))
                    .px(s(10.0))
                    .rounded_full()
                    .border_1()
                    .border_color(p.border)
                    .flex()
                    .items_center()
                    .gap(s(5.0))
                    .text_size(s(11.0))
                    .text_color(p.fg_secondary)
                    .child(glyph(ic::MAP_PIN, 11.0, p.fg_secondary))
                    .child(count_text(rows.len(), "routesExt.locationCountOne", "routesExt.locationCountOther")),
            ))
            .when(id != "direct", |top| {
                top.child(btn("route-import-more", t("routesExt.importMore"), Some(ic::UPLOAD), ButtonKind::Secondary, true, p).on_click(
                    cx.listener(move |this, _, _, cx| this.run_route_command(RouteCommand::ShowSetup(id.into()), cx)),
                ))
            });

        let sort_badge = (!self.routes_ui.sort.key.is_empty())
            .then_some(SortBadge { key: self.routes_ui.sort.key, desc: self.routes_ui.sort.desc });
        let header = self.render_explorer_header(
            HeaderSpec {
                table: TableId::RoutesLocations,
                columns: &columns,
                sort: sort_badge,
                sort_prefix: "routes-sort",
                header_selector: "routes-locations-header",
                leading: None,
                trailing: None,
                pad_left_css: 31.0,
                pad_right_css: 23.0,
                border_top: true,
            },
            p,
            window,
            cx,
            |this, key, _, cx| {
                this.routes_ui.sort = this.routes_ui.sort.toggled(key);
                cx.notify();
            },
        );
        let rows = Rc::new(rows);
        let key_rows = rows.clone();
        let list_cols = columns.clone();
        let count = rows.len();
        let list = uniform_list(
            "routes-loc-scroll",
            count,
            cx.processor(move |this, range: std::ops::Range<usize>, _, cx| {
                range
                    .map(|at| this.render_location(&rows[at], picked_at == Some(at), &list_cols, p, cx))
                    .collect::<Vec<_>>()
            }),
        )
        .track_scroll(&self.routes_ui.table_scroll)
        .flex_1()
        .min_h_0()
        .pt(s(4.0));
        let mut table = div()
            .id("routes-locations")
            .observe()
            .debug_selector(|| "routes-locations".into())
            .role(Role::Grid)
            .aria_label(fill("routesExt.providerLocationsAria", &[("name", &name)]))
            .aria_row_count(count)
            .flex_1()
            .min_h_0()
            .flex()
            .flex_col()
            .on_key_down(cx.listener(move |this, event: &KeyDownEvent, _, cx| {
                if this.handle_column_grip_key(&event.keystroke, cx)
                    || (event.keystroke.key == "escape" && this.columns_ui.cancel_interactions())
                {
                    cx.stop_propagation();
                    cx.notify();
                    return;
                }
                let last = key_rows.len().saturating_sub(1);
                let current = picked_at.and_then(|at| key_rows.get(at));
                let to = match (event.keystroke.key.as_str(), current) {
                    ("down", _) => picked_at.map_or(0, |i| (i + 1).min(last)),
                    ("up", _) => picked_at.map_or(0, |i| i.saturating_sub(1)),
                    ("home", _) => 0,
                    ("end", _) => last,
                    ("enter", Some(route)) => {
                        cx.stop_propagation();
                        return this.run_route_command(RouteCommand::Use(route.id.clone()), cx);
                    }
                    // Never let Delete through: the window would offer to delete downloads.
                    ("delete" | "backspace", Some(route)) => {
                        cx.stop_propagation();
                        if !route.is_direct() {
                            this.run_route_command(RouteCommand::Remove(vec![route.id.clone()], route.name()), cx);
                        }
                        return;
                    }
                    _ => return,
                };
                if let Some(route) = key_rows.get(to) {
                    this.routes_ui.picked = Some(route.id.clone());
                    this.routes_ui.table_scroll.scroll_to_item(to, ScrollStrategy::Nearest);
                    cx.notify();
                }
                cx.stop_propagation();
            }))
            .child(header)
            .child(list);
        if let Some(focus) = &self.routes_ui.table_focus {
            table = table.track_focus(focus);
        }
        div()
            .flex_1()
            .min_w_0()
            .min_h_0()
            .flex()
            .when(stacked, |d| d.flex_col())
            .child(div().flex_1().min_w_0().min_h_0().flex().flex_col().child(top).child(table))
            .child(panel)
    }

    fn render_location(
        &self,
        route: &Route,
        picked: bool,
        columns: &[ResolvedColumn<'static>],
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let health = self.routes_ui.health.get(&route.id);
        let in_use = route.id == self.active_route_id();
        let (id, menu_route, dots_route) = (route.id.clone(), route.clone(), route.clone());
        let tint = |alpha: f32| Rgba { a: alpha, ..p.success };
        let (bg, hover) = match (picked, in_use) {
            (true, true) => (tint(0.12), tint(0.17)),
            (false, true) => (tint(0.07), tint(0.12)),
            (true, false) => (p.accent_soft, Rgba { a: 0.20, ..p.accent }),
            (false, false) => (rgba(0), p.bg_surface),
        };
        let group = SharedString::from(format!("route-loc-{}", route.id));
        let selector = group.clone();
        let faded = if route.enabled { 1.0 } else { 0.55 };
        let radio = div()
            .size(s(14.0))
            .rounded_full()
            .map(|d| if picked { d.border(s(4.5)).border_color(p.accent) } else { d.border_1().border_color(p.fg_faint) });
        let name = div()
            .flex()
            .min_w_0()
            .items_center()
            .gap(s(8.0))
            .text_size(s(12.0))
            .text_color(p.fg_strong)
            .opacity(faded)
            .child(health_dot(SharedString::from(format!("dot-{}", route.id)), health, p))
            .child(div().flex_shrink_0().max_w(relative(0.8)).truncate().child(route.name()))
            .when(in_use, |d| d.child(chip(t("routesExt.inUseLower"), true, p).flex_none()))
            .when(!route.enabled, |d| d.child(div().min_w_0().overflow_hidden().child(chip(t("routesExt.skippedWhenSwitching"), false, p).truncate())));
        let mono = || div().truncate().font_family(MONO_FONT).text_size(s(11.0));
        let dots = icon_button(&format!("route-more-{}", route.id), t("routesExt.moreActions"), ic::DOTS, p.fg_primary, p)
            .invisible()
            .group_hover(group.clone(), |s| s.visible())
            .on_click(cx.listener(move |this, event: &ClickEvent, _, cx| {
                this.routes_ui.picked = Some(dots_route.id.clone());
                this.open_route_menu(event.position(), this.location_menu(&dots_route), cx);
            }));
        let last_ix = columns.len().saturating_sub(1);
        let mut row = div()
            .id(group.clone())
            .observe()
            .debug_selector(move || selector.to_string())
            .group(group)
            .role(Role::Row)
            .aria_label(format!("{}, {}", route.name(), Health::status(health, route.is_direct())))
            .aria_selected(picked)
            .h(s(30.0))
            .pl(s(15.0))
            .pr(s(11.0))
            .rounded(px(6.0))
            .bg(bg)
            .hover(move |s| s.bg(hover))
            .flex()
            .items_center()
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(move |this, _, _, cx| {
                    this.routes_ui.picked = Some(id.clone());
                    cx.notify();
                }),
            )
            .on_mouse_down(
                MouseButton::Right,
                cx.listener(move |this, event: &MouseDownEvent, _, cx| {
                    this.routes_ui.picked = Some(menu_route.id.clone());
                    this.open_route_menu(event.position, this.location_menu(&menu_route), cx);
                }),
            );
        let mut radio_opt = Some(radio);
        let mut name_opt = Some(name);
        let mut dots_opt = Some(dots);
        for (ci, col) in columns.iter().enumerate() {
            let content: AnyElement = match col.def.id {
                "pick" => radio_opt.take().map_or_else(|| div().into_any_element(), IntoElement::into_any_element),
                "name" => name_opt.take().map_or_else(|| div().into_any_element(), IntoElement::into_any_element),
                "endpoint" => mono().opacity(faded).text_color(p.fg_muted).child(route.address()).into_any_element(),
                "ip" => mono().opacity(faded).text_color(p.fg_muted).child(Health::ip_text(health)).into_any_element(),
                "latency" => mono().text_color(Health::latency_ink(health, p)).child(Health::latency_text(health)).into_any_element(),
                "checked" => div().truncate().text_size(s(11.0)).text_color(p.fg_muted).child(Health::ago(health, UNKNOWN)).into_any_element(),
                "actions" => dots_opt.take().map_or_else(|| div().into_any_element(), IntoElement::into_any_element),
                _ => div().into_any_element(),
            };
            row = row.child(column_cell(col, ci == last_ix, p, content));
        }
        div().pl(s(16.0)).pr(s(12.0)).child(row)
    }
}

fn provider_row(id: &str, picture: &str, name: &str, sub: &str, off: bool, p: UiPalette) -> crate::test_hook::ObservedStatefulDiv {
    let selector = id.to_string();
    let sub = if sub.is_empty() { UNKNOWN } else { sub };
    div()
        .id(SharedString::from(id.to_string()))
        .observe()
        .debug_selector(move || selector)
        .aria_label(format!("{name}, {sub}"))
        .flex_none()
        .w_full()
        .px(s(8.0))
        .py(s(6.0))
        .rounded(px(6.0))
        .flex()
        .items_center()
        .gap(s(10.0))
        .cursor_pointer()
        .hover(move |s| s.bg(p.bg_surface_2))
        .child(provider_tile(picture, name, 30.0, p).when(off, |tile| tile.opacity(0.8)))
        .child(
            div()
                .flex_1()
                .min_w_0()
                .child(
                    div()
                        .truncate()
                        .text_size(s(12.5))
                        .line_height(relative(1.5))
                        .font_weight(FontWeight::SEMIBOLD)
                        .text_color(if off { p.fg_secondary } else { p.fg_primary })
                        .child(name.to_string()),
                )
                .child(div().truncate().text_size(s(11.0)).line_height(relative(1.5)).text_color(p.fg_subtle).child(sub.to_string())),
        )
}
