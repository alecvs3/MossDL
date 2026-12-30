//! The Add download window. It shows what `add_state.rs` knows; `add_actions.rs` does the work.

use gpui_kit::component::input::{Enter, Input, Textarea};
use gpui_kit::*;
use mossdl_ui_model::packages::archive_part;

use crate::add_parts::{file_card, hints, page_card, tick_line};
use crate::add_state::{Answer, Entry, Found, Inputs};
use crate::dialog::{dlg, notice, spinner, Tone};
use crate::explore_parts::press;
use crate::explore_url::{host_of, leaf_name};
use crate::form_parts::hint;
use crate::i18n::{fill, t};
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

impl MossdlAppView {
    pub(crate) fn render_add_dialog(&self, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let Some(inputs) = &self.add_ui.inputs else {
            // The boxes are made as the window opens, so this is never drawn.
            return self.dialog(Tone::Info, ic::PLUS, t("shellExt.addUrlTitle"), "", 640.0, div(), div(), p, cx);
        };
        let body = div()
            .flex()
            .flex_col()
            .gap(dlg(12.0))
            .child(self.link_box(inputs, p, window, cx))
            .children(self.add_notices(p))
            .child(self.add_details(inputs, p, window, cx))
            .children(self.archive_choices(p, cx));
        let footer = self.add_footer(inputs, p, window, cx);
        self.dialog(Tone::Info, ic::PLUS, t("shellExt.addUrlTitle"), t("shellExt.addUrlSubtitle"), 640.0, body, footer, p, cx)
            .children(self.render_media_menu(p, cx))
    }

    fn link_box(&self, inputs: &Inputs, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> Div {
        let focused = inputs.links.read(cx).focus_handle(cx).is_focused(window);
        let rows = if self.add_ui.entries.len() > 1 { 4.0 } else { 2.0 };
        div()
            .flex()
            .flex_col()
            .child(div().mb(dlg(6.0)).text_size(dlg(11.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_secondary).child(t("shellExt.addUrlLinkLabel")))
            .child(
                div()
                    .debug_selector(|| "add-links".into())
                    // The box passes Enter on after reporting it, and the key would then type a line break.
                    .on_action(|_: &Enter, _, cx| cx.stop_propagation())
                    .rounded(px(5.0))
                    .bg(p.bg_surface_2)
                    .border_1()
                    .border_color(if focused { p.fg_accent } else { p.border })
                    .overflow_hidden()
                    .child(
                        Textarea::new(&inputs.links)
                            .appearance(false)
                            .aria_label(t("shellExt.addUrlLinksAria"))
                            .text_size(dlg(12.0))
                            .h(dlg(rows * 18.6 + 18.0)),
                    ),
            )
            .child(self.link_status(p, cx))
    }

    /// Always there, so nothing below it moves when it changes.
    fn link_status(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let ui = &self.add_ui;
        let waiting = ui.entries.iter().filter(|e| e.answer == Answer::Waiting).count();
        let line = div()
            .debug_selector(|| "add-status".into())
            .mt(dlg(6.0))
            .min_h(dlg(18.0))
            .flex()
            .flex_row()
            .items_center()
            .gap(dlg(6.0))
            .text_size(dlg(10.5))
            .text_color(p.fg_muted);
        if waiting > 0 {
            let checking = ui.single().map_or_else(
                || fill("shellExt.addUrlCheckingLinks", &[("count", &ui.entries.len().to_string())]),
                |one| {
                    let host = host_of(&one.url);
                    if host.is_empty() { t("common.checking").into() } else { fill("shellExt.addUrlCheckingHost", &[("host", &host)]) }
                },
            );
            let then = if ui.add_when_checked { format!(" {}", t("native.addWhenChecked")) } else { String::new() };
            return line.child(spinner("add-checking", 11.0, p.fg_muted)).child(format!("{checking}{then}"));
        }
        if ui.from_clipboard {
            return line.child(icon(ic::CLIPBOARD_LIST, 11.0, p.fg_muted)).child(t("shellExt.addUrlPastedFromClipboard")).child(
                press("add-clear", Role::Button, t("shellExt.addUrlClearLink"))
                    .underline()
                    .cursor_pointer()
                    .text_color(p.fg_accent)
                    .child(t("shellExt.addUrlClearLink"))
                    .on_click(cx.listener(|this, _, window, cx| this.set_links(String::new(), window, cx))),
            );
        }
        if ui.entries.len() > 1 {
            return line.child(icon(ic::LINK, 11.0, p.fg_muted)).child(fill("shellExt.addUrlLinksFound", &[("count", &ui.entries.len().to_string())]));
        }
        line
    }

    fn add_notices(&self, p: UiPalette) -> Vec<Div> {
        let mut notes = Vec::new();
        let Some(entry) = self.add_ui.single() else { return notes };
        if let Answer::Failed(error) = &entry.answer {
            let error = error.trim_end_matches('.');
            let text = fill("shellExt.addUrlCheckFailedNotice", &[("error", error)]);
            notes.push(notice("add-failed", Tone::Warn, text, p));
        }
        let Some(found) = entry.found() else { return notes };
        if let Some((url, hops)) = &found.unwrapped {
            notes.push(notice("add-unwrapped", Tone::Info, match *hops {
                1 => fill("shellExt.addUrlUnwrappedOneStep", &[("host", &host_of(url))]),
                n => fill("shellExt.addUrlUnwrappedManySteps", &[("host", &host_of(url)), ("hops", &n.to_string())]),
            }, p));
        }
        if !found.redirected_from.is_empty() {
            notes.push(notice("add-redirected", Tone::Info, fill("shellExt.addUrlRedirectedFrom", &[("host", &host_of(&found.redirected_from))]), p));
        }
        if !found.message.is_empty() && matches!(found.kind.as_str(), "unsupported" | "shortlink" | "unknown") {
            let tone = if found.kind == "unsupported" { Tone::Error } else { Tone::Warn };
            notes.push(notice("add-message", tone, found.message.clone(), p));
        }
        notes
    }

    /// The part that depends on what the links are.
    fn add_details(&self, inputs: &Inputs, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> Div {
        let ui = &self.add_ui;
        if ui.entries.is_empty() {
            return hints(p);
        }
        if ui.entries.len() > 1 {
            return self.render_add_list(p, cx);
        }
        match (ui.found(), ui.found().map_or("", |f| f.kind.as_str())) {
            (Some(found), "hoster" | "file" | "shortlink" | "unknown") => {
                let focused = inputs.name.read(cx).focus_handle(cx).is_focused(window);
                if found.is_media() {
                    self.render_media_card(found, &inputs.name, focused, p, cx)
                } else {
                    file_card(found, &inputs.name, focused, p)
                }
            }
            (Some(found), "folder") => self.render_add_tree(found, p, cx),
            (Some(Found { page: Some(page), .. }), "page") => page_card(page, p),
            _ => div(),
        }
    }

    /// Shown once a link is part of a split archive.
    fn archive_choices(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        if !self.add_ui.has_parts() {
            return None;
        }
        let now = self.chosen_archive();
        let part = self.add_ui.single().and_then(|e| archive_part(&e.name()));
        let extract = match part {
            Some((_, n)) => fill("shellExt.addUrlMultipartExtractLabel", &[("part", &n.to_string())]),
            None => t("shellExt.addUrlBatchMultipartExtractLabel").into(),
        };
        let line = |id: &'static str, label: String, on: bool, set: fn(&mut crate::explore_requests::ArchiveSettings), cx: &mut Context<Self>| {
            tick_line(id, label, on, p).on_click(cx.listener(move |this, _, _, cx| {
                let mut chosen = this.chosen_archive();
                set(&mut chosen);
                this.add_ui.archive = Some(chosen);
                cx.notify();
            }))
        };
        let folder = t("shellExt.archiveKeepInSingleFolder").to_string();
        let delete = t("shellExt.archiveDeletePartsAfterExtract").to_string();
        Some(
            div()
                .flex()
                .flex_col()
                .gap(dlg(6.0))
                .child(line("add-subfolder", folder, now.subfolder, |a| a.subfolder = !a.subfolder, cx))
                .child(line("add-extract", extract, now.extract, |a| a.extract = !a.extract, cx))
                .children(now.extract.then(|| line("add-delete-parts", delete, now.delete_after, |a| a.delete_after = !a.delete_after, cx).ml(dlg(20.0)))),
        )
    }

    fn add_footer(&self, inputs: &Inputs, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> Div {
        let ui = &self.add_ui;
        let folder = inputs.folder.read(cx);
        let focused = folder.focus_handle(cx).is_focused(window);
        let plan = self.add_plan(cx).len();
        let busy = ui.checking() || ui.adding;
        let ready = plan > 0 && !busy && !folder.value().trim().is_empty();
        let page = ui.found().is_some_and(Found::is_page);
        let label = match ui.single().map(|e| &e.answer) {
            _ if ui.adding => t("shellExt.addUrlAddingEllipsis").into(),
            _ if ui.checking() => t("common.checking").into(),
            Some(Answer::Found(found)) if found.kind == "page" => t("shellExt.addUrlDownloadHtml").into(),
            Some(Answer::Failed(_)) => t("shellExt.addUrlAddAnyway").into(),
            _ if plan > 1 => fill("shellExt.addUrlDownloadFilesCount", &[("count", &plan.to_string())]),
            _ => t("shellExt.addUrlDownload").to_string(),
        };
        let kind = if page { ButtonKind::Secondary } else { ButtonKind::Primary };
        let download = button("add-url-submit", &label, None, kind, ready, p)
            .min_w(dlg(90.0))
            .on_click(cx.listener(|this, _, window, cx| this.add_submit(window, cx)));
        let explore = ui.found().and_then(Found::explore_target).map(|_| {
            let kind = if page { ButtonKind::Primary } else { ButtonKind::Secondary };
            button("add-explore", t("shellExt.openInExplore"), None, kind, !busy, p)
                .tooltip(hint(t("shellExt.addUrlOpenInExploreTitle")))
                .on_click(cx.listener(|this, _, window, cx| this.add_explore(window, cx)))
        });
        // The main button is always the last one.
        let (first, last) = if page { (Some(download), explore) } else { (explore, Some(download)) };
        div()
            .flex()
            .flex_col()
            .gap(dlg(10.0))
            .child(
                div()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(dlg(8.0))
                    .child(div().flex_none().text_size(dlg(11.0)).text_color(p.fg_muted).child(t("shellExt.saveTo")))
                    .child(icon(ic::FOLDER, 13.0, p.fg_subtle))
                    .child(add_field("add-folder", focused, p).flex_1().child(
                        Input::new(&inputs.folder).appearance(false).aria_label(t("shellExt.saveToFolderAria")).text_size(dlg(11.0)),
                    ))
                    .child(
                        button("add-url-browse", t("shellExt.browseEllipsis"), None, ButtonKind::Secondary, !ui.adding, p)
                            .h(dlg(28.0))
                            .on_click(cx.listener(|this, _, window, cx| this.add_browse(window, cx))),
                    ),
            )
            .child(
                div()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(dlg(8.0))
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .truncate()
                            .text_size(dlg(10.0))
                            .text_color(p.fg_subtle)
                            .child(if page { t("shellExt.addUrlHintEnterExplore") } else { t("shellExt.addUrlHintEnterAdd") }),
                    )
                    .child(self.dialog_cancel(p, cx))
                    .children(first)
                    .children(last),
            )
    }
}

/// The frame of a one-line box in this window.
pub fn add_field(id: &'static str, focused: bool, p: UiPalette) -> ObservedStatefulDiv {
    div()
        .id(id)
        .observe()
        .debug_selector(move || id.into())
        .min_w_0()
        .h(dlg(28.0))
        .rounded(px(5.0))
        .border_1()
        .border_color(if focused { p.fg_accent } else { p.border })
        .bg(p.bg_surface_2)
        .flex()
        .items_center()
        .overflow_hidden()
}

/// What a line of the list says about its link, and whether that is bad news.
pub fn entry_text(entry: &Entry) -> (String, bool) {
    match &entry.answer {
        Answer::Waiting => (t("common.checking").into(), false),
        Answer::Failed(error) => (error.clone(), true),
        Answer::Found(found) => match found.kind.as_str() {
            "page" => (t("shellExt.addUrlBatchWebPageHint").into(), false),
            "unsupported" => (found.message.clone(), true),
            "hoster" if !found.provider_name.is_empty() => (format!("{} · {}", found.provider_name, host_of(&found.url)), false),
            _ => (format!("{} · {}", found.kind_label(), host_of(&found.url)), false),
        },
    }
}

/// The site whose picture stands beside a link.
pub fn site_id(found: Option<&Found>, url: &str) -> (String, String) {
    let host = host_of(url);
    let id = found.map(|f| f.provider.clone()).filter(|id| !id.is_empty() && !matches!(id.as_str(), "generic" | "media"));
    let id = id.or_else(|| crate::explore_url::file_host(&host).map(str::to_string)).unwrap_or_else(|| host.clone());
    let name = if host.is_empty() { leaf_name(url) } else { host };
    (id, name)
}
