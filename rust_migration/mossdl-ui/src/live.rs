//! The only path between the window and the engine.
//!
//! Every command is a request; the list changes when the engine reports the change, never before
//! (AGENTS.md: no engine simulation). Without an engine the window shows sample data and every
//! command says so.

use std::collections::{HashMap, HashSet};
use std::sync::Arc;
use std::time::Duration;

use gpui_kit::*;
use mossdl_engine_host::EngineHost;
use mossdl_platform_shell::win_dwm::is_out_of_sight;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::downloads::DownloadItem;
use serde_json::{json, Map, Value};

use crate::add_actions::ADD_DIALOG;
use crate::clipboard::copy_text;
use crate::i18n::{fill, tr};
use crate::shell_view::MossdlAppView;
use crate::speed_chart::SpeedLog;

/// A blocking request to the engine. Tests replace it with a recording.
pub trait EngineApi: Send + Sync + 'static {
    fn request(&self, method: &str, params: Value) -> Result<Value, String>;
}

impl EngineApi for EngineHost {
    fn request(&self, method: &str, params: Value) -> Result<Value, String> {
        EngineHost::request(self, method, params)
    }
}

const ACTIVE_REFRESH: Duration = Duration::from_millis(500);
const IDLE_REFRESH: Duration = Duration::from_millis(1500);
/// Nobody sees a minimised window, but a new captcha must still open the browser in time.
const MINIMISED_REFRESH: Duration = Duration::from_secs(5);

fn refresh_after(active: bool, minimised: bool) -> Duration {
    match (minimised, active) {
        (true, _) => MINIMISED_REFRESH,
        (_, true) => ACTIVE_REFRESH,
        _ => IDLE_REFRESH,
    }
}
const SECTIONS: &[&str] =
    &["tasks", "settings", "routes", "accounts", "providers", "captcha_pending", "queues", "health", "linkgrabber"];
pub(crate) const NO_ENGINE: &str = "This is sample data. Start MossDL without --demo to use it.";

#[derive(Default)]
pub struct LiveState {
    engine: Option<Arc<dyn EngineApi>>,
    /// Full task objects by id, for details the list does not show.
    pub tasks: HashMap<String, Value>,
    /// The other snapshot sections as the engine sent them.
    pub sections: HashMap<String, Value>,
    /// Links waiting for "Remove duplicates" to be confirmed.
    pub duplicate_ids: Vec<String>,
    /// Why the last refresh failed; `None` while the engine answers.
    pub error: Option<String>,
    pub loaded: bool,
    /// Speeds the engine reported since the window opened, newest last, for the chart in the details.
    pub speeds: HashMap<String, SpeedLog>,
    known: Map<String, Value>,
    refreshing: bool,
    pub(crate) events: crate::engine_events::EventsUi,
    /// Settings sent but not confirmed, so an older snapshot cannot flip a switch back.
    saving: HashSet<(String, String)>,
    _poll: Option<Task<()>>,
}

impl LiveState {
    pub fn connected(&self) -> bool {
        self.engine.is_some()
    }

    /// A snapshot section, or `Null` before it has arrived.
    pub fn section(&self, name: &str) -> &Value {
        self.sections.get(name).unwrap_or(&Value::Null)
    }
}

impl MossdlAppView {
    /// Replace the sample data with the engine's data and keep it current.
    pub fn connect(&mut self, engine: Arc<dyn EngineApi>, cx: &mut Context<Self>) {
        self.model.set_downloads(Vec::new());
        self.model.sidebar_badges.clear();
        self.live = LiveState { engine: Some(engine), ..Default::default() };
        self.read_captures(cx);
        self.poll_now(cx);
    }

    /// Refresh and start counting again, for example when the window comes back to the front.
    pub(crate) fn poll_now(&mut self, cx: &mut Context<Self>) {
        if !self.live.connected() {
            return;
        }
        self.refresh(cx);
        self.live._poll = Some(cx.spawn(async move |this, cx| loop {
            let Ok(pause) = this.update(cx, |this, _| {
                let active = this.model.downloads.iter().any(|d| d.bucket_order() < 2);
                let hidden = this.hwnd.is_some_and(is_out_of_sight);
                this.idle_memory.look(hidden);
                refresh_after(active, hidden)
            }) else {
                return;
            };
            cx.background_executor().timer(pause).await;
            if this.update(cx, |this, cx| this.refresh(cx)).is_err() {
                return;
            }
        }));
    }

    /// Fill the pages with sample data. Commands still say that nothing is connected.
    pub fn load_samples(&mut self) {
        self.live.sections = crate::seed::demo_sections();
    }

    /// Ask the engine off the UI thread, then hand the answer to `done` on it.
    pub fn call(
        &mut self,
        method: &'static str,
        params: Value,
        cx: &mut Context<Self>,
        done: impl FnOnce(&mut Self, Result<Value, String>, &mut Context<Self>) + 'static,
    ) {
        self.work(cx, move |engine| engine.request(method, params), done);
    }

    /// Like [`Self::call`] for work that needs several requests in order.
    /// Closures are boxed so all call sites sharing `T` reuse one spawn/task instantiation.
    pub fn work<T: Send + 'static>(
        &mut self,
        cx: &mut Context<Self>,
        job: impl FnOnce(&dyn EngineApi) -> Result<T, String> + Send + 'static,
        done: impl FnOnce(&mut Self, Result<T, String>, &mut Context<Self>) + 'static,
    ) {
        self.work_erased(cx, Box::new(job), Box::new(done));
    }

    fn work_erased<T: Send + 'static>(
        &mut self,
        cx: &mut Context<Self>,
        job: Box<dyn FnOnce(&dyn EngineApi) -> Result<T, String> + Send + 'static>,
        done: Box<dyn FnOnce(&mut Self, Result<T, String>, &mut Context<Self>) + 'static>,
    ) {
        let Some(engine) = self.live.engine.clone() else {
            done(self, Err(NO_ENGINE.into()), cx);
            cx.notify();
            return;
        };
        let answer = cx.background_executor().spawn(async move { job(engine.as_ref()) });
        cx.spawn(async move |this, cx| {
            let answer = answer.await;
            // The window can close while the engine is still answering.
            let _ = this.update(cx, |this, cx| {
                done(this, answer, cx);
                cx.notify();
            });
        })
        .detach();
    }

    /// A command whose effect shows up in the next snapshot. Failures become a message.
    pub fn command(&mut self, method: &'static str, params: Value, success: impl Into<String>, cx: &mut Context<Self>) {
        let success = success.into();
        self.call(method, params, cx, move |this, answer, cx| {
            match answer {
                Ok(_) if success.is_empty() => {}
                Ok(_) => this.push_toast(success),
                Err(error) => this.push_toast(error),
            }
            this.refresh(cx);
        });
    }

    pub fn refresh(&mut self, cx: &mut Context<Self>) {
        if self.live.refreshing || !self.live.connected() {
            return;
        }
        self.live.refreshing = true;
        self.read_engine_events(cx);
        let params = json!({ "sections": SECTIONS, "known_revisions": self.live.known });
        self.call("ui_snapshot", params, cx, |this, answer, cx| {
            this.live.refreshing = false;
            match answer {
                Ok(snapshot) => {
                    this.apply_snapshot(snapshot);
                    this.announce(cx);
                    this.note_version(cx);
                    this.open_new_captchas(cx);
                }
                Err(error) => this.live.error = Some(error),
            }
        });
    }

    fn apply_snapshot(&mut self, mut snapshot: Value) {
        self.live.error = None;
        if let Some(Value::Object(revisions)) = snapshot.get_mut("section_revisions").map(Value::take) {
            if went_back(&self.live.known, &revisions) {
                // The engine started anew and counts from zero: an old number could look current, so ask for everything.
                eprintln!("[mossdl-ui] [ENGINE_RESTARTED] reading everything again");
                self.live.known.clear();
            } else {
                self.live.known.extend(revisions);
            }
        }
        if let Some(Value::Array(tasks)) = snapshot.get_mut("tasks").map(Value::take) {
            self.model.set_downloads(tasks.iter().filter_map(DownloadItem::from_task).collect());
            self.record_speeds();
            self.keep_awake.set_active(self.model.downloads.iter().any(|d| d.bucket_order() == 0));
            self.sync_taskbar();
            self.live.tasks = tasks.into_iter().filter_map(|t| Some((t["id"].as_str()?.to_string(), t))).collect();
        }
        if let Some(settings) = snapshot.get("settings").and_then(Value::as_object) {
            for (section, values) in settings {
                for (key, value) in values.as_object().into_iter().flatten() {
                    if self.live.saving.contains(&(section.clone(), key.clone())) {
                        continue;
                    }
                    if let Err(error) = self.model.set_setting(section, key, value.clone()) {
                        eprintln!("[mossdl-ui] ignored setting {section}.{key}: {error}");
                    }
                }
            }
        }
        self.save_look();
        if let Some(sections) = snapshot.as_object_mut() {
            for name in SECTIONS.iter().filter(|name| **name != "tasks") {
                if let Some(value) = sections.remove(*name) {
                    self.live.sections.insert(name.to_string(), value);
                }
            }
        }
        let waiting = self.live.section("captcha_pending").as_array().map_or(0, Vec::len);
        self.model.sidebar_badges.insert("captchas".into(), waiting);
        if !std::mem::replace(&mut self.live.loaded, true) {
            self.model.wizard_visible = self.model.settings.get_bool("general", "onboardingCompleted") == Some(false);
        }
    }

    fn record_speeds(&mut self) {
        let downloads = &self.model.downloads;
        self.live.speeds.retain(|id, _| downloads.iter().any(|d| d.id == *id));
        for item in downloads.iter().filter(|d| d.normalized_status() == "downloading") {
            self.live.speeds.entry(item.id.clone()).or_default().add(item.speed_bps as f32);
        }
    }

    pub(crate) fn save_setting(&mut self, section: &str, key: &str, value: &Value, cx: &mut Context<Self>) {
        if (section, key) == ("general", "clipboardWatcher") {
            self.command("clipboard_set_enabled", json!({ "enabled": value }), "", cx);
        }
        self.save_section(section, json!({ key: value }), cx);
    }

    /// Saves several values of one section together, so the engine never holds only some of them.
    pub(crate) fn save_section(&mut self, section: &str, values: Value, cx: &mut Context<Self>) {
        let ids: Vec<(String, String)> = values.as_object().into_iter().flatten().map(|(key, _)| (section.to_string(), key.clone())).collect();
        self.live.saving.extend(ids.iter().cloned());
        let patch = json!({ "settings": { section: values } });
        self.call("ui_settings_update", patch, cx, move |this, answer, cx| {
            for id in &ids {
                this.live.saving.remove(id);
            }
            if let Err(error) = answer {
                this.push_toast(fill("routesExt.couldNotSave", &[("error", &error.to_string())]));
            }
            // Show what the engine holds, also when it refused the change.
            this.live.known.remove("settings");
            this.refresh(cx);
        });
    }

    pub(crate) fn run_transfer_command(&mut self, action: &str, ids: &[String], cx: &mut Context<Self>) {
        // Stop keeps what has arrived, as in `src/lib/transferActions.ts`: it pauses, and Resume goes on.
        let action = if action == "stop" { "pause" } else { action };
        let method = match action {
            "pause" => "pause_task",
            "resume" => "resume_task",
            "retry" => "retry_task",
            "dedupe" => return self.find_duplicates(cx),
            "clear" => return self.clear_completed(cx),
            "copy" => return self.copy_links(ids, cx),
            "folder" => return self.open_folder(ids, cx),
            other => return self.push_toast(format!("Unknown action: {other}")),
        };
        if ids.is_empty() {
            let method = match action {
                "pause" => "tasks_pause_all",
                "resume" => "tasks_resume_all",
                _ => "retry_failed",
            };
            return self.command(method, json!({}), "", cx);
        }
        let wanted: Vec<Value> = self
            .model
            .downloads
            .iter()
            .filter(|d| ids.contains(&d.id) && accepts(action, d.normalized_status()))
            .map(|d| json!({ "id": d.id, "expected_revision": d.revision }))
            .collect();
        self.work(
            cx,
            move |engine| {
                let failed: Vec<String> =
                    wanted.into_iter().filter_map(|params| engine.request(method, params).err()).collect();
                failed.first().map_or(Ok(()), |first| Err(first.clone()))
            },
            |this, answer, cx| {
                if let Err(error) = answer {
                    this.push_toast(error);
                }
                this.refresh(cx);
            },
        );
    }

    fn find_duplicates(&mut self, cx: &mut Context<Self>) {
        self.call("duplicate_tasks", json!({}), cx, |this, answer, _| match answer {
            Ok(found) => {
                this.live.duplicate_ids =
                    found["ids"].as_array().into_iter().flatten().filter_map(|id| Some(id.as_str()?.to_string())).collect();
                if this.live.duplicate_ids.is_empty() {
                    this.push_toast(tr("shellExt.dedupeNone"));
                } else {
                    this.model.open_modal("Remove duplicates");
                }
            }
            Err(error) => this.push_toast(error),
        });
    }

    pub(crate) fn confirm_remove_duplicates(&mut self, cx: &mut Context<Self>) {
        let ids = std::mem::take(&mut self.live.duplicate_ids);
        self.close_modal("Remove duplicates");
        self.command("remove_duplicate_tasks", json!({ "ids": ids }), "", cx);
    }

    fn copy_links(&mut self, ids: &[String], cx: &mut Context<Self>) {
        let links: Vec<&str> =
            self.model.downloads.iter().filter(|d| ids.contains(&d.id)).map(|d| d.url.as_str()).collect();
        if links.is_empty() {
            return;
        }
        copy_text(links.join("\n"), cx);
    }

    fn open_folder(&mut self, ids: &[String], cx: &mut Context<Self>) {
        let chosen = self.model.downloads.iter().find(|d| ids.contains(&d.id)).or(self.model.downloads.first());
        let folder = chosen.map(|d| d.destination.clone()).unwrap_or_default();
        self.open_directory(folder, cx);
    }

    pub(crate) fn open_directory(&mut self, folder: String, cx: &mut Context<Self>) {
        self.work(
            cx,
            move |_| crate::opener::open(folder),
            |this, answer, _| {
                if let Err(error) = answer {
                    this.push_toast(error);
                }
            },
        );
    }

    pub(crate) fn choose_save_folder(&mut self, cx: &mut Context<Self>) {
        let current = self.model.settings.get_str("general", "savePath").filter(|p| !p.is_empty()).map(Into::into);
        self.work(
            cx,
            move |_| Ok(crate::folder_picker::pick_directory(current)),
            |this, answer, cx| match answer {
                Ok(Some(folder)) => {
                    let value = Value::String(folder.to_string_lossy().into_owned());
                    this.dispatch(UiAction::SetSetting { section: "general".into(), key: "savePath".into(), value }, cx);
                }
                Ok(None) => {}
                Err(error) => this.push_toast(error),
            },
        );
    }

    pub(crate) fn close_modal(&mut self, name: &str) {
        if name == ADD_DIALOG {
            // The app closes it when its links were used; only the user cancels a capture.
            self.add_ui.captured.clear();
        }
        self.model.modal_stack.retain(|open| open != name);
    }
}

/// Revisions are counters such as "12" or "3:7"; one that got smaller means another engine is counting.
fn went_back(known: &Map<String, Value>, new: &Map<String, Value>) -> bool {
    let counters = |value: &Value| value.as_str()?.split(':').map(|part| part.parse::<u64>().ok()).collect::<Option<Vec<_>>>();
    new.iter().any(|(name, value)| {
        let (Some(new), Some(old)) = (counters(value), known.get(name).and_then(counters)) else { return false };
        new.len() == old.len() && new.iter().zip(&old).any(|(new, old)| new < old)
    })
}

fn accepts(action: &str, status: &str) -> bool {
    use mossdl_ui_model::downloads::{can_perform_transfer_action, TransferAction};
    let action = match action {
        "pause" => TransferAction::Pause,
        "resume" => TransferAction::Resume,
        "stop" => TransferAction::Stop,
        _ => TransferAction::Restart,
    };
    can_perform_transfer_action(status, action)
}

#[cfg(test)]
mod tests {
    use super::{refresh_after, went_back};
    use serde_json::json;

    #[test]
    fn a_smaller_counter_means_a_new_engine() {
        let back = |old, new| went_back(json!({ "tasks": old }).as_object().unwrap(), json!({ "tasks": new }).as_object().unwrap());
        assert!(back("12", "3") && back("5:7", "6:1"));
        assert!(!back("3", "12") && !back("5:7", "5:7") && !back("5:7", "1") && !back("ab", "3"));
        assert!(!went_back(&Default::default(), json!({ "tasks": "1" }).as_object().unwrap()));
    }

    #[test]
    fn a_minimised_window_asks_less_often() {
        assert!(refresh_after(true, true) > refresh_after(false, false));
        assert!(refresh_after(false, false) > refresh_after(true, false));
    }
}
