//! The menu for a right click on empty space. Rows and headers bring their own. Same entries as `desktopMenu.ts`.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;

use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{menu_panel, menu_row, menu_separator};

/// (command, label, icon). `None` is a line between groups.
type Entry = Option<(&'static str, String, &'static str)>;

impl MossdlAppView {
    /// Runs after the rows, so a click that one of them took has its menu open by now.
    pub(crate) fn right_click_page(&mut self, event: &MouseDownEvent, window: &Window, cx: &mut Context<Self>) {
        let taken = self.model.context_menu_open
            || self.pages_ui.history.menu.is_some()
            || self.explore_ui.menu.is_some()
            || self.routes_ui.menu.is_some()
            || self.columns_ui.menu.is_some()
            || self.is_typing_in_input(window, cx);
        self.page_menu = (!taken).then_some(event.position);
        cx.notify();
    }

    fn page_menu_entries(&self) -> Vec<Entry> {
        let page = self.model.active_page.as_str();
        let go = |command, name| Some((command, fill("native.goTo", &[("page", t(name))]), if command == "go-explore" { ic::GLOBE } else { ic::DOWNLOAD }));
        let mut entries = vec![
            Some(("add-url", t("nav.addDownload").into(), ic::PLUS)),
            Some(("add-clipboard", t("native.hkClipboard").into(), ic::CLIPBOARD_LIST)),
            Some(("open-folder", t("nav.tray.openFolder").into(), ic::FOLDER)),
            None,
        ];
        if page != "downloads" {
            entries.push(go("go-downloads", "nav.downloads"));
        }
        if page != "explore" {
            entries.push(go("go-explore", "nav.explore"));
        }
        if matches!(page, "downloads" | "history") {
            entries.extend([None, Some(("select-all", t("downloads.actions.selectAll").into(), ic::CHECK_SQUARE))]);
        }
        if page == "downloads" && self.model.downloads.iter().any(|d| d.normalized_status() == "completed") {
            entries.extend([None, Some(("clear-finished", format!("{}…", t("native.hkClearFinished")), ic::CLEAR_DONE))]);
        }
        entries
    }

    pub(crate) fn render_page_menu(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let position = self.page_menu?;
        let mut panel = menu_panel(p)
            .id("page-menu")
            .observe()
            .debug_selector(|| "page-menu".into())
            .role(Role::Menu)
            .aria_label(t("shellExt.pageActions"))
            .min_w(rems(14.0))
            .occlude()
            .on_mouse_down_out(cx.listener(|this, _, _, cx| {
                this.page_menu = None;
                cx.notify();
            }));
        for entry in self.page_menu_entries() {
            let Some((command, label, glyph)) = entry else {
                panel = panel.child(menu_separator(p));
                continue;
            };
            let mut row = menu_row(&format!("page-{command}"), Some(glyph), false, label, self.shortcut_label(command), true, p);
            if command == "clear-finished" {
                row = row.text_color(p.danger);
            }
            panel = panel.child(row.on_click(cx.listener(move |this, _, window, cx| {
                this.page_menu = None;
                this.refocus_root(window, cx);
                match command {
                    "open-folder" => this.open_save_folder(cx),
                    "select-all" if this.model.active_page == "downloads" => {
                        this.dispatch_with_window(UiAction::SelectAll, Some(window), cx);
                    }
                    command => this.run_command(command, window, cx),
                }
            })));
        }
        Some(deferred(anchored().position(position).snap_to_window_with_margin(px(8.0)).child(panel)).with_priority(4))
    }
}
