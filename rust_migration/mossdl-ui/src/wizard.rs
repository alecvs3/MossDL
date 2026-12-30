//! The window of the first start: where downloads go, the tools, the look and the browser extension.
//! It shows the same rows as Settings, so a choice is saved the moment it is made. Only solving
//! captchas waits for "Finish setup", which is how the user agrees to it.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use serde_json::json;

use crate::captcha_tabs::section_title;
use crate::dialog::dlg;
use crate::explore_parts::press;
use crate::i18n::{t, tr};
use crate::icons::{ic, icon};
use crate::settings_catalog::ROWS;
use crate::settings_controls::{frame, heading, toggle};
use crate::settings_general::{CHROME_STORE, FIREFOX_STORE};
use crate::shell_view::MossdlAppView;
use crate::tabs::{tab_state, TabStrip, TabsLie};
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

const STEPS: [&str; 5] = ["protection", "solver", "media", "appearance", "extension"];
const GUIDE: &str = "https://github.com/alecvs3/MossDL#browser-extension";
/// Settings may be open behind the window; its rows are numbered from 0.
const FIRST_ROW: usize = 900;

#[derive(Default)]
pub struct WizardUi {
    step: usize,
    /// The step whose data was asked for.
    loaded: Option<usize>,
    auto_solve: bool,
    scroll: ScrollHandle,
}

impl MossdlAppView {
    /// Asks what a step needs when it opens, follows installs, and starts over next time.
    pub(crate) fn sync_wizard(&mut self, cx: &mut Context<Self>) {
        if !self.model.wizard_visible {
            if self.wizard_ui.loaded.is_some() {
                self.wizard_ui = WizardUi::default();
                self.settings_ui.menu = None;
            }
            return;
        }
        if self.wizard_ui.loaded.is_none() {
            // On from the start for a new user; someone who opens this again sees their own choice.
            let first = !self.setting_on("general", "onboardingCompleted");
            self.wizard_ui.auto_solve = first || (self.setting_on("captcha", "captchaMaster") && self.setting_on("captcha", "captchaAutoSolve"));
        }
        let step = self.wizard_ui.step;
        if self.wizard_ui.loaded.replace(step) != Some(step) && self.live.connected() {
            match STEPS[step] {
                "protection" => self.settings_ask("get_download_directory", json!({}), cx),
                "solver" => self.load_browsers(cx),
                "media" => self.load_media(cx),
                _ => {}
            }
        }
        if self.live.connected() {
            self.poll_installs(cx);
            self.follow_media_install(cx);
        }
    }

    fn wizard_go(&mut self, step: usize, cx: &mut Context<Self>) {
        self.wizard_ui.step = step.min(STEPS.len() - 1);
        self.wizard_ui.scroll.set_offset(Default::default());
        self.settings_ui.menu = None;
        cx.notify();
    }

    /// `agreed` is false for the X: closing the window is no agreement to solving captchas.
    fn wizard_close(&mut self, agreed: bool, window: &mut Window, cx: &mut Context<Self>) {
        if agreed {
            let on = self.wizard_ui.auto_solve;
            let all = json!({ "captchaAcknowledged": true, "captchaMaster": true, "captchaAutoSolve": true });
            self.save_section("captcha", if on { all } else { json!({ "captchaAutoSolve": false }) }, cx);
        }
        self.dispatch_with_window(UiAction::CompleteOnboarding, Some(window), cx);
        self.model.tour_visible = !self.setting_on("general", "tutorialCompleted");
        self.refocus_root(window, cx);
        cx.notify();
    }

    pub(crate) fn render_wizard(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Stateful<Div> {
        let step = self.wizard_ui.step;
        let name = STEPS[step];
        let mut ix = FIRST_ROW;
        let body = div().flex().flex_col().px(dlg(18.0)).pb(dlg(14.0));
        let body = match name {
            "protection" => self.wizard_general(body, &mut ix, p, window, cx),
            "solver" => body.child(self.stealth_browsers(p, cx)),
            "media" => self.media_extras(body.child(heading(t("shellExt.menuTools").to_uppercase(), p)), &mut ix, p, cx),
            "appearance" => {
                let body = self.wizard_row(body, "language", tr("wizard.appearance.languageTitle"), None, &mut ix, p, window, cx);
                let body = self.theme_gallery(body, p, cx).child(div().h(dlg(6.0)));
                self.wizard_row(body, "acrylic", tr("wizard.appearance.acrylicTitle"), None, &mut ix, p, window, cx)
            }
            _ => self.wizard_extension(body, &mut ix, p),
        };

        let mut steps = div().flex_none().px(dlg(18.0)).py(dlg(10.0)).flex().flex_wrap().gap(dlg(6.0));
        for (at, id) in STEPS.iter().enumerate() {
            let label = tr(&format!("wizard.steps.{id}.label"));
            let on = at == step;
            steps = steps.child(
                tab_state(press(&format!("wiz-step-{id}"), Role::Tab, &label), at, STEPS.len(), on)
                    .px(dlg(10.0))
                    .py(dlg(4.0))
                    .rounded(px(6.0))
                    .bg(if on { p.bg_nav_active } else { p.bg_surface })
                    .border_1()
                    .border_color(if on { p.accent_line } else { p.border_subtle })
                    .text_size(dlg(11.0))
                    .text_color(if on { p.fg_accent } else if at < step { p.fg_primary } else { p.fg_muted })
                    .child(format!("{}  {label}", at + 1))
                    .on_click(cx.listener(move |this, _, _, cx| this.wizard_go(at, cx))),
            );
        }

        let head = div()
            .flex_none()
            .px(dlg(18.0))
            .pt(dlg(16.0))
            .flex()
            .items_center()
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .child(div().text_size(dlg(15.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(tr("wizard.title")))
                    .child(div().text_size(dlg(11.0)).text_color(p.fg_muted).child(tr(&format!("wizard.steps.{name}.description")))),
            )
            .child(
                press("wiz-close", Role::Button, &tr("wizard.closeAria"))
                    .flex_none()
                    .size(dlg(28.0))
                    .rounded(px(5.0))
                    .flex()
                    .items_center()
                    .justify_center()
                    .hover(move |s| s.bg(p.bg_surface_3))
                    .child(icon(ic::CLOSE, 15.0, p.fg_muted))
                    .on_click(cx.listener(|this, _, window, cx| this.wizard_close(false, window, cx))),
            );

        let back = (step > 0).then(|| {
            button("wiz-back", &tr("common.back"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(move |this, _, _, cx| this.wizard_go(step - 1, cx)))
        });
        let on = if step + 1 == STEPS.len() {
            button("wiz-finish", &tr("wizard.footer.finish"), None, ButtonKind::Primary, true, p)
                .on_click(cx.listener(|this, _, window, cx| this.wizard_close(true, window, cx)))
        } else {
            button("wiz-next", &tr("common.next"), None, ButtonKind::Primary, true, p).on_click(cx.listener(move |this, _, _, cx| this.wizard_go(step + 1, cx)))
        };
        let foot = div()
            .flex_none()
            .px(dlg(18.0))
            .py(dlg(12.0))
            .border_t_1()
            .border_color(p.border_subtle)
            .flex()
            .items_center()
            .justify_end()
            .gap(dlg(8.0))
            .children(back)
            .child(on);

        let area = div().id("wizard-scroll").flex_1().min_h_0().overflow_y_scroll().track_scroll(&self.wizard_ui.scroll).child(body);
        let card = div()
            .id("setup-wizard")
            .observe()
            .debug_selector(|| "setup-wizard".into())
            .role(Role::Dialog)
            .aria_label(tr("wizard.title"))
            .w(dlg(620.0))
            .max_w(relative(0.94))
            .h(dlg(540.0))
            .max_h(relative(0.92))
            .rounded(px(10.0))
            .bg(p.bg_modal)
            .border_1()
            .border_color(p.border_strong)
            .shadow_lg()
            .overflow_hidden()
            .flex()
            .flex_col()
            .child(head)
            .child(TabStrip {
                id: "wizard-steps",
                label: tr("wizard.stepsAria"),
                lie: TabsLie::Across,
                tabs: steps,
                at: step,
                count: STEPS.len(),
                pick: Box::new(cx.listener(|this, at: &usize, _, cx| this.wizard_go(*at, cx))),
                palette: p,
            })
            .child(area)
            .child(foot);
        // The Settings page draws its own open list.
        let list = if self.model.active_page == "settings" { None } else { self.render_select_menu(p, cx) };
        div().id("wizard-backdrop").absolute().inset_0().occlude().bg(p.bg_backdrop).flex().items_center().justify_center().child(card).children(list)
    }

    /// One row of Settings, with the words of this window.
    #[allow(clippy::too_many_arguments)]
    fn wizard_row(
        &mut self,
        body: Div,
        key: &str,
        title: SharedString,
        about: Option<SharedString>,
        ix: &mut usize,
        p: UiPalette,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> Div {
        let row = ROWS.iter().find(|row| row.key == key).expect("a row of the settings catalog");
        let control = self.row_control(row, p, window, cx);
        body.child(frame(ix, title, about.unwrap_or(crate::settings_catalog::words(row.about).into()), p).child(control))
    }

    fn wizard_general(&mut self, body: Div, ix: &mut usize, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let chosen = self.model.settings.get_str("general", "savePath").filter(|path| !path.is_empty());
        let folder = match (chosen, self.settings_answer("get_download_directory"), self.settings_error("get_download_directory")) {
            (Some(path), ..) => path.to_string(),
            (None, Some(answer), _) => answer["path"].as_str().unwrap_or_default().to_string(),
            (None, None, Some(error)) => error.to_string(),
            (None, None, None) => tr("common.checking").to_string(),
        };
        let solving = tr("captchaSetup.title");
        let on = self.wizard_ui.auto_solve;
        let body = body
            .child(frame(ix, tr("settingsExt.defaultSaveLocation"), folder, p).child(
                button("wiz-folder", &tr("common.browse"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| this.choose_save_folder(cx))),
            ))
            .child(frame(ix, solving.clone(), tr("captchaSetup.detail"), p).child(toggle("wiz-solve", &solving, on, true, p).on_click(cx.listener(
                move |this, _, _, cx| {
                    this.wizard_ui.auto_solve = !on;
                    cx.notify();
                },
            ))));
        let about = tr("wizard.stealth.adblockSubtitle");
        self.wizard_row(body, "adblockFullLists", tr("wizard.stealth.adblockTitle"), Some(about), ix, p, window, cx)
    }

    fn wizard_extension(&self, body: Div, ix: &mut usize, p: UiPalette) -> Div {
        let link = |id: &str, label: &str, url: &'static str| -> ObservedStatefulDiv {
            button(id, label, None, ButtonKind::Secondary, true, p).on_click(move |_, _, cx| crate::opener::browse(url, cx))
        };
        // The browsers know one MossDL at a time, and that stays the current app until this one replaces it.
        let about = t("native.captureAbout");
        body.child(section_title("MossDL Capture", about, p))
            .child(frame(ix, "Chrome Web Store", t("native.browsersList"), p).child(link("wiz-chrome", &tr("wizard.extension.installChrome"), CHROME_STORE)))
            .child(frame(ix, "Firefox Add-ons", "Firefox", p).child(link("wiz-firefox", &tr("wizard.extension.installFirefox"), FIREFOX_STORE)))
            .child(
                frame(ix, tr("shellExt.wizardManualInstallTitle"), tr("shellExt.wizardManualInstallDesc"), p)
                    .child(link("wiz-guide", &tr("shellExt.wizardSetupGuide"), GUIDE)),
            )
    }
}
