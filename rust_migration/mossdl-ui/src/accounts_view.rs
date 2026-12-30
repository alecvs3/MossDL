//! The Accounts tab: saved accounts and saved archive passwords.

use gpui_kit::*;
use serde_json::{json, Value};

use crate::accounts_form::{provider_name, AccountForm};
use crate::form_parts::{empty_note, error_note};
use crate::i18n::{fill, t};
use crate::settings_controls::{frame, heading, status};
use crate::shell_view::MossdlAppView;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

#[derive(Default)]
pub(crate) struct AccountsUi {
    /// The add form, while it is open.
    pub form: Option<AccountForm>,
    /// The account whose Remove button was pressed once.
    removing: Option<String>,
}

impl MossdlAppView {
    pub(crate) fn load_accounts(&mut self, cx: &mut Context<Self>) {
        self.settings_ask("list_site_password_origins", json!({}), cx);
    }

    pub(crate) fn accounts_tab(&mut self, body: Div, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let open = self.settings_ui.accounts.form.is_some();
        let label = if open { t("common.cancel") } else { t("settingsExt.addAccountBtn") };
        let mut body = body.child(
            div()
                .pt(rems(0.8))
                .flex()
                .items_center()
                .gap(rems(1.0))
                .child(div().flex_1().min_w_0().text_size(rems(0.72)).text_color(p.fg_muted).child(
                    t("settingsExt.accountsSub"),
                ))
                .child(button("account-add", label, None, ButtonKind::Primary, true, p).on_click(cx.listener(|this, _, _, cx| {
                    this.toggle_account_form(cx);
                }))),
        );
        if open {
            body = body.child(self.account_form(p, window, cx));
        }
        body = self.account_list(body, p, cx);
        self.site_passwords(body, p, cx)
    }

    fn account_list(&self, body: Div, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let accounts = match self.settings_list("accounts") {
            Ok(accounts) => accounts,
            Err(reason) => {
                return body.child(heading(t("settings.tabs.accounts").to_uppercase(), p)).child(div().py(rems(0.5)).child(error_note(reason, p)));
            }
        };
        let mut body = body.child(heading(fill("settingsExt.configuredAccountsTitle", &[("count", &accounts.len().to_string())]), p));
        if accounts.is_empty() {
            return body.child(empty_note(None, t("settingsExt.noAccountsConfigured"), None, p));
        }
        let mut ix = 0;
        for account in &accounts {
            body = body.child(self.account_row(&mut ix, account, p, cx));
        }
        body
    }

    fn account_row(&self, ix: &mut usize, account: &Value, p: UiPalette, cx: &mut Context<Self>) -> AnyElement {
        let text = |key: &str| account[key].as_str().unwrap_or_default().to_string();
        let id = text("id");
        let provider = text("provider_id");
        let label = match text("label") {
            label if label.is_empty() => provider_name(&provider).to_string(),
            label => label,
        };
        let state = match text("state") {
            state if state.is_empty() => "unverified".to_string(),
            state => state,
        };
        let about = match account["last_error"].as_str().filter(|e| !e.is_empty()) {
            Some(error) => format!("{} · {error}", provider_name(&provider)),
            None => provider_name(&provider).to_string(),
        };
        let ink = match state.as_str() {
            "verified" | "healthy" => p.success,
            "expired" | "quarantined" | "failed" => p.danger,
            _ => p.fg_muted,
        };
        let confirm = self.settings_ui.accounts.removing.as_deref() == Some(id.as_str());
        let remove_label = if confirm { t("native.confirmRemove") } else { t("common.remove") };
        let row = *ix;
        frame(ix, label.clone(), about, p)
            .child(status(state, ink))
            .child(button(&format!("account-remove-{row}"), remove_label, None, ButtonKind::Danger, true, p).on_click(cx.listener(
                move |this, _, _, cx| this.press_remove_account(id.clone(), label.clone(), cx),
            )))
            .into_any_element()
    }

    /// The first press asks, the second removes.
    fn press_remove_account(&mut self, id: String, label: String, cx: &mut Context<Self>) {
        if self.settings_ui.accounts.removing.as_deref() != Some(id.as_str()) {
            self.settings_ui.accounts.removing = Some(id);
            return cx.notify();
        }
        self.settings_ui.accounts.removing = None;
        self.call("account_delete", json!({ "account_id": id }), cx, move |this, answer, cx| {
            match answer {
                Ok(result) if result["deleted"].is_null() => this.push_toast(fill("native.accountGone", &[("label", &label)])),
                Ok(_) => this.push_toast(fill("native.removedRoute", &[("name", &label)])),
                Err(error) => this.push_toast(format!("{}: {error}", t("settingsExt.accountDeleteError"))),
            }
            this.refresh(cx);
        });
    }

    fn site_passwords(&self, body: Div, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let body = body.children(self.settings_failure("list_site_password_origins", t("native.savedPwFail"), p));
        let Some(answer) = self.settings_answer("list_site_password_origins") else {
            return body;
        };
        let origins = answer["origins"].as_array().map_or(&[][..], Vec::as_slice);
        let mut body = body.child(heading(fill("native.savedPasswords", &[("count", &origins.len().to_string())]), p));
        if answer["persistent"] == false {
            body = body.child(div().text_size(rems(0.7)).text_color(p.warning).child(
                t("native.noKeyring"),
            ));
        }
        if origins.is_empty() {
            return body.child(empty_note(None, t("native.noSitePasswords"), Some(t("native.tickRemember")), p));
        }
        let mut ix = 100;
        for (n, entry) in origins.iter().enumerate() {
            let origin = entry["origin"].as_str().unwrap_or_default().to_string();
            body = body.child(
                frame(&mut ix, origin.clone(), "", p).child(
                    button(&format!("password-forget-{n}"), t("native.forgetPassword"), None, ButtonKind::Danger, true, p)
                        .on_click(cx.listener(move |this, _, _, cx| this.forget_password(origin.clone(), cx))),
                ),
            );
        }
        body
    }

    fn forget_password(&mut self, origin: String, cx: &mut Context<Self>) {
        self.call("forget_site_password", json!({ "origin": origin }), cx, |this, answer, cx| {
            match answer {
                Ok(result) if result["forgotten"] == false => this.push_toast(t("native.nothingSaved")),
                Ok(_) => this.push_toast(t("native.pwForgotten")),
                Err(error) => this.push_toast(fill("native.pwForgetFail", &[("error", &error.to_string())])),
            }
            this.settings_ask("list_site_password_origins", json!({}), cx);
        });
    }
}
