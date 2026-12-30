//! VPN programs MossDL steers without their own window: ExpressVPN, and Tailscale's exit nodes.

use std::time::Duration;

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use serde_json::{json, Value};

use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::routes_actions::{run, RouteCommand};
use crate::routes_data::slug;
use crate::routes_menus::MenuItem;
use crate::routes_parts::{btn, chip, dot, link, note, ok_dot, s};
use crate::routes_setup::line_input;
use crate::shell_view::MossdlAppView;
use crate::theme::UiPalette;
use crate::widgets::ButtonKind;

pub const EXPRESS: &str = "expressvpn";
pub const TAILSCALE: &str = "tailscale";
/// The engine reads ExpressVPN's list of regions in the background.
const REGIONS_AGAIN: Duration = Duration::from_secs(3);
/// Tailscale with Mullvad offers hundreds.
const NODES_SHOWN: usize = 40;

/// "usa-new-york" as a person would write it.
pub fn pretty_region(slug: &str) -> String {
    let word = |word: &str| {
        const SHORT: [&str; 18] = ["usa", "uk", "uae", "hk", "sg", "jp", "de", "fr", "nl", "ch", "se", "au", "ca", "nz", "kr", "us", "eu", "la"];
        if SHORT.contains(&word.to_lowercase().as_str()) {
            return word.to_uppercase();
        }
        let mut letters = word.chars();
        letters.next().map_or_else(String::new, |first| first.to_uppercase().chain(letters).collect())
    };
    slug.split(['-', '_', ' ']).filter(|w| !w.is_empty()).map(word).collect::<Vec<_>>().join(" ")
}

/// The route that sends downloads through a program's own connection.
pub(crate) fn app_route(owner: &str, label: &str) -> (Value, String) {
    let route = json!({ "id": format!("sys-{owner}-{}", slug(label, "adapter")), "kind": "system_vpn", "region": label, "enabled": true });
    (route, fill("routesExt.addedSystemVpn", &[("label", &label)]))
}

fn said<'a>(status: &'a Value, key: &str) -> Option<&'a str> {
    status[key].as_str().filter(|text| !text.is_empty())
}

fn node_name(node: &Value) -> String {
    match (said(node, "country"), said(node, "city")) {
        (Some(country), Some(city)) => format!("{country} \u{b7} {city}"),
        _ => said(node, "name").unwrap_or_default().into(),
    }
}

impl MossdlAppView {
    /// Reads how the program is doing. Called when its page opens and by "Refresh".
    pub(crate) fn read_vpn_app(&mut self, cx: &mut Context<Self>) {
        let method = match self.routes_ui.setup.as_ref().map(|form| form.provider.as_str()) {
            Some(EXPRESS) => "expressvpn_status",
            Some(TAILSCALE) => "tailscale_status",
            _ => return,
        };
        self.ask_vpn_app(method, json!({}), |_, _, _| {}, cx);
    }

    /// Every one of these requests answers with the program's new state.
    fn ask_vpn_app(
        &mut self,
        method: &'static str,
        params: Value,
        then: impl FnOnce(&mut Self, &Value, &mut Context<Self>) + 'static,
        cx: &mut Context<Self>,
    ) {
        let Some(form) = self.routes_ui.setup.as_mut() else { return };
        form.busy = true;
        form.verdict = None;
        let owner = form.provider.clone();
        self.call(method, params, cx, move |this, answer, cx| match answer {
            Ok(status) => {
                if let Some(form) = this.setup_form(&owner) {
                    form.busy = false;
                    form.app = Some(status.clone());
                    if status["regions_loading"] == true {
                        this.read_regions_later(cx);
                    }
                }
                then(this, &status, cx);
            }
            Err(error) => this.setup_failed(&owner, error),
        });
        cx.notify();
    }

    fn read_regions_later(&mut self, cx: &mut Context<Self>) {
        let pause = cx.background_executor().timer(REGIONS_AGAIN);
        cx.spawn(async move |this, cx| {
            pause.await;
            // The window can close while waiting.
            let _ = this.update(cx, |this, cx| {
                if this.setup_form(EXPRESS).is_some_and(|form| !form.busy) {
                    this.read_vpn_app(cx);
                }
            });
        })
        .detach();
    }

    pub(crate) fn express_sign_in(&mut self, cx: &mut Context<Self>) {
        let Some(form) = self.routes_ui.setup.as_ref().filter(|form| !form.busy) else { return };
        let code = form.first.read(cx).value().trim().to_string();
        if code.is_empty() {
            return;
        }
        let done = |this: &mut Self, status: &Value, _: &mut Context<Self>| {
            if status["logged_in"] == true {
                // A new form, so the code does not stay in memory.
                this.routes_ui.setup = None;
            }
        };
        self.ask_vpn_app("expressvpn_login", json!({ "activation_code": code }), done, cx);
    }

    fn express_connect(&mut self, region: String, cx: &mut Context<Self>) {
        let done = move |this: &mut Self, status: &Value, cx: &mut Context<Self>| {
            if status["connected"] == true {
                let (route, message) = app_route(EXPRESS, &pretty_region(said(status, "region").unwrap_or("ExpressVPN")));
                this.add_local_route(route, message, cx);
            }
        };
        self.ask_vpn_app("expressvpn_connect", json!({ "region": region }), done, cx);
    }

    fn use_exit_node(&mut self, node: &Value, cx: &mut Context<Self>) {
        let wanted = match node["active"] == true {
            true => String::new(),
            false => said(node, "ip").or(said(node, "name")).unwrap_or_default().into(),
        };
        let label = format!("Tailscale \u{b7} {}", said(node, "city").or(said(node, "name")).unwrap_or_default());
        let add = !wanted.is_empty();
        let done = move |this: &mut Self, _: &Value, cx: &mut Context<Self>| {
            if add {
                let (route, message) = app_route(TAILSCALE, &label);
                this.add_local_route(route, message, cx);
            }
        };
        self.ask_vpn_app("tailscale_set_exit_node", json!({ "node": wanted, "allow_lan": true }), done, cx);
    }

    fn app_refresh(&self, text: &str, free: bool, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        btn("vpn-app-refresh", text, Some(ic::REFRESH_CW), ButtonKind::Secondary, free, p)
            .when(free, |b| b.on_click(cx.listener(|this, _, _, cx| this.read_vpn_app(cx))))
    }

    pub(crate) fn render_express(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let Some(form) = &self.routes_ui.setup else { return div() };
        let free = !form.busy;
        let row = || div().mt(s(8.0)).flex().flex_wrap().items_center().gap(s(8.0));
        let Some(st) = &form.app else {
            let first = note(ic::REFRESH_CW, t("routesExt.checkingExpressVpn"), p).mt(px(0.0));
            return div().when(!free, |d| d.child(first)).when(free, |d| d.child(row().child(self.app_refresh(t("routesExt.recheckInstallation"), free, p, cx))));
        };
        let trouble = said(st, "error").map(|error| note(ic::ALERT_TRIANGLE, error.to_string(), p));
        if st["installed"] != true {
            let auto = st["can_auto_install"] == true;
            let install = auto.then(|| {
                let text = said(st, "install_label").unwrap_or(t("routesExt.installExpressVpn"));
                btn("express-install", text, Some(ic::DOWNLOAD), ButtonKind::Primary, free, p).when(free, |b| {
                    b.on_click(cx.listener(|this, _, _, cx| {
                        this.call("expressvpn_install", json!({}), cx, |this, answer, _| {
                            if let Err(error) = answer {
                                this.setup_failed(EXPRESS, error);
                            }
                        });
                    }))
                })
            });
            let kind = if auto { ButtonKind::Secondary } else { ButtonKind::Primary };
            let page = RouteCommand::OpenUrl(said(st, "install_url").unwrap_or("https://www.expressvpn.com/latest").into());
            let get = btn("express-get", t("routesExt.downloadExpressVpnApp"), Some(ic::EXTERNAL_LINK), kind, true, p).on_click(run(page, cx));
            return div()
                .child(note(ic::ALERT_TRIANGLE, t("routesExt.expressVpnNotFound"), p).mt(px(0.0)))
                .child(row().children(install).child(get).child(self.app_refresh(t("routesExt.recheckInstallation"), free, p, cx)));
        }
        if st["logged_in"] != true {
            let page = RouteCommand::OpenUrl(said(st, "setup_url").unwrap_or("https://www.expressvpn.com/setup").into());
            let text = format!("{}expressvpn.com/setup{}", t("routesExt.expressVpnDetectedBefore"), t("routesExt.expressVpnDetectedAfter"));
            let ready = free && !form.first.read(cx).value().trim().is_empty();
            let enter = btn("express-sign-in", if free { t("routesExt.signIn") } else { t("routesExt.signingIn") }, None, ButtonKind::Primary, ready, p)
                .when(ready, |b| b.on_click(cx.listener(|this, _, _, cx| this.express_sign_in(cx))));
            return div()
                .child(note(ic::SHIELD, text, p).mt(px(0.0)))
                .child(div().flex().child(link("express-setup", "expressvpn.com/setup", p).on_click(run(page, cx))))
                .child(
                    row()
                        .child(line_input("express-code", t("routesExt.expressVpnActivationCodePlaceholder"), &form.first, p))
                        .child(enter)
                        .child(self.app_refresh(t("routesExt.recheck"), free, p, cx)),
                )
                .children(trouble);
        }
        let connected = st["connected"] == true;
        let smart = said(st, "smart_location").map(pretty_region);
        let state = if connected {
            let place = fill("routesExt.expressVpnConnectedTo", &[("region", &said(st, "region").map_or("ExpressVPN".into(), pretty_region))]);
            [Some(place.as_str()), said(st, "protocol"), said(st, "vpn_ip")].into_iter().flatten().collect::<Vec<_>>().join(" \u{b7} ")
        } else {
            let fastest = smart.as_ref().map(|place| format!(" \u{b7} {}", fill("routesExt.expressVpnFastest", &[("location", place)])));
            format!("{}{}", t("routesExt.expressVpnReady"), fastest.unwrap_or_default())
        };
        let smart_text = match &smart {
            Some(place) => fill("routesExt.expressVpnSmartLocationWithName", &[("location", place)]),
            None => t("routesExt.expressVpnSmartLocation").into(),
        };
        let picked = form.region.clone();
        let shown = if picked == "smart" { smart_text.clone() } else { pretty_region(&picked) };
        let regions: Vec<String> = st["regions"].as_array().into_iter().flatten().filter_map(|r| r.as_str().map(Into::into)).collect();
        let choose = btn("express-region", &shown, Some(ic::CHEVRON_DOWN), ButtonKind::Secondary, free, p).when(free, |b| {
            let picked = picked.clone();
            b.on_click(cx.listener(move |this, event: &ClickEvent, _, cx| {
                let entry = |at: usize, slug: &str, text: String| {
                    MenuItem::new(format!("express-region-{at}"), text, None, RouteCommand::ExpressRegion(slug.into())).checked(slug == picked)
                };
                let mut items = vec![entry(0, "smart", smart_text.clone())];
                items.extend(regions.iter().enumerate().map(|(at, slug)| entry(at + 1, slug, pretty_region(slug))));
                this.open_route_menu(event.position(), items, cx);
            }))
        });
        let act = |id, text, path, method: &'static str, cx: &mut Context<Self>| {
            btn(id, text, path, ButtonKind::Secondary, free, p)
                .when(free, |b| b.on_click(cx.listener(move |this, _, _, cx| this.ask_vpn_app(method, json!({}), |_, _, _| {}, cx))))
        };
        let connect = btn("express-connect", if free { t("routesExt.connect") } else { t("routesExt.connecting") }, Some(ic::PLAY), ButtonKind::Primary, free, p)
            .when(free, |b| b.on_click(cx.listener(move |this, _, _, cx| this.express_connect(picked.clone(), cx))));
        let stop = connected.then(|| act("express-disconnect", t("routesExt.disconnect"), Some(ic::POWER), "expressvpn_disconnect", cx));
        let leave = act("express-sign-out", t("routesExt.signOut"), None, "expressvpn_logout", cx);
        let split = said(st, "split_tunnel").is_some_and(|on| on.eq_ignore_ascii_case("enabled"));
        div()
            .child(div().flex().items_center().gap(s(8.0)).text_size(s(12.0)).child(if connected { ok_dot(p) } else { dot(p.fg_faint) }).child(state))
            .when(split, |d| d.child(note(ic::ALERT_TRIANGLE, t("routesExt.expressVpnSplitTunnelWarning"), p)))
            .child(
                row()
                    .child(choose)
                    .when(st["regions_loading"] == true, |d| d.child(div().text_size(s(11.0)).text_color(p.fg_subtle).child(t("routesExt.loadingRegions"))))
                    .child(connect)
                    .children(stop)
                    .child(self.app_refresh(t("routesExt.refresh"), free, p, cx))
                    .child(leave),
            )
            .children(trouble)
    }

    pub(crate) fn render_tailscale(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let Some(form) = &self.routes_ui.setup else { return div() };
        let free = !form.busy;
        let again = if free { t("routesExt.refreshExitNodes") } else { t("routesExt.checkingTailscale") };
        let add = btn("tailscale-add", t("routesExt.addTailscaleRoute"), Some(ic::PLUS), ButtonKind::Secondary, free, p).when(free, |b| {
            b.on_click(cx.listener(|this, _, _, cx| {
                let (route, message) = app_route(TAILSCALE, t("routesExt.tailscaleExitNode"));
                this.add_local_route(route, message, cx);
            }))
        });
        let mut body = div()
            .child(note(ic::INFO, t("routesExt.tailscaleDescription"), p).mt(px(0.0)))
            .child(div().mt(s(8.0)).flex().flex_wrap().gap(s(8.0)).child(self.app_refresh(again, free, p, cx)).child(add));
        let Some(st) = &form.app else { return body };
        let nodes = st["exit_nodes"].as_array().map_or(&[][..], Vec::as_slice);
        let told = if st["installed"] != true {
            Some((ic::ALERT_TRIANGLE, t("routesExt.tailscaleCliNotFound").to_string()))
        } else if st["running"] != true {
            Some((ic::ALERT_TRIANGLE, said(st, "error").unwrap_or(t("routesExt.tailscaleDaemonNotRunning")).to_string()))
        } else {
            nodes.is_empty().then(|| (ic::INFO, t("routesExt.tailscaleNoExitNodes").to_string()))
        };
        body = body.children(told.map(|(path, text)| note(path, text, p).mt(s(10.0))));
        for (at, node) in nodes.iter().take(NODES_SHOWN).enumerate() {
            let (online, active) = (node["online"] == true, node["active"] == true);
            let (text, kind) = if active { (t("routesExt.disable"), ButtonKind::Secondary) } else { (t("routesExt.useExitNode"), ButtonKind::Primary) };
            let ready = free && (online || active);
            let one = node.clone();
            body = body.child(
                div()
                    .mt(s(6.0))
                    .px(s(10.0))
                    .py(s(6.0))
                    .rounded(px(6.0))
                    .border_1()
                    .border_color(p.border_subtle)
                    .bg(p.bg_card)
                    .flex()
                    .items_center()
                    .gap(s(8.0))
                    .text_size(s(12.0))
                    .child(if online { ok_dot(p) } else { dot(p.fg_faint) })
                    .child(div().flex_1().min_w_0().truncate().font_weight(FontWeight::BOLD).child(node_name(node)))
                    .when(node["is_mullvad"] == true, |d| d.child(chip("Mullvad", false, p)))
                    .when(active, |d| d.child(chip(t("routesExt.active"), true, p)))
                    .child(btn(&format!("exit-node-{at}"), text, None, kind, ready, p).when(ready, |b| {
                        b.on_click(cx.listener(move |this, _, _, cx| this.use_exit_node(&one, cx)))
                    })),
            );
        }
        body
    }
}

#[cfg(test)]
mod tests {
    use super::pretty_region;

    #[test]
    fn regions_read_like_places() {
        assert_eq!(pretty_region("usa-new-york"), "USA New York");
        assert_eq!(pretty_region("uk_docklands"), "UK Docklands");
        assert_eq!(pretty_region("smart"), "Smart");
    }
}
