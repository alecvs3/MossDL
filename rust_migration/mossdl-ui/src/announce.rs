//! Tells Windows when a download finishes or fails, as the switches on the Notifications tab promise.
//!
//! Read from the engine's list, not from its events, because a download that Rust runs by itself has none.
//! The sound belongs to the engine; these notifications are silent.

use std::collections::HashMap;

use async_channel::Receiver;
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::downloads::DownloadItem;

use crate::download_menu::RowAction;
use crate::i18n::{fill, t};
use crate::report::scrub;
use crate::shell_view::MossdlAppView;

const SEVERAL: &str = "several";
const NAMES_SHOWN: usize = 3;

pub struct AnnounceUi {
    /// The state of every download in the last list. `None` before the first one.
    known: Option<HashMap<String, String>>,
    /// Unix seconds.
    started: f64,
}

impl Default for AnnounceUi {
    fn default() -> Self {
        Self { known: None, started: jiff::Timestamp::now().as_millisecond() as f64 / 1000.0 }
    }
}

/// The downloads that came to an end since the last list: finished ones and failed ones.
fn ended<'a>(known: &HashMap<String, String>, now: &'a [DownloadItem], started: f64) -> (Vec<&'a DownloadItem>, Vec<&'a DownloadItem>) {
    let since = |item: &&DownloadItem, state: &str| {
        item.normalized_status() == state
            && match known.get(&item.id) {
                Some(before) => before != state,
                // A small file can arrive between two lists.
                None => item.created_at.is_some_and(|at| at >= started),
            }
    };
    // A set is told once, with its last part.
    let whole = |item: &&DownloadItem| {
        let set = item.package_key.as_deref().filter(|key| !key.is_empty());
        set.is_none() || now.iter().all(|other| other.package_key.as_deref() != set || matches!(other.normalized_status(), "completed" | "canceled"))
    };
    let mut done: Vec<_> = now.iter().filter(|item| since(item, "completed")).filter(whole).collect();
    let mut sets = std::collections::HashSet::new();
    done.retain(|item| item.package_key.as_deref().filter(|key| !key.is_empty()).is_none_or(|key| sets.insert(key)));
    (done, now.iter().filter(|item| since(item, "failed")).collect())
}

fn name(item: &DownloadItem) -> &str {
    item.package_name.as_deref().filter(|name| !name.is_empty()).unwrap_or(&item.name)
}

fn notice(items: &[&DownloadItem], one: &'static str, many: &'static str, failed: bool) -> Option<SystemNotification> {
    let first = items.first()?;
    if items.len() > 1 {
        let mut names = items.iter().take(NAMES_SHOWN).map(|item| name(item)).collect::<Vec<_>>().join("\n");
        if items.len() > NAMES_SHOWN {
            names += &format!("\n{}", fill("shellExt.andMoreFiles", &[("count", &(items.len() - NAMES_SHOWN).to_string())]));
        }
        let title = fill(many, &[("count", &items.len().to_string())]);
        return Some(SystemNotification { tag: format!("{SEVERAL}-{failed}").into(), title: title.into(), body: names.into(), actions: Vec::new() });
    }
    let mut body = name(first).to_string();
    if let Some(why) = first.error.as_deref().filter(|why| failed && !why.is_empty()) {
        body += &format!("\n{}", scrub(why));
    }
    let action = |id: &'static str, label: &'static str| SystemNotificationAction { id: id.into(), label: t(label).into() };
    let actions = if failed { Vec::new() } else { vec![action("open", "downloads.actions.openFile"), action("folder", "downloads.actions.revealInFolder")] };
    Some(SystemNotification { tag: first.id.clone().into(), title: t(one).into(), body: body.into(), actions })
}

/// A driver build writes it down instead: a check must never show anything on this person's screen.
fn show(notice: SystemNotification, cx: &App) {
    #[cfg(feature = "driver")]
    {
        let _ = cx;
        let Some(file) = std::env::var_os("MOSSDL_DRIVER_NOTICES") else { return };
        use std::io::Write as _;
        let actions: Vec<_> = notice.actions.iter().map(|action| action.id.to_string()).collect();
        let line = serde_json::json!({ "tag": notice.tag.as_ref(), "title": notice.title.as_ref(), "body": notice.body.as_ref(), "actions": actions });
        let written = std::fs::OpenOptions::new().create(true).append(true).open(file).and_then(|mut file| writeln!(file, "{line}"));
        if let Err(error) = written {
            eprintln!("[mossdl-ui] [NOTICE] not written: {error}");
        }
    }
    #[cfg(not(feature = "driver"))]
    cx.show_system_notification(notice);
}

impl MossdlAppView {
    /// Called with every list from the engine.
    pub(crate) fn announce(&mut self, cx: &mut Context<Self>) {
        let now = self.model.downloads.iter().map(|item| (item.id.clone(), item.normalized_status().to_string())).collect();
        let Some(known) = self.announce_ui.known.replace(now) else { return };
        let (done, failed) = ended(&known, &self.model.downloads, self.announce_ui.started);
        let wanted = |key: &str| self.model.settings.get_bool("notifications", key) != Some(false);
        let done = notice(&done, "settings.rows.notifComplete", "native.finishedCount", false).filter(|_| wanted("notifComplete"));
        let failed = notice(&failed, "settings.rows.notifFailed", "native.failedCount", true).filter(|_| wanted("notifFailed"));
        for notice in done.into_iter().chain(failed) {
            show(notice, cx);
        }
    }

    /// Follows clicks on the notifications. `to_front` is off for the off-screen window of the checks.
    pub fn follow_notices(&mut self, clicks: Receiver<SystemNotificationResponse>, to_front: bool, handle: AnyWindowHandle, cx: &mut Context<Self>) {
        self.live.events.to_front = to_front;
        cx.spawn(async move |this, cx| {
            while let Ok(click) = clicks.recv().await {
                let action = click.action_id.as_deref().unwrap_or_default().to_string();
                if action.is_empty() {
                    let Ok(hwnd) = this.update(cx, |this, _| this.hwnd) else { return };
                    // Not inside `update`: Windows calls back into the window while it is being shown.
                    Self::show_again(hwnd, to_front);
                }
                let told = this.update(cx, |this, cx| {
                    this.with_window(handle, cx, move |this, window, cx| this.answer_notice(&click.tag, &action, window, cx));
                });
                if told.is_err() {
                    return;
                }
            }
        })
        .detach();
    }

    fn answer_notice(&mut self, id: &str, action: &str, window: &mut Window, cx: &mut Context<Self>) {
        let here = [id.to_string()];
        match action {
            "open" => self.run_row_action(RowAction::Open, &here, window, cx),
            "folder" => self.run_row_action(RowAction::Folder, &here, window, cx),
            _ => {
                self.dispatch_with_window(UiAction::Navigate("downloads".into()), Some(window), cx);
                if self.model.downloads.iter().any(|item| item.id == id) {
                    self.model.selection.selected_ids = here.to_vec();
                    self.model.selection.focused_id = Some(id.into());
                }
            }
        }
        cx.notify();
    }
}

#[cfg(test)]
mod tests {
    use super::{ended, notice, DownloadItem, HashMap};
    use serde_json::json;

    fn item(id: &str, state: &str, set: &str, at: f64) -> DownloadItem {
        DownloadItem::from_task(&json!({ "id": id, "state": state, "package_key": set, "display_name": format!("{id}.zip"), "created_at": at, "error": "HTTP 404 https://h.test/x?token=1" })).unwrap()
    }

    fn ids(items: Vec<&DownloadItem>) -> Vec<&str> {
        items.into_iter().map(|item| item.id.as_str()).collect()
    }

    #[test]
    fn only_what_ended_just_now_is_told() {
        let known = HashMap::from([("a", "downloading"), ("b", "completed"), ("c", "queued"), ("d", "failed")].map(|(id, state)| (id.to_string(), state.to_string())));
        let now = [item("a", "completed", "", 1.0), item("b", "completed", "", 1.0), item("c", "failed", "", 1.0), item("d", "failed", "", 1.0), item("quick", "completed", "", 9.0), item("old", "completed", "", 1.0)];
        let (done, failed) = ended(&known, &now, 5.0);
        assert_eq!((ids(done), ids(failed)), (vec!["a", "quick"], vec!["c"]));
    }

    #[test]
    fn a_set_is_told_once_with_its_last_part() {
        let known = HashMap::from([("a", "completed"), ("b", "downloading"), ("c", "downloading")].map(|(id, state)| (id.to_string(), state.to_string())));
        let half = [item("a", "completed", "s", 1.0), item("b", "completed", "s", 1.0), item("c", "downloading", "s", 1.0)];
        assert!(ended(&known, &half, 5.0).0.is_empty());
        let whole = [item("a", "completed", "s", 1.0), item("b", "completed", "s", 1.0), item("c", "completed", "s", 1.0)];
        assert_eq!(ids(ended(&known, &whole, 5.0).0), ["b"]);
    }

    #[test]
    fn a_failure_says_why_without_the_link() {
        let failed = item("a", "failed", "", 1.0);
        let one = notice(&[&failed], "settings.rows.notifFailed", "native.failedCount", true).unwrap();
        assert_eq!((one.title.as_ref(), one.body.as_ref()), ("Download failed", "a.zip\nHTTP 404 [link]"));
        let items: Vec<_> = (0..5).map(|n| item(&n.to_string(), "completed", "", 1.0)).collect();
        let many = notice(&items.iter().collect::<Vec<_>>(), "settings.rows.notifComplete", "native.finishedCount", false).unwrap();
        assert_eq!(many.title.as_ref(), "Downloads finished: 5");
        assert!(many.body.starts_with("0.zip\n1.zip\n2.zip\n") && many.body.contains('2'), "{}", many.body);
    }
}
