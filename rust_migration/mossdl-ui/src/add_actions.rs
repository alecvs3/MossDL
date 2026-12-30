//! What the Add window does: read the links, ask the engine about each, and add them.

use std::collections::HashSet;
use std::time::Duration;

use gpui_kit::component::input::{InputEvent, InputState, TextareaState};
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use serde_json::{json, Value};

use crate::add_links::split_links;
use crate::add_state::{AddUi, Answer, Entry, Found, Inputs, Planned};
use crate::add_tree::Tree;
use crate::clipboard::copied_text;
use crate::explore_requests::ArchiveSettings;
use crate::i18n::{fill, t, tn};
use crate::live::EngineApi;
use crate::shell_view::MossdlAppView;
use crate::toast::ToastAction;

pub const ADD_DIALOG: &str = "Add URL";
/// Wait for a pause in typing before asking about a link; a pasted one is asked about at once.
const TYPING_PAUSE: Duration = Duration::from_millis(350);
/// A long list must not take every worker thread.
const CHECKS_AT_ONCE: usize = 4;

/// A link that was already in Downloads.
struct Known {
    planned: Planned,
    status: String,
    id: String,
    name: String,
    path: Option<String>,
}

#[derive(Default)]
struct Report {
    added: usize,
    known: Vec<Known>,
    failed: Vec<(Planned, String)>,
}

fn add_all(engine: &dyn EngineApi, plan: Vec<Planned>, folder: &str, archive: ArchiveSettings, again: bool) -> Report {
    let mut report = Report::default();
    for planned in plan {
        let answer = engine.request("add_task", planned.params(folder, archive, again)).and_then(|task| {
            let duplicate = &task["duplicate"];
            if duplicate.is_object() {
                let text = |v: &Value| v.as_str().map(str::to_string).filter(|t| !t.is_empty());
                return Ok(Some(Known {
                    status: text(&duplicate["status"]).unwrap_or_default(),
                    id: text(&duplicate["existing_task_id"]).or(text(&task["id"])).unwrap_or_default(),
                    name: text(&task["display_name"]).unwrap_or_else(|| planned.url.clone()),
                    path: text(&duplicate["path"]),
                    planned: planned.clone(),
                }));
            }
            engine.request("download_task", json!({ "id": task["id"] })).map(|_| None)
        });
        match answer {
            Ok(None) => report.added += 1,
            Ok(Some(known)) => report.known.push(known),
            Err(error) => report.failed.push((planned, error)),
        }
    }
    report
}

impl MossdlAppView {
    pub(crate) fn archive_settings(&self) -> ArchiveSettings {
        let on = |key: &str| self.model.settings.get_bool("general", key).unwrap_or(true);
        ArchiveSettings { extract: on("autoExtractArchives"), subfolder: on("packageSubfolder"), delete_after: on("deleteArchivesAfterExtract") }
    }

    pub(crate) fn chosen_archive(&self) -> ArchiveSettings {
        self.add_ui.archive.unwrap_or_else(|| self.archive_settings())
    }

    /// Makes the boxes when the window has just opened and drops them, with late answers, when it closed.
    pub(crate) fn sync_add(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let open = self.model.modal_stack.iter().any(|m| m == ADD_DIALOG);
        if open && self.add_ui.media.looked.is_some() {
            self.follow_media_install(cx);
        }
        if open && self.add_ui.inputs.is_none() {
            self.open_add(window, cx);
        } else if !open && self.add_ui.inputs.is_some() {
            if !self.add_ui.adding {
                self.dismiss_cancelled_capture(cx);
            }
            self.add_ui = AddUi { run: self.add_ui.run + 1, adding: self.add_ui.adding, ..AddUi::default() };
        }
    }

    /// A fresh window with the clipboard's links, if it has any.
    fn open_add(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let links = cx.new(|cx| TextareaState::new(window, cx).placeholder(t("shellExt.addUrlPastePlaceholder")).submit_on_enter(true));
        let name = cx.new(|cx| InputState::new(window, cx).placeholder(t("shellExt.addUrlNamePlaceholder")));
        let folder = cx.new(|cx| InputState::new(window, cx).placeholder(t("shellExt.toolbarFolder")));
        let mut events = vec![
            cx.subscribe_in(&links, window, |this, _, event: &InputEvent, window, cx| match event {
                InputEvent::Change => this.links_changed(window, cx),
                InputEvent::PressEnter { shift: false, .. } => this.add_enter(window, cx),
                _ => {}
            }),
        ];
        for input in [&name, &folder] {
            events.push(cx.subscribe_in(input, window, |this, _, event: &InputEvent, window, cx| {
                if matches!(event, InputEvent::PressEnter { .. }) {
                    this.add_enter(window, cx);
                }
                cx.notify();
            }));
        }
        links.update(cx, |state, cx| state.focus(window, cx));
        let run = self.add_ui.run + 1;
        let adding = self.add_ui.adding;
        self.add_ui = AddUi { run, adding, inputs: Some(Inputs { links: links.clone(), name, folder, _events: events }), ..AddUi::default() };
        self.fill_folder(window, cx);
        let copied = copied_text(cx).map(|text| split_links(&text)).unwrap_or_default();
        if !copied.is_empty() {
            self.set_links(copied.join("\n"), window, cx);
            self.add_ui.from_clipboard = true;
        }
    }

    fn fill_folder(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(folder) = self.model.settings.get_str("general", "savePath").filter(|p| !p.is_empty()).map(str::to_string) {
            return self.set_folder(folder, window, cx);
        }
        let handle = window.window_handle();
        self.work(cx, |engine| engine.request("get_download_directory", json!({})), move |this, answer, cx| {
            let folder = match answer {
                Ok(answer) => answer["path"].as_str().unwrap_or_default().to_string(),
                Err(error) => return this.push_toast(error),
            };
            let untouched = this.add_ui.inputs.as_ref().is_some_and(|i| i.folder.read(cx).value().is_empty());
            if untouched {
                this.with_window(handle, cx, move |this, window, cx| this.set_folder(folder, window, cx));
            }
        });
    }

    fn set_folder(&mut self, folder: String, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(inputs) = &self.add_ui.inputs {
            inputs.folder.update(cx, |state, cx| state.set_value(folder, window, cx));
        }
    }

    /// Runs `job` with the window, from an answer that arrived without one.
    pub(crate) fn with_window(&mut self, handle: AnyWindowHandle, cx: &mut Context<Self>, job: impl FnOnce(&mut Self, &mut Window, &mut Context<Self>) + 'static) {
        let view = cx.entity();
        // Later in this turn, because the view is still in use here.
        cx.defer(move |cx| {
            if let Err(error) = handle.update(cx, |_, window, cx| view.update(cx, |this, cx| job(this, window, cx))) {
                eprintln!("[mossdl-ui] the window closed before an answer for the Add window: {error}");
            }
        });
    }

    pub(crate) fn add_browse(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(inputs) = &self.add_ui.inputs else { return };
        let current = Some(inputs.folder.read(cx).value().to_string()).filter(|f| !f.is_empty()).map(Into::into);
        let handle = window.window_handle();
        self.work(cx, move |_| Ok(crate::folder_picker::pick_directory(current)), move |this, answer, cx| match answer {
            Ok(Some(folder)) => {
                let folder = folder.to_string_lossy().into_owned();
                this.with_window(handle, cx, move |this, window, cx| this.set_folder(folder, window, cx));
            }
            Ok(None) => {}
            Err(error) => this.push_toast(error),
        });
    }

    /// Puts other links in the box, for example one of a list to look at alone.
    pub(crate) fn set_links(&mut self, text: String, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(inputs) = &self.add_ui.inputs {
            inputs.links.clone().update(cx, |state, cx| {
                let end = text.len();
                state.set_value(text, window, cx);
                // Typing goes on after the links, not in front of them.
                state.set_selected_range(end..end, cx);
                state.focus(window, cx);
            });
            self.links_changed(window, cx);
        }
    }

    fn links_changed(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(inputs) = &self.add_ui.inputs else { return };
        let links = split_links(&inputs.links.read(cx).value());
        let before: Vec<&String> = self.add_ui.entries.iter().map(|e| &e.url).collect();
        if links.iter().collect::<Vec<_>>() == before {
            return;
        }
        // One more character is typing; anything else was pasted.
        let length = |links: &[&String]| links.iter().map(|l| l.len()).sum::<usize>();
        let typed = length(&links.iter().collect::<Vec<_>>()).abs_diff(length(&before)) <= 1;
        inputs.name.update(cx, |state, cx| state.set_value("", window, cx));
        let ui = &mut self.add_ui;
        ui.run += 1;
        ui.entries = links.into_iter().map(|url| Entry { url, answer: Answer::Waiting }).collect();
        ui.skipped = HashSet::new();
        ui.tree = None;
        (ui.media.looked, ui.media.menu) = (None, None);
        ui.offered_name.clear();
        (ui.next, ui.started, ui.add_when_checked, ui.from_clipboard) = (0, false, false, false);
        cx.notify();
        if !typed {
            return self.start_checks(window, cx);
        }
        let (run, handle) = (self.add_ui.run, window.window_handle());
        let pause = cx.background_executor().timer(TYPING_PAUSE);
        cx.spawn(async move |this, cx| {
            pause.await;
            // The window can close first.
            let _ = this.update(cx, |this, cx| {
                if this.add_ui.run == run {
                    this.with_window(handle, cx, |this, window, cx| this.start_checks(window, cx));
                }
            });
        })
        .detach();
    }

    fn start_checks(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if !std::mem::replace(&mut self.add_ui.started, true) {
            for _ in 0..CHECKS_AT_ONCE {
                self.check_next(window.window_handle(), cx);
            }
        }
    }

    fn check_next(&mut self, handle: AnyWindowHandle, cx: &mut Context<Self>) {
        let (run, n) = (self.add_ui.run, self.add_ui.next);
        let Some(url) = self.add_ui.entries.get(n).map(|e| e.url.clone()) else { return };
        self.add_ui.next += 1;
        let asked = url.clone();
        self.work(cx, move |engine| engine.request("intake_analyze", json!({ "url": url })), move |this, answer, cx| {
            if this.add_ui.run != run {
                return;
            }
            this.add_ui.entries[n].answer = match answer {
                Ok(answer) => Answer::Found(Box::new(Found::read(&asked, &answer))),
                Err(error) => Answer::Failed(error),
            };
            this.check_next(handle, cx);
            this.with_window(handle, cx, |this, window, cx| this.checked(window, cx));
        });
    }

    /// An answer arrived: offer its name, list a folder, or go on with an early Enter.
    fn checked(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let found = self.add_ui.found().cloned();
        if let (Some(found), Some(inputs)) = (&found, &self.add_ui.inputs) {
            if inputs.name.read(cx).value().is_empty() {
                self.add_ui.offered_name = found.file_name();
                let name = self.add_ui.offered_name.clone();
                inputs.name.update(cx, |state, cx| state.set_value(name, window, cx));
            }
        }
        if let Some(found) = found.filter(|_| self.add_ui.is_folder() && self.add_ui.tree.is_none()) {
            let (run, handle) = (self.add_ui.run, window.window_handle());
            return self.work(cx, move |engine| engine.request("enumerate", json!({ "url": found.url })), move |this, answer, cx| {
                if this.add_ui.run == run {
                    this.add_ui.tree = Some(answer.map(|list| Tree::from_items(list.as_array().map_or(&[][..], Vec::as_slice))));
                    this.with_window(handle, cx, |this, window, cx| this.go_on(window, cx));
                }
            });
        }
        if let Some(found) = self.add_ui.found().filter(|f| f.is_media()).cloned() {
            self.look_at_media(&found, window.window_handle(), cx);
        }
        self.go_on(window, cx);
    }

    fn go_on(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if !self.add_ui.checking() && std::mem::take(&mut self.add_ui.add_when_checked) && self.add_ui.nothing_to_decide() {
            self.add_submit(window, cx);
        }
    }

    fn add_enter(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if self.add_ui.checking() {
            self.add_ui.add_when_checked = true;
            self.start_checks(window, cx);
        } else if self.add_ui.found().is_some_and(Found::is_page) {
            self.add_explore(window, cx);
        } else {
            self.add_submit(window, cx);
        }
        cx.notify();
    }

    pub(crate) fn add_plan(&self, cx: &App) -> Vec<Planned> {
        let name = self.add_ui.inputs.as_ref().map(|i| i.name.read(cx).value().to_string()).unwrap_or_default();
        self.add_ui.plan(&name, self.chosen_archive(), &self.media_options())
    }

    pub(crate) fn add_submit(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(inputs) = &self.add_ui.inputs else { return };
        let folder = inputs.folder.read(cx).value().trim().to_string();
        let plan = self.add_plan(cx);
        // The button is grey in all of these cases.
        if self.add_ui.checking() || self.add_ui.adding || plan.is_empty() || folder.is_empty() {
            return;
        }
        self.keep_media_choices(cx);
        self.add_planned(plan, folder, false, window, cx);
    }

    /// Adds links that were not looked at in the Add window, to the usual folder.
    pub(crate) fn add_links(&mut self, links: Vec<String>, window: &mut Window, cx: &mut Context<Self>) {
        let archive = self.archive_settings();
        self.add_planned(links.iter().map(|url| Planned::plain(url, archive)).collect(), String::new(), false, window, cx);
    }

    /// Ctrl+Shift+V: adds the copied links at once, or opens the window when there are none.
    pub(crate) fn add_from_clipboard(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let links = copied_text(cx).map(|text| split_links(&text)).unwrap_or_default();
        if links.is_empty() {
            self.dispatch_with_window(UiAction::OpenModal(ADD_DIALOG.into()), Some(window), cx);
        } else {
            self.add_links(links, window, cx);
        }
    }

    /// An empty `folder` means the default one.
    fn add_planned(&mut self, plan: Vec<Planned>, folder: String, again: bool, window: &mut Window, cx: &mut Context<Self>) {
        let (run, handle, archive) = (self.add_ui.run, window.window_handle(), self.chosen_archive());
        self.add_ui.adding = true;
        let used = folder.clone();
        let captured = plan.iter().any(|planned| planned.captured.is_some());
        self.work(
            cx,
            move |engine| {
                let folder = match folder.is_empty() {
                    true => engine.request("get_download_directory", json!({}))?["path"].as_str().unwrap_or_default().to_string(),
                    false => folder,
                };
                Ok(add_all(engine, plan, &folder, archive, again))
            },
            move |this, answer, cx| {
                this.add_ui.adding = false;
                if captured {
                    this.read_captures(cx);
                }
                match answer {
                    Ok(report) => this.with_window(handle, cx, move |this, window, cx| this.added(report, used, run, window, cx)),
                    Err(error) => this.push_toast(error),
                }
                this.refresh(cx);
            },
        );
    }

    fn added(&mut self, report: Report, folder: String, run: u64, window: &mut Window, cx: &mut Context<Self>) {
        let open = self.model.modal_stack.iter().any(|m| m == ADD_DIALOG);
        // Other links typed meanwhile are the next ones: leave them and the window alone.
        if open && self.add_ui.run == run {
            if report.failed.is_empty() {
                self.close_modal(ADD_DIALOG);
                self.dispatch_with_window(UiAction::Navigate("downloads".into()), Some(window), cx);
            } else if report.failed.len() < self.add_ui.entries.len() {
                let left: Vec<&str> = report.failed.iter().map(|(planned, _)| planned.pasted.as_str()).collect();
                self.set_links(left.join("\n"), window, cx);
            }
        }
        let mut said = Vec::new();
        match report.added {
            0 => {}
            1 => said.push(t("native.downloadAdded").to_string()),
            count => said.push(tn("native.downloadsAdded", count)),
        }
        if let Some((_, error)) = report.failed.first() {
            let many = report.failed.len() > 1 || report.added > 0;
            said.push(if many { format!("{}: {}: {error}", t("downloads.status.failed"), tn("common.itemCount", report.failed.len())) } else { error.clone() });
        }
        let mut actions = Vec::new();
        if !report.known.is_empty() {
            said.push(known_text(&report.known));
            let path = report.known[0].path.clone().filter(|_| report.known.len() == 1 && report.known[0].status == "finished");
            let ids: Vec<String> = report.known.iter().map(|k| k.id.clone()).collect();
            let again: Vec<Planned> = report.known.into_iter().filter(|k| k.status != "retried").map(|k| k.planned).collect();
            let label = if path.is_some() { t("shellExt.dupDownloadAgain") } else { t("shellExt.addUrlAddAnyway") };
            actions.push(match path {
                Some(path) => ToastAction::new(t("downloads.actions.revealInFolder"), move |this, _, cx| this.reveal_file(path.clone(), cx)),
                None => ToastAction::new(t("shellExt.menuView"), move |this, window, cx| this.show_downloads(&ids, window, cx)),
            });
            if !again.is_empty() {
                actions.push(ToastAction::new(label, move |this, window, cx| this.add_planned(again.clone(), folder.clone(), true, window, cx)));
            }
        }
        self.push_toast_with(said.join(" · "), actions);
    }

    /// Goes to these downloads and selects them.
    fn show_downloads(&mut self, ids: &[String], window: &mut Window, cx: &mut Context<Self>) {
        self.dispatch_with_window(UiAction::Navigate("downloads".into()), Some(window), cx);
        self.model.search_query.clear();
        self.model.selection.selected_ids = ids.iter().cloned().collect();
        self.model.selection.focused_id = ids.first().cloned();
        if let Some(id) = ids.first() {
            self.scroll_to_download(id);
        }
    }

    pub(crate) fn add_explore(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(target) = self.add_ui.found().and_then(Found::explore_target).map(str::to_string) else { return };
        self.close_modal(ADD_DIALOG);
        self.dispatch_with_window(UiAction::Navigate("explore".into()), Some(window), cx);
        self.explore_address(&target, cx);
    }
}

fn known_text(known: &[Known]) -> String {
    if let [one] = known {
        let what = match one.status.as_str() {
            "finished" => "shellExt.dupFinished",
            "retried" => "shellExt.dupRetrying",
            _ => "shellExt.dupAlready",
        };
        return fill(what, &[("name", &one.name)]);
    }
    let retried = known.iter().filter(|k| k.status == "retried").count();
    let parts = [("shellExt.dupAlready", known.len() - retried), ("shellExt.dupRetrying", retried)];
    parts.iter().filter(|(_, count)| *count > 0).map(|(what, count)| fill(what, &[("name", &count.to_string())])).collect::<Vec<_>>().join(" · ")
}
