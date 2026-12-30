//! Keys of the Explore list, as in useExploreKeys.ts: arrows, Home, End and Page keys move; Left and
//! Right close and open; Space ticks (Shift extends); Enter downloads or follows; Ctrl+A, Ctrl+D,
//! Ctrl+C, Delete, * and Shift+F10 act on rows; letters jump to a name.

use gpui_kit::*;

use crate::explore_checks::{remove_targets, Check};
use crate::explore_download::How;
use crate::explore_menu::Item;
use crate::explore_node::*;
use crate::explore_state::now_ms;
use crate::shell_view::MossdlAppView;

const PAGE: usize = 12;
const TYPING_MS: f64 = 700.0;

impl MossdlAppView {
    pub(crate) fn on_explore_key(&mut self, event: &KeyDownEvent, window: &mut Window, cx: &mut Context<Self>) {
        if self.explore_key(event, window, cx) {
            cx.stop_propagation();
            cx.notify();
        }
    }

    /// Returns whether the page used the key; the rest are the app's own shortcuts.
    fn explore_key(&mut self, event: &KeyDownEvent, window: &mut Window, cx: &mut Context<Self>) -> bool {
        if self.page_window_key(&event.keystroke.key, cx) || self.stream_key(&event.keystroke.key, cx) {
            return true;
        }
        let mods = event.keystroke.modifiers;
        let ctrl = mods.control || mods.platform;
        let key = event.keystroke.key.as_str();
        if self.handle_column_grip_key(&event.keystroke, cx) {
            return true;
        }
        if key == "escape" && self.columns_ui.cancel_interactions() {
            return true;
        }
        if !self.model.modal_stack.is_empty() || self.model.wizard_visible || self.model.menu_open.is_some() {
            return false;
        }
        if self.explore_ui.menu.is_some() {
            return self.menu_key(key, window, cx);
        }
        let is_search = crate::hotkeys::command_for_keystroke(&event.keystroke, &self.hotkey_map()) == Some("search");
        let Some(inputs) = &self.explore_ui.inputs else { return false };
        let typing = inputs.typing(window, cx);
        let to_input = if key == "l" && ctrl && !mods.shift {
            Some(inputs.address.clone())
        } else if is_search && (!typing || crate::hotkeys::allowed_while_typing("search", &event.keystroke)) {
            Some(inputs.query.clone())
        } else {
            None
        };
        if let Some(input) = to_input {
            input.update(cx, |state, cx| {
                state.focus(window, cx);
                state.select_all(window, cx);
            });
            return true;
        }
        if inputs.typing(window, cx) {
            let searching = inputs.query.focus_handle(cx).is_focused(window);
            match key {
                "escape" if self.explore_ui.auth_open => {
                    self.explore_ui.auth_open = false;
                    self.focus_explore_list(window, cx);
                }
                "escape" if searching && !self.explore_ui.view.query.is_empty() => {
                    self.explore_ui.set_query(String::new());
                    self.explore_ui.sync_query();
                }
                "escape" => self.focus_explore_list(window, cx),
                "down" if searching => {
                    self.explore_update();
                    self.focus_explore_list(window, cx);
                    self.go_to_row(0, false);
                }
                _ => return false,
            }
            return true;
        }
        if mods.alt {
            return false;
        }
        self.explore_update();
        self.list_key(key, event.keystroke.key_char.as_deref(), ctrl, mods.shift, cx)
    }

    fn list_key(&mut self, key: &str, typed: Option<&str>, ctrl: bool, shift: bool, cx: &mut Context<Self>) -> bool {
        let ui = &mut self.explore_ui;
        if key == "escape" && (ui.verify_open || ui.auth_open || ui.group_menu) {
            (ui.verify_open, ui.auth_open, ui.group_menu) = (false, false, false);
            return true;
        }
        let rows = ui.listing.rows.clone();
        let at = ui.selection.focused_id.as_deref().and_then(|id| ui.listing.position(id));
        match key {
            "escape" => self.explore_ui.clear_selection(),
            "d" if ctrl => self.explore_ui.clear_selection(),
            "a" if ctrl => {
                let all: Vec<_> = rows.iter().map(|r| r.node.clone()).collect();
                self.explore_ui.set_checked(&all, true);
            }
            "delete" | "backspace" => {
                // On a row outside the selection, only that row goes.
                let own = at.map(|at| rows[at].node.clone()).filter(|n| !ui.selection.selected_ids.contains(&n.id));
                let picked = own.map_or_else(|| remove_targets(&rows, &ui.selected()), |n| vec![n]);
                self.explore_remove(picked, cx);
            }
            _ if ctrl && key != "c" => return false,
            _ if rows.is_empty() => return !ctrl && matches!(key, "enter" | "space" | "up" | "down"),
            "down" => self.go_to_row(at.map_or(0, |at| at + 1), shift),
            "up" => self.go_to_row(at.map_or(0, |at| at.saturating_sub(1)), shift),
            "home" => self.go_to_row(0, shift),
            "end" => self.go_to_row(rows.len() - 1, shift),
            "pagedown" => self.go_to_row(at.map_or(0, |at| at + PAGE), shift),
            "pageup" => self.go_to_row(at.map_or(0, |at| at.saturating_sub(PAGE)), shift),
            _ => return self.row_key(key, typed, ctrl, shift, at, cx),
        }
        true
    }

    fn row_key(&mut self, key: &str, typed: Option<&str>, ctrl: bool, shift: bool, at: Option<usize>, cx: &mut Context<Self>) -> bool {
        let rows = self.explore_ui.listing.rows.clone();
        let Some(at) = at else {
            if matches!(key, "enter" | "space") {
                self.go_to_row(0, false);
                return true;
            }
            return self.jump_to_name(typed, 0);
        };
        let (row, n) = (&rows[at], &rows[at].node);
        let chosen = self.explore_ui.listing.chosen();
        let own = std::slice::from_ref(n);
        match key {
            "f10" if shift => self.menu_at_row(at),
            "menu" | "contextmenu" => self.menu_at_row(at),
            "right" if row.open => self.go_to_row(at + 1, false),
            "right" if !n.children.is_empty() => self.explore_ui.set_open(own, true),
            "right" => {}
            "left" if row.open => self.explore_ui.set_open(own, false),
            "left" => {
                if let Some(parent) = row.parent.as_deref().and_then(|id| self.explore_ui.listing.position(id)) {
                    self.go_to_row(parent, false);
                }
            }
            "space" => {
                let on = self.explore_ui.listing.info[at].summary.check != Check::On;
                self.explore_ui.set_checked(own, on);
                self.explore_ui.selection.anchor_id = Some(n.id.clone());
            }
            "enter" if chosen.len() > 1 && chosen.iter().any(|c| c.id == n.id) => {
                self.explore_download(chosen, How { links_too: true, ..Default::default() }, cx);
            }
            // Enter on a heading opens it; it never downloads everything inside.
            "enter" if n.is_header() || matches!(n.kind_of_row, NodeType::Group | NodeType::Folder) => self.explore_ui.set_open(own, !row.open),
            "enter" => self.explore_primary(n, cx),
            "c" if ctrl => {
                let from = if chosen.is_empty() { own.to_vec() } else { chosen };
                let urls: Vec<String> = from.iter().map(|n| n.url.clone()).filter(|u| !u.is_empty()).collect();
                let what = if urls.len() > 1 { "native.copiedAddresses" } else { "native.copiedAddress" };
                self.explore_copy(urls, what, cx);
            }
            _ if typed == Some("*") => self.explore_ui.set_all_open(n, true),
            _ => return self.jump_to_name(typed, at),
        }
        true
    }

    pub(crate) fn go_to_row(&mut self, to: usize, extend: bool) {
        let rows = self.explore_ui.listing.rows.clone();
        let Some(row) = rows.get(to.min(rows.len().saturating_sub(1))) else { return };
        let id = row.node.id.clone();
        if extend && self.explore_ui.selection.anchor_id.is_some() {
            let span = self.explore_ui.span_to(&id);
            self.explore_ui.set_checked(&span, true);
            self.explore_ui.selection.focused_id = Some(id.clone());
        } else {
            self.explore_ui.focus_row(&id);
        }
        self.explore_scroll_to(&id);
    }

    fn jump_to_name(&mut self, typed: Option<&str>, at: usize) -> bool {
        let Some(typed) = typed.filter(|t| t.chars().count() == 1 && !t.trim().is_empty()) else { return false };
        let (before, when) = std::mem::take(&mut self.explore_ui.typed);
        let text = if now_ms() - when < TYPING_MS { before + &typed.to_lowercase() } else { typed.to_lowercase() };
        let rows = self.explore_ui.listing.rows.clone();
        let from = at + usize::from(text.chars().count() == 1);
        let fits = |i: &usize| rows[*i].node.label.trim_start_matches(['“', '"']).to_lowercase().starts_with(&text);
        let hit = (0..rows.len()).map(|i| (i + from) % rows.len()).find(fits);
        self.explore_ui.typed = (text, now_ms());
        if let Some(hit) = hit {
            self.go_to_row(hit, false);
        }
        true
    }

    fn menu_at_row(&mut self, at: usize) {
        let n = self.explore_ui.listing.rows[at].node.clone();
        let list = self.explore_ui.scroll.base_handle().clone();
        let above = self.explore_ui.row_heights.iter().take(at + 1).fold(px(0.0), |sum, row| sum + row.height);
        let (bounds, y) = (list.bounds(), list.bounds().top() + above + list.offset().y);
        self.open_explore_menu(&n, point(bounds.left() + px(60.0), y.clamp(bounds.top(), bounds.bottom())));
    }

    fn menu_key(&mut self, key: &str, window: &mut Window, cx: &mut Context<Self>) -> bool {
        let Some(menu) = &mut self.explore_ui.menu else { return false };
        let usable: Vec<usize> = (0..menu.items.len()).filter(|i| matches!(menu.items[*i], Item::Entry { act: Some(_), .. })).collect();
        let now = menu.current.and_then(|c| usable.iter().position(|i| *i == c));
        let step = |to: usize| usable.get(to % usable.len().max(1)).copied();
        match key {
            "escape" => self.explore_ui.menu = None,
            "down" => menu.current = step(now.map_or(0, |n| n + 1)),
            "up" => menu.current = step(now.unwrap_or(0) + usable.len().saturating_sub(1)),
            "home" => menu.current = step(0),
            "end" => menu.current = usable.last().copied(),
            "enter" | "space" => {
                if let Some(Item::Entry { act: Some(act), .. }) = menu.current.map(|c| &menu.items[c]) {
                    let act = act.clone();
                    self.run_explore_act(act, window, cx);
                }
            }
            _ => {}
        }
        true
    }
}
