//! The Connections page: its state, tabs, menus and the bar for undoing a removal.
//! Same layout as `src/figma/pages/routes/`; every value comes from the engine.

use std::collections::{HashMap, HashSet, VecDeque};

use gpui_kit::component::input::{InputEvent, InputState};
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::selection::SelectionMachine;
use serde_json::{json, Value};

use crate::i18n::{fill, t};
use crate::routes_actions::{RouteCommand, Undo};
use crate::routes_data::{Health, Route};
use crate::routes_menus::RouteMenu;
use crate::routes_parts::{btn, dot, health_dot, link, mini_switch, s, Sort};
use crate::routes_proxy_sheet::ProxySheet;
use crate::routes_setup::SetupForm;
use crate::routes_vpn_watch::VpnWatch;
use crate::shell_view::MossdlAppView;
use crate::tabs::{tab_state, TabStrip, TabsLie};
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::ButtonKind;

/// Below this width the connection panel goes under the table instead of beside it.
const STACK_BELOW: f32 = 1120.0;

#[derive(Clone, Copy, PartialEq, Default)]
pub enum Tab {
    #[default]
    Connections,
    Proxies,
    Settings,
}

const TABS: [(&str, &str, Tab); 3] = [
    ("connections", "routesExt.connections", Tab::Connections),
    ("proxies", "routesExt.proxies", Tab::Proxies),
    ("settings", "routesExt.settings", Tab::Settings),
];

pub struct RoutesUi {
    pub tab: Tab,
    /// The chosen provider row; until one is picked, the provider in use.
    pub provider: Option<String>,
    /// Show the setup guide although the provider has locations.
    pub guide: bool,
    pub query: String,
    pub query_input: Option<Entity<InputState>>,
    pub list_focus: Option<FocusHandle>,
    pub table_focus: Option<FocusHandle>,
    pub table_scroll: UniformListScrollHandle,
    pub picked: Option<String>,
    pub sort: Sort,
    pub proxy_sort: Sort,
    pub selection: SelectionMachine,
    pub health: HashMap<String, Health>,
    pub check_queue: VecDeque<String>,
    pub checks_running: usize,
    /// The route in use that was last checked by opening the page.
    pub checked_active: Option<String>,
    pub switching: bool,
    pub finding_next: bool,
    pub default_vpn: String,
    asked_default: bool,
    pub undo: Option<Undo>,
    pub removals: usize,
    /// Routes the engine is deleting right now.
    pub deleting: HashSet<String>,
    pub menu: Option<RouteMenu>,
    pub setup: Option<SetupForm>,
    pub sheet: Option<ProxySheet>,
    pub(crate) vpn_watch: VpnWatch,
}

impl Default for RoutesUi {
    fn default() -> Self {
        Self {
            tab: Tab::default(),
            provider: None,
            guide: false,
            query: String::new(),
            query_input: None,
            list_focus: None,
            table_focus: None,
            table_scroll: UniformListScrollHandle::new(),
            picked: None,
            sort: Sort::by("name"),
            proxy_sort: Sort::by("address"),
            selection: SelectionMachine::default(),
            health: HashMap::new(),
            check_queue: VecDeque::new(),
            checks_running: 0,
            checked_active: None,
            switching: false,
            finding_next: false,
            default_vpn: String::new(),
            asked_default: false,
            undo: None,
            removals: 0,
            deleting: HashSet::new(),
            menu: None,
            setup: None,
            sheet: None,
            vpn_watch: VpnWatch::default(),
        }
    }
}

impl MossdlAppView {
    /// Fields and the first questions to the engine, when the page is drawn.
    fn prepare_routes(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if self.routes_ui.query_input.is_none() {
            let input = cx.new(|cx| InputState::new(window, cx).placeholder(t("routesExt.findProvider")));
            cx.subscribe(&input, |this, input, event: &InputEvent, cx| {
                if matches!(event, InputEvent::Change) {
                    this.routes_ui.query = input.read(cx).value().to_string();
                    cx.notify();
                }
            })
            .detach();
            self.routes_ui.query_input = Some(input);
            self.routes_ui.list_focus = Some(cx.focus_handle());
            self.routes_ui.table_focus = Some(cx.focus_handle());
        }
        if !self.live.connected() || !self.live.loaded {
            return;
        }
        if !std::mem::replace(&mut self.routes_ui.asked_default, true) {
            self.call("vpn_get_default", json!({}), cx, |this, answer, _| match answer {
                Ok(answer) => this.routes_ui.default_vpn = answer["default_route_id"].as_str().unwrap_or_default().into(),
                Err(error) => this.push_toast(error),
            });
        }
        self.watch_vpns(cx);
        // Check the route in use whenever it changes, so its status is real.
        let active = self.active_route_id();
        if self.routes_ui.checked_active.as_ref() != Some(&active) && self.routes().iter().any(|r| r.id == active) {
            self.routes_ui.checked_active = Some(active.clone());
            self.check_routes(vec![active], cx);
        }
    }

    pub(crate) fn render_routes_page(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        self.prepare_routes(window, cx);
        let routes = self.routes();
        let width = f32::from(window.viewport_size().width) / f32::from(window.rem_size()) * 16.0;
        let stacked = width < STACK_BELOW;
        let body = match self.routes_ui.tab {
            Tab::Connections => self.render_connections_tab(&routes, stacked, p, window, cx).into_any_element(),
            Tab::Proxies => self.render_proxies_tab(&routes, p, window, cx).into_any_element(),
            Tab::Settings => self.render_route_settings(&routes, p, cx).into_any_element(),
        };
        div()
            .relative()
            .flex_1()
            .min_w_0()
            .min_h_0()
            .flex()
            .flex_col()
            .child(self.render_routes_head(&routes, width < 960.0, p, cx))
            .children(self.render_vpn_found(&self.active_route_id(), p, cx))
            .child(body)
            .children(self.render_undo_bar(p, cx))
            .children(self.render_route_menu(p, cx))
    }

    fn render_routes_head(&self, routes: &[Route], tight: bool, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let mut tabs = div().h_full().flex().gap(s(22.0));
        for (at, (id, title, tab)) in TABS.into_iter().enumerate() {
            let title = t(title);
            let on = self.routes_ui.tab == tab;
            let count = if tab == Tab::Proxies { routes.iter().filter(|r| r.is_proxy()).count() } else { 0 };
            tabs = tabs.child(
                div()
                    .id(SharedString::from(format!("rtab-{id}")))
                    .observe()
                    .debug_selector(move || format!("rtab-{id}"))
                    .map(|tile| tab_state(tile, at, TABS.len(), on))
                    .aria_label(title)
                    .relative()
                    .h_full()
                    .flex()
                    .items_center()
                    .gap(s(6.0))
                    .text_size(s(13.5))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(if on { p.fg_primary } else { p.fg_subtle })
                    .cursor_pointer()
                    .hover(move |s| s.text_color(if on { p.fg_primary } else { p.fg_secondary }))
                    .child(title)
                    .when(count > 0, |d| {
                        let number = div().text_size(s(10.5)).font_weight(FontWeight::MEDIUM).text_color(p.fg_faint);
                        d.child(number.child(count.to_string()))
                    })
                    .when(on, |d| d.child(div().absolute().left_0().right_0().bottom_0().h(px(2.0)).bg(p.fg_accent)))
                    .on_click(cx.listener(move |this, _, _, cx| {
                        this.routes_ui.tab = tab;
                        this.routes_ui.menu = None;
                        cx.notify();
                    })),
            );
        }

        let active_id = self.active_route_id();
        let active = routes.iter().find(|r| r.id == active_id);
        let direct = active_id == "direct";
        let health = self.routes_ui.health.get(&active_id);
        // An id the engine no longer lists is shown as it is, not as t("routesExt.direct").
        let name = active.map_or_else(|| if direct { t("routesExt.direct").into() } else { active_id.clone() }, Route::label);
        let default = routes.iter().find(|r| direct && r.id == self.routes_ui.default_vpn);
        let auto = self.route_switch("autoSwitchOnQuota");

        div()
            .id("routes-top-bar")
            .observe()
            .flex_none()
            .w_full()
            .h(s(44.0))
            .px(s(16.0))
            .border_b_1()
            .border_color(p.border_subtle)
            .flex()
            .items_center()
            .gap(s(10.0))
            .child(TabStrip {
                id: "routes-tabs",
                label: t("nav.connections").into(),
                lie: TabsLie::Across,
                tabs,
                at: TABS.iter().position(|(_, _, tab)| *tab == self.routes_ui.tab).unwrap_or(0),
                count: TABS.len(),
                pick: Box::new(cx.listener(|this, at: &usize, _, cx| {
                    this.routes_ui.tab = TABS[*at].2;
                    this.routes_ui.menu = None;
                    cx.notify();
                })),
                palette: p,
            })
            .child(div().flex_1())
            .children(default.map(|route| {
                let id = route.id.clone();
                btn("route-connect-default", &fill("routesExt.connectRoute", &[("name", &route.label())]), None, ButtonKind::Primary, !self.routes_ui.switching, p)
                    .h(s(26.0))
                    .on_click(cx.listener(move |this, _, _, cx| this.run_route_command(RouteCommand::Use(id.clone()), cx)))
            }))
            .child(
                div()
                    .id("routes-now")
                    .observe()
                    .debug_selector(|| "routes-now".into())
                    .role(Role::Status)
                    .aria_label(fill("native.downloadsUseName", &[("name", &name)]))
                    .min_w_0()
                    .flex()
                    .items_center()
                    .gap(s(7.0))
                    .text_size(s(11.5))
                    .whitespace_nowrap()
                    .text_color(p.fg_muted)
                    .child(if direct { dot(p.fg_faint).into_any_element() } else { health_dot("routes-now-dot", health, p) })
                    .child(t("routesExt.downloadsUse"))
                    .child(div().truncate().font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(name)),
            )
            .when(!direct, |bar| {
                let back = link("route-use-direct", t("routesExt.useDirect"), p);
                bar.child(back.on_click(cx.listener(|this, _, _, cx| this.run_route_command(RouteCommand::Disconnect, cx))))
            })
            // The same switch is in the panel, so a narrow window can do without this one.
            .when(!tight, |bar| {
                bar.child(div().w(px(1.0)).h(s(16.0)).bg(p.border)).child(
                    div()
                        .id("routes-hdr-autoswitch")
                        .flex()
                        .items_center()
                        .gap(s(8.0))
                        .px(s(4.0))
                        .text_size(s(11.5))
                        .whitespace_nowrap()
                        .text_color(p.fg_muted)
                        .cursor_pointer()
                        .hover(move |s| s.text_color(p.fg_strong))
                        .child(t("routesExt.autoSwitchOnQuota"))
                        .child(mini_switch("sw-hdr-quota", t("routesExt.autoSwitchOnQuota"), auto, p))
                        .on_click(cx.listener(move |this, _, window, cx| {
                            this.set_route_switch("autoSwitchOnQuota", !auto, window, cx);
                        })),
                )
            })
    }

    pub(crate) fn route_switch(&self, key: &str) -> bool {
        self.model.settings.get_bool("routes", key).unwrap_or(false)
    }

    pub(crate) fn set_route_switch(&mut self, key: &str, on: bool, window: &mut Window, cx: &mut Context<Self>) {
        let set = UiAction::SetSetting { section: "routes".into(), key: key.into(), value: Value::Bool(on) };
        self.dispatch_with_window(set, Some(window), cx);
    }

    fn render_undo_bar(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let undo = self.routes_ui.undo.as_ref()?;
        let undo_link = link("route-undo", t("native.undo"), p).font_weight(FontWeight::SEMIBOLD);
        Some(
            div().absolute().bottom(s(14.0)).left_0().right_0().flex().justify_center().child(
                div()
                    .id("route-undo-bar")
                    .occlude()
                    .px(s(14.0))
                    .py(s(8.0))
                    .rounded(px(7.0))
                    .bg(p.bg_menu)
                    .border_1()
                    .border_color(p.border_strong)
                    .shadow_lg()
                    .flex()
                    .items_center()
                    .gap(s(16.0))
                    .text_size(s(11.5))
                    .text_color(p.fg_strong)
                    .child(fill("native.removedRoute", &[("name", &undo.label)]))
                    .child(undo_link.on_click(cx.listener(|this, _, _, cx| {
                        this.routes_ui.undo = None;
                        cx.notify();
                    }))),
            ),
        )
    }
}
