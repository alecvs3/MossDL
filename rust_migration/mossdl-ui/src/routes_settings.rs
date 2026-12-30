//! The Settings tab of Connections. The engine reads every option here.

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

use crate::i18n::t;
use crate::icons::ic;
use crate::routes_actions::RouteCommand;
use crate::routes_data::Route;
use crate::routes_menus::MenuItem;
use crate::routes_parts::{checkbox, glyph, heading, s, Tick};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::Reachable as _;

const NOTE: &str = "routesExt.wireguardLocationsNote";

fn words(title: &'static str, about: &'static str, p: UiPalette) -> Div {
    div()
        .flex_1()
        .min_w_0()
        .child(div().text_size(s(12.0)).line_height(relative(1.45)).text_color(p.fg_primary).child(title))
        .when(!about.is_empty(), |d| {
            d.child(div().mt(px(1.0)).text_size(s(11.0)).line_height(relative(1.45)).text_color(p.fg_subtle).child(about))
        })
}

fn card(p: UiPalette) -> Div {
    div().mt(s(6.0)).mb(s(18.0)).rounded(px(8.0)).border_1().border_color(p.border_subtle).bg(p.bg_card)
}

impl MossdlAppView {
    pub(crate) fn render_route_settings(&self, routes: &[Route], p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let active = self.active_route_id();
        let chosen = routes.iter().find(|r| r.id == active).map_or(active.clone(), Route::label);
        let choices: Vec<(String, String)> = routes.iter().filter(|r| r.enabled).map(|r| (r.id.clone(), r.label())).collect();
        let select = div()
            .id("route-new-downloads")
            .observe()
            .debug_selector(|| "route-new-downloads".into())
            .role(Role::ComboBox)
            .reachable(p)
            .aria_label(t("routesExt.connectionForNewDownloads"))
            .aria_value(chosen.clone())
            .flex_none()
            .h(s(26.0))
            .max_w(s(260.0))
            .px(s(8.0))
            .rounded(px(4.0))
            .border_1()
            .border_color(p.border)
            .bg(p.bg_surface_2)
            .hover(move |s| s.bg(p.bg_surface_3))
            .flex()
            .items_center()
            .gap(s(8.0))
            .text_size(s(11.5))
            .cursor_pointer()
            .child(div().min_w_0().truncate().child(chosen))
            .child(glyph(ic::CHEVRON_DOWN, 11.0, p.fg_secondary))
            .on_click(cx.listener(move |this, event: &ClickEvent, _, cx| {
                let item = |(id, name): &(String, String)| {
                    MenuItem::new(format!("rs-{id}"), name.clone(), None, RouteCommand::UseForNew(id.clone())).checked(*id == active)
                };
                this.open_route_menu(event.position(), choices.iter().map(item).collect(), cx);
            }));
        let quota = t("routesExt.autoSwitchQuotaDesc");
        let fallback = t("routesExt.allowDirectFallbackDesc");
        div().id("routes-settings").flex_1().min_h_0().overflow_y_scroll().child(
            div()
                .w_full()
                .max_w(s(820.0))
                .mx_auto()
                .px(s(24.0))
                .pt(s(16.0))
                .pb(s(32.0))
                .child(heading(t("routesExt.automaticSwitching"), p))
                .child(
                    card(p)
                        .child(self.route_check("rset-autoswitch", t("routesExt.autoSwitchQuotaLabel"), quota, "autoSwitchOnQuota", false, p, cx))
                        .child(self.route_check("rset-inc-proxies", t("routesExt.includeProxiesWhenSwitching"), "", "switchIncludesProxies", true, p, cx).border_t_1()),
                )
                .child(heading(t("routesExt.newDownloads"), p))
                .child(
                    card(p)
                        .child(
                            div()
                                .min_h(s(44.0))
                                .px(s(14.0))
                                .py(s(9.0))
                                .flex()
                                .items_center()
                                .gap(s(14.0))
                                .child(words(t("routesExt.connectionForNewDownloads"), t("routesExt.connectionForNewDownloadsDesc"), p))
                                .child(select),
                        )
                        .child(self.route_check("rset-direct-fallback", t("routesExt.allowDirectFallbackLabel"), fallback, "allowDirectFallback", false, p, cx).border_t_1()),
                )
                .child(div().text_size(s(11.0)).line_height(relative(1.5)).text_color(p.fg_subtle).child(t(NOTE))),
        )
    }

    #[allow(clippy::too_many_arguments)]
    fn route_check(
        &self,
        id: &'static str,
        title: &'static str,
        about: &'static str,
        key: &'static str,
        sub: bool,
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> crate::test_hook::ObservedStatefulDiv {
        let on = self.route_switch(key);
        div()
            .id(id)
            .observe()
            .debug_selector(move || id.into())
            .role(Role::CheckBox)
            .reachable(p)
            .aria_label(title)
            .aria_toggled(if on { Toggled::True } else { Toggled::False })
            .min_h(s(44.0))
            .px(s(14.0))
            .py(s(9.0))
            .when(sub, |d| d.pl(s(42.0)))
            .border_color(p.border_subtle)
            .flex()
            .items_center()
            .gap(s(12.0))
            .cursor_pointer()
            .hover(move |s| s.bg(p.bg_surface_2))
            .child(checkbox(if on { Tick::On } else { Tick::Off }, p))
            .child(words(title, about, p))
            .on_click(cx.listener(move |this, _, window, cx| this.set_route_switch(key, !on, window, cx)))
    }
}
