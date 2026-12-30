//! "Extract it now?" for an archive that finished while unpacking by itself is off.

use gpui_kit::*;
use mossdl_ui_model::events::{extract_archive_choices, ArchiveChoice, EngineEvent};
use serde_json::{json, Value};

use crate::confirm_view::{dialog_buttons, names_box, sentence};
use crate::dialog::{dlg, notice, Tone};
use crate::i18n::t;
use crate::icons::ic;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObservedStatefulDiv;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

pub(crate) const ARCHIVE_CHOICE: &str = "Archive choice";

#[derive(Default)]
pub(crate) struct ChoiceUi {
    waiting: Vec<ArchiveChoice>,
    /// The first one is on screen.
    shown: bool,
    busy: bool,
    error: Option<String>,
}

impl MossdlAppView {
    pub(crate) fn note_archive_choices(&mut self, events: &[Value]) {
        let events: Vec<EngineEvent> = events.iter().filter_map(|event| serde_json::from_value(event.clone()).ok()).collect();
        for choice in extract_archive_choices(&events) {
            let known = |c: &ArchiveChoice| c.task_id == choice.task_id && c.package_key == choice.package_key;
            if !self.choice_ui.waiting.iter().any(known) {
                self.choice_ui.waiting.push(choice);
            }
        }
    }

    /// One question at a time, and never over another window. Closing it keeps the archive as it is.
    pub(crate) fn sync_choice(&mut self) {
        let open = self.model.modal_stack.iter().any(|open| open == ARCHIVE_CHOICE);
        if self.choice_ui.shown && !open {
            self.choice_ui.waiting.remove(0);
            (self.choice_ui.shown, self.choice_ui.busy, self.choice_ui.error) = (false, false, None);
        }
        if !self.choice_ui.shown && !self.choice_ui.waiting.is_empty() && self.model.modal_stack.is_empty() && !self.model.wizard_visible {
            self.choice_ui.shown = true;
            self.model.open_modal(ARCHIVE_CHOICE);
        }
    }

    fn unpack_choice(&mut self, cx: &mut Context<Self>) {
        let ui = &mut self.choice_ui;
        let Some(choice) = ui.waiting.first().cloned().filter(|_| !ui.busy) else { return };
        (ui.busy, ui.error) = (true, None);
        let mut params = json!({ "path": choice.input_path, "task_id": choice.task_id });
        if !choice.output_directory.is_empty() {
            params["output_directory"] = json!(choice.output_directory);
        }
        self.call("archive_extract_job", params, cx, move |this, answer, cx| {
            let open = this.choice_ui.shown && this.choice_ui.waiting.first() == Some(&choice);
            match answer {
                Ok(_) if open => this.close_modal(ARCHIVE_CHOICE),
                Ok(_) => {}
                Err(error) if open => (this.choice_ui.busy, this.choice_ui.error) = (false, Some(error)),
                Err(error) => this.push_toast(error),
            }
            this.refresh(cx);
        });
        cx.notify();
    }

    pub(crate) fn render_choice_dialog(&self, p: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let ui = &self.choice_ui;
        let path = ui.waiting.first().map(|choice| choice.input_path.clone()).unwrap_or_default();
        let name = path.rsplit(['/', '\\']).next().unwrap_or_default().to_string();
        let body = div()
            .flex()
            .flex_col()
            .gap(dlg(12.0))
            .child(sentence(format!("{} {name} {}", t("exploreExt.archiveFinishedPrefix"), t("exploreExt.archiveFinishedSuffix")), p))
            .child(names_box(&[path], p))
            .children(ui.error.clone().map(|error| notice("choice-error", Tone::Error, error, p)));
        let keep = button("choice-keep", t("exploreExt.archiveKeep"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| {
            this.close_modal(ARCHIVE_CHOICE);
            cx.notify();
        }));
        let label = if ui.busy { t("exploreExt.archiveExtracting") } else { t("exploreExt.archiveExtractNow") };
        let unpack = button("choice-extract", label, None, ButtonKind::Primary, !ui.busy, p).on_click(cx.listener(|this, _, _, cx| this.unpack_choice(cx)));
        let buttons = vec![keep.into_any_element(), unpack.into_any_element()];
        self.dialog(Tone::Info, ic::LAYERS, t("exploreExt.archivePackageReady"), name, 430.0, body, dialog_buttons("", buttons, p), p, cx)
    }
}
