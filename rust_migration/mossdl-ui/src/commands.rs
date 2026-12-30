//! App-wide commands. Menus and shortcuts both run these, so every menu and dialog
//! always reflects the user's real live key bindings.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::downloads::{can_perform_transfer_action, TransferAction};
use serde_json::{json, Value};

use crate::add_actions::ADD_DIALOG;
use crate::hotkeys::{
    command_for_keystroke, parse_hotkey_map, primary_menu_label, HotkeyMap,
};
use crate::shell_view::MossdlAppView;

const DOCUMENTATION: &str = "https://github.com/alecvs3/MossDL#readme";
const REPORT_BUG: &str = "https://github.com/alecvs3/MossDL/issues/new?template=bug_report.yml&version=";

/// The command for a key press using default bindings (used by tests and callers without app state).
pub fn command_for(keystroke: &Keystroke) -> Option<&'static str> {
    command_for_keystroke(keystroke, &HotkeyMap::new())
}

/// The default first shortcut of a command as people read it, e.g. `"Ctrl+Shift+P"`.
pub fn shortcut_label(command: &str) -> Option<String> {
    primary_menu_label(command, &HotkeyMap::new())
}

impl MossdlAppView {
    /// Active customized hotkey overrides parsed from `general.hotkeys`.
    pub(crate) fn hotkey_map(&self) -> HotkeyMap {
        let raw = self.model.settings.get_str("general", "hotkeys").unwrap_or_default();
        parse_hotkey_map(raw)
    }

    /// Primary shortcut label for `command` respecting the user's current bindings.
    pub(crate) fn shortcut_label(&self, command: &str) -> Option<String> {
        primary_menu_label(command, &self.hotkey_map())
    }

    /// Whether any download accepts `action`, so "Pause all" is grey when nothing is running.
    pub(crate) fn any_accepts(&self, action: TransferAction) -> bool {
        self.model.downloads.iter().any(|d| can_perform_transfer_action(d.normalized_status(), action))
    }

    pub(crate) fn run_command(&mut self, command: &str, window: &mut Window, cx: &mut Context<Self>) {
        self.model.menu_open = None;
        if self.history_command(command, window, cx) {
            return;
        }
        if let Some(page) = command.strip_prefix("go-") {
            self.dispatch_with_window(UiAction::Navigate(page.into()), Some(window), cx);
            return;
        }
        if command.starts_with("file-") {
            self.file_command(command, window, cx);
            return cx.notify();
        }
        match command {
            "add-url" => self.open_dialog(ADD_DIALOG, window, cx),
            "add-clipboard" => self.add_from_clipboard(window, cx),
            "shortcuts" => self.open_dialog("Keyboard Shortcuts", window, cx),
            "about" => self.open_dialog("About MossDL", window, cx),
            "clear-finished" => {
                self.dispatch_with_window(UiAction::ClickToolbar("clear".into()), Some(window), cx);
            }
            "pause-all" => self.command("tasks_pause_all", json!({}), "", cx),
            "resume-all" => self.command("tasks_resume_all", json!({}), "", cx),
            "select-all" => {
                self.dispatch_with_window(UiAction::SelectAll, Some(window), cx);
            }
            "delete" => {
                self.dispatch_with_window(UiAction::PressDelete, Some(window), cx);
            }
            "search" => self.focus_page_search(window, cx),
            "zoom-in" => {
                self.dispatch_with_window(UiAction::ZoomStep(10), Some(window), cx);
            }
            "zoom-out" => {
                self.dispatch_with_window(UiAction::ZoomStep(-10), Some(window), cx);
            }
            "zoom-reset" => {
                self.dispatch_with_window(UiAction::ZoomReset, Some(window), cx);
            }
            "toggle-theme" => {
                // From what is drawn, so that "like Windows" changes too.
                let next = if self.look.theme == "daylight" { "midnight" } else { "daylight" };
                self.dispatch_with_window(UiAction::SetTheme(next.into()), Some(window), cx);
            }
            "clipboard-watcher" => {
                let on = self.model.settings.get_bool("general", "clipboardWatcher").unwrap_or(false);
                let set = UiAction::SetSetting {
                    section: "general".into(),
                    key: "clipboardWatcher".into(),
                    value: Value::Bool(!on),
                };
                self.dispatch_with_window(set, Some(window), cx);
            }
            "diagnostics" => {
                self.dispatch_with_window(UiAction::Navigate("settings".into()), Some(window), cx);
            }
            "whats-new" => self.open_whats_new(cx),
            "toggle-logs" => self.toggle_logs(window, cx),
            "tutorial" => self.start_tour(crate::tour::TourId::Quickstart, cx),
            "advanced-tour" => self.start_tour(crate::tour::TourId::Advanced, cx),
            "documentation" => crate::opener::browse(DOCUMENTATION, cx),
            "report-bug" => crate::opener::browse(&format!("{REPORT_BUG}{}", env!("CARGO_PKG_VERSION")), cx),
            "escape" => {
                if std::mem::take(&mut self.dock_open) {
                    cx.notify();
                    return;
                }
                if self.page_menu.take().is_some() {
                    cx.notify();
                    return;
                }
                if self.columns_ui.cancel_interactions() {
                    cx.notify();
                    return;
                }
                // An open list closes before the window under it.
                if self.add_ui.media.menu.take().is_some() {
                    cx.notify();
                    return;
                }
                if self.settings_ui.menu.take().is_some() {
                    cx.notify();
                    return;
                }
                self.dispatch_with_window(UiAction::PressEscape, Some(window), cx);
                self.refocus_root(window, cx);
            }
            "quit" => cx.quit(),
            other => self.push_toast(format!("Unknown command: {other}")),
        }
        cx.notify();
    }

    fn open_dialog(&mut self, name: &str, window: &mut Window, cx: &mut Context<Self>) {
        if self.model.modal_stack.last().map(String::as_str) != Some(name) {
            self.dispatch_with_window(UiAction::OpenModal(name.into()), Some(window), cx);
        }
    }

    fn focus_page_search(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let input = match self.model.active_page.as_str() {
            "settings" => self.settings_search_input.clone(),
            "explore" => self.explore_ui.inputs.as_ref().map(|i| i.query.clone()),
            "routes" => self.routes_ui.query_input.clone(),
            _ => {
                self.dispatch_with_window(UiAction::FocusSearch, Some(window), cx);
                self.search_input.clone()
            }
        };
        if let Some(input) = input {
            input.update(cx, |state, cx| {
                state.focus(window, cx);
                state.select_all(window, cx);
            });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{command_for, shortcut_label};
    use gpui_kit::Keystroke;

    #[test]
    fn keys_find_their_command() {
        for (press, command) in [
            ("ctrl-n", Some("add-url")),
            ("ctrl-shift-p", Some("pause-all")),
            ("ctrl-=", Some("zoom-in")),
            ("ctrl-shift-+", Some("zoom-in")),
            ("ctrl-5", Some("go-history")),
            ("delete", Some("delete")),
            ("n", None),
            ("ctrl-alt-n", None),
        ] {
            assert_eq!(command_for(&Keystroke::parse(press).unwrap()), command, "{press}");
        }
        let ctrl = if cfg!(target_os = "macos") { "⌘" } else { "Ctrl" };
        assert_eq!(shortcut_label("pause-all"), Some(format!("{ctrl}+Shift+P")));
    }
}
