//! The parts of the General tab that are more than one setting each.

use gpui_kit::*;
use serde_json::json;

use crate::i18n::{fill, t};
use crate::settings_controls::{frame, heading, status};
use crate::shell_view::MossdlAppView;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

/// Same addresses as `src/figma/extensionLinks.ts`.
pub(crate) const CHROME_STORE: &str = "https://chromewebstore.google.com/detail/mossdl-capture/dknlgnaknfaoflbmobdknjfjdagieccm";
pub(crate) const FIREFOX_STORE: &str = "https://addons.mozilla.org/firefox/addon/mossdl-capture/";

fn small(id: &str, label: &str, enabled: bool, p: UiPalette) -> crate::test_hook::ObservedStatefulDiv {
    button(id, label, None, ButtonKind::Secondary, enabled, p)
}

impl MossdlAppView {
    /// Whether the listener is up, as the engine reports it.
    pub(crate) fn click_n_load_status(&self, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> Option<AnyElement> {
        if !self.setting_on("general", "clickNLoad") {
            return None;
        }
        let cnl = &self.live.section("health")["cnl"];
        let state = cnl["state"].as_str()?;
        let (text, ink) = match state {
            "listening" => (fill("settingsExt.cnlListening", &[("port", &cnl["port"].to_string())]), p.success),
            "port_in_use" => (t("settingsExt.cnlPortInUseBadge").to_string(), p.warning),
            "error" => (t("settingsExt.cnlBindErrorBadge").to_string(), p.warning),
            _ => (t("settingsExt.cnlStoppedBadge").to_string(), p.fg_muted),
        };
        let failed = matches!(state, "port_in_use" | "error");
        let about = match (state, cnl["error"].as_str()) {
            ("port_in_use", _) => t("settingsExt.cnlPortInUseSub").to_string(),
            (_, Some(error)) => fill("settingsExt.cnlListenerError", &[("error", error)]),
            _ => String::new(),
        };
        let mut row = frame(ix, t("settingsExt.clickNLoad"), about, p).child(status(text, ink));
        if failed {
            row = row.child(small("cnl-retry", t("common.retry"), true, p).on_click(cx.listener(|this, _, _, cx| {
                this.command("cnl_retry_bind", json!({}), "", cx);
            })));
        }
        Some(row.into_any_element())
    }

    pub(crate) fn general_extras(&mut self, body: Div, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let mut body = body.child(heading(t("settingsExt.pluginFeatBrowser").to_uppercase(), p)).child(
            frame(ix, t("native.browserExtension"), t("settingsExt.bridgeDefaultSub"), p)
                .child(small("ext-chrome", t("settingsExt.chromeStore"), true, p).on_click(|_, _, cx| crate::opener::browse(CHROME_STORE, cx)))
                .child(small("ext-firefox", t("settingsExt.firefoxAmo"), true, p).on_click(|_, _, cx| crate::opener::browse(FIREFOX_STORE, cx))),
        );
        body = self.shared_logins(body, ix, p, cx);
        body = self.portability_rows(body, ix, p, cx);
        body = self.update_rows(body, ix, p, cx);
        body.child(
            frame(ix, t("wizard.title"), t("settingsExt.setupWizardSub"), p).child(
                button("btn-launch-wizard", t("settingsExt.launchWizard"), None, ButtonKind::Primary, true, p).on_click(cx.listener(|this, _, window, cx| {
                    this.model.wizard_visible = true;
                    this.refocus_root(window, cx);
                    cx.notify();
                })),
            ),
        )
    }

    fn shared_logins(&self, body: Div, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let mut body = body.children(self.settings_failure("browser_sessions_list", t("settingsExt.sharedLogins"), p));
        let Some(answer) = self.settings_answer("browser_sessions_list") else {
            return body;
        };
        let sessions = answer["sessions"].as_array().map_or(&[][..], Vec::as_slice);
        if sessions.is_empty() {
            return body.child(frame(ix, t("settingsExt.sharedLogins"), t("native.noSharedLogins"), p));
        }
        for (n, session) in sessions.iter().enumerate() {
            let domain = session["domain"].as_str().unwrap_or_default().to_string();
            let cookies = session["cookie_count"].as_u64().map_or_else(String::new, |c| format!(" · {c}"));
            body = body.child(
                frame(ix, domain.clone(), format!("{}{cookies}", t("settingsExt.sharedLoginsSub")), p).child(
                    small(&format!("clear-login-{n}"), t("common.clear"), true, p)
                        .on_click(cx.listener(move |this, _, _, cx| this.clear_login(domain.clone(), cx))),
                ),
            );
        }
        body
    }

    fn clear_login(&mut self, domain: String, cx: &mut Context<Self>) {
        self.call("browser_session_clear", json!({ "domain": domain }), cx, move |this, answer, cx| {
            match answer {
                // Also when it was gone already.
                Ok(_) => this.push_toast(fill("settingsExt.clearedSharedLoginToast", &[("domain", &domain)])),
                Err(error) => this.push_toast(fill("settingsExt.clearSessionError", &[("error", &error)])),
            }
            this.settings_ask("browser_sessions_list", json!({}), cx);
        });
    }
}
