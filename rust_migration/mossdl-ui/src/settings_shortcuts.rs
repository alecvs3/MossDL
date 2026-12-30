//! Settings → Shortcuts: view every keyboard shortcut in MossDL, rebind commands live,
//! detect conflicts immediately, and clear or reset bindings.

use std::collections::BTreeMap;

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use serde_json::Value;

use crate::form_parts::hint;
use crate::hotkeys::{
    assign_binding, binding_from_keystroke, bindings_for, clear_binding, find_command,
    find_conflicts, format_binding, heading_of, is_customised, recording_rejection_reason, reset_binding,
    serialize_hotkey_map, ContextualShortcut, HotkeyCommand, HotkeyGroup, HotkeyMap, COMMANDS,
    CONTEXTUAL_SHORTCUTS,
};
use crate::i18n::{fill, t, tr};
use crate::icons::{ic, icon};
use crate::settings_controls::heading;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette, MONO_FONT};
use crate::widgets::{button, ButtonKind, Reachable as _};

#[derive(Default)]
pub struct ShortcutsUi {
    /// Command ID currently listening for the next keypress.
    pub(crate) recording: Option<&'static str>,
    /// Inline guidance shown if the user pressed a disallowed key while recording.
    pub(crate) record_hint: Option<String>,
    /// Scroll state for the Help → Keyboard Shortcuts modal.
    pub(crate) modal_scroll: ScrollHandle,
}

fn alpha(color: Rgba, a: f32) -> Rgba {
    Rgba { a, ..color }
}

fn keycap_chip(text: impl Into<SharedString>, conflicted: bool, customised: bool, p: UiPalette) -> Div {
    let (bg, border, fg) = if conflicted {
        (alpha(p.warning, 0.14), alpha(p.warning, 0.65), p.warning)
    } else if customised {
        (p.accent_soft, p.accent_line, p.fg_accent)
    } else {
        (p.bg_surface_2, p.border, p.fg_strong)
    };
    div()
        .flex_none()
        .h(css(24.0))
        .px(css(8.0))
        .rounded(px(5.0))
        .bg(bg)
        .border_1()
        .border_color(border)
        .flex()
        .items_center()
        .justify_center()
        .font_family(MONO_FONT)
        .text_size(css(10.5))
        .font_weight(FontWeight::SEMIBOLD)
        .whitespace_nowrap()
        .text_color(fg)
        .child(text.into())
}

fn small_action(id: String, label: impl Into<SharedString>, p: UiPalette) -> crate::test_hook::ObservedStatefulDiv {
    let selector = id.clone();
    let label: SharedString = label.into();
    div()
        .id(SharedString::from(id))
        .observe()
        .debug_selector(move || selector)
        .role(Role::Button)
        .reachable(p)
        .aria_label(label.clone())
        .flex_none()
        .h(css(24.0))
        .px(css(8.0))
        .rounded(px(5.0))
        .bg(p.bg_surface_2)
        .border_1()
        .border_color(p.border)
        .hover(move |s| s.bg(p.bg_surface_3).border_color(p.border_strong).text_color(p.fg_primary))
        .active(|s| s.opacity(0.85))
        .cursor_pointer()
        .flex()
        .items_center()
        .justify_center()
        .gap(css(4.0))
        .text_size(css(10.5))
        .font_weight(FontWeight::SEMIBOLD)
        .whitespace_nowrap()
        .text_color(p.fg_secondary)
        .child(label)
}

fn small_icon_action(
    id: String,
    aria: String,
    tip: SharedString,
    glyph: &'static str,
    tint: Rgba,
    p: UiPalette,
) -> crate::test_hook::ObservedStatefulDiv {
    let selector = id.clone();
    let group = SharedString::from(id.clone());
    div()
        .id(SharedString::from(id))
        .observe()
        .debug_selector(move || selector)
        .group(group.clone())
        .role(Role::Button)
        .reachable(p)
        .aria_label(aria)
        .tooltip(hint(tip))
        .flex_none()
        .size(css(24.0))
        .rounded(px(5.0))
        .bg(p.bg_surface_2)
        .border_1()
        .border_color(p.border)
        .hover(move |s| s.bg(p.bg_surface_3).border_color(p.border_strong))
        .active(|s| s.opacity(0.85))
        .cursor_pointer()
        .flex()
        .items_center()
        .justify_center()
        .child(icon(glyph, 11.0, p.fg_muted).group_hover(group, move |s| s.text_color(tint)))
}

fn card_shell(p: UiPalette) -> Div {
    div()
        .w_full()
        .rounded(px(8.0))
        .bg(p.bg_surface)
        .border_1()
        .border_color(p.border_subtle)
        .overflow_hidden()
        .flex()
        .flex_col()
}

impl MossdlAppView {
    pub(crate) fn cancel_shortcut_recording(&mut self) {
        self.settings_ui.shortcuts.recording = None;
        self.settings_ui.shortcuts.record_hint = None;
    }

    fn start_shortcut_recording(&mut self, command_id: &'static str, window: &mut Window, cx: &mut Context<Self>) {
        self.settings_ui.shortcuts.recording = Some(command_id);
        self.settings_ui.shortcuts.record_hint = None;
        // Root must own focus so the very next keypress reaches `capture_shortcut_key`.
        self.refocus_root(window, cx);
        cx.notify();
    }

    fn save_hotkey_map(&mut self, map: &HotkeyMap, window: &mut Window, cx: &mut Context<Self>) {
        let raw = serialize_hotkey_map(map);
        self.save_value("general", "hotkeys", Value::String(raw), window, cx);
    }

    /// Captures the next keystroke while the user is rebinding a shortcut.
    /// Returns `true` when recording was active and consumed the keystroke.
    pub(crate) fn capture_shortcut_key(&mut self, keystroke: &Keystroke, window: &mut Window, cx: &mut Context<Self>) -> bool {
        let Some(command_id) = self.settings_ui.shortcuts.recording else {
            return false;
        };
        let mods = keystroke.modifiers;
        if keystroke.key == "escape" && !mods.control && !mods.alt && !mods.platform && !mods.shift {
            self.cancel_shortcut_recording();
            cx.notify();
            return true;
        }
        if let Some(reason) = recording_rejection_reason(keystroke) {
            self.settings_ui.shortcuts.record_hint = Some(reason.to_string());
            cx.notify();
            return true;
        }
        let Some(binding) = binding_from_keystroke(keystroke) else {
            // Bare modifier press (Ctrl / Shift / Alt) — keep waiting for the key.
            return true;
        };

        let current = self.hotkey_map();
        let (next, stolen_from) = assign_binding(&current, command_id, &binding);
        self.cancel_shortcut_recording();
        self.save_hotkey_map(&next, window, cx);

        let nice = format_binding(&binding);
        let conflicts = find_conflicts(&next);
        if let Some(clashing) = conflicts.get(&binding) {
            let others: Vec<&str> = clashing
                .iter()
                .filter(|&&id| id != command_id)
                .filter_map(|id| find_command(id).map(|c| c.name()))
                .collect();
            if !others.is_empty() {
                self.push_toast(fill("native.hkAlsoUsedBy", &[("keys", &nice), ("commands", &others.join(", "))]));
            }
        } else if let Some(other_id) = stolen_from {
            let from_label = find_command(other_id).map_or(other_id, |c| c.name());
            let to_label = find_command(command_id).map_or(command_id, |c| c.name());
            self.push_toast(fill("native.hkMoved", &[("keys", &nice), ("from", from_label), ("to", to_label)]));
        }
        cx.notify();
        true
    }

    pub(crate) fn shortcuts_tab(&self, mut body: Div, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let map = self.hotkey_map();
        let conflicts = find_conflicts(&map);
        let custom_count = map.len();

        // Intro card with Reset All button when customized.
        let mut intro = div()
            .id("sc-intro")
            .observe()
            .debug_selector(|| "sc-intro".into())
            .w_full()
            .mt(css(12.0))
            .mb(css(4.0))
            .px(css(14.0))
            .py(css(11.0))
            .rounded(px(8.0))
            .bg(p.bg_surface)
            .border_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_row()
            .items_center()
            .justify_between()
            .gap(css(14.0))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .flex()
                    .flex_col()
                    .gap(px(3.0))
                    .child(
                        div()
                            .text_size(css(12.0))
                            .font_weight(FontWeight::MEDIUM)
                            .text_color(p.fg_primary)
                            .child(tr("settingsExt.shortcutIntroMain")),
                    )
                    .child(
                        div()
                            .text_size(css(10.5))
                            .text_color(p.fg_muted)
                            .child(tr("settingsExt.shortcutIntroSub")),
                    ),
            );
        if custom_count > 0 {
            let badge_text = fill("native.hkCustomised", &[("count", &custom_count.to_string())]);
            let reset_all = button(
                "sc-reset-all",
                &tr("settingsExt.shortcutResetAll"),
                Some(ic::REFRESH_CW),
                ButtonKind::Secondary,
                true,
                p,
            )
            .h(css(26.0))
            .px(css(10.0))
            .text_size(css(11.0))
            .on_click(cx.listener(|this, _, window, cx| {
                this.cancel_shortcut_recording();
                this.save_hotkey_map(&HotkeyMap::new(), window, cx);
                this.push_toast(t("native.resetShortcutsDone"));
            }));
            intro = intro.child(
                div()
                    .flex_none()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(8.0))
                    .child(
                        div()
                            .px(css(8.0))
                            .py(css(2.5))
                            .rounded_full()
                            .bg(p.accent_soft)
                            .border_1()
                            .border_color(p.accent_line)
                            .text_size(css(10.0))
                            .font_weight(FontWeight::SEMIBOLD)
                            .text_color(p.fg_accent)
                            .child(badge_text),
                    )
                    .child(reset_all),
            );
        }
        body = body.child(intro);

        if !conflicts.is_empty() {
            let count = conflicts.len();
            let msg = fill("native.hkConflicts", &[("count", &count.to_string())]);
            body = body.child(
                div()
                    .id("sc-conflict-banner")
                    .observe()
                    .debug_selector(|| "sc-conflict-banner".into())
                    .w_full()
                    .mt(css(8.0))
                    .px(css(12.0))
                    .py(css(8.0))
                    .rounded(px(7.0))
                    .bg(alpha(p.warning, 0.11))
                    .border_1()
                    .border_color(alpha(p.warning, 0.36))
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(8.0))
                    .child(icon(ic::ALERT_TRIANGLE, 13.0, p.warning))
                    .child(
                        div()
                            .flex_1()
                            .text_size(css(11.0))
                            .font_weight(FontWeight::MEDIUM)
                            .text_color(p.warning)
                            .child(msg),
                    ),
            );
        }

        // Customizable app-wide command groups.
        for &group in HotkeyGroup::ALL {
            let commands: Vec<&'static HotkeyCommand> = COMMANDS.iter().filter(|c| c.group == group).collect();
            if commands.is_empty() {
                continue;
            }
            let last_ix = commands.len().saturating_sub(1);
            let mut card = card_shell(p);
            for (ix, cmd) in commands.into_iter().enumerate() {
                card = card.child(self.shortcut_command_row(cmd, &map, &conflicts, ix == last_ix, p, cx));
            }
            body = body.child(heading(group.heading(), p)).child(card);
        }

        // Built-in page, list, Explore, and table column shortcuts so every shortcut is discoverable.
        body = body.child(
            div()
                .w_full()
                .mt(css(18.0))
                .pt(css(12.0))
                .border_t_1()
                .border_color(p.border_subtle)
                .flex()
                .flex_col()
                .gap(px(2.0))
                .child(
                    div()
                        .text_size(css(12.0))
                        .font_weight(FontWeight::SEMIBOLD)
                        .text_color(p.fg_primary)
                        .child(tr("native.hkPageShortcuts")),
                )
                .child(
                    div()
                        .text_size(css(10.5))
                        .text_color(p.fg_muted)
                        .child(tr("native.hkPageShortcutsDesc")),
                ),
        );

        let mut groups: Vec<&'static str> = Vec::new();
        for item in CONTEXTUAL_SHORTCUTS {
            if !groups.contains(&item.group) {
                groups.push(item.group);
            }
        }
        for group_name in groups {
            let items: Vec<&ContextualShortcut> = CONTEXTUAL_SHORTCUTS.iter().filter(|i| i.group == group_name).collect();
            let last_ix = items.len().saturating_sub(1);
            let mut card = card_shell(p);
            for (ix, item) in items.into_iter().enumerate() {
                card = card.child(contextual_row(item, ix == last_ix, p));
            }
            body = body.child(heading(heading_of(group_name), p)).child(card);
        }

        body
    }

    pub(crate) fn shortcut_command_row(
        &self,
        cmd: &'static HotkeyCommand,
        map: &HotkeyMap,
        conflicts: &BTreeMap<String, Vec<&'static str>>,
        is_last: bool,
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> AnyElement {
        let bindings = bindings_for(cmd, map);
        let customised = is_customised(cmd.id, map);
        let recording = self.settings_ui.shortcuts.recording == Some(cmd.id);

        let mut clashing_with: Vec<&'static str> = Vec::new();
        for binding in &bindings {
            if let Some(ids) = conflicts.get(binding) {
                for &other_id in ids {
                    if other_id != cmd.id {
                        let label = find_command(other_id).map_or(other_id, |c| c.name());
                        if !clashing_with.contains(&label) {
                            clashing_with.push(label);
                        }
                    }
                }
            }
        }

        let mut left = div()
            .flex_1()
            .min_w_0()
            .flex()
            .flex_col()
            .gap(px(2.0))
            .child(
                div()
                    .text_size(css(12.0))
                    .font_weight(FontWeight::MEDIUM)
                    .text_color(p.fg_primary)
                    .child(cmd.name()),
            );
        if !cmd.description.is_empty() {
            left = left.child(
                div()
                    .text_size(css(10.5))
                    .text_color(p.fg_muted)
                    .child(cmd.about()),
            );
        }
        if recording {
            let hint_text = self
                .settings_ui
                .shortcuts
                .record_hint
                .clone()
                .unwrap_or_else(|| t("native.pressNewKeys").into());
            let hint_color = if self.settings_ui.shortcuts.record_hint.is_some() { p.warning } else { p.fg_accent };
            left = left.child(
                div()
                    .pt(px(2.0))
                    .text_size(css(10.5))
                    .font_weight(FontWeight::MEDIUM)
                    .text_color(hint_color)
                    .child(hint_text),
            );
        } else if !clashing_with.is_empty() {
            let warn_text = tr("settingsExt.shortcutAlsoUsedBy").replace("{{commands}}", &clashing_with.join(", "));
            left = left.child(
                div()
                    .id(SharedString::from(format!("sc-clash-{}", cmd.id)))
                    .observe()
                    .debug_selector(move || format!("sc-clash-{}", cmd.id))
                    .pt(px(2.0))
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(4.0))
                    .child(icon(ic::ALERT_TRIANGLE, 11.0, p.warning))
                    .child(
                        div()
                            .text_size(css(10.5))
                            .font_weight(FontWeight::MEDIUM)
                            .text_color(p.warning)
                            .child(warn_text),
                    ),
            );
        }

        let mut right = div()
            .flex_none()
            .flex()
            .flex_row()
            .items_center()
            .gap(css(6.0));

        if recording {
            right = right
                .child(
                    div()
                        .id(SharedString::from(format!("sc-recording-{}", cmd.id)))
                        .observe()
                        .debug_selector(move || format!("sc-recording-{}", cmd.id))
                        .h(css(24.0))
                        .px(css(10.0))
                        .rounded(px(5.0))
                        .bg(p.accent_soft)
                        .border_1()
                        .border_color(p.accent_line)
                        .flex()
                        .items_center()
                        .text_size(css(10.5))
                        .font_weight(FontWeight::SEMIBOLD)
                        .text_color(p.fg_accent)
                        .child(tr("settingsExt.shortcutPressKeys")),
                )
                .child(
                    small_action("sc-cancel-record".into(), tr("common.cancel"), p).on_click(cx.listener(|this, _, _, cx| {
                        this.cancel_shortcut_recording();
                        cx.notify();
                    })),
                );
        } else {
            if bindings.is_empty() {
                right = right.child(
                    div()
                        .id(SharedString::from(format!("sc-keys-{}", cmd.id)))
                        .observe()
                        .debug_selector(move || format!("sc-keys-{}", cmd.id))
                        .h(css(24.0))
                        .px(css(8.0))
                        .rounded(px(5.0))
                        .bg(p.bg_surface_2)
                        .border_1()
                        .border_color(p.border_subtle)
                        .flex()
                        .items_center()
                        .text_size(css(10.5))
                        .text_color(p.fg_subtle)
                        .child(tr("settingsExt.shortcutNotSet")),
                );
            } else {
                let mut chips = div()
                    .id(SharedString::from(format!("sc-keys-{}", cmd.id)))
                    .observe()
                    .debug_selector(move || format!("sc-keys-{}", cmd.id))
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(4.0));
                for binding in &bindings {
                    let conflicted = conflicts.contains_key(binding);
                    chips = chips.child(keycap_chip(format_binding(binding), conflicted, customised, p));
                }
                if !cmd.fixed {
                    chips = chips.cursor_pointer().on_click(cx.listener(move |this, _, window, cx| {
                        this.start_shortcut_recording(cmd.id, window, cx);
                    }));
                }
                right = right.child(chips);
            }

            if cmd.fixed {
                right = right.child(
                    div()
                        .px(css(6.0))
                        .text_size(css(10.0))
                        .font_weight(FontWeight::MEDIUM)
                        .text_color(p.fg_subtle)
                        .child(tr("settingsExt.shortcutFixed")),
                );
            } else {
                right = right.child(
                    small_action(format!("sc-change-{}", cmd.id), tr("settingsExt.shortcutChange"), p).on_click(cx.listener(
                        move |this, _, window, cx| {
                            this.start_shortcut_recording(cmd.id, window, cx);
                        },
                    )),
                );
                if !bindings.is_empty() {
                    right = right.child(
                        small_icon_action(
                            format!("sc-clear-{}", cmd.id),
                            fill("settingsExt.shortcutRemoveAria", &[("label", cmd.name())]),
                            tr("settingsExt.shortcutRemoveTitle"),
                            ic::CLOSE,
                            p.danger,
                            p,
                        )
                        .on_click(cx.listener(move |this, _, window, cx| {
                            this.cancel_shortcut_recording();
                            let next = clear_binding(&this.hotkey_map(), cmd.id);
                            this.save_hotkey_map(&next, window, cx);
                        })),
                    );
                }
                if customised {
                    right = right.child(
                        small_icon_action(
                            format!("sc-reset-{}", cmd.id),
                            fill("settingsExt.shortcutResetAria", &[("label", cmd.name())]),
                            tr("settingsExt.shortcutResetTitle"),
                            ic::REFRESH_CW,
                            p.fg_accent,
                            p,
                        )
                        .on_click(cx.listener(move |this, _, window, cx| {
                            this.cancel_shortcut_recording();
                            let next = reset_binding(&this.hotkey_map(), cmd.id);
                            this.save_hotkey_map(&next, window, cx);
                        })),
                    );
                }
            }
        }

        let row_bg = if recording { p.accent_soft } else { rgba(0) };
        div()
            .id(SharedString::from(format!("sc-row-{}", cmd.id)))
            .observe()
            .debug_selector(move || format!("sc-row-{}", cmd.id))
            .w_full()
            .px(css(12.0))
            .py(css(9.0))
            .bg(row_bg)
            .when(!is_last, |d| d.border_b_1().border_color(p.border_subtle))
            .when(!recording, |d| d.hover(move |s| s.bg(p.bg_surface_2)))
            .flex()
            .flex_row()
            .items_center()
            .justify_between()
            .gap(css(14.0))
            .child(left)
            .child(right)
            .into_any_element()
    }
}

fn contextual_row(item: &ContextualShortcut, is_last: bool, p: UiPalette) -> Div {
    let mut chips = div().flex_none().flex().flex_row().flex_wrap().items_center().justify_end().gap(css(4.0));
    for key in item.keys {
        chips = chips.child(keycap_chip(format_binding(key), false, false, p));
    }
    chips = chips.child(
        div()
            .pl(css(4.0))
            .text_size(css(10.0))
            .font_weight(FontWeight::MEDIUM)
            .text_color(p.fg_subtle)
            .child(tr("native.hkBuiltIn")),
    );

    div()
        .w_full()
        .px(css(12.0))
        .py(css(8.5))
        .when(!is_last, |d| d.border_b_1().border_color(p.border_subtle))
        .hover(move |s| s.bg(p.bg_surface_2))
        .flex()
        .flex_row()
        .items_center()
        .justify_between()
        .gap(css(14.0))
        .child(
            div()
                .flex_1()
                .min_w_0()
                .flex()
                .flex_col()
                .gap(px(2.0))
                .child(div().text_size(css(12.0)).font_weight(FontWeight::MEDIUM).text_color(p.fg_primary).child(t(item.label)))
                .child(div().text_size(css(10.5)).text_color(p.fg_muted).child(t(item.description))),
        )
        .child(chips)
}

#[cfg(test)]
mod tests {
    use crate::commands::shortcut_label;
    use crate::hotkeys::COMMANDS;

    #[test]
    fn every_listed_command_has_keys() {
        for cmd in COMMANDS {
            assert!(shortcut_label(cmd.id).is_some(), "{}", cmd.id);
        }
    }
}
