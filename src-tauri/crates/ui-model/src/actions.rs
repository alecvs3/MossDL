//! Typed UI action dispatcher so GPUI/egui/Blitz renderers remain 100% dumb projections.
//!
//! Renderers convert user gestures into [`UiAction`], call [`AppUiModel::dispatch`],
//! and inspect the returned [`ActionOutcome`] for repaint/backend side effects.

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::downloads::{compute_toolbar_buttons, SortColumn};
use crate::shell::AppUiModel;

#[derive(Debug, Clone, PartialEq)]
pub enum UiAction {
    Navigate(String),
    ClickToolbar(String),
    PressEscape,
    PressDelete,
    FocusSearch,
    SetSearchQuery(String),
    ToggleSort(SortColumn),
    RowClick(String),
    RowCtrlClick(String),
    RowShiftClick(String),
    RowRightClick(String),
    SelectAll,
    TogglePackage(String),
    SetTheme(String),
    ToggleTheme,
    OpenModal(String),
    CloseTopModal,
    SwitchSettingsTab(String),
    SetSetting {
        section: String,
        key: String,
        value: Value,
    },
    ZoomStep(i32),
    ZoomReset,
    CompleteOnboarding,
    DismissTour,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub enum UiEffect {
    /// Request the control-plane / backend to run a transfer toolbar action.
    TransferCommand {
        variant: String,
        target_ids: Vec<String>,
    },
    /// Persist a validated setting mutation to the control-plane store.
    PersistSetting {
        section: String,
        key: String,
        value: Value,
    },
    /// Notify the native shell/renderer that the active theme palette changed.
    ThemeChanged { theme: String },
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ActionOutcome {
    pub changed: bool,
    pub detail: String,
    pub effects: Vec<UiEffect>,
    pub error: Option<String>,
}

impl ActionOutcome {
    pub fn ok(changed: bool, detail: impl Into<String>) -> Self {
        Self {
            changed,
            detail: detail.into(),
            effects: Vec::new(),
            error: None,
        }
    }

    pub fn with_effect(changed: bool, detail: impl Into<String>, effect: UiEffect) -> Self {
        Self {
            changed,
            detail: detail.into(),
            effects: vec![effect],
            error: None,
        }
    }

    pub fn with_effects(changed: bool, detail: impl Into<String>, effects: Vec<UiEffect>) -> Self {
        Self {
            changed,
            detail: detail.into(),
            effects,
            error: None,
        }
    }

    pub fn err(message: impl Into<String>) -> Self {
        Self {
            changed: false,
            detail: "error".into(),
            effects: Vec::new(),
            error: Some(message.into()),
        }
    }

    pub fn is_ok(&self) -> bool {
        self.error.is_none()
    }
}

impl AppUiModel {
    /// Dispatch a single typed [`UiAction`] through the headless UI state machine.
    pub fn dispatch(&mut self, action: UiAction) -> ActionOutcome {
        match action {
            UiAction::Navigate(page) => {
                let changed = self.active_page != page
                    || self.menu_open.is_some()
                    || self.context_menu_open
                    || self.search_focused;
                self.navigate(&page);
                ActionOutcome::ok(changed, format!("navigated:{}", self.active_page))
            }
            UiAction::ClickToolbar(variant) => self.dispatch_toolbar(&variant),
            UiAction::PressEscape => {
                let result = self.press_escape();
                ActionOutcome::ok(result != "noop", result)
            }
            UiAction::PressDelete => {
                let opened = self.press_delete_key();
                let detail = if opened {
                    "opened_delete_modal"
                } else {
                    "delete_blocked_or_empty"
                };
                ActionOutcome::ok(opened, detail)
            }
            UiAction::FocusSearch => {
                let prev = self.search_focused;
                self.focus_search();
                let detail = if self.search_focused {
                    "search_focused"
                } else {
                    "search_blocked_by_modal"
                };
                ActionOutcome::ok(self.search_focused != prev, detail)
            }
            UiAction::SetSearchQuery(query) => {
                let changed = self.search_query != query || !self.search_focused;
                self.search_query = query;
                self.search_focused = true;
                ActionOutcome::ok(changed, "search_query_updated")
            }
            UiAction::ToggleSort(col) => {
                self.toggle_sort(col);
                ActionOutcome::ok(true, "sort_toggled")
            }
            UiAction::RowClick(id) => {
                self.menu_open = None;
                self.context_menu_open = false;
                if self.selection.click(&id) {
                    self.details_sheet_id = Some(id);
                    ActionOutcome::ok(true, "opened_details_sheet")
                } else {
                    // The open details belong to another row.
                    self.details_sheet_id = None;
                    ActionOutcome::ok(true, "row_focused")
                }
            }
            UiAction::RowCtrlClick(id) => {
                self.menu_open = None;
                self.context_menu_open = false;
                self.selection.ctrl_click(&id);
                ActionOutcome::ok(true, "row_toggled_selection")
            }
            UiAction::RowShiftClick(id) => {
                self.menu_open = None;
                self.context_menu_open = false;
                let order = self.selection_order();
                self.selection.shift_click(&id, &order);
                ActionOutcome::ok(true, "row_range_selected")
            }
            UiAction::RowRightClick(_id) => {
                self.menu_open = None;
                self.context_menu_open = true;
                ActionOutcome::ok(true, "opened_context_menu")
            }
            UiAction::SelectAll => {
                if self.has_open_modal() || self.search_focused {
                    return ActionOutcome::ok(false, "select_all_blocked");
                }
                let order = self.selection_order();
                let changed = self.selection.selected_ids != order;
                self.selection.select_all(&order);
                ActionOutcome::ok(changed, "selected_all")
            }
            UiAction::TogglePackage(package_key) => {
                let expanded = self.toggle_package_expanded(&package_key);
                let detail = if expanded {
                    "package_expanded"
                } else {
                    "package_collapsed"
                };
                ActionOutcome::ok(true, detail)
            }
            UiAction::SetTheme(theme) => {
                let changed = self.set_theme(&theme);
                if changed {
                    ActionOutcome::with_effects(
                        true,
                        format!("theme:{}", self.theme),
                        vec![
                            UiEffect::ThemeChanged {
                                theme: self.theme.clone(),
                            },
                            UiEffect::PersistSetting {
                                section: "appearance".into(),
                                key: "themeName".into(),
                                value: Value::String(self.theme.clone()),
                            },
                        ],
                    )
                } else {
                    ActionOutcome::ok(false, format!("theme:{}", self.theme))
                }
            }
            UiAction::ToggleTheme => {
                let next = if self.theme == "daylight" {
                    "midnight"
                } else {
                    "daylight"
                };
                self.dispatch(UiAction::SetTheme(next.to_string()))
            }
            UiAction::OpenModal(name) => {
                self.open_modal(name.clone());
                ActionOutcome::ok(true, format!("opened_modal:{name}"))
            }
            UiAction::CloseTopModal => match self.modal_stack.pop() {
                Some(name) => ActionOutcome::ok(true, format!("closed_modal:{name}")),
                None => ActionOutcome::ok(false, "no_modal_open"),
            },
            UiAction::SwitchSettingsTab(tab) => {
                let changed = self.settings_tab != tab;
                self.settings_tab = tab;
                ActionOutcome::ok(changed, format!("settings_tab:{}", self.settings_tab))
            }
            UiAction::SetSetting {
                section,
                key,
                value,
            } => {
                let prev_theme = self.theme.clone();
                match self.set_setting(&section, &key, value.clone()) {
                    Ok(changed) => {
                        let mut effects = Vec::new();
                        if changed {
                            effects.push(UiEffect::PersistSetting {
                                section: section.clone(),
                                key: key.clone(),
                                value,
                            });
                        }
                        if self.theme != prev_theme {
                            effects.push(UiEffect::ThemeChanged {
                                theme: self.theme.clone(),
                            });
                        }
                        ActionOutcome::with_effects(
                            changed || self.theme != prev_theme,
                            format!("setting:{section}.{key}"),
                            effects,
                        )
                    }
                    Err(msg) => ActionOutcome::err(msg),
                }
            }
            UiAction::ZoomStep(delta) => {
                let prev = self.zoom_percent;
                self.zoom_step(delta);
                ActionOutcome::ok(self.zoom_percent != prev, format!("zoom:{}", self.zoom_percent))
            }
            UiAction::ZoomReset => {
                let prev = self.zoom_percent;
                self.zoom_reset();
                ActionOutcome::ok(self.zoom_percent != prev, format!("zoom:{}", self.zoom_percent))
            }
            UiAction::CompleteOnboarding => {
                let was_visible = self.wizard_visible;
                self.wizard_visible = false;
                let setting_changed = self
                    .settings
                    .set("general", "onboardingCompleted", Value::Bool(true))
                    .unwrap_or(false);
                let mut effects = Vec::new();
                if setting_changed {
                    effects.push(UiEffect::PersistSetting {
                        section: "general".into(),
                        key: "onboardingCompleted".into(),
                        value: Value::Bool(true),
                    });
                }
                ActionOutcome::with_effects(
                    was_visible || setting_changed,
                    "onboarding_completed",
                    effects,
                )
            }
            UiAction::DismissTour => {
                let was_visible = self.tour_visible;
                self.tour_visible = false;
                let setting_changed = self
                    .settings
                    .set("general", "tutorialCompleted", Value::Bool(true))
                    .unwrap_or(false);
                let mut effects = Vec::new();
                if setting_changed {
                    effects.push(UiEffect::PersistSetting {
                        section: "general".into(),
                        key: "tutorialCompleted".into(),
                        value: Value::Bool(true),
                    });
                }
                ActionOutcome::with_effects(
                    was_visible || setting_changed,
                    "tour_dismissed",
                    effects,
                )
            }
        }
    }

    fn dispatch_toolbar(&mut self, variant: &str) -> ActionOutcome {
        let buttons = compute_toolbar_buttons(&self.downloads, &self.selection);
        let Some(&enabled) = buttons.get(variant) else {
            return ActionOutcome::err(format!("unknown toolbar button: {variant}"));
        };
        if !enabled {
            return ActionOutcome::ok(false, format!("disabled:{variant}"));
        }

        match variant {
            "add-url" => {
                self.open_modal("Add URL");
                ActionOutcome::ok(true, "opened_modal:Add URL")
            }
            "delete" => {
                self.open_modal("Delete downloads");
                ActionOutcome::ok(true, "opened_modal:Delete downloads")
            }
            // Turned off with "Don't ask me again".
            "clear" if self.settings.get_bool("general", "confirmClear") == Some(false) => ActionOutcome::with_effect(
                false,
                "toolbar:clear",
                UiEffect::TransferCommand { variant: "clear".into(), target_ids: Vec::new() },
            ),
            "clear" => {
                self.open_modal("Clear completed");
                ActionOutcome::ok(true, "opened_modal:Clear completed")
            }
            _ => {
                let all_ids: Vec<String> = self.downloads.iter().map(|d| d.id.clone()).collect();
                let target_ids = self.selection.resolve_target_ids(&all_ids);
                ActionOutcome::with_effect(
                    false,
                    format!("toolbar:{variant}"),
                    UiEffect::TransferCommand {
                        variant: variant.to_string(),
                        target_ids,
                    },
                )
            }
        }
    }
}
