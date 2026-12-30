//! The panel beside the locations: act on the picked server, see what the engine measured for it,
//! and the switching rules. Nothing here is estimated.

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::routes_actions::{run, RouteCommand};
use crate::routes_data::{Health, Route, UNKNOWN};
use crate::routes_parts::{btn, dot, glyph, heading, health_dot, link, mini_switch, s};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{format_bytes, UiPalette, MONO_FONT};
use crate::widgets::ButtonKind;

fn fact(name: &'static str, value: impl IntoElement, p: UiPalette) -> Div {
    div()
        .flex()
        .gap(s(10.0))
        .text_size(s(11.5))
        .child(div().flex_none().w(s(74.0)).text_color(p.fg_subtle).child(name))
        .child(div().flex_1().min_w_0().flex().items_center().gap(s(6.0)).text_color(p.fg_strong).child(value))
}

fn line(text: impl Into<SharedString>) -> Div {
    div().min_w_0().truncate().child(text.into())
}

fn mono(text: impl Into<SharedString>) -> Div {
    line(text).font_family(MONO_FONT).text_size(s(11.0))
}

impl MossdlAppView {
    pub(crate) fn render_connection_panel(
        &self,
        picked: Option<&Route>,
        all: &[Route],
        shown: &[Route],
        stacked: bool,
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let active_id = self.active_route_id();
        let active = all.iter().find(|r| r.id == active_id);
        let active_health = self.routes_ui.health.get(&active_id);
        let health = picked.and_then(|r| self.routes_ui.health.get(&r.id));
        let in_use = picked.is_some_and(|r| r.id == active_id);
        let checking = health.is_some_and(|h| h.checking);
        let switching = self.routes_ui.switching;

        let state = match active {
            Some(route) => format!("{} · {}", route.name(), Health::status(active_health, route.is_direct())),
            None => UNKNOWN.into(),
        };
        let connecting = switching && !in_use;
        let main_label = match picked {
            _ if in_use => t("routesExt.inUse").into(),
            _ if connecting => t("routesExt.connecting").into(),
            Some(route) => fill("routesExt.connectTo", &[("name", &route.name())]),
            None => t("routesExt.connect").into(),
        };
        let can_connect = picked.is_some() && !in_use && !switching && !checking;
        let main_glyph = if connecting { ic::REFRESH_CW } else { ic::PLAY };
        let mut main = btn("route-connect-cta", &main_label, Some(main_glyph), ButtonKind::Primary, can_connect, p)
            .w_full()
            .h(s(34.0))
            .overflow_hidden()
            .rounded(px(6.0))
            .text_size(s(12.0))
            .font_weight(FontWeight::SEMIBOLD);
        if let (true, Some(route)) = (can_connect, picked) {
            main = main.on_click(run(RouteCommand::Use(route.id.clone()), cx));
        } else {
            main = main.opacity(0.55);
        }
        let can_disconnect = active_id != "direct" && !switching;
        let disconnect = btn("route-disconnect", t("routesExt.disconnect"), Some(ic::POWER), ButtonKind::Secondary, can_disconnect, p)
            .flex_1()
            .h(s(30.0))
            .when(can_disconnect, |b| b.on_click(run(RouteCommand::Disconnect, cx)));
        let finding = self.routes_ui.finding_next;
        let next_glyph = if finding { ic::REFRESH_CW } else { ic::SWAP };
        let next = btn("route-next-best", if finding { t("routesExt.checking") } else { t("routesExt.nextBest") }, Some(next_glyph), ButtonKind::Secondary, !finding, p)
            .flex_1()
            .h(s(30.0))
            .when(!finding, |b| b.on_click(run(RouteCommand::NextBest, cx)));
        let ids: Vec<String> = shown.iter().map(|r| r.id.clone()).collect();
        let busy = !ids.is_empty() && ids.iter().any(|id| self.routes_ui.check_queue.contains(id) || self.is_checking(id));
        let check_all = btn("route-check-all", if busy { t("routesExt.checking") } else { t("routesExt.checkAllServers") }, Some(ic::REFRESH_CW), ButtonKind::Secondary, !busy, p)
            .w_full()
            .h(s(30.0))
            .when(!busy, |b| b.on_click(run(RouteCommand::Check(ids), cx)));

        let mut selected = div().flex().flex_col().gap(s(6.0)).child(
            div().flex().items_center().justify_between().mb(s(1.0)).child(heading(t("routesExt.selectedServer"), p)).children(picked.map(|route| {
                link("route-check-now", t("routesExt.checkNow"), p).on_click(run(RouteCommand::Check(vec![route.id.clone()]), cx))
            })),
        );
        if let Some(route) = picked {
            selected = selected
                .child(fact(t("routesExt.location"), line(route.name()), p))
                .children(route.endpoint.clone().map(|endpoint| fact(t("routesExt.server"), mono(endpoint), p)))
                .child(fact(
                    t("routesExt.status"),
                    div()
                        .flex()
                        .items_center()
                        .gap(s(6.0))
                        .child(health_dot("route-status-dot", health, p))
                        .child(Health::status(health, route.is_direct())),
                    p,
                ))
                .child(fact(t("routesExt.exitIp"), mono(Health::ip_text(health)), p))
                .child(fact(t("routesExt.latency"), line(Health::latency_text(health)).text_color(Health::latency_ink(health, p)), p))
                .child(fact(t("routesExt.checked"), line(Health::ago(health, t("routesExt.never"))), p));
            if route.kind == "wireguard" {
                let place = if route.runs_in_mossdl() {
                    t("routesExt.runsInMossdl")
                } else {
                    t("routesExt.runsInWireguardApp")
                };
                selected = selected.child(fact(t("routesExt.runsIn"), div().min_w_0().child(place), p));
            }
            if let Some(tunnel) = health.and_then(|h| h.tunnel.as_ref()) {
                let age = tunnel["handshake_age"].as_f64().map_or(UNKNOWN.into(), |age| fill("routesExt.secondsAgo", &[("count", &format!("{age:.0}"))]));
                let bytes = |key: &str| tunnel[key].as_u64().map_or(UNKNOWN.into(), format_bytes);
                let traffic = div()
                    .flex()
                    .items_center()
                    .gap(s(4.0))
                    .child(glyph(ic::DOWNLOAD, 10.0, p.fg_subtle))
                    .child(bytes("rx_bytes"))
                    .child(div().w(s(4.0)))
                    .child(glyph(ic::UPLOAD, 10.0, p.fg_subtle))
                    .child(bytes("tx_bytes"));
                selected = selected.child(fact(t("routesExt.handshake"), line(age), p)).child(fact(t("routesExt.traffic"), traffic, p));
            }
            if let Some(error) = health.filter(|h| !h.healthy && !h.checking).and_then(|h| h.error.clone()) {
                let text = div()
                    .id("route-problem")
                    .observe()
                    .debug_selector(|| "route-problem".into())
                    .min_w_0()
                    .text_size(s(10.5))
                    .text_color(p.danger)
                    .child(error);
                selected = selected.child(fact(t("routesExt.problem"), text, p));
            }
        } else {
            selected = selected.child(div().text_size(s(11.0)).text_color(p.fg_subtle).child(t("routesExt.pickServerInList")));
        }

        let switches = div()
            .flex()
            .flex_col()
            .gap(s(7.0))
            .child(heading(t("routesExt.switching"), p))
            .child(self.render_panel_switch("sw-route-quota", t("routesExt.autoSwitchOnQuota"), "autoSwitchOnQuota", p, cx))
            .child(self.render_panel_switch("sw-route-proxies", t("routesExt.includeProxies"), "switchIncludesProxies", p, cx))
            .child(self.render_panel_switch("sw-route-fallback", t("routesExt.allowDirectFallback"), "allowDirectFallback", p, cx));

        let actions = div()
            .flex()
            .flex_col()
            .gap(s(7.0))
            .child(
                div().flex().items_center().justify_between().gap(s(8.0)).child(heading(t("routesExt.connection"), p)).child(
                    div()
                        .min_w_0()
                        .flex()
                        .items_center()
                        .gap(s(6.0))
                        .text_size(s(11.0))
                        .text_color(p.fg_secondary)
                        .child(if active.is_some() { health_dot("route-active-dot", active_health, p) } else { dot(p.fg_faint).into_any_element() })
                        .child(line(state)),
                ),
            )
            .child(main)
            .child(div().flex().gap(s(7.0)).child(disconnect).child(next))
            .child(check_all);

        div()
            .id("routes-inspector")
            .observe()
            .debug_selector(|| "routes-inspector".into())
            .aria_label(t("routesExt.connection"))
            .flex_none()
            .overflow_y_scroll()
            .p(s(14.0))
            .border_color(p.border_subtle)
            .bg(p.bg_card)
            .flex()
            .gap(s(18.0))
            .map(|side| {
                if stacked {
                    // Under the table: actions and switches on the left, the facts on the right.
                    let left = div().flex_1().min_w_0().flex().flex_col().gap(s(14.0)).child(actions).child(switches);
                    side.w_full().max_h(relative(0.48)).border_t_1().child(left).child(selected.flex_1().min_w_0())
                } else {
                    side.w(s(272.0)).border_l_1().flex_col().child(actions).child(selected).child(switches)
                }
            })
    }

    pub(crate) fn is_checking(&self, id: &str) -> bool {
        self.routes_ui.health.get(id).is_some_and(|h| h.checking)
    }

    fn render_panel_switch(
        &self,
        id: &'static str,
        label: &'static str,
        key: &'static str,
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let on = self.route_switch(key);
        div()
            .id(SharedString::from(format!("{id}-row")))
            .flex_none()
            .h(s(30.0))
            .px(s(2.0))
            .flex()
            .items_center()
            .justify_between()
            .gap(s(10.0))
            .text_size(s(12.0))
            .text_color(p.fg_strong)
            .cursor_pointer()
            .hover(move |s| s.text_color(p.fg_primary))
            .child(line(label))
            .child(mini_switch(id, label, on, p))
            .on_click(cx.listener(move |this, _, window, cx| this.set_route_switch(key, !on, window, cx)))
    }
}
