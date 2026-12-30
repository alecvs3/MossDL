//! Keys for the files in the Downloads list, as in Explorer: rename, copy, show, retry and so on.
//! The keys themselves are in `hotkeys.rs`, where they can be changed.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;

use crate::clipboard::copy_text;
use crate::download_keys::Stop;
use crate::download_menu::RowAction;
use crate::i18n::t;
use crate::shell_view::MossdlAppView;
use crate::task_status::file_path;

/// The command whose key does the same as a line of the right-click menu.
pub(crate) fn command_of(action: RowAction) -> Option<&'static str> {
    Some(match action {
        RowAction::Rename => "file-rename",
        RowAction::OpenWith => "file-open-with",
        RowAction::Folder => "file-reveal",
        RowAction::Details => "file-details",
        RowAction::Copy => "file-copy",
        RowAction::CopyPath => "file-copy-path",
        RowAction::Pause => "file-pause",
        RowAction::Resume => "file-resume",
        RowAction::Retry => "file-retry",
        RowAction::Top => "file-top",
        RowAction::MoveTo => "file-move",
        RowAction::Remove => "delete",
        _ => return None,
    })
}

/// How much of a name is marked when it is edited: all but the extension, so typing keeps that.
pub(crate) fn stem_length(name: &str) -> usize {
    name.rfind('.').filter(|at| *at > 0).unwrap_or(name.len())
}

impl MossdlAppView {
    /// Runs a `file-` command on what is selected, or else on the row with the focus.
    pub(crate) fn file_command(&mut self, command: &str, window: &mut Window, cx: &mut Context<Self>) {
        match self.model.active_page.as_str() {
            "downloads" => {}
            "history" => return self.history_file_command(command, cx),
            _ => return,
        }
        let (ids, package) = self.file_targets();
        if ids.is_empty() {
            return;
        }
        let action = match command {
            "file-rename" => return self.rename_target(&ids, window, cx),
            "file-menu" => {
                let at = self.menu_place(&ids, window);
                return self.open_row_menu(ids, package, at, window, cx);
            }
            "file-open-with" => RowAction::OpenWith,
            "file-reveal" => RowAction::Folder,
            "file-details" => RowAction::Details,
            "file-copy" => RowAction::Copy,
            "file-copy-path" => RowAction::CopyPath,
            "file-pause" => RowAction::Pause,
            "file-resume" => RowAction::Resume,
            "file-retry" => RowAction::Retry,
            "file-top" => RowAction::Top,
            "file-move" => RowAction::MoveTo,
            other => return self.push_toast(format!("Unknown command: {other}")),
        };
        self.run_row_action(action, &ids, window, cx);
    }

    /// The downloads a key acts on, in the order of the list, and whether they are one package.
    fn file_targets(&self) -> (Vec<String>, bool) {
        let stops = self.list_stops();
        let chosen = &self.model.selection.selected_ids;
        if let Some(Stop::Package { ids, .. }) = self.current_stop(&stops).map(|at| &stops[at].1) {
            if chosen.is_empty() || (chosen.len() == ids.len() && ids.iter().all(|id| chosen.contains(id))) {
                return (ids.clone(), true);
            }
        }
        let listed: Vec<String> = self.model.downloads.iter().map(|d| d.id.clone()).collect();
        let wanted = self.model.selection.resolve_target_ids(&listed);
        (listed.into_iter().filter(|id| wanted.contains(id)).collect(), false)
    }

    /// Edits the name of the row with the focus, or else of the first one. A closed package opens for that.
    fn rename_target(&mut self, ids: &[String], window: &mut Window, cx: &mut Context<Self>) {
        let focused = self.model.selection.focused_id.clone().filter(|id| ids.contains(id));
        let Some(id) = focused.or_else(|| ids.first().cloned()) else { return };
        let closed = self.list_stops().into_iter().find_map(|(_, stop)| match stop {
            Stop::Package { key, ids, expanded: false } if ids.contains(&id) => Some(key),
            _ => None,
        });
        if let Some(key) = closed {
            self.dispatch_with_window(UiAction::TogglePackage(key), Some(window), cx);
        }
        // In a folded group there is no row to type in.
        if !self.list_stops().iter().any(|(_, stop)| matches!(stop, Stop::Task { id: listed, .. } if *listed == id)) {
            return;
        }
        self.model.selection.focused_id = Some(id.clone());
        self.scroll_to_download(&id);
        self.run_row_action(RowAction::Rename, &[id], window, cx);
    }

    /// Where the menu opens for the keyboard: at the name in the row.
    fn menu_place(&self, ids: &[String], window: &Window) -> Point<Pixels> {
        let entries = self.download_entries();
        let at = self.current_entry(&entries).or_else(|| {
            let first = ids.first()?;
            self.list_stops().into_iter().find(|(_, stop)| stop.holds(first)).map(|(at, _)| at)
        });
        let rem = window.rem_size();
        let above = entries.iter().take(at.unwrap_or(0)).fold(px(0.0), |sum, entry| sum + rem * self.entry_height(entry));
        let list = self.downloads_ui.scroll.base_handle();
        let (bounds, y) = (list.bounds(), list.bounds().top() + above + list.offset().y + rem * 1.5);
        point(bounds.left() + rem * 5.0, y.clamp(bounds.top(), bounds.bottom()))
    }

    /// The path of each finished file; of the others, the folder they are saved in.
    pub(crate) fn copy_paths(&mut self, ids: &[String], cx: &mut Context<Self>) {
        let chosen = self.model.downloads.iter().filter(|d| ids.contains(&d.id));
        let paths: Vec<String> = chosen.map(|d| file_path(d).unwrap_or_else(|| d.destination.clone())).filter(|path| !path.is_empty()).collect();
        if paths.is_empty() {
            return self.push_toast(t("native.noFinishedFile"));
        }
        copy_text(paths.join("\n"), cx);
        self.push_toast(t("common.copied"));
    }

    fn history_file_command(&mut self, command: &str, cx: &mut Context<Self>) {
        let ids = self.pages_ui.history.selection.selected_ids.clone();
        let Some(first) = ids.first() else { return };
        match command {
            "file-copy" => self.copy_history_links(&ids, cx),
            "file-retry" => self.retry_history(&ids, cx),
            "file-reveal" => self.open_from_history(first, true, cx),
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::stem_length;

    #[test]
    fn the_extension_is_not_marked() {
        for (name, marked) in [("film.mkv", "film"), ("a.part1.rar", "a.part1"), (".profile", ".profile"), ("README", "README"), ("тест.zip", "тест")] {
            assert_eq!(&name[..stem_length(name)], marked);
        }
    }
}
