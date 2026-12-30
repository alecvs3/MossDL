//! Copy or apply settings as text, and remove list entries whose files are gone.

use std::collections::HashSet;

use gpui_kit::*;
use serde_json::{json, Value};

use crate::clipboard::{copied_text, copy_text};
use crate::form_parts::{error_note, hint};
use crate::i18n::{fill, t};
use crate::settings_controls::{frame, heading, toggle};
use crate::shell_view::MossdlAppView;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

#[derive(Default)]
pub(crate) struct Portability {
    /// The pasted text, the changes it would make and the ones ticked.
    text: String,
    diffs: Option<Vec<Value>>,
    selected: HashSet<String>,
    missing: Vec<String>,
    note: Option<String>,
    error: Option<String>,
}

fn key_of(diff: &Value) -> String {
    format!("{}.{}", diff["section"].as_str().unwrap_or_default(), diff["key"].as_str().unwrap_or_default())
}

fn value_text(value: &Value) -> String {
    match value {
        Value::Null => "—".into(),
        Value::String(text) if text.is_empty() => "(empty)".into(),
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

impl MossdlAppView {
    pub(crate) fn portability_rows(&self, body: Div, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let ui = &self.settings_ui.portability;
        let mut body = body.child(heading(t("settingsPortability.sectionTitle").to_uppercase(), p)).child(
            frame(ix, t("settingsPortability.exportImportLabel"), t("settingsPortability.exportImportSub"), p)
                .child(button("set-export", t("settingsPortability.copySettings"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| this.export_settings(cx))))
                .child(
                    button("set-import", t("settingsPortability.importSettings"), None, ButtonKind::Secondary, true, p)
                        .on_click(cx.listener(|this, _, _, cx| this.preview_import(cx))),
                ),
        );
        if let Some(diffs) = &ui.diffs {
            for (n, diff) in diffs.iter().enumerate() {
                let key = key_of(diff);
                let on = ui.selected.contains(&key);
                let warning = if diff["warning"] == "executable_path" { t("settingsPortability.execWarning") } else { "" };
                let change = format!("{} → {} {warning}", value_text(&diff["current_value"]), value_text(&diff["incoming_value"]));
                body = body.child(frame(ix, key.clone(), change, p).child(toggle(&format!("diff-{n}"), &key, on, true, p).on_click(
                    cx.listener(move |this, _, _, cx| {
                        let selected = &mut this.settings_ui.portability.selected;
                        if !selected.remove(&key) {
                            selected.insert(key.clone());
                        }
                        cx.notify();
                    }),
                )));
            }
            let count = ui.selected.len();
            let apply = button("set-apply", &fill("settingsPortability.applySelected", &[("count", &count.to_string()), ("total", &diffs.len().to_string())]), None, ButtonKind::Primary, count > 0, p);
            body = body.child(
                div().py(rems(0.5)).flex().justify_end().gap(rems(0.5))
                    .child(button("set-import-cancel", t("common.cancel"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| {
                        this.settings_ui.portability.diffs = None;
                        cx.notify();
                    })))
                    .child(apply.on_click(cx.listener(move |this, _, _, cx| {
                        if count > 0 {
                            this.apply_import(cx);
                        }
                    }))),
            );
        }
        let mut clean = frame(ix, t("settingsPortability.deleteMissingLabel"), t("settingsPortability.deleteMissingSub"), p)
            .child(button("set-scan", t("settingsPortability.scanMissing"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| this.scan_missing(cx))));
        if !ui.missing.is_empty() {
            let label = fill("settingsPortability.confirmDeleteMissing", &[("count", &ui.missing.len().to_string())]);
            clean = clean.child(
                button("set-remove-missing", &label, None, ButtonKind::Danger, true, p)
                    .tooltip(hint(t("settingsPortability.deleteMissingSub")))
                    .on_click(cx.listener(|this, _, _, cx| this.remove_missing(cx))),
            );
        }
        body = body.child(clean);
        body.children(ui.note.as_ref().map(|note| div().py(rems(0.4)).text_size(rems(0.72)).text_color(p.fg_secondary).child(note.clone())))
            .children(ui.error.as_ref().map(|error| div().py(rems(0.4)).child(error_note(error.clone(), p))))
    }

    /// Start a new action: old results no longer apply.
    fn portability_reset(&mut self) {
        let ui = &mut self.settings_ui.portability;
        ui.note = None;
        ui.error = None;
    }

    fn export_settings(&mut self, cx: &mut Context<Self>) {
        self.portability_reset();
        self.call("settings_export", json!({}), cx, |this, answer, cx| {
            let ui = &mut this.settings_ui.portability;
            match answer.map(|result| result["text"].as_str().map(str::to_string)) {
                Ok(Some(text)) => {
                    copy_text(text, cx);
                    ui.note = Some(t("settingsPortability.copied").into());
                }
                Ok(None) => ui.error = Some(t("native.noSettingsText").into()),
                Err(error) => ui.error = Some(error),
            }
        });
    }

    fn preview_import(&mut self, cx: &mut Context<Self>) {
        self.portability_reset();
        let text = copied_text(cx).unwrap_or_default();
        if text.trim().is_empty() {
            self.settings_ui.portability.error = Some(t("settingsPortability.pastePlaceholder").into());
            return cx.notify();
        }
        self.settings_ui.portability.text = text.clone();
        self.call("settings_import_preview", json!({ "text": text }), cx, |this, answer, _| {
            let ui = &mut this.settings_ui.portability;
            match answer {
                Ok(result) => {
                    let diffs = result["diffs"].as_array().cloned().unwrap_or_default();
                    ui.selected = diffs.iter().filter(|d| d["default_checked"] == true).map(key_of).collect();
                    if diffs.is_empty() {
                        ui.note = Some(t("settingsPortability.noChanges").into());
                    }
                    ui.diffs = (!diffs.is_empty()).then_some(diffs);
                }
                Err(error) => {
                    ui.diffs = None;
                    ui.error = Some(error);
                }
            }
        });
    }

    fn apply_import(&mut self, cx: &mut Context<Self>) {
        self.portability_reset();
        let ui = &self.settings_ui.portability;
        let chosen: Vec<Value> = ui
            .diffs
            .iter()
            .flatten()
            .filter(|d| ui.selected.contains(&key_of(d)))
            .map(|d| json!({ "section": d["section"], "key": d["key"] }))
            .collect();
        let params = json!({ "text": ui.text, "selected": chosen });
        self.call("settings_import_apply", params, cx, |this, answer, cx| {
            let ui = &mut this.settings_ui.portability;
            match answer {
                Ok(result) => {
                    ui.note = Some(fill("settingsPortability.appliedCount", &[("count", &result["applied_count"].as_u64().unwrap_or_default().to_string())]));
                    ui.diffs = None;
                    ui.text.clear();
                }
                Err(error) => ui.error = Some(error),
            }
            this.refresh(cx);
        });
    }

    fn scan_missing(&mut self, cx: &mut Context<Self>) {
        self.portability_reset();
        self.settings_ui.portability.missing.clear();
        self.call("find_missing_tasks", json!({}), cx, |this, answer, _| {
            let ui = &mut this.settings_ui.portability;
            match answer {
                Ok(result) => {
                    ui.missing = result["missing_ids"].as_array().into_iter().flatten().filter_map(|id| Some(id.as_str()?.to_string())).collect();
                    if ui.missing.is_empty() {
                        let checked = result["checked"].as_u64().unwrap_or_default();
                        ui.note = Some(fill("settingsPortability.noneMissing", &[("checked", &checked.to_string())]));
                    }
                }
                Err(error) => ui.error = Some(error),
            }
        });
    }

    fn remove_missing(&mut self, cx: &mut Context<Self>) {
        self.portability_reset();
        let ids = std::mem::take(&mut self.settings_ui.portability.missing);
        self.call("delete_missing_tasks", json!({ "ids": ids }), cx, |this, answer, cx| {
            let ui = &mut this.settings_ui.portability;
            match answer {
                Ok(result) => {
                    ui.note = Some(fill("settingsPortability.removedMissing", &[("count", &result["deleted_count"].as_u64().unwrap_or_default().to_string())]));
                }
                Err(error) => ui.error = Some(error),
            }
            this.refresh(cx);
        });
    }
}
