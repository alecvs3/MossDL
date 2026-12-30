//! Standard desktop selection machine mirroring `src/lib/rangeSelection.ts`.
//!
//! Enforces `AGENTS.md` Rule #1: standard `selected_ids`, `focused_id`,
//! `anchor_id` desktop semantics (no ad-hoc `isHighlighted` flags).

use std::collections::HashSet;

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct SelectionMachine {
    pub selected_ids: Vec<String>,
    pub focused_id: Option<String>,
    pub anchor_id: Option<String>,
}

impl SelectionMachine {
    pub fn select_range(order: &[String], anchor: &str, focus: &str) -> Vec<String> {
        let start = order.iter().position(|id| id == anchor);
        let end = order.iter().position(|id| id == focus);
        match (start, end) {
            (Some(s), Some(e)) => {
                let (from, to) = if s <= e { (s, e) } else { (e, s) };
                order[from..=to].to_vec()
            }
            (None, Some(_)) => vec![focus.to_string()],
            _ => Vec::new(),
        }
    }

    pub fn toggle_selection(selected: &[String], id: &str) -> Vec<String> {
        if selected.iter().any(|x| x == id) {
            selected.iter().filter(|x| x.as_str() != id).cloned().collect()
        } else {
            let mut next = selected.to_vec();
            next.push(id.to_string());
            next
        }
    }

    pub fn prune(&mut self, available_order: &[String]) {
        let available: HashSet<&str> = available_order.iter().map(String::as_str).collect();
        self.selected_ids.retain(|id| available.contains(id.as_str()));
        if let Some(ref f) = self.focused_id {
            if !available.contains(f.as_str()) {
                self.focused_id = None;
            }
        }
        if let Some(ref a) = self.anchor_id {
            if !available.contains(a.as_str()) {
                self.anchor_id = None;
            }
        }
    }

    /// Plain click: clears multi-selection and focuses the row; clicking the
    /// already-focused single row signals `true` (open details sheet).
    pub fn click(&mut self, id: &str) -> bool {
        self.anchor_id = Some(id.to_string());
        if !self.selected_ids.is_empty() {
            self.selected_ids.clear();
            self.focused_id = Some(id.to_string());
            return false;
        }
        if self.focused_id.as_deref() == Some(id) {
            true
        } else {
            self.focused_id = Some(id.to_string());
            false
        }
    }

    /// Ctrl+Click: toggles membership in `selected_ids` without clearing others.
    pub fn ctrl_click(&mut self, id: &str) {
        self.selected_ids = Self::toggle_selection(&self.selected_ids, id);
        self.focused_id = Some(id.to_string());
        self.anchor_id = Some(id.to_string());
    }

    /// Shift+Click: selects contiguous range `[anchor..=id]` in visual order.
    pub fn shift_click(&mut self, id: &str, visual_order: &[String]) {
        let anchor = self
            .anchor_id
            .clone()
            .or_else(|| self.focused_id.clone())
            .unwrap_or_else(|| id.to_string());
        self.selected_ids = Self::select_range(visual_order, &anchor, id);
        self.focused_id = Some(id.to_string());
        self.anchor_id = Some(anchor);
    }

    pub fn select_all(&mut self, visual_order: &[String]) {
        self.selected_ids = visual_order.to_vec();
    }

    pub fn clear(&mut self) {
        self.selected_ids.clear();
    }

    /// Active targets: explicit multi-selection wins, else focused row if present.
    pub fn resolve_target_ids(&self, available_ids: &[String]) -> Vec<String> {
        let present: HashSet<&str> = available_ids.iter().map(String::as_str).collect();
        let valid_sel: Vec<String> = self
            .selected_ids
            .iter()
            .filter(|id| present.contains(id.as_str()))
            .cloned()
            .collect();
        if !valid_sel.is_empty() {
            return valid_sel;
        }
        if let Some(ref f) = self.focused_id {
            if present.contains(f.as_str()) {
                return vec![f.clone()];
            }
        }
        Vec::new()
    }
}
