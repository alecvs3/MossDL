//! Follows VPN programs the user turns on or off themselves, while the Connections page is open.

use std::time::Duration;

use gpui_kit::*;
use mossdl_platform_shell::win_dwm::is_out_of_sight;
use serde_json::{json, Value};

use crate::i18n::{fill, t};
use crate::routes_actions::RouteCommand;
use crate::routes_parts::{link, ok_dot, s};
use crate::routes_vpn_apps::{app_route, pretty_region, EXPRESS};
use crate::shell_view::MossdlAppView;
use crate::theme::UiPalette;

const LOOK_AGAIN: Duration = Duration::from_secs(4);

/// What was seen last.
#[derive(Default)]
pub struct VpnWatch {
    running: bool,
    /// The whole answer, to notice any change.
    seen: Option<Value>,
}

impl VpnWatch {
    /// Where ExpressVPN is connected to, as the program names it.
    pub fn express_region(&self) -> Option<&str> {
        let express = &self.seen.as_ref()?["expressvpn"];
        express["region"].as_str().filter(|region| express["connected"] == true && !region.is_empty())
    }
}

impl MossdlAppView {
    /// Starts looking when the page is drawn; it ends by itself when another page opens.
    pub(crate) fn watch_vpns(&mut self, cx: &mut Context<Self>) {
        if std::mem::replace(&mut self.routes_ui.vpn_watch.running, true) {
            return;
        }
        cx.spawn(async move |this, cx| loop {
            let again = this.update(cx, |this, cx| {
                let on = this.model.active_page == "routes" && this.live.connected();
                this.routes_ui.vpn_watch.running = on;
                // ExpressVPN answers one question at a time, so ours would only wait behind a connect.
                let busy = this.routes_ui.switching || this.routes_ui.setup.as_ref().is_some_and(|form| form.busy);
                if on && !busy && !this.hwnd.is_some_and(is_out_of_sight) {
                    this.look_at_vpns(cx);
                }
                on
            });
            // An error means that the window has closed.
            if !again.unwrap_or(false) {
                return;
            }
            cx.background_executor().timer(LOOK_AGAIN).await;
        })
        .detach();
    }

    fn look_at_vpns(&mut self, cx: &mut Context<Self>) {
        self.call("vpn_apps_state", json!({}), cx, |this, answer, cx| {
            let state = match answer {
                Ok(state) => state,
                Err(error) => return eprintln!("[mossdl-ui] [VPN_WATCH] not read: {error}"),
            };
            let before = this.routes_ui.vpn_watch.seen.replace(state);
            if before.is_some() && before != this.routes_ui.vpn_watch.seen {
                this.vpns_changed(cx);
            }
        });
    }

    fn vpns_changed(&mut self, cx: &mut Context<Self>) {
        let saved = self.routes().into_iter().filter(|r| r.kind == "system_vpn").map(|r| r.id).collect();
        self.check_routes(saved, cx);
        if self.routes_ui.setup.as_ref().is_some_and(|form| form.provider == EXPRESS && !form.busy) {
            self.read_vpn_app(cx);
        }
    }

    /// "Connected to USA New York · Use for downloads", while downloads go another way.
    pub(crate) fn render_vpn_found(&self, active: &str, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let region = pretty_region(self.routes_ui.vpn_watch.express_region()?);
        let (route, _) = app_route(EXPRESS, &region);
        if route["id"] == active || active.starts_with("sys-expressvpn-smart") {
            return None;
        }
        let said = fill("routesExt.expressVpnConnectedTo", &[("region", &region)]);
        let take = link("vpn-found-use", t("routesExt.useForDownloads"), p).on_click(cx.listener(move |this, _, _, cx| this.use_found_vpn(route.clone(), cx)));
        let text = div().text_color(p.fg_strong).child(format!("ExpressVPN \u{b7} {said}"));
        Some(
            div()
                .id("vpn-found")
                .debug_selector(|| "vpn-found".into())
                .flex_none()
                .px(s(16.0))
                .py(s(7.0))
                .border_b_1()
                .border_color(p.border_subtle)
                .flex()
                .items_center()
                .gap(s(8.0))
                .text_size(s(11.5))
                .child(ok_dot(p))
                .child(text)
                .child(take),
        )
    }

    fn use_found_vpn(&mut self, route: Value, cx: &mut Context<Self>) {
        let id = route["id"].as_str().unwrap_or_default().to_string();
        self.work(
            cx,
            move |engine| {
                engine.request("route_save", route)?;
                engine.request("routes_list", json!({}))
            },
            move |this, answer, cx| match answer {
                Ok(list) => {
                    if list.is_array() {
                        this.live.sections.insert("routes".into(), list);
                    }
                    this.run_route_command(RouteCommand::Use(id), cx);
                }
                Err(error) => this.push_toast(error),
            },
        );
    }
}
