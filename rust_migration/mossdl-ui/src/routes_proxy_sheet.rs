//! The side sheet for pasting proxies. It shows what will be imported and why a line is skipped
//! before anything is saved.

use gpui_kit::component::input::{InputEvent, Textarea, TextareaState};
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use serde_json::{json, Value};

use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::routes_data::count_text;
use crate::routes_parts::{btn, field, glyph, heading, link, s};
use crate::routes_proxy_parse::{parse_proxies, Parsed, Proxy};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{UiPalette, MONO_FONT};
use crate::widgets::{icon_button, ButtonKind, Reachable as _};

pub struct ProxySheet {
    pub text: Entity<TextareaState>,
    socks: bool,
    busy: bool,
    parsed: Parsed,
    /// Lines from the public list, added to the box when it is next drawn.
    incoming: Option<String>,
}

fn public_line(item: &Value) -> Option<String> {
    let port = item["port"].as_str().map(str::to_string).or_else(|| item["port"].as_u64().map(|p| p.to_string()))?;
    let kinds: Vec<&str> = item["protocols"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
    let scheme = if kinds.contains(&"socks5") {
        "socks5"
    } else if kinds.is_empty() || kinds.iter().any(|kind| kind.starts_with("http")) {
        "http"
    } else {
        kinds[0]
    };
    Some(format!("{scheme}://{}:{port}", item["ip"].as_str()?))
}

impl MossdlAppView {
    pub(crate) fn open_proxy_sheet(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if self.routes_ui.sheet.is_none() {
            let text = cx.new(|cx| TextareaState::new(window, cx));
            cx.subscribe(&text, |this, _, event: &InputEvent, cx| {
                if matches!(event, InputEvent::Change) {
                    this.read_pasted_proxies(cx);
                }
            })
            .detach();
            self.routes_ui.sheet = Some(ProxySheet { text, socks: false, busy: false, parsed: Parsed::default(), incoming: None });
        }
        if let Some(sheet) = &self.routes_ui.sheet {
            sheet.text.clone().update(cx, |text, cx| text.focus(window, cx));
        }
        cx.notify();
    }

    fn read_pasted_proxies(&mut self, cx: &mut Context<Self>) {
        if let Some(sheet) = &mut self.routes_ui.sheet {
            sheet.parsed = parse_proxies(&sheet.text.read(cx).value(), sheet.socks);
            cx.notify();
        }
    }

    fn fetch_public_list(&mut self, cx: &mut Context<Self>) {
        let Some(sheet) = &mut self.routes_ui.sheet else { return };
        sheet.busy = true;
        self.call("routes_fetch_public_proxies", json!({ "limit": 40 }), cx, |this, answer, _| {
            let Some(sheet) = &mut this.routes_ui.sheet else { return };
            sheet.busy = false;
            match answer {
                Ok(list) => {
                    let lines: Vec<String> = list.as_array().into_iter().flatten().filter_map(public_line).collect();
                    sheet.incoming = Some(lines.join("\n"));
                }
                Err(error) => this.push_toast(fill("routesExt.loadPublicListFailed", &[("error", &error.to_string())])),
            }
        });
        cx.notify();
    }

    /// Save the proxies; logins go to the secret store, never into the route.
    fn import_proxies(&mut self, cx: &mut Context<Self>) {
        let Some(sheet) = &mut self.routes_ui.sheet else { return };
        if sheet.busy || sheet.parsed.proxies.is_empty() {
            return;
        }
        sheet.busy = true;
        let proxies: Vec<Proxy> = sheet.parsed.proxies.clone();
        self.work(
            cx,
            move |engine| {
                let mut ids = Vec::new();
                for proxy in proxies {
                    let id = proxy.route_id();
                    let login = match &proxy.login {
                        Some((user, pass)) => {
                            let secret = json!({ "name": format!("proxy/{id}"), "value": format!("{user}:{pass}"), "kind": "proxy" });
                            engine.request("secret_put", secret)?["credential_ref"].clone()
                        }
                        None => Value::Null,
                    };
                    let route = json!({
                        "id": id, "kind": proxy.kind(), "endpoint": proxy.endpoint(), "region": null,
                        "enabled": true, "credential_ref": login,
                    });
                    engine.request("route_save", route)?;
                    ids.push(id);
                }
                Ok((ids, engine.request("routes_list", json!({}))?))
            },
            |this, answer, cx| match answer {
                Ok((ids, list)) => {
                    this.routes_ui.sheet = None;
                    this.push_toast(fill("routesExt.importedProxiesChecking", &[("count", &count_text(ids.len(), "routesExt.proxyCountOne", "routesExt.proxyCountOther"))]));
                    this.routes_added(list, ids, cx);
                }
                Err(error) => {
                    if let Some(sheet) = &mut this.routes_ui.sheet {
                        sheet.busy = false;
                    }
                    this.push_toast(fill("routesExt.importFailed", &[("error", &error.to_string())]));
                    this.refresh(cx);
                }
            },
        );
        cx.notify();
    }

    pub(crate) fn render_proxy_sheet(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let sheet = self.routes_ui.sheet.as_mut()?;
        if let Some(lines) = sheet.incoming.take() {
            let text = sheet.text.clone();
            let joined = format!("{}\n{lines}", text.read(cx).value().trim());
            sheet.parsed = parse_proxies(&joined, sheet.socks);
            text.update(cx, |text, cx| text.set_value(joined.trim().to_string(), window, cx));
        }
        let sheet = self.routes_ui.sheet.as_ref()?;
        let (socks, count) = (sheet.socks, sheet.parsed.proxies.len());
        let ready = count > 0 && !sheet.busy;
        let kind = |id: &'static str, title: &'static str, value: bool, cx: &mut Context<Self>| {
            let on = socks == value;
            div()
                .id(id)
                .observe()
                .debug_selector(move || id.into())
                .role(Role::RadioButton)
                .reachable(p)
                .aria_label(title)
                .aria_toggled(if on { Toggled::True } else { Toggled::False })
                .h(s(24.0))
                .px(s(9.0))
                .rounded(px(3.0))
                .flex()
                .items_center()
                .cursor_pointer()
                .text_color(if on { p.fg_primary } else { p.fg_secondary })
                .when(on, |d| d.bg(p.bg_surface_3))
                .hover(move |s| s.text_color(p.fg_primary))
                .child(title)
                .on_click(cx.listener(move |this, _, _, cx| {
                    if let Some(sheet) = &mut this.routes_ui.sheet {
                        sheet.socks = value;
                    }
                    this.read_pasted_proxies(cx);
                }))
        };
        let line = || div().flex_none().h(s(24.0)).px(s(8.0)).flex().items_center().gap(s(6.0)).border_b_1().border_color(p.border_subtle);
        let mono = || div().min_w_0().truncate().font_family(MONO_FONT).text_size(s(11.0));
        let mut found = div()
            .id("proxy-parsed")
            .flex_1()
            .min_h(s(90.0))
            .overflow_y_scroll()
            .rounded(px(5.0))
            .border_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_col()
            .text_size(s(11.0))
            .child(
                line()
                    .justify_between()
                    .text_color(p.fg_muted)
                    .child(fill("routesExt.countRecognised", &[("count", &count.to_string())]))
                    .when(!sheet.parsed.rejected.is_empty(), |d| {
                        d.child(div().text_color(p.danger).child(fill("routesExt.countSkipped", &[("count", &sheet.parsed.rejected.len().to_string())])))
                    }),
            );
        // The skipped lines come first when there are many good ones, so the reasons are seen.
        for (text, reason) in sheet.parsed.rejected.iter().take(100) {
            found = found.child(
                line()
                    .justify_between()
                    .child(mono().text_color(p.danger).child(text.clone()))
                    .child(div().flex_none().text_size(s(10.5)).text_color(p.fg_subtle).child(reason.clone())),
            );
        }
        for proxy in sheet.parsed.proxies.iter().take(200) {
            let title = if proxy.socks { "SOCKS5" } else { "HTTP" };
            found = found.child(
                line()
                    .child(mono().flex_none().w(s(46.0)).text_size(s(10.0)).text_color(p.fg_secondary).child(title))
                    .child(mono().child(format!("{}:{}", proxy.host, proxy.port)))
                    .when(proxy.login.is_some(), |d| d.child(glyph(ic::KEY, 10.0, p.fg_secondary))),
            );
        }
        if count > 200 {
            found = found.child(line().text_color(p.fg_subtle).child(fill("native.andMore", &[("count", &(count - 200).to_string())])));
        }

        let formats = format!("{}\nhost:port · host:port:user:pass · user:pass@host:port · socks5://user:pass@host:port · JSON", t("routesExt.proxyFormatIntro"));
        let import = if count > 0 { fill("routesExt.importCount", &[("count", &count.to_string())]) } else { t("routesExt.import").into() };
        Some(
            div()
                .id("proxy-sheet")
                .observe()
                .debug_selector(|| "proxy-sheet".into())
                .role(Role::Dialog)
                .aria_label(t("routesExt.addProxies"))
                .flex_none()
                .w(s(340.0))
                .min_h_0()
                .overflow_y_scroll()
                .px(s(16.0))
                .py(s(14.0))
                .border_l_1()
                .border_color(p.border_subtle)
                .bg(p.bg_card)
                .flex()
                .flex_col()
                .gap(s(10.0))
                .on_key_down(cx.listener(|this, event: &KeyDownEvent, _, cx| {
                    match event.keystroke.key.as_str() {
                        "escape" => this.routes_ui.sheet = None,
                        "enter" if event.keystroke.modifiers.secondary(cx) => this.import_proxies(cx),
                        _ => return,
                    }
                    cx.stop_propagation();
                    cx.notify();
                }))
                .child(
                    div().flex_none().flex().items_center().justify_between().child(heading(t("routesExt.addProxies"), p)).child(
                        icon_button("proxy-sheet-close", t("routesExt.close"), ic::CLOSE, p.fg_primary, p).on_click(cx.listener(|this, _, _, cx| {
                            this.routes_ui.sheet = None;
                            cx.notify();
                        })),
                    ),
                )
                .child(div().flex_none().text_size(s(11.0)).line_height(relative(1.6)).text_color(p.fg_subtle).child(formats))
                .child(
                    div().flex_none().h(s(130.0)).flex().child(
                        field("proxy-text", p).h_full().child(
                            Textarea::new(&sheet.text)
                                .appearance(false)
                                .aria_label(t("routesExt.proxiesOnePerLine"))
                                .h_full()
                                .font_family(MONO_FONT)
                                .text_size(s(11.0)),
                        ),
                    ),
                )
                .child(
                    div()
                        .flex_none()
                        .flex()
                        .items_center()
                        .justify_between()
                        .text_size(s(11.5))
                        .text_color(p.fg_secondary)
                        .child(t("routesExt.proxyDefaultType"))
                        .child(
                            div()
                                .p(px(1.0))
                                .rounded(px(4.0))
                                .border_1()
                                .border_color(p.border)
                                .flex()
                                .child(kind("proxy-kind-http", "HTTP", false, cx))
                                .child(kind("proxy-kind-socks", "SOCKS5", true, cx)),
                        ),
                )
                .child(found)
                .child(
                    div()
                        .flex_none()
                        .flex()
                        .items_center()
                        .justify_between()
                        .child(
                            link("proxy-public", if sheet.busy { t("common.loading") } else { t("routesExt.addFromPublicList") }, p)
                                .when(!sheet.busy, |l| l.on_click(cx.listener(|this, _, _, cx| this.fetch_public_list(cx)))),
                        )
                        .child(
                            btn("proxy-import", &import, None, ButtonKind::Primary, ready, p)
                                .when(ready, |b| b.on_click(cx.listener(|this, _, _, cx| this.import_proxies(cx)))),
                        ),
                ),
        )
    }
}
