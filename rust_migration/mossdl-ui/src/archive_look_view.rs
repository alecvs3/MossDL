//! The window for `archive_look`.

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use serde_json::Value;

use crate::archive_look::{problem, About, LookUi};
use crate::confirm_view::{dialog_buttons, sentence};
use crate::dialog::{dlg, notice, spinner, Tone};
use crate::explore_checks::Check;
use crate::explore_parts::{press, tick, toggled};
use crate::i18n::{fill, t, tn};
use crate::icons::ic;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObservedStatefulDiv;
use crate::theme::{format_bytes, UiPalette, MONO_FONT};
use crate::widgets::{button, ButtonKind};

const ROW: f32 = 22.0;
const ROWS_SHOWN: usize = 11;

fn faint(text: impl Into<SharedString>, p: UiPalette) -> Div {
    div().text_size(dlg(10.5)).text_color(p.fg_muted).child(text.into())
}

fn size_of(value: &Value) -> String {
    format_bytes(value.as_u64().unwrap_or_default())
}

/// "12 files · 40 MB unpacked", when the engine could count them.
fn totals(found: &Value) -> Option<String> {
    let files = found["files"].as_u64()? as usize;
    Some(format!("{} · {}", tn("common.fileCount", files), fill("native.sizeUnpacked", &[("size", &size_of(&found["unpacked_size"]))])))
}

impl MossdlAppView {
    fn archive_file(&self, ui: &LookUi, n: usize, p: UiPalette, cx: &mut Context<Self>) -> Option<AnyElement> {
        let file = ui.files().get(n)?;
        let path = file["path"].as_str().unwrap_or_default().to_string();
        let on = ui.picked.contains(&path);
        let line = |row: Div| row.w_full().h(dlg(ROW)).px(dlg(8.0)).flex().items_center().gap(dlg(8.0)).text_size(dlg(11.0)).text_color(p.fg_secondary);
        let words = div().flex_1().min_w_0().truncate().child(path.clone());
        let size = div().flex_none().text_color(p.fg_muted).child(size_of(&file["size"]));
        if !ui.can_pick() {
            return Some(line(div()).child(words).child(size).into_any_element());
        }
        let check = if on { Check::On } else { Check::Off };
        let row = press(format!("archive-file-{n}"), Role::CheckBox, path.clone()).aria_toggled(toggled(check)).cursor_pointer().w_full();
        let row = row.child(line(div()).child(tick(check, 14.0, p)).child(words).child(size)).on_click(cx.listener(move |this, _, _, cx| {
            if let Some(ui) = this.look_ui.as_mut().filter(|ui| !ui.busy) {
                if !ui.picked.remove(&path) {
                    ui.picked.insert(path.clone());
                }
            }
            cx.notify();
        }));
        Some(row.into_any_element())
    }

    fn archive_files(&self, ui: &LookUi, total: u64, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        let count = ui.files().len();
        if count == 0 {
            return None;
        }
        let rows = uniform_list(
            "archive-files",
            count,
            cx.processor(move |this, range: std::ops::Range<usize>, _, cx| {
                let Some(ui) = &this.look_ui else { return vec![] };
                range.filter_map(|n| this.archive_file(ui, n, p, cx)).collect()
            }),
        );
        let more = total.saturating_sub(count as u64);
        Some(
            div()
                .flex()
                .flex_col()
                .gap(dlg(4.0))
                .child(
                    div()
                        .debug_selector(|| "archive-files".into())
                        .py(dlg(4.0))
                        .rounded(px(5.0))
                        .bg(p.bg_surface)
                        .border_1()
                        .border_color(p.border_subtle)
                        .child(rows.w_full().h(dlg(ROW * count.min(ROWS_SHOWN) as f32))),
                )
                .children((more > 0).then(|| faint(fill("shellExt.andMoreFiles", &[("count", &more.to_string())]), p))),
        )
    }

    fn inner_archive(&self, n: usize, archive: &Value, chosen: bool, busy: bool, p: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let missing = archive["missing"].as_array().and_then(|parts| parts.first()).map(|part| part.to_string());
        let usable = missing.is_none() && !busy;
        let name = archive["name"].as_str().unwrap_or_default().to_string();
        let path = archive["path"].as_str().unwrap_or_default().to_string();
        let mut about = vec![size_of(&archive["size"])];
        about.extend(totals(archive));
        about.extend(missing.map(|part| fill("native.partMissing", &[("part", &part)])));
        press(format!("inner-archive-{n}"), Role::RadioButton, name.clone())
            .aria_selected(chosen)
            .px(dlg(10.0))
            .py(dlg(6.0))
            .rounded(px(5.0))
            .border_1()
            .border_color(if chosen { p.accent_line } else { p.border_subtle })
            .bg(if chosen { p.accent_soft } else { p.bg_surface })
            .when(usable, |row| row.cursor_pointer())
            .child(div().truncate().text_size(dlg(11.5)).text_color(p.fg_primary).child(name))
            .child(faint(about.join(" · "), p))
            .on_click(cx.listener(move |this, _, _, cx| {
                if let Some(About::Inside { chosen, .. }) = this.look_ui.as_mut().filter(|_| usable).map(|ui| &mut ui.about) {
                    *chosen = Some(path.clone());
                }
                cx.notify();
            }))
    }

    pub(crate) fn render_look_dialog(&self, p: UiPalette, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let Some(ui) = &self.look_ui else {
            return self.dialog(Tone::Info, ic::LAYERS, t("native.previewContents"), "", 520.0, div(), div(), p, cx);
        };
        let inside = matches!(ui.about, About::Inside { .. });
        let title = if inside { t("native.archivesInside") } else { t("native.previewContents") };
        let mut body = div().flex().flex_col().gap(dlg(10.0)).child(div().text_size(dlg(11.0)).font_family(MONO_FONT).text_color(p.fg_secondary).child(ui.name.clone()));
        body = match &ui.answer {
            None if ui.error.is_none() => body.child(
                div().flex().items_center().gap(dlg(8.0)).child(spinner("archive-reading", 13.0, p.fg_muted)).child(faint(t("native.readingArchive"), p)),
            ),
            None => body,
            Some(found) if inside => self.inside_body(body, ui, found, p, cx),
            Some(found) => self.contents_body(body, ui, found, p, cx),
        };
        body = body
            .children(ui.note.clone().map(|note| notice("archive-note", Tone::Info, note, p)))
            .children(ui.error.clone().map(|error| notice("archive-error", Tone::Error, error, p)));
        let mut buttons = vec![self.dialog_cancel(p, cx).into_any_element()];
        match &ui.about {
            About::Inside { chosen, .. } => {
                let label = if ui.busy { t("native.starting") } else { t("downloads.actions.extractNow") };
                let ready = !ui.busy && chosen.is_some();
                buttons.push(button("archive-unpack-inside", label, None, ButtonKind::Primary, ready, p).on_click(cx.listener(|this, _, _, cx| this.unpack_inside(cx))).into_any_element());
            }
            About::Contents { add, .. } => {
                if ui.can_pick() {
                    let label = if ui.busy { t("exploreExt.archiveExtracting").to_string() } else { fill("native.takeSelected", &[("count", &ui.picked.len().to_string())]) };
                    let ready = !ui.busy && !ui.picked.is_empty();
                    buttons.push(button("archive-take", &label, None, ButtonKind::Primary, ready, p).on_click(cx.listener(|this, _, _, cx| this.take_from_zip(cx))).into_any_element());
                }
                if !add.is_empty() {
                    let label = t("exploreExt.rowAddToDownloads");
                    buttons.push(button("archive-add", label, None, ButtonKind::Primary, true, p).on_click(cx.listener(|this, _, _, cx| this.add_previewed(cx))).into_any_element());
                }
            }
        }
        self.dialog(Tone::Info, ic::LAYERS, title, "", 520.0, body, dialog_buttons("", buttons, p), p, cx)
    }

    fn contents_body(&self, body: Div, ui: &LookUi, found: &Value, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let read = found["read_bytes"].as_u64().filter(|bytes| *bytes > 0 && ui.note.is_none());
        let locked = found["encrypted"] == true;
        body.children(found["error"].as_str().map(|code| notice("archive-problem", Tone::Warn, problem(code), p)))
            .children(self.archive_files(ui, found["files"].as_u64().unwrap_or_default(), p, cx))
            .children(totals(found).map(|text| sentence(if locked { format!("{text} · {}", t("native.enterPasswordPlain")) } else { text }, p)))
            .children(ui.is_cut().then(|| notice("archive-cut", Tone::Warn, t("native.archiveListCut"), p)))
            .children(read.map(|bytes| faint(fill("native.readFromSite", &[("size", &format_bytes(bytes))]), p)))
    }

    fn inside_body(&self, body: Div, ui: &LookUi, found: &Value, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let chosen = ui.chosen_archive();
        let is_chosen = |archive: &Value| chosen.is_some_and(|c| c["path"] == archive["path"]);
        let rows: Vec<_> = ui.archives().iter().enumerate().map(|(n, a)| self.inner_archive(n, a, is_chosen(a), ui.busy, p, cx)).collect();
        let body = body.children(rows.is_empty().then(|| sentence(t("native.noArchivesInside"), p))).children(rows);
        let Some(archive) = chosen else { return body };
        let problem = archive["error"].is_string().then(|| if archive["encrypted"] == true { t("native.archiveLocked") } else { t("native.archiveUnreadable") });
        let after = if found["deletes_archives"] == true { t("native.archiveDeletedAfter") } else { t("native.archiveKeptAfter") };
        body.children(self.archive_files(ui, archive["files"].as_u64().unwrap_or_default(), p, cx))
            .children(problem.map(|text| notice("archive-problem", Tone::Warn, text, p)))
            .child(faint(after, p))
    }
}
