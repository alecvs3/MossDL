//! The bars around the Downloads list: what needs the user, and what to do with the ticked rows.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use serde_json::{json, Value};

use crate::download_menu::{is_failed, RowAction};
use crate::i18n::{fill, t, tn};
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{button, icon_button, ButtonKind};

fn captcha_text(kind: &str) -> &'static str {
    let kind = kind.to_lowercase();
    let known = [
        ("turnstile", "native.captchaCloudflare"),
        ("recaptcha", "native.captchaRecaptcha"),
        ("hcaptcha", "native.captchaHcaptcha"),
        ("image", "native.captchaPicture"),
        ("browser", "native.captchaBrowser"),
    ];
    t(known.iter().find(|(name, _)| kind.contains(name)).map_or("native.captchaHuman", |k| k.1))
}

impl MossdlAppView {
    /// CAPTCHAs nobody is working on yet.
    fn open_captchas(&self) -> Vec<&Value> {
        let pending = self.live.section("captcha_pending").as_array().map_or(&[][..], Vec::as_slice);
        let solving = |c: &&Value| matches!(c["params"]["coordinator_state"].as_str(), Some("clearcote_pending" | "clearcote_active"));
        pending.iter().filter(|c| !solving(c)).collect()
    }

    pub(crate) fn render_attention_banner(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        let open = self.open_captchas();
        let (title, text, first) = match (&self.live.error, open.first()) {
            (Some(error), _) if self.live.loaded => {
                (t("native.engineSilent").to_string(), format!("{error}. {}", t("native.tryingAgain")), None)
            }
            (_, Some(first)) => {
                let title = tn("native.checksNeedYou", open.len());
                (title, captcha_text(first["captcha_type"].as_str().unwrap_or("")).to_string(), Some(*first))
            }
            _ => return None,
        };
        let words = div()
            .flex_1()
            .min_w_0()
            .child(div().text_size(rems(0.8)).font_weight(FontWeight::SEMIBOLD).text_color(p.warning).child(title))
            .child(div().truncate().text_size(rems(0.74)).text_color(p.fg_secondary).child(text));
        let mut bar = div()
            .flex_none()
            .mx(rems(0.875))
            .mt(rems(0.6))
            .mb(rems(0.2))
            .px(rems(0.8))
            .py(rems(0.55))
            .rounded(px(8.0))
            .bg(Rgba { a: 0.09, ..p.warning })
            .border_1()
            .border_color(Rgba { a: 0.28, ..p.warning })
            .flex()
            .flex_row()
            .items_center()
            .gap(rems(0.7))
            .child(icon(ic::SHIELD, 17.0, p.warning))
            .child(words);
        if let Some(id) = first.and_then(|c| c["id"].as_str()).map(String::from) {
            // A picture to click is answered on the Captchas page, not by a solver.
            if first.is_some_and(|c| c["captcha_type"] != "positional_click") {
                let all = id.clone();
                bar = bar.child(button("banner-solve", t("captchas.solve"), Some(ic::SHIELD), ButtonKind::Primary, true, p).on_click(
                    cx.listener(move |this, _, _, cx| this.solve_captcha(&id, cx)),
                ));
                if self.model.settings.get_bool("captcha", "captchaAutoSolve") != Some(true) {
                    bar = bar.child(button("banner-auto", t("native.alwaysSolve"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(
                        move |this, _, window, cx| {
                            let set = UiAction::SetSetting {
                                section: "captcha".into(),
                                key: "captchaAutoSolve".into(),
                                value: Value::Bool(true),
                            };
                            this.dispatch_with_window(set, Some(window), cx);
                            this.solve_captcha(&all, cx);
                        },
                    )));
                }
            }
            bar = bar.child(button("banner-view", t("shellExt.menuView"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(
                |this, _, window, cx| {
                    this.dispatch_with_window(UiAction::Navigate("captchas".into()), Some(window), cx);
                },
            )));
        }
        Some(bar)
    }

    fn solve_captcha(&mut self, id: &str, cx: &mut Context<Self>) {
        let params = json!({ "challenge_id": id, "solver_id": "clearcote" });
        self.command("captcha_solve", params, t("shellExt.captchaSolvingButton"), cx);
    }

    /// Floats over the list while rows are ticked.
    pub(crate) fn render_selection_bar(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        let ids = self.model.selection.selected_ids.clone();
        if ids.is_empty() {
            return None;
        }
        let failed = self.model.downloads.iter().filter(|d| ids.contains(&d.id) && is_failed(d)).count();
        let mut bar = div()
            .id("selection-bar")
            .observe()
            .debug_selector(|| "selection-bar".into())
            .occlude()
            .pl(rems(0.9))
            .pr(rems(0.4))
            .py(rems(0.4))
            .rounded(px(10.0))
            .bg(p.bg_menu)
            .border_1()
            .border_color(p.border_strong)
            .shadow_xl()
            .flex()
            .flex_row()
            .items_center()
            .gap(rems(0.4))
            .child(
                div()
                    .pr(rems(0.5))
                    .text_size(rems(0.78))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(p.fg_secondary)
                    .child(fill("common.selectedCount", &[("count", &ids.len().to_string())])),
            );
        for (action, label, glyph, shown) in [
            (RowAction::Pause, t("downloads.actions.pause").to_string(), ic::PAUSE, true),
            (RowAction::Resume, t("downloads.actions.resume").to_string(), ic::PLAY, true),
            (RowAction::Retry, fill("shellExt.retryFailedCount", &[("count", &failed.to_string())]), ic::REFRESH_CW, failed > 0),
            (RowAction::Remove, t("common.remove").to_string(), ic::TRASH, true),
        ] {
            if shown {
                let kind = if action == RowAction::Remove { ButtonKind::Danger } else { ButtonKind::Secondary };
                let ids = ids.clone();
                let id = format!("selection-{}", action.id());
                bar = bar.child(button(&id, &label, Some(glyph), kind, true, p).on_click(
                    cx.listener(move |this, _, window, cx| this.run_row_action(action, &ids, window, cx)),
                ));
            }
        }
        bar = bar.child(icon_button("selection-clear", t("exploreExt.historyClearSelectionAria"), ic::CLOSE, p.fg_primary, p).on_click(cx.listener(
            |this, _, _, cx| {
                this.model.selection.clear();
                cx.notify();
            },
        )));
        Some(div().absolute().left_0().right_0().bottom(rems(0.8)).flex().justify_center().child(bar))
    }
}
