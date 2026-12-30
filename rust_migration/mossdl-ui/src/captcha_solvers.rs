//! The Solvers tab: the engine's solvers in the order it tries them, the browsers it can install,
//! and a FlareSolverr address.

use std::time::{Duration, Instant};

use gpui_kit::*;
use serde_json::{json, Value};

use crate::captcha_tabs::section_title;
use crate::captchas_data::text_of;
use crate::form_parts::{error_note, head_switch, hint, mono, text_field};
use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};
use crate::widgets::{button, progress_track, ButtonKind};

const KEYED: [&str; 4] = ["twocaptcha", "anticaptcha", "capmonster", "audio_speech"];
const FLARE_BOX: &str = ":flaresolverr";
const BOTH: &str = "stealth_browsers_install_progress";
const POLL: Duration = Duration::from_millis(450);

struct Browser {
    id: &'static str,
    title: &'static str,
    hint: &'static str,
    status: &'static str,
    progress: &'static str,
    start: &'static str,
    uninstall: &'static str,
}

const BROWSERS: [Browser; 2] = [
    Browser {
        id: "clearcote",
        title: "Clearcote (Chromium)",
        hint: "routesExt.clearcoteHint",
        status: "clearcote_status",
        progress: "clearcote_install_progress",
        start: "clearcote_install_start",
        uninstall: "clearcote_uninstall",
    },
    Browser {
        id: "camoufox",
        title: "Camoufox (Slim Gecko)",
        hint: "routesExt.camoufoxHint",
        status: "camoufox_status",
        progress: "camoufox_install_progress",
        start: "camoufox_install_start",
        uninstall: "camoufox_uninstall",
    },
];

fn card(p: UiPalette) -> Div {
    div().w_full().mb(css(10.0)).p(css(12.0)).rounded(px(8.0)).bg(p.bg_card).border_1().border_color(p.border)
}

fn dot(ink: Rgba) -> Div {
    div().flex_none().size(css(8.0)).rounded_full().bg(ink)
}

impl MossdlAppView {
    pub(crate) fn load_solvers(&mut self, cx: &mut Context<Self>) {
        self.ask("captcha_get_config", json!({}), cx);
        self.ask("flaresolverr_check_health", json!({}), cx);
        self.load_browsers(cx);
    }

    pub(crate) fn load_browsers(&mut self, cx: &mut Context<Self>) {
        self.ask(BOTH, json!({}), cx);
        for browser in &BROWSERS {
            self.ask(browser.status, json!({}), cx);
            self.ask(browser.progress, json!({}), cx);
        }
    }

    /// Follow running installs with the engine's own progress, and read the status when they end.
    pub(crate) fn poll_installs(&mut self, cx: &mut Context<Self>) {
        let ui = &mut self.pages_ui.captchas;
        let running: Vec<&'static str> =
            [BOTH, BROWSERS[0].progress, BROWSERS[1].progress].into_iter().filter(|m| ui.answers.get(m).is_some_and(|a| a["running"] == true)).collect();
        if running.is_empty() {
            if std::mem::take(&mut ui.installing) {
                BROWSERS.iter().for_each(|b| self.ask(b.status, json!({}), cx));
            }
            return;
        }
        ui.installing = true;
        if ui.polled_at.is_none_or(|at| at.elapsed() > POLL) {
            ui.polled_at = Some(Instant::now());
            running.into_iter().for_each(|method| self.ask(method, json!({}), cx));
        }
    }

    pub(crate) fn solvers_tab(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let mut solvers = self.pages_ui.captchas.answers.get("captcha_get_config").and_then(|c| c["solvers"].as_array()).cloned();
        if let Some(solvers) = &mut solvers {
            solvers.sort_by_key(|s| s["priority"].as_i64().unwrap_or(i64::MAX));
        }
        let error = self.pages_ui.captchas.failed.get("captcha_get_config").cloned();
        let mut page = div()
            .child(section_title(t("routesExt.solvers"), t("routesExt.solversSubtitle"), p))
            .children(error.as_ref().map(|e| error_note(fill("routesExt.couldNotReadSolverSettings", &[("error", &e.to_string())]), p)));
        if let Some(solvers) = solvers {
            let mut table = div().rounded(px(8.0)).bg(p.bg_card).border_1().border_color(p.border).overflow_hidden();
            for (ix, solver) in solvers.iter().enumerate() {
                table = table.child(self.solver_row(ix, solver, p, window, cx));
            }
            page = page.child(table);
        } else if error.is_none() {
            page = page.child(div().text_size(css(11.0)).text_color(p.fg_subtle).child(t("common.checking")));
        }
        page.child(self.stealth_browsers(p, cx)).child(self.flare_card(p, window, cx))
    }

    /// The browsers for guarded pages, each with its state and its install button. Also a step of the first start.
    pub(crate) fn stealth_browsers(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let ui = &self.pages_ui.captchas;
        let running = |method| ui.answers.get(method).is_some_and(|a: &Value| a["running"] == true);
        let busy = running(BOTH) || BROWSERS.iter().any(|b| running(b.progress));
        // Clearcote does not run everywhere; the engine says so.
        let supported = |b: &Browser| ui.answers.get(b.status).is_none_or(|s| s["supported"] != false);
        let targets: Vec<&str> = std::iter::once("node").chain(BROWSERS.iter().filter(|b| supported(b)).map(|b| b.id)).collect();
        let missing = BROWSERS.iter().any(|b| supported(b) && ui.answers.get(b.status).is_some_and(|s| s["installed"] == false));
        let shown: Vec<&Browser> = BROWSERS.iter().filter(|b| supported(b) || ui.answers[b.status]["installed"] == true).collect();
        let mut part = div().child(
            div()
                .mt(css(22.0))
                .mb(css(8.0))
                .flex()
                .flex_row()
                .items_center()
                .child(div().flex_1().text_size(css(13.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(t("routesExt.stealthBrowserSolvers")))
                .children(missing.then(|| {
                    let label = if busy { t("shellExt.installing") } else { t("routesExt.installStealthBrowsers") };
                    button("solvers-install", label, None, ButtonKind::Primary, !busy, p).on_click(cx.listener(move |this, _, _, cx| {
                        if !busy {
                            this.start_install("stealth_browsers_install_start", BOTH, json!({ "targets": targets }), cx);
                        }
                    }))
                })),
        );
        for browser in shown {
            part = part.child(self.browser_card(browser, p, cx));
        }
        part
    }

    fn solver_row(&mut self, ix: usize, s: &Value, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let id = s["id"].as_str().unwrap_or_default().to_string();
        let name = text_of(s, "name").unwrap_or(&id).to_string();
        let (on, has_key) = (s["enabled"] == true, s["has_key"] == true);
        let mut about = div().flex_1().min_w_0().child(div().text_size(css(12.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(name.clone()));
        if KEYED.contains(&id.as_str()) {
            let (key, solver, solver_name) = (format!(":key-{id}"), id.clone(), name.clone());
            let hint = if has_key { t("routesExt.replaceKeyPlaceholder") } else { t("routesExt.apiKeyPlaceholder") };
            let input = self.kept_input(&key, hint, true, window, cx, move |this, cx| this.save_solver_key(&solver, &solver_name, cx));
            let saved = if has_key { fill("routesExt.keySavedMasked", &[("key", text_of(s, "masked_key").unwrap_or("***"))]) } else { t("routesExt.noKeySaved").into() };
            let balance = self.pages_ui.captchas.balances.get(&id).map(|b| fill("routesExt.balanceSuffix", &[("balance", &b.to_string())])).unwrap_or_default();
            let typed = !input.read(cx).value().trim().is_empty();
            let (solver, solver_name, paid) = (id.clone(), name.clone(), id.clone());
            about = about.child(div().text_size(css(11.0)).text_color(p.fg_subtle).child(saved + &balance)).child(
                div()
                    .mt(css(6.0))
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(8.0))
                    .child(text_field("solver-key", &fill("routesExt.solverApiKeyAria", &[("name", &name)]), &input, None, p).h(css(28.0)).flex_1())
                    .child(button(&format!("solver-save-{id}"), t("routesExt.saveKey"), None, ButtonKind::Secondary, typed, p).on_click(
                        cx.listener(move |this, _, _, cx| this.save_solver_key(&solver, &solver_name, cx)),
                    ))
                    .children((has_key && id != "audio_speech").then(|| {
                        button(&format!("solver-balance-{id}"), t("routesExt.balance"), None, ButtonKind::Secondary, true, p)
                            .on_click(cx.listener(move |this, _, _, cx| this.check_balance(&paid, cx)))
                    })),
            );
        }
        let label = fill("routesExt.useItem", &[("name", &name)]);
        div()
            .px(css(12.0))
            .py(css(9.0))
            .border_b_1()
            .border_color(p.border_subtle)
            .hover(move |s| s.bg(p.bg_card_hover))
            .flex()
            .flex_row()
            .items_center()
            .gap(css(10.0))
            .child(div().id("rank").flex_none().w(css(34.0)).flex().justify_center().tooltip(hint(t("routesExt.triedInThisOrder"))).child(mono((ix + 1).to_string(), 11.0, p.fg_subtle)))
            .child(about)
            .child(head_switch(&format!("solver-use-{id}"), "", &label, on, p).on_click(cx.listener(move |this, _, _, cx| {
                let done = format!("{name} {}", if on { "off" } else { "on" });
                this.save_solver(json!({ "id": id, "enabled": !on }), &name, done, None, cx);
            })))
    }

    fn save_solver_key(&mut self, id: &str, name: &str, cx: &mut Context<Self>) {
        let input = format!(":key-{id}");
        let key = self.typed(&input, cx);
        if !key.is_empty() {
            self.save_solver(json!({ "id": id, "api_key": key }), name, t("routesExt.keySaved").into(), Some(input), cx);
        }
    }

    fn save_solver(&mut self, solver: Value, name: &str, done: String, input: Option<String>, cx: &mut Context<Self>) {
        let name = name.to_string();
        self.call("captcha_set_config", json!({ "config": { "solvers": [solver] } }), cx, move |this, answer, cx| {
            match answer {
                Ok(_) => {
                    this.push_toast(done);
                    if let Some(input) = input {
                        this.pages_ui.captchas.inputs.remove(&input);
                    }
                }
                Err(error) => this.push_toast(fill("routesExt.couldNotSaveSolver", &[("name", &name), ("error", &error.to_string())])),
            }
            this.ask("captcha_get_config", json!({}), cx);
        });
    }

    fn check_balance(&mut self, id: &str, cx: &mut Context<Self>) {
        let id = id.to_string();
        self.pages_ui.captchas.balances.insert(id.clone(), t("common.checking").into());
        self.call("captcha_check_balance", json!({ "solver_id": id }), cx, move |this, answer, _| {
            let text = match answer {
                Ok(answer) => answer["balance"].as_f64().map_or("—".into(), |b| format!("${b:.2}")),
                Err(error) => fill("routesExt.couldNotCheck", &[("error", &error.to_string())]),
            };
            this.pages_ui.captchas.balances.insert(id, text);
        });
    }

    fn start_install(&mut self, method: &'static str, progress: &'static str, params: Value, cx: &mut Context<Self>) {
        self.call(method, params, cx, move |this, answer, _| {
            let ui = &mut this.pages_ui.captchas;
            ui.installing = true;
            // The start answers with the same shape as the progress.
            ui.answers.insert(progress, answer.unwrap_or_else(|error| json!({ "running": false, "error": error })));
        });
    }

    fn browser_card(&self, b: &'static Browser, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let ui = &self.pages_ui.captchas;
        let empty = Value::Null;
        let alone = ui.answers.get(b.progress).unwrap_or(&empty);
        let both = ui.answers.get(BOTH).unwrap_or(&empty);
        let joint = &both["items"][b.id];
        let from_both = both["running"] == true || (alone["running"] != true && alone["error"].is_null() && !joint["error"].is_null());
        let install = if from_both { joint } else { alone };
        let status = ui.answers.get(b.status);
        let failed = text_of(install, "error").or_else(|| text_of(both, "error"));
        let (running, installed) = (install["running"] == true, status.is_some_and(|s| s["installed"] == true));
        let percent = install["percent"].as_f64().unwrap_or(0.0);
        let text = if running {
            format!("{percent:.0}% · {}", text_of(install, "message").unwrap_or_default())
        } else if let Some(error) = failed {
            fill("routesExt.installFailed", &[("error", &error.to_string())])
        } else if let Some(status) = status {
            if installed {
                let size = status["size_mb"].as_f64().map_or("—".into(), |mb| format!("{mb}"));
                fill("routesExt.installedVersionSize", &[("version", text_of(status, "version").unwrap_or("?")), ("sizeMb", &size.to_string())])
            } else {
                t(b.hint).into()
            }
        } else {
            ui.failed.get(b.status).map_or(t("common.checking").into(), |e| fill("routesExt.couldNotCheck", &[("error", &e.to_string())]))
        };
        let ink = if running { p.fg_accent } else if installed { p.success } else { p.fg_faint };
        // Setting up is no place to remove things.
        let action = status.filter(|_| !(installed && self.model.wizard_visible)).map(|_| {
            if installed {
                button(&format!("{}-uninstall", b.id), t("routesExt.uninstall"), None, ButtonKind::Secondary, !running, p).on_click(cx.listener(move |this, _, _, cx| {
                    this.call(b.uninstall, json!({}), cx, move |this, answer, cx| {
                        if let Err(error) = answer {
                            this.push_toast(format!("{}: {error}", b.title));
                        }
                        this.ask(b.status, json!({}), cx);
                    });
                }))
            } else {
                button(&format!("{}-install", b.id), if running { t("shellExt.installing") } else { t("routesExt.install") }, None, ButtonKind::Primary, !running, p).on_click(
                    cx.listener(move |this, _, _, cx| {
                        if !running {
                            this.start_install(b.start, b.progress, json!({}), cx);
                        }
                    }),
                )
            }
        });
        let bar = running.then(|| div().mt(css(6.0)).flex().child(progress_track(b.id, percent as f32, 4.0, p.accent, p)));
        let label = format!("{}: {text}", b.title);
        let words = div().id(b.id).observe().flex_1().min_w_0().role(Role::Group).aria_label(label).child(about(b.title, text, p).children(bar));
        card(p).flex().flex_row().items_center().gap(css(10.0)).child(dot(ink)).child(words).children(action)
    }

    fn flare_card(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        const ADDRESS: &str = "http://127.0.0.1:8191";
        let input = self.kept_input(FLARE_BOX, ADDRESS, false, window, cx, |this, cx| this.save_flare(cx));
        let ui = &mut self.pages_ui.captchas;
        let health = ui.answers.get("flaresolverr_check_health");
        if let Some(address) = health.and_then(|h| text_of(h, "endpoint")).filter(|_| !ui.flare_filled) {
            let address = address.to_string();
            ui.flare_filled = true;
            input.update(cx, |input, cx| input.set_value(address, window, cx));
        }
        let ui = &self.pages_ui.captchas;
        let (ink, text) = match ui.answers.get("flaresolverr_check_health") {
            Some(health) if health["available"] == true => (p.success, t("routesExt.reachable").to_string()),
            Some(_) => (p.fg_faint, t("routesExt.notRunningAtAddress").into()),
            None => (p.fg_faint, ui.failed.get("flaresolverr_check_health").map_or(t("common.checking").into(), |e| fill("routesExt.couldNotCheck", &[("error", &e.to_string())]))),
        };
        let typed = !input.read(cx).value().trim().is_empty();
        card(p)
            .child(div().flex().flex_row().items_center().gap(css(10.0)).child(dot(ink)).child(about("FlareSolverr", text, p)))
            .child(
                div()
                    .mt(css(8.0))
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(8.0))
                    .child(text_field("flare-box", t("routesExt.flareSolverrAddress"), &input, None, p).h(css(28.0)).flex_1())
                    .child(
                        button("flare-save", t("routesExt.saveAndTest"), Some(ic::REFRESH_CW), ButtonKind::Secondary, typed, p)
                            .on_click(cx.listener(|this, _, _, cx| this.save_flare(cx))),
                    ),
            )
    }

    fn save_flare(&mut self, cx: &mut Context<Self>) {
        let address = self.typed(FLARE_BOX, cx);
        if address.is_empty() {
            return;
        }
        self.call("flaresolverr_configure", json!({ "endpoint": address }), cx, |this, answer, _| match answer {
            Ok(health) => {
                this.pages_ui.captchas.answers.insert("flaresolverr_check_health", health);
            }
            Err(error) => this.push_toast(format!("FlareSolverr: {error}")),
        });
    }
}

fn about(title: &str, text: String, p: UiPalette) -> Div {
    div()
        .flex_1()
        .min_w_0()
        .child(div().text_size(css(12.5)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(title.to_string()))
        .child(div().text_size(css(11.0)).text_color(p.fg_subtle).child(text))
}
