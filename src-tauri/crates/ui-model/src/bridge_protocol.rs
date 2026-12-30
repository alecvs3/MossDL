//! JSON-RPC 2.0 `UiTestBridge` protocol shared by any Rust UI binary
//! (headless model bridge, GPUI spike, egui spike, or Blitz spike).

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::actions::UiAction;
use crate::downloads::SortColumn;
use crate::settings::SettingsSchema;
use crate::shell::AppUiModel;
use crate::theme_guard::{audit_theme_wcag_aa, contrast_ratio, DAYLIGHT_LIGHT, MIDNIGHT_DARK};

#[derive(Debug, Deserialize)]
pub struct BridgeRequest {
    pub id: Value,
    pub method: String,
    #[serde(default)]
    pub params: Value,
}

#[derive(Debug, Serialize)]
pub struct BridgeResponse {
    pub jsonrpc: &'static str,
    pub id: Value,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

impl BridgeResponse {
    pub fn ok(id: Value, result: Value) -> Self {
        Self { jsonrpc: "2.0", id, result: Some(result), error: None }
    }
    pub fn err(id: Value, msg: impl Into<String>) -> Self {
        Self { jsonrpc: "2.0", id, result: None, error: Some(msg.into()) }
    }
}

/// Dispatch one `UiTestBridge` JSON-RPC call onto `AppUiModel`.
/// Concrete UI shells (GPUI/egui/Blitz) can wrap this and hook real DB/render actions.
pub fn dispatch_model_command(model: &mut AppUiModel, method: &str, params: &Value) -> Result<Value, String> {
    match method {
        "project_state" => serde_json::to_value(model.to_canonical_state()).map_err(|e| e.to_string()),
        "force_refresh" => Ok(json!({ "ok": true })),
        "navigate" => {
            let page = params.get("page_id").and_then(Value::as_str).unwrap_or("downloads");
            model.dispatch(UiAction::Navigate(page.to_string()));
            Ok(json!({ "active_page": model.active_page }))
        }
        "open_menu" => {
            let label = params.get("menu_label").and_then(Value::as_str).unwrap_or("");
            model.menu_open = Some(label.to_string());
            Ok(json!({ "menu_open": model.menu_open }))
        }
        "click_menu_item" => {
            let pat = params.get("item_label_regex").and_then(Value::as_str).unwrap_or("").to_lowercase();
            model.menu_open = None;
            if pat.contains("about") {
                model.dispatch(UiAction::OpenModal("About MossDL".into()));
            } else if pat.contains("shortcut") {
                model.dispatch(UiAction::OpenModal("Keyboard Shortcuts".into()));
            } else if pat.contains("add") {
                model.dispatch(UiAction::OpenModal("Add URL".into()));
            }
            Ok(json!({ "open_modals": model.modal_stack }))
        }
        "press_key" => {
            let key = params.get("key").and_then(Value::as_str).unwrap_or("");
            match key {
                "Escape" => { model.dispatch(UiAction::PressEscape); }
                "Delete" => { model.dispatch(UiAction::PressDelete); }
                "Control+Equal" | "Control+Plus" => { model.dispatch(UiAction::ZoomStep(10)); }
                "Control+Minus" => { model.dispatch(UiAction::ZoomStep(-10)); }
                "Control+0" => { model.dispatch(UiAction::ZoomReset); }
                "Control+f" | "Control+F" => { model.dispatch(UiAction::FocusSearch); }
                "Control+a" | "Control+A" => { model.dispatch(UiAction::SelectAll); }
                _ => {}
            }
            Ok(json!({ "ok": true }))
        }
        "set_viewport" => Ok(json!({ "ok": true })),
        "fill_search" => {
            let text = params.get("text").and_then(Value::as_str).unwrap_or("");
            model.dispatch(UiAction::SetSearchQuery(text.to_string()));
            Ok(json!({ "search_query": model.search_query }))
        }
        "click_download_row" => {
            let needle = params.get("name_substr").and_then(Value::as_str).unwrap_or("").to_lowercase();
            let ctrl = params.get("ctrl").and_then(Value::as_bool).unwrap_or(false);
            let shift = params.get("shift").and_then(Value::as_bool).unwrap_or(false);
            let right = params.get("right_click").and_then(Value::as_bool).unwrap_or(false);
            let target_id = model
                .downloads
                .iter()
                .find(|d| d.name.to_lowercase().contains(&needle))
                .map(|d| d.id.clone());
            if let Some(id) = target_id {
                if right {
                    model.dispatch(UiAction::RowRightClick(id));
                } else if ctrl {
                    model.dispatch(UiAction::RowCtrlClick(id));
                } else if shift {
                    model.dispatch(UiAction::RowShiftClick(id));
                } else {
                    model.dispatch(UiAction::RowClick(id));
                }
            }
            Ok(json!({ "selected": model.selection.selected_ids.len() }))
        }
        "toggle_package_row" => {
            let needle = params.get("name_substr").and_then(Value::as_str).unwrap_or("").to_lowercase();
            let pk = model
                .download_rows()
                .0
                .into_iter()
                .filter(|row| row.is_package)
                .filter_map(|row| row.package_key)
                .find(|k| k.to_lowercase().contains(&needle));
            let expanded = pk
                .map(|k| model.dispatch(UiAction::TogglePackage(k)).detail == "package_expanded")
                .unwrap_or(false);
            Ok(json!({ "expanded": expanded }))
        }
        "is_package_expanded" => {
            let needle = params.get("name_substr").and_then(Value::as_str).unwrap_or("").to_lowercase();
            let expanded = model
                .expanded_packages
                .iter()
                .find(|(k, _)| k.to_lowercase().contains(&needle))
                .map(|(_, v)| *v)
                .unwrap_or(false);
            Ok(json!(expanded))
        }
        "click_sort_column" => {
            let pat = params.get("col_label_regex").and_then(Value::as_str).unwrap_or("").to_lowercase();
            let col = if pat.contains("size") {
                SortColumn::Size
            } else if pat.contains("speed") {
                SortColumn::Speed
            } else {
                SortColumn::Name
            };
            model.dispatch(UiAction::ToggleSort(col));
            Ok(json!({ "ok": true }))
        }
        "open_settings_tab" => {
            let pat = params.get("tab_label_regex").and_then(Value::as_str).unwrap_or("").to_lowercase();
            model.dispatch(UiAction::SwitchSettingsTab(pat));
            Ok(json!({ "settings_tab": model.settings_tab }))
        }
        "set_setting" => {
            let section = params.get("section").and_then(Value::as_str).unwrap_or("");
            let key = params.get("key").and_then(Value::as_str).unwrap_or("");
            let value = params.get("value").cloned().unwrap_or(Value::Null);
            let outcome = model.dispatch(UiAction::SetSetting {
                section: section.to_string(),
                key: key.to_string(),
                value,
            });
            if let Some(err) = outcome.error {
                Err(err)
            } else {
                Ok(json!({ "ok": true, "changed": outcome.changed, "theme": model.theme }))
            }
        }
        "get_settings" => serde_json::to_value(&model.settings.values).map_err(|e| e.to_string()),
        "search_settings" => {
            let query = params.get("query").and_then(Value::as_str).unwrap_or("");
            let matches = SettingsSchema::global().search(query);
            Ok(json!({ "matches": matches }))
        }
        "set_theme" => {
            let theme = params.get("theme").and_then(Value::as_str).unwrap_or("midnight");
            model.dispatch(UiAction::SetTheme(theme.to_string()));
            Ok(json!({ "theme": model.theme }))
        }
        "toggle_theme" => {
            model.dispatch(UiAction::ToggleTheme);
            Ok(json!({ "theme": model.theme }))
        }
        "open_subtab" => {
            let pat = params.get("tab_label_regex").and_then(Value::as_str).unwrap_or("").to_lowercase();
            model.captchas_tab = pat;
            Ok(json!({ "ok": true }))
        }
        "check_layout" => {
            let palette = if model.theme == "daylight" { &DAYLIGHT_LIGHT } else { &MIDNIGHT_DARK };
            let violations: Vec<Value> = audit_theme_wcag_aa(palette)
                .into_iter()
                .map(|msg| json!({ "code": "WCAG_CONTRAST_FAILURE", "severity": "error", "message": msg, "details": {} }))
                .collect();
            Ok(Value::Array(violations))
        }
        "measure_contrast" => {
            let palette = if model.theme == "daylight" { &DAYLIGHT_LIGHT } else { &MIDNIGHT_DARK };
            let ratio = contrast_ratio(palette.fg_primary, palette.bg_tour_card);
            Ok(json!({ "ratio": ratio, "theme": palette.name }))
        }
        "save_screenshot" | "shutdown" => Ok(json!({ "ok": true })),
        other => Err(format!("Unknown UiTestBridge method: {other}")),
    }
}
