//! Root headless UI state machine (`AppUiModel`) with strict modal/Escape
//! stack isolation, hotkey gating, and canonical parity state projection.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};

use crate::downloads::{
    compute_toolbar_buttons, project_visible_rows, CanonicalTaskRow, DownloadItem, SortColumn, SortDir,
};
use crate::events::{apply_task_event, EngineEvent};
use crate::selection::SelectionMachine;
use crate::settings::SettingsState;

pub const MIN_ZOOM: i32 = 80;
pub const MAX_ZOOM: i32 = 150;
pub const DEFAULT_ZOOM: i32 = 100;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CanonicalAppState {
    pub active_page: String,
    pub theme: String,
    pub open_modals: Vec<String>,
    pub toolbar_buttons: BTreeMap<String, bool>,
    pub sidebar_badges: BTreeMap<String, usize>,
    pub visible_rows: Vec<CanonicalTaskRow>,
    pub selected_row_count: usize,
    pub history_row_count: usize,
    pub search_focused: bool,
    pub active_element_role: String,
    pub zoom_percent: i32,
    pub wizard_visible: bool,
    pub tour_visible: bool,
    pub details_sheet_open: bool,
    pub context_menu_open: bool,
    pub toasts: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct AppUiModel {
    pub active_page: String,
    pub settings_tab: String,
    pub captchas_tab: String,
    pub routes_tab: String,
    pub theme: String,
    pub zoom_percent: i32,
    pub wizard_visible: bool,
    pub tour_visible: bool,
    pub modal_stack: Vec<String>,
    pub dropdown_open: Option<String>,
    pub menu_open: Option<String>,
    pub context_menu_open: bool,
    pub details_sheet_id: Option<String>,
    pub search_query: String,
    pub search_focused: bool,
    pub sort: Option<(SortColumn, SortDir)>,
    pub downloads: Vec<DownloadItem>,
    pub history_count: usize,
    pub selection: SelectionMachine,
    pub expanded_packages: HashMap<String, bool>,
    pub sidebar_badges: BTreeMap<String, usize>,
    pub toasts: Vec<String>,
    pub settings: SettingsState,
}

impl Default for AppUiModel {
    fn default() -> Self {
        let settings = SettingsState::defaults();
        let theme = settings
            .get_str("appearance", "themeName")
            .unwrap_or("midnight")
            .to_string();
        Self {
            active_page: "downloads".into(),
            settings_tab: "general".into(),
            captchas_tab: "history".into(),
            routes_tab: "connections".into(),
            theme,
            zoom_percent: DEFAULT_ZOOM,
            wizard_visible: false,
            tour_visible: false,
            modal_stack: Vec::new(),
            dropdown_open: None,
            menu_open: None,
            context_menu_open: false,
            details_sheet_id: None,
            search_query: String::new(),
            search_focused: false,
            sort: None,
            downloads: Vec::new(),
            history_count: 0,
            selection: SelectionMachine::default(),
            expanded_packages: HashMap::new(),
            sidebar_badges: BTreeMap::new(),
            toasts: Vec::new(),
            settings,
        }
    }
}

impl AppUiModel {
    pub fn has_open_modal(&self) -> bool {
        self.wizard_visible || !self.modal_stack.is_empty()
    }

    pub fn navigate(&mut self, page_id: &str) {
        self.active_page = page_id.to_string();
        self.menu_open = None;
        self.context_menu_open = false;
        self.search_focused = false;
    }

    pub fn open_modal(&mut self, name: impl Into<String>) {
        self.menu_open = None;
        self.context_menu_open = false;
        self.modal_stack.push(name.into());
    }

    /// Strict nested Escape stack isolation:
    /// dropdown -> context menu -> menu bar -> top modal -> tour -> details sheet -> search focus.
    pub fn press_escape(&mut self) -> &'static str {
        if self.dropdown_open.take().is_some() {
            return "closed_dropdown";
        }
        if self.context_menu_open {
            self.context_menu_open = false;
            return "closed_context_menu";
        }
        if self.menu_open.take().is_some() {
            return "closed_menu";
        }
        if self.modal_stack.pop().is_some() {
            return "closed_modal";
        }
        if self.tour_visible {
            self.tour_visible = false;
            return "closed_tour";
        }
        // The row keeps the focus, so the keys go on from there.
        if self.details_sheet_id.take().is_some() {
            return "closed_sheet";
        }
        if self.search_focused {
            self.search_focused = false;
            return "blurred_search";
        }
        "noop"
    }

    /// Guardrail: Delete hotkey NEVER leaks while a modal is open or search input is focused!
    pub fn press_delete_key(&mut self) -> bool {
        if self.has_open_modal() || self.search_focused {
            return false;
        }
        if self.active_page != "downloads" {
            return false;
        }
        let ids: Vec<String> = self.downloads.iter().map(|d| d.id.clone()).collect();
        let targets = self.selection.resolve_target_ids(&ids);
        if targets.is_empty() {
            return false;
        }
        self.open_modal("Delete downloads");
        true
    }

    pub fn zoom_step(&mut self, delta: i32) {
        self.zoom_percent = (self.zoom_percent + delta).clamp(MIN_ZOOM, MAX_ZOOM);
    }

    pub fn zoom_reset(&mut self) {
        self.zoom_percent = DEFAULT_ZOOM;
    }

    pub fn focus_search(&mut self) {
        if !self.has_open_modal() {
            self.search_focused = true;
        }
    }

    pub fn toggle_sort(&mut self, col: SortColumn) {
        self.sort = match self.sort {
            Some((c, SortDir::Asc)) if c == col => Some((col, SortDir::Desc)),
            _ => Some((col, SortDir::Asc)),
        };
    }

    pub fn set_downloads(&mut self, next: Vec<DownloadItem>) {
        self.downloads = next;
        let ids: Vec<String> = self.downloads.iter().map(|d| d.id.clone()).collect();
        self.selection.prune(&ids);
        if let Some(ref sid) = self.details_sheet_id {
            if !ids.iter().any(|x| x == sid) {
                self.details_sheet_id = None;
            }
        }
    }

    pub fn apply_events(&mut self, events: &[EngineEvent]) {
        for ev in events {
            let tid = ev
                .task_id
                .as_deref()
                .or_else(|| ev.payload.get("task_id").and_then(|v| v.as_str()));
            if let Some(id) = tid {
                if let Some(task) = self.downloads.iter_mut().find(|d| d.id == id) {
                    apply_task_event(task, ev);
                }
            }
        }
    }

    pub fn toggle_package_expanded(&mut self, package_key: &str) -> bool {
        let entry = self.expanded_packages.entry(package_key.to_string()).or_insert(false);
        *entry = !*entry;
        *entry
    }

    /// Update active theme and keep canonical `appearance.themeName` in sync.
    pub fn set_theme(&mut self, theme: &str) -> bool {
        let theme_changed = self.theme != theme;
        self.theme = theme.to_string();
        let setting_changed = self
            .settings
            .set("appearance", "themeName", Value::String(self.theme.clone()))
            .unwrap_or(false);
        theme_changed || setting_changed
    }

    /// Validate and apply one canonical UI setting, syncing dependent shell fields
    /// (such as `appearance.themeName` -> `self.theme`).
    pub fn set_setting(&mut self, section: &str, key: &str, value: Value) -> Result<bool, String> {
        let changed = self.settings.set(section, key, value.clone())?;
        if section == "appearance" && key == "themeName" {
            if let Some(theme_name) = value.as_str() {
                self.theme = theme_name.to_string();
            }
        } else if !changed {
            // Read again with every snapshot: a setup or tour that was opened once more stays open.
        } else if section == "general" && key == "onboardingCompleted" && value == Value::Bool(true) {
            self.wizard_visible = false;
        } else if section == "general" && key == "tutorialCompleted" && value == Value::Bool(true) {
            self.tour_visible = false;
        }
        Ok(changed)
    }

    /// The rows of the list and the ids in the order they are shown.
    pub fn download_rows(&self) -> (Vec<CanonicalTaskRow>, Vec<String>) {
        self.rows_with(|key| self.expanded_packages.get(key).copied().unwrap_or(false))
    }

    fn rows_with(&self, expanded: impl Fn(&str) -> bool) -> (Vec<CanonicalTaskRow>, Vec<String>) {
        let related = self.settings.get_bool("general", "packageSubfolder").unwrap_or(true);
        project_visible_rows(&self.downloads, &self.selection, expanded, &self.search_query, self.sort, related)
    }

    pub fn visual_order(&self) -> Vec<String> {
        self.download_rows().1
    }

    /// Every download that matches the filter, in list order. A closed package stands for all its parts.
    pub fn selection_order(&self) -> Vec<String> {
        self.rows_with(|_| true).1
    }

    pub fn to_canonical_state(&self) -> CanonicalAppState {
        let (visible_rows, _) = self.download_rows();
        let selected_row_count = visible_rows.iter().filter(|r| r.selected).count();
        let mut open_modals = self.modal_stack.clone();
        if self.wizard_visible {
            open_modals.insert(0, "setup-wizard".into());
        }
        CanonicalAppState {
            active_page: self.active_page.clone(),
            theme: self.theme.clone(),
            open_modals,
            toolbar_buttons: compute_toolbar_buttons(&self.downloads, &self.selection),
            sidebar_badges: self.sidebar_badges.clone(),
            visible_rows,
            selected_row_count,
            history_row_count: self.history_count,
            search_focused: self.search_focused,
            active_element_role: if self.search_focused { "input".into() } else { "body".into() },
            zoom_percent: self.zoom_percent,
            wizard_visible: self.wizard_visible,
            tour_visible: self.tour_visible,
            details_sheet_open: self.details_sheet_id.is_some(),
            context_menu_open: self.context_menu_open,
            toasts: self.toasts.clone(),
        }
    }
}
