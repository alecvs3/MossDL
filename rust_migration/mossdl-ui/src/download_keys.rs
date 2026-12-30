//! Keys in the download list. As in Explorer's tree, Left and Right fold packages.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;

use crate::download_menu::RowAction;
use crate::downloads_view::Entry;
use crate::shell_view::MossdlAppView;
use crate::task_status::file_path;

/// A row the keys can stop on. An open or closed package stands for all its parts.
pub(crate) enum Stop {
    Task { id: String, part: bool },
    Package { key: String, ids: Vec<String>, expanded: bool },
}

impl Stop {
    fn is_package(&self) -> bool {
        matches!(self, Self::Package { .. })
    }

    pub(crate) fn holds(&self, wanted: &String) -> bool {
        match self {
            Self::Task { id, .. } => id == wanted,
            Self::Package { ids, .. } => ids.contains(wanted),
        }
    }

    /// The download that gets the focus; the far end of a package when a selection grows over it.
    fn anchor(&self, from_below: bool) -> Option<&String> {
        match self {
            Self::Task { id, .. } => Some(id),
            Self::Package { ids, .. } if from_below => ids.first(),
            Self::Package { ids, .. } => ids.last(),
        }
    }
}

impl MossdlAppView {
    /// Arrow keys, Enter and Space in the list; `file_keys.rs` has the others. Returns whether the key was used.
    pub(crate) fn press_list_key(&mut self, key: &Keystroke, window: &mut Window, cx: &mut Context<Self>) -> bool {
        if self.downloads_ui.rename.is_some() {
            if key.key == "escape" {
                self.downloads_ui.rename = None;
                self.refocus_root(window, cx);
                cx.notify();
            }
            return true;
        }
        let mods = key.modifiers;
        let model = &self.model;
        let busy = model.has_open_modal() || model.search_focused || model.context_menu_open || model.menu_open.is_some();
        if model.active_page != "downloads" || busy || mods.control || mods.alt || mods.platform {
            return false;
        }
        let key = key.key.as_str();
        if !matches!(key, "up" | "down" | "home" | "end" | "pageup" | "pagedown" | "left" | "right" | "enter" | "space") {
            return false;
        }
        let stops = self.list_stops();
        let current = self.current_stop(&stops);
        if matches!(key, "up" | "down" | "home" | "end" | "pageup" | "pagedown") {
            self.move_row_focus(key, mods.shift, &stops, current, window, cx);
            return true;
        }
        let Some(at) = current else { return false };
        let action = match (&stops[at].1, key) {
            (Stop::Package { key, expanded: false, .. }, "right" | "enter") | (Stop::Package { key, expanded: true, .. }, "left" | "enter") => {
                self.dispatch_with_window(UiAction::TogglePackage(key.clone()), Some(window), cx);
                return true;
            }
            (Stop::Package { .. }, "right") => {
                self.stop_at(&stops, at + 1, cx);
                return true;
            }
            (Stop::Task { part: true, .. }, "left") => {
                if let Some(package) = stops[..at].iter().rposition(|(_, stop)| stop.is_package()) {
                    self.stop_at(&stops, package, cx);
                }
                return true;
            }
            (Stop::Task { id, .. }, "space") => {
                self.dispatch_with_window(UiAction::RowCtrlClick(id.clone()), Some(window), cx);
                return true;
            }
            (Stop::Task { id, .. }, "enter") => {
                let done = self.model.downloads.iter().any(|d| d.id == *id && file_path(d).is_some());
                if done { RowAction::Open } else { RowAction::Details }
            }
            _ => return false,
        };
        let focused: Vec<String> = stops[at].1.anchor(true).cloned().into_iter().collect();
        self.run_row_action(action, &focused, window, cx);
        true
    }

    /// Every row the keys can stop on, with its place in the list.
    pub(crate) fn list_stops(&self) -> Vec<(usize, Stop)> {
        let id_of = |at: usize| self.model.downloads.get(at).map(|d| d.id.clone());
        let stop = |entry| match entry {
            Entry::Task { item, part, .. } => Some(Stop::Task { id: id_of(item)?, part }),
            Entry::Package { key, parts, expanded, .. } => {
                Some(Stop::Package { key, ids: parts.into_iter().filter_map(id_of).collect(), expanded })
            }
            Entry::Group { .. } => None,
        };
        self.download_entries().into_iter().enumerate().filter_map(|(at, entry)| Some((at, stop(entry)?))).collect()
    }

    /// The focus is always on a download. It means the package when that is closed or selected as a whole.
    pub(crate) fn current_stop(&self, stops: &[(usize, Stop)]) -> Option<usize> {
        let selection = &self.model.selection;
        let focused = selection.focused_id.as_ref()?;
        stops.iter().position(|(_, stop)| match stop {
            Stop::Task { id, .. } => id == focused,
            Stop::Package { ids, expanded, .. } => {
                ids.contains(focused) && (!expanded || ids.iter().all(|id| selection.selected_ids.contains(id)))
            }
        })
    }

    /// The line the keys are on: [`Self::current_stop`] without collecting the stops, for every drawing.
    pub(crate) fn current_entry(&self, entries: &[Entry]) -> Option<usize> {
        let selection = &self.model.selection;
        let focused = selection.focused_id.as_ref()?;
        let id_of = |at: &usize| self.model.downloads.get(*at).map(|d| &d.id);
        entries.iter().position(|entry| match entry {
            Entry::Task { item, .. } => id_of(item) == Some(focused),
            Entry::Package { parts, expanded, .. } => {
                parts.iter().any(|part| id_of(part) == Some(focused))
                    && (!expanded || parts.iter().filter_map(id_of).all(|id| selection.selected_ids.contains(id)))
            }
            Entry::Group { .. } => false,
        })
    }

    fn move_row_focus(
        &mut self,
        key: &str,
        extend: bool,
        stops: &[(usize, Stop)],
        current: Option<usize>,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        const PAGE: usize = 10;
        let Some(last) = stops.len().checked_sub(1) else { return };
        let up = matches!(key, "up" | "pageup" | "home");
        let mut next = match (key, current) {
            ("home", _) => 0,
            ("end", _) => last,
            (_, None) => if up { last } else { 0 },
            ("up", Some(at)) => at.saturating_sub(1),
            ("pageup", Some(at)) => at.saturating_sub(PAGE),
            ("pagedown", Some(at)) => (at + PAGE).min(last),
            (_, Some(at)) => (at + 1).min(last),
        };
        if !extend {
            return self.stop_at(stops, next, cx);
        }
        // An open package is selected through its parts, so a growing selection passes over its own row.
        if matches!(stops[next].1, Stop::Package { expanded: true, .. }) {
            next = if up { next.saturating_sub(1) } else { (next + 1).min(last) };
        }
        let Some(id) = stops[next].1.anchor(up).cloned() else { return };
        self.dispatch_with_window(UiAction::RowShiftClick(id), Some(window), cx);
        self.downloads_ui.scroll.scroll_to_item(stops[next].0, ScrollStrategy::Nearest);
        cx.notify();
    }

    fn stop_at(&mut self, stops: &[(usize, Stop)], at: usize, cx: &mut Context<Self>) {
        let Some((entry, stop)) = stops.get(at) else { return };
        let Some(first) = stop.anchor(true).cloned() else { return };
        let selection = &mut self.model.selection;
        selection.selected_ids.clear();
        if let Stop::Package { ids, .. } = stop {
            selection.selected_ids.extend(ids.iter().cloned());
        }
        selection.focused_id = Some(first.clone());
        selection.anchor_id = Some(first.clone());
        if self.model.details_sheet_id.is_some() {
            // Details describe one download, not a package.
            self.model.details_sheet_id = (!stop.is_package()).then_some(first);
        }
        self.downloads_ui.scroll.scroll_to_item(*entry, ScrollStrategy::Nearest);
        cx.notify();
    }
}
