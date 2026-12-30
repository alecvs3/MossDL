//! A provider's setup page: the written guide, sign-in, and importing WireGuard .conf files.
//! The engine's own parser judges a pasted config, so the verdict always matches the import.

use std::time::Duration;

use gpui_kit::component::input::{InputEvent, InputState, Textarea, TextareaState};
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use serde_json::json;

use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::routes_actions::RouteCommand;
use crate::routes_data::Entry;
use crate::routes_parts::{btn, chip, field, glyph, heading, help, label, link, note, provider_tile, s, verdict};
use crate::routes_providers::{provider, Auth, Mode};
use crate::routes_vpn_apps::EXPRESS;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{UiPalette, MONO_FONT};
use crate::widgets::{ButtonKind, Reachable as _};

/// Wait for a pause in typing before asking the engine about the config.
const TYPING_PAUSE: Duration = Duration::from_millis(250);

/// What is typed on one provider's setup page. Dropped when another page opens or it succeeds, so
/// passwords do not stay in memory.
pub struct SetupForm {
    pub provider: String,
    pub first: Entity<InputState>,
    pub second: Entity<InputState>,
    pub seed: Entity<TextareaState>,
    pub conf: Entity<TextareaState>,
    pub location: Entity<InputState>,
    /// A name taken from the config, for the empty location box.
    pub suggested: Option<String>,
    pub busy: bool,
    pub verdict: Option<(bool, String)>,
    pub sign_in_error: Option<String>,
    /// Name and description of VPN adapters the engine found.
    pub adapters: Option<Vec<(String, String)>>,
    pub tor: Option<Vec<(u64, String, bool)>>,
    /// What ExpressVPN or Tailscale said last.
    pub app: Option<serde_json::Value>,
    /// The ExpressVPN region to connect to.
    pub region: String,
    /// Only the newest config check may show its verdict.
    typed: usize,
}

impl MossdlAppView {
    /// The open form, if it is still this provider's.
    pub(crate) fn setup_form(&mut self, provider: &str) -> Option<&mut SetupForm> {
        self.routes_ui.setup.as_mut().filter(|form| form.provider == provider)
    }

    fn ensure_setup_form(&mut self, id: &str, window: &mut Window, cx: &mut Context<Self>) {
        if self.setup_form(id).is_none() {
            let auth = provider(id).and_then(|p| p.auth);
            let (first, second) = match auth {
                Some(Auth::AccountNumber) => ("0000 0000 0000 0000", ""),
                Some(Auth::AccountId) => ("i-XXXX-XXXX-XXXX", t("routesExt.twoFaPlaceholder")),
                Some(Auth::AccessToken) => (t("routesExt.nordAccessTokenPlaceholder"), ""),
                None if id == EXPRESS => (t("routesExt.expressVpnActivationCodePlaceholder"), ""),
                _ => ("p1234567", t("routesExt.accountPasswordPlaceholder")),
            };
            let conf_hint = "[Interface]\nPrivateKey = …\n\n[Peer]\nEndpoint = …";
            let mut line = |hint: &'static str, secret: bool| {
                cx.new(|cx| InputState::new(window, cx).placeholder(hint).masked(secret))
            };
            let first = line(first, auth == Some(Auth::AccessToken) || id == EXPRESS);
            let second = line(second, auth == Some(Auth::Credentials));
            let location = line(t("routesExt.locationNamePlaceholder"), false);
            let mut area = || cx.new(|cx| TextareaState::new(window, cx).placeholder(conf_hint));
            let (seed, conf) = (area(), area());
            for input in [&first, &second] {
                cx.subscribe(input, |this, _, event: &InputEvent, cx| {
                    if matches!(event, InputEvent::PressEnter { .. }) {
                        if this.setup_form(EXPRESS).is_some() {
                            this.express_sign_in(cx);
                        } else {
                            this.sign_in(cx);
                        }
                    }
                    cx.notify();
                })
                .detach();
            }
            cx.subscribe(&location, |_, _, _: &InputEvent, cx| cx.notify()).detach();
            cx.subscribe(&seed, |_, _, _: &InputEvent, cx| cx.notify()).detach();
            cx.subscribe(&conf, |this, _, event: &InputEvent, cx| {
                if matches!(event, InputEvent::Change) {
                    this.check_typed_conf(cx);
                }
            })
            .detach();
            self.routes_ui.setup = Some(SetupForm {
                provider: id.into(),
                first,
                second,
                seed,
                conf,
                location,
                suggested: None,
                busy: false,
                verdict: None,
                sign_in_error: None,
                adapters: None,
                tor: None,
                app: None,
                region: "smart".into(),
                typed: 0,
            });
            self.read_vpn_app(cx);
        }
        let Some(form) = self.setup_form(id) else { return };
        if let Some(name) = form.suggested.take() {
            let location = form.location.clone();
            if location.read(cx).value().is_empty() {
                location.update(cx, |input, cx| input.set_value(name, window, cx));
            }
        }
    }

    fn check_typed_conf(&mut self, cx: &mut Context<Self>) {
        let Some(form) = self.routes_ui.setup.as_mut() else { return };
        form.typed += 1;
        form.verdict = None;
        let (id, typed, text) = (form.provider.clone(), form.typed, form.conf.read(cx).value().to_string());
        cx.notify();
        if text.trim().is_empty() {
            return;
        }
        let pause = cx.background_executor().timer(TYPING_PAUSE);
        cx.spawn(async move |this, cx| {
            pause.await;
            // The window can close while waiting.
            let _ = this.update(cx, |this, cx| {
                if this.setup_form(&id).is_none_or(|form| form.typed != typed) {
                    return;
                }
                this.call("route_import_wireguard", json!({ "conf_text": text }), cx, move |this, answer, _| {
                    let Some(form) = this.setup_form(&id).filter(|form| form.typed == typed) else { return };
                    form.verdict = Some(match answer {
                        Ok(parsed) => {
                            let endpoint = parsed["endpoint"].as_str().unwrap_or_default();
                            form.suggested = Some(endpoint.rsplit_once(':').map_or(endpoint, |(host, _)| host).into());
                            (true, fill("routesExt.confLooksGood", &[("endpoint", &endpoint)]))
                        }
                        Err(error) => (false, error),
                    });
                });
            });
        })
        .detach();
    }

    fn import_typed_conf(&mut self, cx: &mut Context<Self>) {
        let Some(form) = &self.routes_ui.setup else { return };
        let (id, conf) = (form.provider.clone(), form.conf.read(cx).value().to_string());
        let location = form.location.read(cx).value().trim().to_string();
        self.import_confs(id, move || Ok(vec![(location, conf)]), cx);
        cx.notify();
    }

    fn browse_for_confs(&mut self, id: String, cx: &mut Context<Self>) {
        let pick = |_: &dyn crate::live::EngineApi| Ok(mossdl_platform_shell::dialogs::pick_files(t("native.confField"), &["conf"]));
        self.work(cx, pick, move |this, paths, cx| match paths {
            Ok(paths) => this.import_conf_files(id, paths, cx),
            Err(error) => this.push_toast(error),
        });
    }

    pub(crate) fn render_provider_setup(
        &mut self,
        entry: &Entry,
        stacked: bool,
        p: UiPalette,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        self.ensure_setup_form(entry.id, window, cx);
        let known = entry.provider;
        let top = div()
            .flex_none()
            .px(s(20.0))
            .pt(s(16.0))
            .pb(s(12.0))
            .flex()
            .items_center()
            .gap(s(12.0))
            .child(provider_tile(entry.id, entry.name, 44.0, p))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .child(div().truncate().text_size(s(19.0)).line_height(relative(1.3)).font_weight(FontWeight::BOLD).child(entry.name))
                    .children(known.map(|known| {
                        let mode = chip(known.mode.text(), known.mode == Mode::Any, p);
                        div().flex().flex_wrap().gap(s(6.0)).mt(s(4.0)).child(chip(known.badge_text(), false, p)).child(mode)
                    })),
            )
            .when(!entry.routes.is_empty(), |top| {
                let back = btn("setup-back", t("routesExt.backToLocations"), None, ButtonKind::Secondary, true, p);
                top.child(back.on_click(cx.listener(|this, _, _, cx| {
                    this.routes_ui.guide = false;
                    cx.notify();
                })))
            });

        let generic = [t("routesExt.genericWgStep1"), t("routesExt.genericWgStep2")];
        let steps: Vec<String> = match known {
            Some(known) => known.steps.iter().map(|step| known.say(step)).collect(),
            None => generic.map(str::to_string).into(),
        };
        let mut guide = div().flex().flex_col().gap(s(8.0)).child(heading(t("routesExt.setUp"), p).mb(s(2.0)));
        for (at, step) in steps.into_iter().enumerate() {
            let number = div()
                .flex_none()
                .size(s(20.0))
                .rounded_full()
                .bg(p.bg_surface_3)
                .flex()
                .items_center()
                .justify_center()
                .text_size(s(11.0))
                .font_weight(FontWeight::SEMIBOLD)
                .text_color(p.fg_primary)
                .child((at + 1).to_string());
            guide = guide.child(
                div()
                    .flex()
                    .gap(s(10.0))
                    .text_size(s(12.0))
                    .line_height(relative(1.45))
                    .text_color(p.fg_secondary)
                    .child(number)
                    .child(div().flex_1().min_w_0().child(step)),
            );
        }
        if let Some(known) = known {
            guide = guide.child(note(ic::SHIELD, known.say(known.note), p).mt(s(6.0)));
            for (at, (text, url)) in known.links.iter().enumerate() {
                let open = RouteCommand::OpenUrl(url.to_string());
                guide = guide.child(div().flex().child(
                    link(&format!("setup-link-{at}"), &known.link_label(text), p)
                        .child(glyph(ic::EXTERNAL_LINK, 11.0, p.fg_accent))
                        .on_click(cx.listener(move |this, _, _, cx| this.run_route_command(open.clone(), cx))),
                ));
            }
        }

        // Routes made by signing in carry the server's key; imported files do not.
        let signed_in = entry.routes.iter().filter(|r| r.raw["peer_public_key"].is_string()).count();
        let auth = known.and_then(|known| known.auth);
        let mut add = div().flex().flex_col().child(heading(fill("routesExt.addProvider", &[("name", &entry.name)]), p).mb(s(10.0)));
        if let Some(auth) = auth {
            add = add.child(self.render_sign_in(entry.name, auth, signed_in, p, cx));
        }
        if auth.is_none() || signed_in == 0 {
            if auth.is_some() {
                add = add.child(label(t("routesExt.orImportConfigFiles"), p));
            }
            add = match known.map(|known| known.mode) {
                Some(Mode::Tor) => add.child(self.render_tor_setup(p, cx)),
                Some(Mode::Exit) => add.child(self.render_tailscale(p, cx)),
                Some(Mode::Adapter) => add.child(self.render_express(p, cx)),
                Some(mode) if mode.wireguard() => add.child(self.render_conf_import(entry.id, p, cx)),
                _ => add
                    .child(self.render_conf_import(entry.id, p, cx))
                    .child(heading(t("native.ownVpnHeading"), p).mt(s(22.0)).mb(s(10.0)))
                    .child(self.render_adapters("system", t("native.yourVpnApp"), p, cx)),
            };
        }
        let verdict = self.routes_ui.setup.as_ref().and_then(|form| form.verdict.clone());
        add = add.children(verdict.map(|(ok, text)| verdict_line(ok, text, p)));

        div().flex_1().min_w_0().min_h_0().flex().flex_col().child(top).child(
            div()
                .id("routes-setup")
                .observe()
                .debug_selector(|| "routes-setup".into())
                .flex_1()
                .min_h_0()
                .overflow_y_scroll()
                .px(s(20.0))
                .pt(s(4.0))
                .pb(s(24.0))
                .flex()
                .gap(s(28.0))
                .map(|body| {
                    if stacked {
                        body.flex_col().child(guide.flex_none()).child(add.flex_none())
                    } else {
                        body.items_start().child(guide.flex_1().min_w_0()).child(add.flex_1().min_w_0())
                    }
                }),
        )
    }

    fn render_conf_import(&self, id: &'static str, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let Some(form) = &self.routes_ui.setup else { return div() };
        let busy = form.busy;
        let named = !form.location.read(cx).value().trim().is_empty();
        let ready = !busy && named && form.verdict.as_ref().is_some_and(|(ok, _)| *ok);
        let drop = div()
            .id("conf-drop")
            .observe()
            .debug_selector(|| "conf-drop".into())
            .role(Role::Button)
            .reachable(p)
            .aria_label(t("native.dropConfAria"))
            .p(s(16.0))
            .rounded(px(8.0))
            .border_1()
            .border_dashed()
            .border_color(p.border_strong)
            .flex()
            .items_center()
            .gap(s(12.0))
            .text_size(s(12.0))
            .text_color(p.fg_secondary)
            .cursor_pointer()
            .hover(move |s| s.border_color(p.fg_accent).bg(p.accent_soft))
            .drag_over::<ExternalPaths>(move |s, _, _, _| s.border_color(p.fg_accent).bg(p.accent_soft))
            .on_drop(cx.listener(move |this, files: &ExternalPaths, _, cx| {
                this.import_conf_files(id.into(), files.paths().to_vec(), cx);
                cx.notify();
            }))
            .when(!busy, |d| d.on_click(cx.listener(move |this, _, _, cx| this.browse_for_confs(id.into(), cx))))
            .child(glyph(ic::UPLOAD, 20.0, p.fg_subtle))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .child(
                        div()
                            .flex()
                            .flex_wrap()
                            .gap(s(4.0))
                            .child(
                                div()
                                    .font_weight(FontWeight::BOLD)
                                    .child(if busy { t("routesExt.importing") } else { t("routesExt.dropConfFilesHere") }),
                            )
                            .child(t("routesExt.or"))
                            .child(div().text_color(p.fg_accent).child(t("routesExt.browse"))),
                    )
                    .child(help(t("routesExt.dropConfHelp"), p).mt(s(2.0))),
            );
        div()
            .child(drop)
            .child(label(t("routesExt.orPasteOne"), p))
            .child(text_area("conf-text", t("native.confField"), &form.conf, p))
            .child(
                div()
                    .mt(s(8.0))
                    .flex()
                    .items_center()
                    .gap(s(8.0))
                    .child(line_input("conf-location", t("routesExt.locationName"), &form.location, p))
                    .child(
                        btn("conf-import", if busy { t("routesExt.importing") } else { t("routesExt.import") }, None, ButtonKind::Primary, ready, p)
                            .when(ready, |b| b.on_click(cx.listener(|this, _, _, cx| this.import_typed_conf(cx)))),
                    ),
            )
    }
}

fn verdict_line(ok: bool, text: String, p: UiPalette) -> impl IntoElement {
    verdict("setup-verdict", ok, text, p)
}

pub fn line_input(id: &'static str, name: &'static str, state: &Entity<InputState>, p: UiPalette) -> impl IntoElement {
    use gpui_kit::component::input::Input;
    field(id, p).child(Input::new(state).appearance(false).aria_label(name).text_size(s(12.0)))
}

pub fn text_area(id: &'static str, name: &'static str, state: &Entity<TextareaState>, p: UiPalette) -> Div {
    div().h(s(110.0)).flex().child(
        field(id, p)
            .h_full()
            .child(Textarea::new(state).appearance(false).aria_label(name).h_full().font_family(MONO_FONT).text_size(s(11.0))),
    )
}
