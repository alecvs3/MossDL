//! What the History page can do with a download: details, retry, open, copy, remove and clear.

use gpui_kit::*;
use serde_json::json;

use crate::clipboard::copy_text;
use crate::history_data::Entry;
use crate::i18n::{fill, t, tn};
use crate::live::EngineApi;
use crate::shell_view::MossdlAppView;
use crate::toast::ToastAction;

#[derive(Clone)]
struct Link {
    url: String,
    folder: String,
}

#[derive(Default)]
struct Again {
    added: usize,
    /// A failed download with the same link, which the engine then tries again.
    retried: usize,
    /// Name and link of what another download already covers.
    known: Vec<(String, Link)>,
    errors: Vec<String>,
}

fn start_again(engine: &dyn EngineApi, jobs: Vec<(String, Link, Option<i64>)>, again: bool) -> Again {
    let mut done = Again::default();
    for (id, link, live) in jobs {
        if let Some(revision) = live {
            if let Err(error) = engine.request("retry_task", json!({ "id": id, "expected_revision": revision })) {
                done.errors.push(error);
            }
            continue;
        }
        // It left the Downloads list, so it has to be added again.
        let mut params = json!({ "url": link.url, "destination": link.folder });
        if again {
            params["add_anyway"] = json!(true);
        }
        let started = engine.request("add_task", params).and_then(|task| {
            if task["duplicate"]["status"] == "retried" {
                done.retried += 1;
                return Ok(None);
            }
            if task["duplicate"].is_object() {
                return Ok(Some(task["display_name"].as_str().unwrap_or(&link.url).to_string()));
            }
            engine.request("download_task", json!({ "id": task["id"] }))?;
            done.added += 1;
            Ok(None)
        });
        match started {
            Ok(None) => {}
            Ok(Some(name)) => done.known.push((name, link)),
            Err(error) => done.errors.push(error),
        }
    }
    done
}

/// `folder` can be the folder or the file itself.
fn file_and_folder(folder: &str, name: &str) -> (String, String) {
    let folder = match folder.trim_end_matches(['/', '\\']) {
        drive if drive.ends_with(':') => format!("{drive}\\"),
        "" if !folder.is_empty() => "/".into(),
        other => other.to_string(),
    };
    let (low, low_name) = (folder.to_lowercase(), name.to_lowercase());
    if !name.is_empty() && (low.ends_with(&format!("/{low_name}")) || low.ends_with(&format!("\\{low_name}"))) {
        let parent = folder.len().checked_sub(name.len() + 1).and_then(|end| folder.get(..end)).unwrap_or(&folder).to_string();
        let parent = if parent.ends_with(':') { parent + "\\" } else { parent };
        return (folder, parent);
    }
    let separator = if folder.ends_with(['/', '\\']) { "" } else if folder.contains('\\') { "\\" } else { "/" };
    (format!("{folder}{separator}{name}"), folder)
}

impl MossdlAppView {
    pub(crate) fn toggle_history_details(&mut self, id: &str, row: usize, cx: &mut Context<Self>) {
        let ui = &mut self.pages_ui.history;
        if !ui.expanded.remove(id) {
            ui.expanded.insert(id.into());
            if self.live.connected() {
                let id = id.to_string();
                ui.timelines.remove(&id);
                self.call("task_timeline", json!({ "id": id }), cx, move |this, answer, _| {
                    let ui = &mut this.pages_ui.history;
                    ui.timelines.insert(id, answer);
                    ui.list.remeasure();
                });
            }
        }
        self.pages_ui.history.list.remeasure_items(row..row + 1);
        cx.notify();
    }

    pub(crate) fn retry_history(&mut self, ids: &[String], cx: &mut Context<Self>) {
        let ui = &self.pages_ui.history;
        let jobs = ids.iter().filter_map(|id| ui.entry(id)).map(|e| (e.id.clone(), Link { url: e.url.clone(), folder: e.folder.clone() }, e.live)).collect();
        self.download_again(jobs, false, cx);
    }

    /// `again`: also what Downloads already has.
    fn download_again(&mut self, jobs: Vec<(String, Link, Option<i64>)>, again: bool, cx: &mut Context<Self>) {
        self.work(cx, move |engine| Ok(start_again(engine, jobs, again)), |this, answer: Result<Again, String>, cx| {
            match answer {
                Ok(done) => this.told_again(done),
                Err(error) => this.push_toast(error),
            }
            this.refresh(cx);
        });
    }

    fn told_again(&mut self, done: Again) {
        let mut said = Vec::new();
        match done.added {
            0 => {}
            1 => said.push(t("native.downloadAdded").to_string()),
            count => said.push(tn("native.downloadsAdded", count)),
        }
        match done.retried {
            0 => {}
            1 => said.push(t("native.tryingAgain").trim_end_matches('…').to_string()),
            count => said.push(fill("shellExt.dupRetrying", &[("name", &count.to_string())])),
        }
        match done.known.as_slice() {
            [] => {}
            [one] => said.push(fill("shellExt.dupAlready", &[("name", &one.0)])),
            many => said.push(fill("shellExt.dupAlready", &[("name", &many.len().to_string())])),
        }
        if let Some(error) = done.errors.first() {
            said.push(if done.errors.len() > 1 { fill("native.notStarted", &[("count", &done.errors.len().to_string()), ("error", &error.to_string())]) } else { error.clone() });
        }
        if said.is_empty() {
            return;
        }
        let known: Vec<Link> = done.known.into_iter().map(|(_, link)| link).collect();
        let actions = if known.is_empty() {
            Vec::new()
        } else {
            vec![ToastAction::new(t("shellExt.addUrlAddAnyway"), move |this, _, cx| {
                this.download_again(known.iter().map(|link| (String::new(), link.clone(), None)).collect(), true, cx);
            })]
        };
        self.push_toast_with(said.join(" · "), actions);
    }

    /// As in the current app: gone from History, and from Downloads if still there. Files stay.
    pub(crate) fn remove_from_history(&mut self, ids: &[String], cx: &mut Context<Self>) {
        let ui = &mut self.pages_ui.history;
        let pick = |wanted: fn(&Entry) -> bool| -> Vec<String> {
            ids.iter().filter_map(|id| ui.entry(id)).filter(|e| wanted(e)).map(|e| e.id.clone()).collect()
        };
        let (live, recorded) = (pick(|e| e.live.is_some()), pick(|e| e.recorded));
        ui.selection.clear();
        self.work(
            cx,
            move |engine| {
                let mut kept = None;
                if !live.is_empty() {
                    let result = engine.request("delete_task", json!({ "ids": live, "delete_files": false }))?;
                    kept = result["skipped"][0]["reason"].as_str().map(String::from);
                }
                // An empty list would clear everything.
                if !recorded.is_empty() {
                    engine.request("history_clear", json!({ "task_ids": recorded }))?;
                }
                kept.map_or(Ok(()), Err)
            },
            |this, answer, cx| {
                if let Err(error) = answer {
                    this.push_toast(fill("native.removeFail", &[("error", &error.to_string())]));
                }
                this.refresh(cx);
                this.load_history(cx);
            },
        );
    }

    pub(crate) fn clear_completed_history(&mut self, cx: &mut Context<Self>) {
        let done = self.pages_ui.history.entries.iter().filter(|e| e.recorded && e.status == "completed");
        let ids: Vec<String> = done.map(|e| e.id.clone()).collect();
        if ids.is_empty() {
            return self.push_toast(t("native.noCompleted"));
        }
        self.call("history_clear", json!({ "task_ids": ids }), cx, |this, answer, cx| {
            match answer {
                Ok(_) => this.push_toast(t("native.historyCleared")),
                Err(error) => this.push_toast(fill("native.historyClearFail", &[("error", &error.to_string())])),
            }
            this.load_history(cx);
        });
    }

    pub(crate) fn open_from_history(&mut self, id: &str, folder_only: bool, cx: &mut Context<Self>) {
        let Some(e) = self.pages_ui.history.entry(id).filter(|e| !e.folder.is_empty() || e.extracted.is_some()) else {
            return self.push_toast(t("native.noFolderKnown"));
        };
        let (file, folder) = file_and_folder(&e.folder, &e.name);
        let (extracted, completed) = (e.extracted.clone(), e.status == "completed");
        self.work(
            cx,
            move |_| {
                let what = if folder_only || extracted.is_some() { "native.openFolderFail" } else { "native.openFileFail" };
                let result = match extracted {
                    Some(unpacked) => crate::opener::open(unpacked),
                    None if !folder_only => crate::opener::open(file),
                    // The file can have been moved or unpacked; its folder is the next best place.
                    None if completed && crate::opener::reveal(file).is_ok() => Ok(()),
                    None => crate::opener::open(folder),
                };
                result.map_err(|error| fill(what, &[("error", &error.to_string())]))
            },
            |this, answer, _| {
                if let Err(error) = answer {
                    this.push_toast(error);
                }
            },
        );
    }

    pub(crate) fn copy_history_links(&mut self, ids: &[String], cx: &mut Context<Self>) {
        let ui = &self.pages_ui.history;
        let links: Vec<&str> = ids.iter().filter_map(|id| ui.entry(id)).map(|e| e.url.as_str()).collect();
        copy_text(links.join("\n"), cx);
    }
}

#[cfg(test)]
mod tests {
    use super::file_and_folder;

    #[test]
    fn a_destination_can_be_the_file_or_its_folder() {
        let both = |folder, name| file_and_folder(folder, name);
        assert_eq!(both("D:\\Films", "a.mkv"), ("D:\\Films\\a.mkv".into(), "D:\\Films".into()));
        assert_eq!(both("D:\\a.mkv", "a.mkv"), ("D:\\a.mkv".into(), "D:\\".into()));
        assert_eq!(both("D:\\", "a.mkv"), ("D:\\a.mkv".into(), "D:\\".into()));
        assert_eq!(both("/home/me/", "a.mkv"), ("/home/me/a.mkv".into(), "/home/me".into()));
    }
}
