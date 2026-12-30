//! Asks for the password of archives that stopped at one, one archive after the other.

use gpui_kit::component::input::{Input, InputEvent, InputState};
use gpui_kit::*;
use serde_json::{json, Value};

use crate::add_parts::tick_line;
use crate::add_view::add_field;
use crate::archive_retry::Stopped;
use crate::confirm_view::dialog_buttons;
use crate::dialog::{dlg, notice, Tone};
use crate::explore_parts::press;
use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObservedStatefulDiv;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

pub(crate) const ARCHIVE_PASSWORD: &str = "Archive password";

pub(crate) struct PasswordUi {
    jobs: Vec<Stopped>,
    /// Another folder to unpack into.
    folder: Option<String>,
    at: usize,
    input: Entity<InputState>,
    /// The state of the job that the answer is for; `None` until the engine told it.
    revision: Option<i64>,
    suggestions: Value,
    remember: bool,
    busy: bool,
    error: Option<String>,
    /// Counts the archives asked about, so a late answer is not used for the next one.
    run: u64,
    window: AnyWindowHandle,
    _events: Subscription,
}

impl MossdlAppView {
    pub(crate) fn locked_archives(&self, ids: &[String]) -> Vec<Stopped> {
        self.stopped_archives(ids).into_iter().filter(|archive| archive.password.is_some()).collect()
    }

    pub(crate) fn ask_archive_password(&mut self, ids: &[String], window: &mut Window, cx: &mut Context<Self>) {
        let jobs = self.locked_archives(ids);
        if jobs.is_empty() {
            return self.push_toast(t("native.notWaiting"));
        }
        self.ask_password_for(jobs, None, window, cx);
    }

    pub(crate) fn ask_password_for(&mut self, jobs: Vec<Stopped>, folder: Option<String>, window: &mut Window, cx: &mut Context<Self>) {
        let input = cx.new(|cx| InputState::new(window, cx).placeholder(t("native.enterPasswordPlain")).masked(true));
        let _events = cx.subscribe(&input, |this, _, event: &InputEvent, cx| match event {
            InputEvent::PressEnter { .. } => this.send_archive_password(cx),
            InputEvent::Change => cx.notify(),
            _ => {}
        });
        input.update(cx, |state, cx| state.focus(window, cx));
        self.password_ui =
            Some(PasswordUi { jobs, folder, at: 0, input, revision: None, suggestions: Value::Null, remember: false, busy: false, error: None, run: 0, window: window.window_handle(), _events });
        self.model.open_modal(ARCHIVE_PASSWORD);
        self.load_locked(cx);
    }

    /// Closed with Esc or a click beside it.
    pub(crate) fn sync_password(&mut self) {
        if self.password_ui.is_some() && !self.model.modal_stack.iter().any(|open| open == ARCHIVE_PASSWORD) {
            self.password_ui = None;
        }
    }

    fn load_locked(&mut self, cx: &mut Context<Self>) {
        let Some(ui) = self.password_ui.as_mut() else { return };
        let Some(archive) = ui.jobs.get(ui.at).cloned() else {
            self.password_ui = None;
            self.close_modal(ARCHIVE_PASSWORD);
            return cx.notify();
        };
        ui.run += 1;
        (ui.revision, ui.suggestions, ui.remember, ui.busy, ui.error) = (None, Value::Null, false, false, None);
        let (run, job) = (ui.run, archive.job.clone());
        self.call("list_archive_jobs", json!({ "task_id": archive.task }), cx, move |this, answer, _| {
            let Some(ui) = this.password_ui.as_mut().filter(|ui| ui.run == run) else { return };
            let found = answer.map(|jobs| {
                let waiting = jobs.as_array().into_iter().flatten().find(|j| j["id"] == job.as_str() && j["state"] == "needs_user");
                waiting.and_then(|j| j["revision"].as_i64())
            });
            match found {
                Ok(Some(revision)) => ui.revision = Some(revision),
                Ok(None) => ui.error = Some(t("native.notWaitingClose").into()),
                Err(error) => ui.error = Some(fill("native.lookFail", &[("error", &error.to_string())])),
            }
        });
        self.call("archive_password_suggestions", json!({ "job_id": archive.job }), cx, move |this, answer, _| {
            let Some(ui) = this.password_ui.as_mut().filter(|ui| ui.run == run) else { return };
            match answer {
                Ok(answer) => ui.suggestions = answer,
                // Typing still works without them.
                Err(error) => eprintln!("[mossdl-ui] no archive password suggestions: {error}"),
            }
        });
    }

    fn next_locked(&mut self, cx: &mut Context<Self>) {
        let Some(ui) = self.password_ui.as_mut() else { return };
        ui.at += 1;
        let handle = ui.window;
        self.load_locked(cx);
        self.with_window(handle, cx, |this, window, cx| match &this.password_ui {
            Some(ui) => ui.input.update(cx, |state, cx| {
                state.set_value("", window, cx);
                state.focus(window, cx);
            }),
            None => this.refocus_root(window, cx),
        });
        cx.notify();
    }

    pub(crate) fn send_archive_password(&mut self, cx: &mut Context<Self>) {
        let Some(ui) = self.password_ui.as_mut() else { return };
        let password = ui.input.read(cx).value().to_string();
        let (Some(revision), Some(archive)) = (ui.revision, ui.jobs.get(ui.at)) else { return };
        if ui.busy || password.is_empty() {
            return;
        }
        (ui.busy, ui.error) = (true, None);
        let (run, job, remember, folder) = (ui.run, archive.job.clone(), ui.remember, ui.folder.clone());
        self.work(
            cx,
            move |engine| {
                let kept = engine.request("secret_put", json!({ "value": password, "kind": "archive_password" }))?;
                let mut params = json!({ "job_id": job, "password_ref": kept["credential_ref"], "expected_revision": revision });
                if remember {
                    params["remember_for_origin"] = json!(true);
                }
                if let Some(folder) = folder {
                    params["output_directory"] = json!(folder);
                }
                engine.request("retry_archive_job", params)
            },
            move |this, answer, cx| {
                this.refresh(cx);
                let open = this.password_ui.as_mut().filter(|ui| ui.run == run);
                match (answer, open) {
                    (Ok(_), Some(_)) => this.next_locked(cx),
                    (Ok(_), None) => {}
                    (Err(error), Some(ui)) => (ui.busy, ui.error) = (false, Some(fill("native.unpackFail", &[("error", &error.to_string())]))),
                    (Err(error), None) => this.push_toast(fill("native.unpackFail", &[("error", &error.to_string())])),
                }
            },
        );
        cx.notify();
    }

    pub(crate) fn render_password_dialog(&self, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> ObservedStatefulDiv {
        let Some((ui, archive)) = self.password_ui.as_ref().and_then(|ui| Some((ui, ui.jobs.get(ui.at)?))) else {
            return self.dialog(Tone::Info, ic::KEY, t("native.enterPasswordPlain"), "", 430.0, div(), div(), p, cx);
        };
        let saved = ui.suggestions["saved_for_origin"] == true;
        let hints = ui.suggestions["hints"].as_array().into_iter().flatten().filter_map(Value::as_str).enumerate().map(|(n, hint)| {
            let label = if n == 0 && saved { fill("native.savedHint", &[("hint", hint)]) } else { hint.to_string() };
            let hint = hint.to_string();
            press(format!("password-hint-{n}"), Role::Button, label.clone())
                .cursor_pointer()
                .max_w_full()
                .px(dlg(8.0))
                .py(dlg(3.0))
                .rounded(px(5.0))
                .bg(p.bg_surface_2)
                .border_1()
                .border_color(p.border)
                .hover(move |s| s.border_color(p.border_strong))
                .text_size(dlg(11.0))
                .text_color(p.fg_secondary)
                .child(div().truncate().child(label))
                .on_click(cx.listener(move |this, _, window, cx| {
                    if let Some(ui) = &this.password_ui {
                        ui.input.update(cx, |state, cx| {
                            state.set_value(hint.clone(), window, cx);
                            state.focus(window, cx);
                        });
                    }
                    cx.notify();
                }))
        });
        let hints: Vec<_> = hints.collect();
        let origin = ui.suggestions["source_origin"].as_str().filter(|origin| !origin.is_empty()).map(|origin| {
            let until = if ui.suggestions["persistent"] == false { format!(" {}", t("native.untilClose")) } else { String::new() };
            tick_line("password-remember", format!("{}{until}", fill("native.rememberFor", &[("origin", origin)])), ui.remember, p).on_click(cx.listener(|this, _, _, cx| {
                if let Some(ui) = this.password_ui.as_mut() {
                    ui.remember = !ui.remember;
                }
                cx.notify();
            }))
        });
        let focused = ui.input.read(cx).focus_handle(cx).is_focused(window);
        let content = div()
            .flex()
            .flex_col()
            .gap(dlg(11.0))
            .children((archive.password == Some(true)).then(|| notice("password-wrong", Tone::Warn, t("native.wrongPassword"), p)))
            .children((!hints.is_empty()).then(|| div().flex().flex_wrap().gap(dlg(6.0)).children(hints)))
            .child(
                add_field("password-input", focused, p)
                    .child(Input::new(&ui.input).appearance(false).disabled(ui.busy).aria_label(t("native.enterPasswordPlain")).text_size(dlg(12.0))),
            )
            .children(origin)
            .children(ui.error.clone().map(|error| notice("password-error", Tone::Error, error, p)));
        let ready = !ui.busy && ui.revision.is_some() && !ui.input.read(cx).value().is_empty();
        let mut buttons = vec![self.dialog_cancel(p, cx).into_any_element()];
        if ui.jobs.len() > 1 {
            let skip = button("password-skip", t("common.skip"), None, ButtonKind::Secondary, !ui.busy, p);
            buttons.push(if ui.busy { skip } else { skip.on_click(cx.listener(|this, _, _, cx| this.next_locked(cx))) }.into_any_element());
        }
        let unpack = button("password-submit", if ui.busy { t("native.starting") } else { t("downloads.actions.extractNow") }, None, ButtonKind::Primary, ready, p)
            .on_click(cx.listener(|this, _, _, cx| this.send_archive_password(cx)));
        buttons.push(unpack.into_any_element());
        let title = match ui.jobs.len() {
            1 => t("native.enterPasswordPlain").to_string(),
            count => format!("{} ({}/{count})", t("native.enterPasswordPlain"), ui.at + 1),
        };
        self.dialog(Tone::Info, ic::KEY, title, archive.name.clone(), 430.0, content, dialog_buttons("", buttons, p), p, cx)
    }
}
