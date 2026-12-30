//! The form that adds an account. Secrets go to the engine once and are kept nowhere here.

use gpui_kit::*;
use serde_json::{json, Value};

use crate::form_parts::error_note;
use crate::i18n::{fill, t};
use crate::settings_catalog::words;
use crate::settings_controls::{boxed, frame, select_box};
use crate::settings_state::SelectMenu;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

const PROVIDERS: &[(&str, &str)] = &[
    ("google-drive", "settingsExt.providerGoogleDrive"),
    ("mega", "Mega"),
    ("real-debrid", "Real-Debrid"),
    ("alldebrid", "AllDebrid"),
    ("premiumize", "Premiumize"),
    ("torbox", "TorBox"),
    ("mega-debrid", "Mega-Debrid"),
    ("1fichier", "1Fichier"),
    ("rapidgator", "Rapidgator"),
    ("mediafire", "MediaFire"),
    ("webshare", "Webshare.cz"),
    ("generic", "native.genericHost"),
];

const BOXES: [&str; 3] = ["account-label", "account-user", "account-secret"];

pub(crate) struct AccountForm {
    provider: &'static str,
    error: Option<String>,
    saving: bool,
}

pub(crate) fn provider_name(id: &str) -> &str {
    PROVIDERS.iter().find(|p| p.0 == id).map_or(id, |p| words(p.1))
}

/// The kind the current app records for a provider's secret.
fn account_type(provider: &str, secret: &str) -> &'static str {
    match provider {
        "google-drive" if secret.contains('=') => "cookie",
        "google-drive" => "oauth",
        "webshare" => "credentials",
        "real-debrid" | "alldebrid" | "premiumize" | "torbox" | "mega-debrid" | "1fichier" => "api_key",
        "mega" => "session",
        _ => "cookie",
    }
}

fn caveat(provider: &str) -> Option<&'static str> {
    match provider {
        "mega" => Some(t("native.megaCaveat")),
        "1fichier" | "mediafire" | "rapidgator" => {
            Some(t("native.hostCaveat"))
        }
        _ => None,
    }
}

impl MossdlAppView {
    pub(crate) fn toggle_account_form(&mut self, cx: &mut Context<Self>) {
        let form = &mut self.settings_ui.accounts.form;
        *form = match form {
            Some(_) => None,
            None => Some(AccountForm { provider: "google-drive", error: None, saving: false }),
        };
        self.settings_drop_boxes(&BOXES);
        cx.notify();
    }

    pub(crate) fn pick_account_provider(&mut self, id: &str, cx: &mut Context<Self>) {
        let Some(&(provider, _)) = PROVIDERS.iter().find(|p| p.0 == id) else {
            return self.push_toast(fill("native.unknownProvider", &[("id", id)]));
        };
        if let Some(form) = &mut self.settings_ui.accounts.form {
            (form.provider, form.error) = (provider, None);
            // A secret typed for one service must not be sent to another.
            self.settings_drop_boxes(&["account-user", "account-secret"]);
        }
        cx.notify();
    }

    pub(crate) fn account_form(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (provider, error, saving) = match &self.settings_ui.accounts.form {
            Some(form) => (form.provider, form.error.clone(), form.saving),
            None => ("generic", None, false),
        };
        let label = self.settings_box("account-label", "", t("settingsExt.accountLabelPlaceholder"), false, None, window, cx);
        let secret_title = match provider {
            "google-drive" => t("settingsExt.secretLabelGoogle"),
            "webshare" => t("native.webshareSecret"),
            "real-debrid" | "alldebrid" | "premiumize" | "torbox" | "mega-debrid" => t("native.apiToken"),
            _ => t("settingsExt.secretLabelGeneric"),
        };
        let secret = self.settings_box("account-secret", "", t("native.keptKeychain"), true, None, window, cx);
        let user = (provider == "webshare").then(|| self.settings_box("account-user", "", t("routesExt.username"), false, None, window, cx));
        let items = PROVIDERS.iter().map(|&(id, name)| (json!(id), words(name).to_string())).collect::<Vec<_>>();
        let pick = select_box("account-provider", t("settingsExt.providerServiceLabel"), provider_name(provider).to_string(), p).on_click(cx.listener(
            move |this, event: &ClickEvent, _, cx| {
                let items = items.clone();
                this.settings_ui.menu = Some(SelectMenu { at: event.position(), section: "", key: "provider", items, current: json!(provider) });
                cx.notify();
            },
        ));
        let ready = !saving
            && !self.settings_typed("account-label", cx).is_empty()
            && !self.settings_typed("account-secret", cx).is_empty()
            && (provider != "webshare" || !self.settings_typed("account-user", cx).is_empty());

        let mut ix = 200;
        let mut form = div()
            .id("account-form")
            .observe()
            .debug_selector(|| "account-form".into())
            .role(Role::Group)
            .aria_label(t("native.newAccount"))
            .my(rems(0.6))
            .px(rems(0.8))
            .pb(rems(0.6))
            .rounded(px(8.0))
            .bg(p.bg_card)
            .border_1()
            .border_color(p.border)
            .flex()
            .flex_col()
            .child(frame(&mut ix, t("settingsExt.providerServiceLabel"), "", p).child(pick))
            .child(frame(&mut ix, t("downloads.columns.name"), t("native.accountNameAbout"), p).child(boxed("account-label", t("settingsExt.accountLabelField"), &label, 220.0, p)));
        if let Some(user) = user {
            form = form.child(frame(&mut ix, t("routesExt.username"), "", p).child(boxed("account-user", t("routesExt.username"), &user, 220.0, p)));
        }
        let google = (provider == "google-drive").then(|| {
            button("google-signin", t("native.googleAuth"), Some(crate::icons::ic::EXTERNAL_LINK), ButtonKind::Secondary, true, p)
                .on_click(cx.listener(|this, _, _, cx| this.google_sign_in(cx)))
        });
        let help = if provider == "google-drive" { t("native.googlePaste") } else { "" };
        form = form.child(
            frame(&mut ix, secret_title, help, p).children(google).child(boxed("account-secret", secret_title, &secret, 220.0, p)),
        );
        form.children(caveat(provider).map(|text| div().py(rems(0.4)).text_size(rems(0.7)).text_color(p.warning).child(text)))
            .children(error.map(|error| div().py(rems(0.4)).child(error_note(error, p))))
            .child(div().pt(rems(0.5)).flex().justify_end().child(
                button("account-save", if saving { t("native.saving") } else { t("settingsExt.saveAccountBtn") }, None, ButtonKind::Primary, ready, p)
                    .on_click(cx.listener(move |this, _, _, cx| {
                        if ready {
                            this.save_account(cx);
                        }
                    })),
            ))
    }

    fn google_sign_in(&mut self, cx: &mut Context<Self>) {
        self.call("google_oauth_get_auth_url", json!({}), cx, |this, answer, cx| match answer {
            Ok(Value::Object(result)) if result.get("auth_url").is_some_and(Value::is_string) => {
                crate::opener::browse(result["auth_url"].as_str().unwrap_or_default(), cx);
            }
            Ok(_) => this.push_toast(t("native.noSignInAddress")),
            Err(error) => this.push_toast(error),
        });
    }

    fn save_account(&mut self, cx: &mut Context<Self>) {
        let label = self.settings_typed("account-label", cx);
        let secret = self.settings_typed("account-secret", cx);
        let user = self.settings_typed("account-user", cx);
        let Some(form) = &mut self.settings_ui.accounts.form else { return };
        (form.saving, form.error) = (true, None);
        let provider = form.provider;
        let webshare = provider == "webshare";
        let secret_value = match webshare {
            true => json!({ "username": user, "account_password": secret }).to_string(),
            false => secret.clone(),
        };
        let params = json!({
            "provider_id": provider,
            "label": label,
            "account_type": account_type(provider, &secret),
            "secret_value": secret_value,
            "verify": webshare,
        });
        self.call("account_create", params, cx, move |this, answer, cx| {
            match answer {
                Ok(created) => {
                    let checked = matches!(created["state"].as_str(), Some("verified" | "healthy"));
                    this.settings_ui.accounts.form = None;
                    this.settings_drop_boxes(&BOXES);
                    this.push_toast(match checked {
                        true => fill("settingsExt.accountSaved", &[("label", &label)]),
                        false => fill("native.accountSavedUnchecked", &[("label", &label)]),
                    });
                }
                Err(error) => {
                    if let Some(form) = &mut this.settings_ui.accounts.form {
                        (form.saving, form.error) = (false, Some(error));
                    }
                }
            }
            this.refresh(cx);
        });
        cx.notify();
    }
}
