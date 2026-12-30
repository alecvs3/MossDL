//! Says that downloads stopped because the drive is full, and lets them go on once there is room.

use std::collections::HashSet;

use gpui_kit::*;
use serde_json::Value;

use crate::confirm_view::{dialog_buttons, names_box, sentence};
use crate::dialog::{dlg, Tone};
use crate::i18n::t;
use crate::icons::ic;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObservedStatefulDiv;
use crate::theme::{format_bytes, UiPalette};
use crate::widgets::{button, ButtonKind};

pub(crate) const LOW_DISK: &str = "Low disk space";

#[derive(Default)]
pub struct LowDiskUi {
    /// In the open dialog.
    shown: Vec<String>,
    /// Already told about; asked again only after another try.
    told: HashSet<String>,
}

pub(crate) fn lacks_space(task: &Value) -> bool {
    task["state"] == "needs_user" && task["user_action"] == "disk_space"
}

/// How much must be freed. The engine's own number, or what is left of its other two.
fn shortfall(facts: &Value) -> u64 {
    let of = |key: &str| facts[key].as_u64().unwrap_or(0);
    match of("shortfall_bytes") {
        0 => of("needed_bytes").saturating_sub(of("free_bytes")),
        known => known,
    }
}

impl MossdlAppView {
    /// Opens the dialog for downloads that ran out of space since it was last closed, and closes it when none is left.
    pub(crate) fn sync_low_disk(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let short: Vec<String> = self.model.downloads.iter().map(|d| &d.id).filter(|id| lacks_space(self.raw_task(id))).cloned().collect();
        let ui = &mut self.low_disk;
        ui.told.retain(|id| short.contains(id));
        let fresh = short.iter().filter(|id| !ui.told.contains(*id)).cloned();
        if self.model.modal_stack.iter().any(|open| open == LOW_DISK) {
            ui.shown.retain(|id| short.contains(id));
            ui.shown.extend(fresh);
            ui.told.extend(ui.shown.iter().cloned());
            if ui.shown.is_empty() {
                self.close_modal(LOW_DISK);
            }
            return;
        }
        let fresh: Vec<String> = fresh.collect();
        let busy = !self.model.modal_stack.is_empty() || self.model.wizard_visible || self.model.tour_visible;
        if busy || fresh.is_empty() {
            return;
        }
        ui.told.extend(fresh.iter().cloned());
        ui.shown = fresh;
        self.model.open_modal(LOW_DISK);
        self.refocus_root(window, cx);
    }

    pub(crate) fn render_low_disk_dialog(&self, p: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let shown = &self.low_disk.shown;
        let names: Vec<String> = self.model.downloads.iter().filter(|d| shown.contains(&d.id)).map(|d| d.name.clone()).collect();
        let first = shown.first().map_or(&Value::Null, |id| self.raw_task(id));
        let facts = &first["user_challenge"];
        let bytes = |key: &str| facts[key].as_u64().unwrap_or(0);
        let folder = facts["destination"].as_str().or(first["destination"].as_str()).unwrap_or_default().to_string();
        let line = |label: &'static str, bytes: u64, ink: Rgba| {
            div()
                .flex()
                .justify_between()
                .gap(dlg(8.0))
                .child(div().text_color(if ink == p.warning { ink } else { p.fg_muted }).child(label))
                .child(div().font_weight(FontWeight::SEMIBOLD).text_color(ink).child(format_bytes(bytes)))
        };
        let table = div()
            .debug_selector(|| "low-disk-facts".into())
            .px(dlg(12.0))
            .py(dlg(9.0))
            .rounded(px(6.0))
            .bg(p.bg_surface)
            .border_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_col()
            .gap(dlg(6.0))
            .text_size(dlg(11.0))
            .child(line(t("native.freeSpace"), bytes("free_bytes"), p.fg_primary))
            .child(line(t("native.requiredSpace"), bytes("needed_bytes"), p.fg_primary))
            .children((bytes("reserved_bytes") > 0).then(|| line(t("native.reservedSpace"), bytes("reserved_bytes"), p.fg_secondary)))
            .child(line(t("native.freeAtLeast"), shortfall(facts), p.warning).pt(dlg(6.0)).border_t_1().border_color(p.border_subtle));
        let one = names.len() == 1;
        let title = if one { t("native.notEnoughSpace").to_string() } else { format!("{} ({})", t("native.notEnoughSpace"), names.len()) };
        let text = t("native.pausedDiskFull");
        let content = div()
            .flex()
            .flex_col()
            .gap(dlg(10.0))
            .child(sentence(text, p))
            .child(table)
            .children((!folder.is_empty()).then(|| {
                div().text_size(dlg(11.0)).text_color(p.fg_muted).child(format!("{}: {folder}", t("shellExt.toolbarFolder")))
            }))
            .child(names_box(&names, p));
        let open = button("low-disk-folder", t("common.openFolder"), Some(ic::FOLDER), ButtonKind::Secondary, !folder.is_empty(), p)
            .on_click(cx.listener(move |this, _, _, cx| this.open_directory(folder.clone(), cx)));
        let retry = button("low-disk-retry", t("common.retry"), Some(ic::PLAY), ButtonKind::Primary, true, p)
            .on_click(cx.listener(|this, _, window, cx| this.retry_low_disk(window, cx)));
        let keep = button("modal-cancel", t("native.keepPaused"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, window, cx| {
            this.close_modal(LOW_DISK);
            this.refocus_root(window, cx);
            cx.notify();
        }));
        let footer = dialog_buttons("", vec![open.into_any_element(), keep.into_any_element(), retry.into_any_element()], p);
        self.dialog(Tone::Warn, ic::ALERT_TRIANGLE, title, t("native.freeSpaceRetry"), 470.0, content, footer, p, cx)
    }

    pub(crate) fn retry_low_disk(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let ids = std::mem::take(&mut self.low_disk.shown);
        self.close_modal(LOW_DISK);
        self.refocus_root(window, cx);
        // Nobody left would mean "resume everything".
        if !ids.is_empty() {
            self.run_transfer_command("resume", &ids, cx);
        }
        cx.notify();
    }
}

#[cfg(test)]
mod tests {
    use super::shortfall;
    use serde_json::json;

    #[test]
    fn what_to_free() {
        assert_eq!(shortfall(&json!({ "shortfall_bytes": 5, "needed_bytes": 9, "free_bytes": 1 })), 5);
        assert_eq!(shortfall(&json!({ "needed_bytes": 9, "free_bytes": 1 })), 8);
        assert_eq!(shortfall(&json!({})), 0);
    }
}
