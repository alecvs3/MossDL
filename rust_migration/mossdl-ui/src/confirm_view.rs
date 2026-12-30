//! The questions asked before downloads leave the list: remove, remove duplicates, clear completed.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use serde_json::{json, Value};

use crate::add_parts::tick_line;
use crate::dialog::{dlg, Tone};
use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObservedStatefulDiv;
use crate::theme::{UiPalette, MONO_FONT};
use crate::widgets::{button, ButtonKind};

pub(crate) const REMOVE: &str = "Delete downloads";
pub(crate) const DUPLICATES: &str = "Remove duplicates";
pub(crate) const CLEAR: &str = "Clear completed";
const NAMES_SHOWN: usize = 5;

#[derive(Default)]
pub struct ConfirmUi {
    /// The dialog the ticks below belong to.
    open: Option<String>,
    delete_files: bool,
    dont_ask: bool,
}

pub(crate) fn sentence(text: impl Into<SharedString>, p: UiPalette) -> Div {
    div().text_size(dlg(12.0)).line_height(relative(1.5)).text_color(p.fg_secondary).child(text.into())
}

/// The first names of a list, then how many more there are.
pub(crate) fn names_box(names: &[String], p: UiPalette) -> Div {
    let more = names.len().saturating_sub(NAMES_SHOWN);
    div()
        .debug_selector(|| "dialog-names".into())
        .px(dlg(10.0))
        .py(dlg(7.0))
        .rounded(px(5.0))
        .bg(p.bg_surface)
        .border_1()
        .border_color(p.border_subtle)
        .flex()
        .flex_col()
        .gap(dlg(4.0))
        .text_size(dlg(10.5))
        .text_color(p.fg_muted)
        .children(names.iter().take(NAMES_SHOWN).map(|name| div().font_family(MONO_FONT).truncate().child(name.clone())))
        .children((more > 0).then(|| div().text_color(p.fg_subtle).child(fill("shellExt.andMoreFiles", &[("count", &more.to_string())]))))
}

/// The buttons at the right of a dialog, with an optional hint at the left.
pub(crate) fn dialog_buttons(hint: &'static str, buttons: Vec<AnyElement>, p: UiPalette) -> Div {
    div()
        .flex()
        .items_center()
        .justify_between()
        .gap(dlg(10.0))
        .child(div().min_w_0().truncate().text_size(dlg(10.5)).text_color(p.fg_subtle).child(hint))
        .child(div().flex_none().flex().gap(dlg(8.0)).children(buttons))
}

fn body() -> Div {
    div().flex().flex_col().gap(dlg(12.0))
}

impl MossdlAppView {
    /// Every question starts with its own answers, not with those of the last time.
    pub(crate) fn sync_confirm(&mut self) {
        let top = self.model.modal_stack.last();
        if self.confirm_ui.open.as_ref() != top {
            // Files left behind come back as duplicates, so they go too unless unticked.
            self.confirm_ui = ConfirmUi { open: top.cloned(), delete_files: true, dont_ask: false };
        }
    }

    /// Enter gives the answer of the main button.
    pub(crate) fn confirm_with_enter(&mut self, window: &mut Window, cx: &mut Context<Self>) -> bool {
        match self.model.modal_stack.last().map(String::as_str) {
            Some(REMOVE) => self.confirm_remove(window, cx),
            Some(DUPLICATES) => self.confirm_remove_duplicates(cx),
            Some(CLEAR) => self.confirm_clear(window, cx),
            Some(crate::low_disk::LOW_DISK) => self.retry_low_disk(window, cx),
            _ => return false,
        }
        true
    }

    fn to_remove(&self) -> (Vec<String>, Vec<String>) {
        let all: Vec<String> = self.model.downloads.iter().map(|d| d.id.clone()).collect();
        let ids = self.model.selection.resolve_target_ids(&all);
        let names = self.model.downloads.iter().filter(|d| ids.contains(&d.id)).map(|d| d.name.clone()).collect();
        (ids, names)
    }

    pub(crate) fn render_remove_dialog(&self, p: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let (_, names) = self.to_remove();
        let (title, question) = match &names[..] {
            [name] => (t("shellExt.deleteDownloadTitle").to_string(), format!("{} \"{name}\"{}", t("shellExt.deleteConfirmSinglePrefix"), t("shellExt.deleteConfirmSingleSuffix"))),
            _ => (
                fill("shellExt.deleteDownloadsTitle", &[("count", &names.len().to_string())]),
                format!("{} {} {}", t("shellExt.deleteConfirmMultiPrefix"), names.len(), t("shellExt.deleteConfirmMultiSuffix")),
            ),
        };
        let ticked = self.confirm_ui.delete_files;
        let label = if cfg!(windows) { t("native.recycleAlso") } else { t("shellExt.alsoDeleteFromDisk") };
        let about = if cfg!(windows) { t("native.recycleAbout") } else { t("native.partsAlwaysDeleted") };
        let content = body()
            .child(sentence(question, p))
            .children((names.len() > 1).then(|| names_box(&names, p)))
            .child(
                div()
                    .flex()
                    .flex_col()
                    .gap(dlg(3.0))
                    .child(tick_line("del-files", label.into(), ticked, p).on_click(cx.listener(|this, _, _, cx| {
                        this.confirm_ui.delete_files = !this.confirm_ui.delete_files;
                        cx.notify();
                    })))
                    .child(div().pl(dlg(23.0)).text_size(dlg(10.0)).text_color(p.fg_subtle).child(about)),
            );
        let delete = button("del-confirm", t("common.delete"), Some(ic::TRASH), ButtonKind::Danger, !names.is_empty(), p)
            .on_click(cx.listener(|this, _, window, cx| this.confirm_remove(window, cx)));
        let footer = dialog_buttons(t("native.enterEsc"), vec![self.dialog_cancel(p, cx).into_any_element(), delete.into_any_element()], p);
        self.dialog(Tone::Error, ic::ALERT_TRIANGLE, title, t("shellExt.deleteSubtitle"), 430.0, content, footer, p, cx)
    }

    pub(crate) fn confirm_remove(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let (ids, _) = self.to_remove();
        let delete_files = self.confirm_ui.delete_files;
        self.close_modal(REMOVE);
        self.refocus_root(window, cx);
        if ids.is_empty() {
            return self.push_toast(t("native.goneAlready"));
        }
        self.work(
            cx,
            move |engine| {
                let answer = engine.request("delete_task", json!({ "ids": ids, "delete_files": delete_files }))?;
                // Removed on purpose, so History forgets them too. An empty list would clear all of it.
                let gone = &answer["affected_ids"];
                if gone.as_array().is_some_and(|gone| !gone.is_empty()) {
                    engine.request("history_clear", json!({ "task_ids": gone }))?;
                }
                Ok(answer)
            },
            |this, answer, cx| {
                this.push_toast(match answer {
                    Ok(answer) => removed_message(&answer),
                    Err(error) => fill("shellExt.errorWithMessage", &[("error", &error)]),
                });
                this.refresh(cx);
            },
        );
    }

    pub(crate) fn render_duplicates_dialog(&self, p: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let copies = &self.live.duplicate_ids;
        let names: Vec<String> = self.model.downloads.iter().filter(|d| copies.contains(&d.id)).map(|d| d.name.clone()).collect();
        let text = fill("shellExt.dedupeBody", &[("number", &copies.len().to_string())]);
        let content = body().child(sentence(text, p)).children((!names.is_empty()).then(|| names_box(&names, p)));
        let remove = button("dup-confirm", &format!("{} ({})", t("common.remove"), copies.len()), None, ButtonKind::Primary, true, p)
            .on_click(cx.listener(|this, _, _, cx| this.confirm_remove_duplicates(cx)));
        let footer = dialog_buttons("Esc", vec![self.dialog_cancel(p, cx).into_any_element(), remove.into_any_element()], p);
        self.dialog(Tone::Info, ic::COPY, t("shellExt.toolbarDedupeTitle"), t("native.filesKept"), 430.0, content, footer, p, cx)
    }

    pub(crate) fn render_clear_dialog(&self, p: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let count = self.model.downloads.iter().filter(|d| d.normalized_status() == "completed").count();
        let title = if count == 1 { t("shellExt.clearFinishedTitleOne").to_string() } else { fill("shellExt.clearFinishedTitleMany", &[("count", &count.to_string())]) };
        let content = body()
            .child(sentence(t("shellExt.clearFinishedBody"), p))
            .child(tick_line("clr-dont-ask", t("shellExt.dontAskAgain").into(), self.confirm_ui.dont_ask, p).on_click(cx.listener(|this, _, _, cx| {
                this.confirm_ui.dont_ask = !this.confirm_ui.dont_ask;
                cx.notify();
            })));
        let clear = button("clr-confirm", t("shellExt.clearList"), Some(ic::CLEAR_DONE), ButtonKind::Primary, count > 0, p)
            .on_click(cx.listener(|this, _, window, cx| this.confirm_clear(window, cx)));
        let footer = dialog_buttons(t("native.enterEsc"), vec![self.dialog_cancel(p, cx).into_any_element(), clear.into_any_element()], p);
        self.dialog(Tone::Info, ic::CLEAR_DONE, title, t("native.filesKept"), 430.0, content, footer, p, cx)
    }

    pub(crate) fn confirm_clear(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let dont_ask = self.confirm_ui.dont_ask;
        self.close_modal(CLEAR);
        self.refocus_root(window, cx);
        if dont_ask {
            self.dispatch(UiAction::SetSetting { section: "general".into(), key: "confirmClear".into(), value: json!(false) }, cx);
        }
        self.clear_completed(cx);
    }

    pub(crate) fn clear_completed(&mut self, cx: &mut Context<Self>) {
        self.command("clear_completed_tasks", json!({}), t("native.clearedDone"), cx);
    }
}

fn removed_message(answer: &Value) -> String {
    let count = |key: &str| answer[key].as_array().map_or(0, Vec::len);
    if let Some(error) = answer["file_delete_error"].as_str() {
        return fill("native.filesStillOnDisk", &[("error", error)]);
    }
    match count("skipped") {
        0 => fill("native.deletedCount", &[("count", &count("affected_ids").to_string())]),
        skipped => fill("native.notDeleted", &[("count", &skipped.to_string()), ("reason", answer["skipped"][0]["reason"].as_str().unwrap_or(t("native.unknownReason")))]),
    }
}
