//! The parts of the Captcha tab that are more than one setting each.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use serde_json::json;

use crate::i18n::{fill, t};
use crate::settings_controls::{boxed, frame};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

const KEY_BOX: &str = "captcha-key";
/// The name the engine reads this key back under.
const KEY_NAME: &str = "captcha-2captcha";

impl MossdlAppView {
    pub(crate) fn captcha_waiting(&self, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> AnyElement {
        let about = match self.settings_list("captcha_pending") {
            Ok(list) if list.is_empty() => t("routesExt.nothingWaiting").to_string(),
            Ok(list) => fill("native.captchasWaiting", &[("count", &list.len().to_string())]),
            Err(reason) => reason,
        };
        frame(ix, t("settingsExt.sectionPendingChallenges"), about, p)
            .child(button("open-captchas", t("native.openCaptchas"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, window, cx| {
                this.dispatch_with_window(UiAction::Navigate("captchas".into()), Some(window), cx);
            })))
            .into_any_element()
    }

    pub(crate) fn captcha_confirm(&self, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        div()
            .id("captcha-confirm")
            .observe()
            .debug_selector(|| "captcha-confirm".into())
            .role(Role::Group)
            .aria_label(t("settingsExt.captchaConfirmTitle"))
            .my(rems(0.4))
            .p(rems(0.75))
            .rounded(px(8.0))
            .bg(Rgba { a: 0.10, ..p.danger })
            .border_1()
            .border_color(Rgba { a: 0.3, ..p.danger })
            .flex()
            .flex_col()
            .gap(rems(0.4))
            .child(div().text_size(rems(0.76)).font_weight(FontWeight::SEMIBOLD).text_color(p.danger).child(t("settingsExt.captchaConfirmTitle")))
            .child(div().text_size(rems(0.7)).text_color(p.fg_secondary).child(
                t("settingsExt.captchaConfirmBody"),
            ))
            .child(
                div()
                    .flex()
                    .gap(rems(0.5))
                    .child(button("captcha-enable", t("native.enableSolvers"), None, ButtonKind::Danger, true, p).on_click(cx.listener(
                        |this, _, window, cx| {
                            this.settings_ui.captcha_confirm = false;
                            this.save_value("captcha", "captchaMaster", json!(true), window, cx);
                        },
                    )))
                    .child(button("captcha-cancel", t("common.cancel"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| {
                        this.settings_ui.captcha_confirm = false;
                        cx.notify();
                    }))),
            )
    }

    /// The paid service's key goes to the secret store, never into the settings.
    pub(crate) fn captcha_key(&mut self, ix: &mut usize, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let input = self.settings_box(KEY_BOX, "", t("native.pasteKey"), true, None, window, cx);
        let typed = !self.settings_typed(KEY_BOX, cx).is_empty();
        frame(ix, t("native.captchaKey"), t("native.captchaKeyAbout"), p)
            .child(boxed(KEY_BOX, t("native.captchaKey"), &input, 170.0, p))
            .child(button("captcha-key-save", t("routesExt.saveKey"), None, ButtonKind::Secondary, typed, p).on_click(cx.listener(|this, _, _, cx| {
                this.save_captcha_key(cx);
            })))
            .into_any_element()
    }

    fn save_captcha_key(&mut self, cx: &mut Context<Self>) {
        let value = self.settings_typed(KEY_BOX, cx);
        if value.is_empty() {
            return;
        }
        let params = json!({ "name": KEY_NAME, "value": value, "kind": "api_key" });
        self.call("secret_put", params, cx, |this, answer, _| match answer {
            Ok(_) => {
                this.settings_drop_boxes(&[KEY_BOX]);
                this.push_toast(t("routesExt.keySaved"));
            }
            Err(error) => this.push_toast(fill("routesExt.couldNotSave", &[("error", &error.to_string())])),
        });
    }
}
