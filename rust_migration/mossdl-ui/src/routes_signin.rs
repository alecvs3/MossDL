//! Signing in to a VPN provider, and adding a VPN or Tor that already runs on this computer.

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use serde_json::{json, Value};

use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::routes_data::slug;
use crate::routes_parts::{btn, dot, help, label, note, ok_dot, s, verdict};
use crate::routes_providers::{provider, Auth};
use crate::routes_setup::{line_input, text_area};
use crate::shell_view::MossdlAppView;
use crate::theme::UiPalette;
use crate::widgets::ButtonKind;

impl MossdlAppView {
    /// What the engine needs to sign in, or `None` while something is missing.
    fn sign_in_payload(&self, cx: &App) -> Option<Value> {
        let form = self.routes_ui.setup.as_ref()?;
        let first = form.first.read(cx).value().trim().to_string();
        let second = form.second.read(cx).value().to_string();
        let payload = match provider(&form.provider)?.auth? {
            Auth::AccountNumber => {
                let digits: String = first.chars().filter(char::is_ascii_digit).collect();
                (digits.len() == 16).then(|| json!({ "account_number": digits }))
            }
            Auth::AccountId => (first.len() >= 6).then(|| match second.trim() {
                "" => json!({ "account_id": first }),
                code => json!({ "account_id": first, "totp": code }),
            }),
            Auth::AccessToken => (first.len() >= 16).then(|| json!({ "access_token": first })),
            Auth::Credentials => {
                (!first.is_empty() && !second.is_empty()).then(|| json!({ "username": first, "password": second }))
            }
            Auth::OneClick => Some(json!({})),
            Auth::ConfSeed => {
                let conf = form.seed.read(cx).value().to_string();
                conf.contains("[Interface]").then(|| json!({ "conf_text": conf }))
            }
        };
        payload.filter(|_| !form.busy)
    }

    pub(crate) fn sign_in(&mut self, cx: &mut Context<Self>) {
        if let Some(payload) = self.sign_in_payload(cx) {
            self.account_request("provider_account_login", payload, cx);
        }
    }

    fn account_request(&mut self, method: &'static str, mut params: Value, cx: &mut Context<Self>) {
        let Some(form) = self.routes_ui.setup.as_mut() else { return };
        form.busy = true;
        form.sign_in_error = None;
        let id = form.provider.clone();
        let name = provider(&id).map_or("", |p| p.name);
        params["provider"] = id.clone().into();
        self.work(
            cx,
            move |engine| {
                engine.request(method, params)?;
                engine.request("routes_list", json!({}))
            },
            move |this, answer, cx| match answer {
                Ok(list) => {
                    this.push_toast(match method {
                        "provider_account_login" => fill("routesExt.signedInToProvider", &[("name", name)]),
                        "provider_account_refresh" => t("routesExt.serverListUpdated").into(),
                        _ => fill("routesExt.signedOutOfProvider", &[("name", name)]),
                    });
                    if method == "provider_account_refresh" {
                        if let Some(form) = this.setup_form(&id) {
                            form.busy = false;
                        }
                        if list.is_array() {
                            this.live.sections.insert("routes".into(), list);
                        }
                        this.refresh(cx);
                    } else {
                        this.routes_added(list, Vec::new(), cx);
                    }
                }
                Err(error) => match this.setup_form(&id) {
                    Some(form) => {
                        form.busy = false;
                        form.sign_in_error = Some(error);
                    }
                    None => this.push_toast(error),
                },
            },
        );
        cx.notify();
    }

    pub(crate) fn render_sign_in(&self, name: &str, auth: Auth, signed_in: usize, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let Some(form) = &self.routes_ui.setup else { return div() };
        let busy = form.busy;
        let error = form.sign_in_error.clone().map(|error| verdict("sign-in-error", false, error, p));
        if signed_in > 0 {
            let key = if signed_in == 1 { "routesExt.signedInLocationsOne" } else { "routesExt.signedInLocationsOther" };
            let text = fill(key, &[("count", &signed_in.to_string())]);
            let action = |id, title, path, method: &'static str, cx: &mut Context<Self>| {
                btn(id, title, Some(path), ButtonKind::Secondary, !busy, p).flex_1().when(!busy, |b| {
                    b.on_click(cx.listener(move |this, _, _, cx| this.account_request(method, json!({}), cx)))
                })
            };
            let update = action("account-refresh", t("routesExt.updateServerList"), ic::REFRESH_CW, "provider_account_refresh", cx);
            let leave = action("account-logout", t("routesExt.signOut"), ic::POWER, "provider_account_logout", cx);
            return div()
                .child(note(ic::SHIELD, text, p).mt(px(0.0)))
                .child(div().mt(s(10.0)).flex().gap(s(7.0)).child(update).child(leave))
                .children(error);
        }
        let ready = self.sign_in_payload(cx).is_some();
        let submit = |title: String, waiting: &str, path, cx: &mut Context<Self>| {
            let title = if busy { waiting.to_string() } else { title };
            btn("sign-in", &title, path, ButtonKind::Primary, ready, p)
                .when(ready, |b| b.on_click(cx.listener(|this, _, _, cx| this.sign_in(cx))))
        };
        let row = || div().flex().items_center().gap(s(8.0));
        let first = |title| line_input("sign-in-first", title, &form.first, p);
        let second = |title| line_input("sign-in-second", title, &form.second, p);
        let sign_in = |cx: &mut Context<Self>| submit(t("routesExt.signIn").into(), t("routesExt.signingIn"), None, cx);
        let (body, hint) = match auth {
            Auth::AccountNumber => (
                div().child(label(t("routesExt.accountNumber"), p).mt(px(0.0))).child(row().child(first(t("routesExt.accountNumber"))).child(sign_in(cx))),
                fill("routesExt.accountNumberHelp", &[("providerName", name)]),
            ),
            Auth::AccountId => (
                div().child(label(t("routesExt.accountId"), p).mt(px(0.0))).child(
                    row()
                        .child(first(t("routesExt.accountId")))
                        .child(div().flex_none().w(s(100.0)).flex().child(second(t("routesExt.twoFaAriaLabel"))))
                        .child(sign_in(cx)),
                ),
                fill("routesExt.accountIdHelp", &[("providerName", name)]),
            ),
            Auth::AccessToken => (
                div().child(label(t("routesExt.manualAccessToken"), p).mt(px(0.0))).child(row().child(first(t("routesExt.manualAccessToken"))).child(sign_in(cx))),
                t("routesExt.accessTokenHelp").into(),
            ),
            Auth::Credentials => (
                div()
                    .child(label(t("routesExt.username"), p).mt(px(0.0)))
                    .child(row().child(first(t("routesExt.username"))))
                    .child(label(t("routesExt.password"), p).mt(s(6.0)))
                    .child(row().child(second(t("routesExt.password"))).child(sign_in(cx))),
                fill("routesExt.credentialsHelp", &[("providerName", name)]),
            ),
            Auth::OneClick => (
                row().child(submit(fill("routesExt.enableFreeProvider", &[("providerName", name)]), t("routesExt.registeringWarp"), Some(ic::SHIELD), cx)),
                t("routesExt.warpHelp").into(),
            ),
            Auth::ConfSeed => (
                div()
                    .child(label(fill("routesExt.pasteSingleWgConf", &[("providerName", name)]), p).mt(px(0.0)))
                    .child(text_area("sign-in-conf", t("native.confField"), &form.seed, p))
                    .child(row().mt(s(6.0)).child(submit(
                        fill("routesExt.unlockAllServers", &[("providerName", name)]),
                        t("routesExt.loadingAllServers"),
                        Some(ic::SHIELD),
                        cx,
                    ))),
                fill("routesExt.confSeedHelp", &[("providerName", name)]),
            ),
        };
        body.child(help(hint, p)).children(error)
    }

    /// Save a route that is not a WireGuard config, then check it.
    pub(crate) fn add_local_route(&mut self, route: Value, message: String, cx: &mut Context<Self>) {
        let Some(form) = self.routes_ui.setup.as_mut() else { return };
        form.busy = true;
        form.verdict = None;
        let owner = form.provider.clone();
        let id = route["id"].as_str().unwrap_or_default().to_string();
        self.work(
            cx,
            move |engine| {
                engine.request("route_save", route)?;
                engine.request("routes_list", json!({}))
            },
            move |this, answer, cx| match answer {
                Ok(list) => {
                    this.push_toast(message);
                    this.routes_added(list, vec![id], cx);
                }
                Err(error) => this.setup_failed(&owner, error),
            },
        );
        cx.notify();
    }

    pub(crate) fn setup_failed(&mut self, owner: &str, error: String) {
        match self.setup_form(owner) {
            Some(form) => {
                form.busy = false;
                form.verdict = Some((false, error));
            }
            None => self.push_toast(error),
        }
    }

    /// Ask the engine what runs here; `keep` puts the answer in the form.
    fn detect(
        &mut self,
        method: &'static str,
        params: Value,
        cx: &mut Context<Self>,
        keep: fn(&mut crate::routes_setup::SetupForm, &Value),
    ) {
        let Some(form) = self.routes_ui.setup.as_mut() else { return };
        form.busy = true;
        form.verdict = None;
        let owner = form.provider.clone();
        self.call(method, params, cx, move |this, answer, _| match answer {
            Ok(answer) => {
                if let Some(form) = this.setup_form(&owner) {
                    form.busy = false;
                    keep(form, &answer);
                }
            }
            Err(error) => this.setup_failed(&owner, error),
        });
        cx.notify();
    }

    /// VPN connections made by another app. `owner` is the provider part of the new route's id.
    pub(crate) fn render_adapters(&self, owner: &'static str, name: &str, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let Some(form) = &self.routes_ui.setup else { return div() };
        let free = !form.busy;
        let intro = fill("native.adapterConnectFirst", &[("name", name)]);
        let scan = btn("adapters-scan", if free { t("routesExt.scanSystemVpnAdapters") } else { t("routesExt.scanning") }, Some(ic::REFRESH_CW), ButtonKind::Secondary, free, p)
            .when(free, |b| {
                b.on_click(cx.listener(|this, _, _, cx| {
                    this.detect("vpn_detect_adapters", json!({ "force": true }), cx, |form, answer| {
                        let text = |a: &Value, key: &str| a[key].as_str().unwrap_or_default().to_string();
                        let list = answer["adapters"].as_array().into_iter().flatten();
                        form.adapters = Some(list.map(|a| (text(a, "name"), text(a, "description"))).collect());
                    })
                }))
            });
        let mut body = div().child(note(ic::INFO, intro, p).mt(px(0.0))).child(div().mt(s(8.0)).flex().child(scan));
        if form.adapters.as_ref().is_some_and(Vec::is_empty) {
            let text = fill("native.noAdapters", &[("name", name)]);
            body = body.child(note(ic::ALERT_TRIANGLE, text, p).mt(s(10.0)));
        }
        for (at, (adapter, about)) in form.adapters.iter().flatten().enumerate() {
            let id = format!("sys-{owner}-{}", slug(adapter, "adapter"));
            let route = json!({ "id": id, "kind": "system_vpn", "region": adapter, "enabled": true });
            let message = fill("routesExt.addedSystemVpn", &[("label", &adapter)]);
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
                    .child(div().flex_none().font_weight(FontWeight::BOLD).child(adapter.clone()))
                    .child(div().flex_1().min_w_0().truncate().text_size(s(11.0)).text_color(p.fg_subtle).child(about.clone()))
                    .child(btn(&format!("adapter-use-{at}"), t("routesExt.useAdapter"), None, ButtonKind::Secondary, free, p).when(free, |b| {
                        b.on_click(cx.listener(move |this, _, _, cx| this.add_local_route(route.clone(), message.clone(), cx)))
                    })),
            );
        }
        body
    }

    pub(crate) fn render_tor_setup(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let Some(form) = &self.routes_ui.setup else { return div() };
        let free = !form.busy;
        let intro = t("routesExt.torDescription");
        let detect = btn("tor-detect", if free { t("routesExt.detectLocalTor") } else { t("routesExt.detecting") }, Some(ic::REFRESH_CW), ButtonKind::Secondary, free, p)
            .when(free, |b| {
                b.on_click(cx.listener(|this, _, _, cx| {
                    this.detect("tor_detect", json!({}), cx, |form, answer| {
                        let list = answer["instances"].as_array().into_iter().flatten();
                        let read = |i: &Value| Some((i["port"].as_u64()?, i["label"].as_str()?.to_string(), i["running"] == true));
                        form.tor = Some(list.filter_map(read).collect());
                    })
                }))
            });
        let usual = [(9050, t("routesExt.torDaemonLabel").to_string(), false), (9150, t("routesExt.torBrowserLabel").to_string(), false)];
        let mut row = div().mt(s(8.0)).flex().flex_wrap().gap(s(8.0)).child(detect);
        for (port, title, running) in form.tor.clone().unwrap_or_else(|| usual.into()) {
            let route = json!({
                "id": format!("tor-local-{port}"), "kind": "socks5", "endpoint": format!("socks5://127.0.0.1:{port}"),
                "region": title, "enabled": true,
            });
            let text = if running { fill("routesExt.addTorRunning", &[("label", &title)]) } else { fill("routesExt.addProvider", &[("name", &title)]) };
            let kind = if running { ButtonKind::Primary } else { ButtonKind::Secondary };
            let message = fill("routesExt.addedRoute", &[("label", &title)]);
            row = row.child(
                btn(&format!("tor-add-{port}"), &text, None, kind, free, p)
                    .child(if running { ok_dot(p) } else { dot(p.fg_faint) })
                    .when(free, |b| {
                        b.on_click(cx.listener(move |this, _, _, cx| this.add_local_route(route.clone(), message.clone(), cx)))
                    }),
            );
        }
        div().child(note(ic::INFO, intro, p).mt(px(0.0))).child(row)
    }
}
