//! Slice 3 Visual Parity Modals, Tour Popover & Toast Pill
//! matching `02_current_add_url_modal.png` and `DESIGN_SYSTEM_SPEC.md`.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;

use crate::add_actions::ADD_DIALOG;
use crate::archive_choice::ARCHIVE_CHOICE;
use crate::archive_look::ARCHIVE_LOOK;
use crate::archive_password::ARCHIVE_PASSWORD;
use crate::confirm_view::{dialog_buttons, CLEAR, DUPLICATES, REMOVE};
use crate::dialog::Tone;
use crate::i18n::{fill, t, tr};
use crate::icons::ic;
use crate::low_disk::LOW_DISK;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObservedStatefulDiv;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

impl MossdlAppView {
    pub(crate) fn render_modal_overlay(
        &self,
        top_modal: &str,
        palette: UiPalette,
        window: &Window,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let dialog_card = match top_modal {
            ADD_DIALOG => self.render_add_dialog(palette, window, cx),
            REMOVE => self.render_remove_dialog(palette, cx),
            DUPLICATES => self.render_duplicates_dialog(palette, cx),
            CLEAR => self.render_clear_dialog(palette, cx),
            LOW_DISK => self.render_low_disk_dialog(palette, cx),
            ARCHIVE_CHOICE => self.render_choice_dialog(palette, cx),
            ARCHIVE_LOOK => self.render_look_dialog(palette, cx),
            ARCHIVE_PASSWORD => self.render_password_dialog(palette, window, cx),
            "Keyboard Shortcuts" => self.render_shortcuts_dialog(palette, cx),
            "About MossDL" => self.render_about_dialog(palette, cx),
            other => self.render_generic_dialog(other, palette, cx),
        };

        div()
            .id("modal-backdrop")
            .absolute()
            .inset_0()
            .occlude()
            .bg(palette.bg_backdrop)
            .flex()
            .items_center()
            .justify_center()
            .on_click(cx.listener(|this, _, window, cx| {
                this.dispatch_with_window(UiAction::PressEscape, Some(window), cx);
            }))
            .child(dialog_card)
            .with_animation("modal-backdrop-in", Animation::new(std::time::Duration::from_millis(140)).with_easing(ease_out_quint()), |el, t| el.opacity(t.max(0.05)))
    }

    fn render_shortcuts_dialog(&self, palette: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        use gpui_kit::component::scroll::ScrollableElement as _;
        use crate::hotkeys::{bindings_for, find_conflicts, format_binding, HotkeyGroup, COMMANDS, CONTEXTUAL_SHORTCUTS};
        use crate::theme::{css, MONO_FONT};

        let map = self.hotkey_map();
        let conflicts = find_conflicts(&map);
        let scroll = &self.settings_ui.shortcuts.modal_scroll;
        let mut list = div()
            .id("sc-modal-scroll")
            .w_full()
            .max_h(rems(25.0))
            .overflow_y_scroll()
            .track_scroll(scroll)
            .pr(css(10.0))
            .flex()
            .flex_col()
            .gap(css(10.0));

        let chip = |text: String, conflicted: bool| {
            let (bg, border, fg) = if conflicted {
                (Rgba { a: 0.14, ..palette.warning }, Rgba { a: 0.6, ..palette.warning }, palette.warning)
            } else {
                (palette.bg_surface_2, palette.border, palette.fg_accent)
            };
            div()
                .flex_none()
                .px(css(7.0))
                .py(css(2.0))
                .rounded(px(4.0))
                .bg(bg)
                .border_1()
                .border_color(border)
                .font_family(MONO_FONT)
                .text_size(css(10.0))
                .font_weight(FontWeight::SEMIBOLD)
                .whitespace_nowrap()
                .text_color(fg)
                .child(text)
        };

        for &group in HotkeyGroup::ALL {
            let cmds: Vec<_> = COMMANDS.iter().filter(|c| c.group == group).collect();
            let last_ix = cmds.len().saturating_sub(1);
            let mut section = div().w_full().flex().flex_col().child(
                div()
                    .pb(css(3.0))
                    .text_size(css(9.5))
                    .font_weight(FontWeight::BOLD)
                    .text_color(palette.fg_muted)
                    .child(group.heading()),
            );
            for (ix, cmd) in cmds.into_iter().enumerate() {
                let bindings = bindings_for(cmd, &map);
                let mut chips = div().flex_none().flex().flex_row().items_center().gap(css(4.0));
                if bindings.is_empty() {
                    chips = chips.child(
                        div()
                            .text_size(css(10.0))
                            .text_color(palette.fg_subtle)
                            .child(tr("settingsExt.shortcutNotSet")),
                    );
                } else {
                    for b in &bindings {
                        chips = chips.child(chip(format_binding(b), conflicts.contains_key(b)));
                    }
                }
                let mut row = div()
                    .w_full()
                    .py(css(5.0))
                    .flex()
                    .flex_row()
                    .items_center()
                    .justify_between()
                    .gap(css(12.0))
                    .child(div().text_size(css(11.5)).text_color(palette.fg_secondary).child(cmd.name()))
                    .child(chips);
                if ix < last_ix {
                    row = row.border_b_1().border_color(palette.border_subtle);
                }
                section = section.child(row);
            }
            list = list.child(section);
        }

        // Key built-in list & Explore shortcuts summary.
        let mut ctx_section = div().w_full().flex().flex_col().child(
            div()
                .pb(css(3.0))
                .text_size(css(9.5))
                .font_weight(FontWeight::BOLD)
                .text_color(palette.fg_muted)
                .child(crate::hotkeys::heading_of("native.hkListsGroup")),
        );
        let ctx_last = CONTEXTUAL_SHORTCUTS.len().saturating_sub(1);
        for (ix, item) in CONTEXTUAL_SHORTCUTS.iter().enumerate() {
            let mut chips = div().flex_none().flex().flex_row().flex_wrap().justify_end().gap(css(4.0));
            for key in item.keys.iter().take(3) {
                chips = chips.child(chip(format_binding(key), false));
            }
            let mut row = div()
                .w_full()
                .py(css(5.0))
                .flex()
                .flex_row()
                .items_center()
                .justify_between()
                .gap(css(12.0))
                .child(div().text_size(css(11.5)).text_color(palette.fg_secondary).child(crate::i18n::t(item.label)))
                .child(chips);
            if ix < ctx_last {
                row = row.border_b_1().border_color(palette.border_subtle);
            }
            ctx_section = ctx_section.child(row);
        }
        list = list.child(ctx_section);

        let customize = button("sc-open-settings", t("nav.settings"), Some(ic::SETTINGS), ButtonKind::Secondary, true, palette)
            .on_click(cx.listener(|this, _, window, cx| {
                this.dispatch_with_window(UiAction::PressEscape, Some(window), cx);
                this.dispatch_with_window(UiAction::Navigate("settings".into()), Some(window), cx);
                this.dispatch_with_window(UiAction::SwitchSettingsTab("shortcuts".into()), Some(window), cx);
            }));
        let done = button("sc-close", t("common.done"), None, ButtonKind::Primary, true, palette).on_click(cx.listener(|this, _, window, cx| {
            this.dispatch_with_window(UiAction::PressEscape, Some(window), cx);
        }));
        let footer = dialog_buttons("", vec![customize.into_any_element(), done.into_any_element()], palette);
        let body = div().relative().w_full().child(list).vertical_scrollbar(scroll);
        self.dialog(Tone::Info, ic::KEY, tr("shellExt.keyboardShortcuts"), t("native.hkLive"), 540.0, body, footer, palette, cx)
    }

    fn render_about_dialog(&self, palette: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let log_path = self.telemetry.log_path().to_string_lossy().to_string();
        let facts = div()
            .flex()
            .flex_col()
            .gap(rems(0.3))
            .text_size(rems(0.74))
            .text_color(palette.fg_secondary)
            .child(t("native.aboutLine"))
            .child(fill("native.logFile", &[("path", &log_path)]));
        let done = button("about-close", t("common.close"), None, ButtonKind::Primary, true, palette).on_click(cx.listener(|this, _, window, cx| {
            this.dispatch_with_window(UiAction::PressEscape, Some(window), cx);
        }));
        let footer = dialog_buttons("", vec![done.into_any_element()], palette);
        self.dialog(Tone::Info, ic::INFO, format!("{} 0.6.0-alpha", t("shellExt.aboutMossdl")), t("native.aboutSub"), 460.0, facts, footer, palette, cx)
    }

    fn render_generic_dialog(&self, title: &str, palette: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let done = button("gen-close", t("common.close"), None, ButtonKind::Primary, true, palette).on_click(cx.listener(|this, _, window, cx| {
            this.dispatch_with_window(UiAction::PressEscape, Some(window), cx);
        }));
        let footer = dialog_buttons("", vec![done.into_any_element()], palette);
        self.dialog(Tone::Info, ic::INFO, title.to_string(), "", 420.0, div(), footer, palette, cx)
    }
}
