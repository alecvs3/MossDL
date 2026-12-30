//! Looking into archives: what one holds before it is downloaded, taking single files out of a ZIP,
//! and unpacking archives that were inside another one.

use std::collections::BTreeSet;
use std::sync::Arc;

use gpui_kit::*;
use mossdl_ui_model::downloads::DownloadItem;
use serde_json::{json, Value};

use crate::archive_parts::{archive_name, is_lone_part, one_archive, same_set};
use crate::explore_download::How;
use crate::explore_node::{Node, Origin};
use crate::i18n::{fill, t, tn};
use crate::shell_view::MossdlAppView;
use crate::theme::format_bytes;

pub(crate) const ARCHIVE_LOOK: &str = "Archive contents";

/// A ZIP on the web from which single files can be fetched.
#[derive(Clone)]
pub(crate) struct RemoteZip {
    pub url: String,
    /// Its download, whose connection has to be used.
    pub task: Option<String>,
}

pub(crate) enum About {
    Contents { zip: Option<RemoteZip>, add: Vec<Arc<Node>> },
    /// Archives an unpacked download still holds.
    Inside { task: String, chosen: Option<String> },
}

pub(crate) struct LookUi {
    pub about: About,
    pub name: String,
    pub answer: Option<Value>,
    pub picked: BTreeSet<String>,
    pub busy: bool,
    pub note: Option<String>,
    pub error: Option<String>,
    /// Tells a late answer from the one waited for.
    run: u64,
}

impl LookUi {
    /// The files listed now: path and size.
    pub fn files(&self) -> &[Value] {
        let from = match &self.about {
            About::Contents { .. } => self.answer.as_ref(),
            About::Inside { .. } => self.chosen_archive(),
        };
        from.and_then(|found| found["entries"].as_array()).map_or(&[], Vec::as_slice)
    }

    pub fn archives(&self) -> &[Value] {
        self.answer.as_ref().and_then(|found| found["archives"].as_array()).map_or(&[], Vec::as_slice)
    }

    pub fn chosen_archive(&self) -> Option<&Value> {
        let About::Inside { chosen: Some(path), .. } = &self.about else { return None };
        self.archives().iter().find(|archive| archive["path"] == path.as_str())
    }

    pub fn can_pick(&self) -> bool {
        matches!(self.about, About::Contents { zip: Some(_), .. }) && !self.files().is_empty()
    }

    /// The list stops before the archive's end.
    pub fn is_cut(&self) -> bool {
        let Some(found) = self.answer.as_ref().filter(|found| found["entries"].is_array()) else { return false };
        found["complete"] == false || is_lone_part(&self.name, found["parts"].as_u64().unwrap_or(1))
    }
}

/// Why the list could not be read, for the engine's code.
pub(crate) fn problem(code: &str) -> &'static str {
    match code {
        "names_locked" => t("native.archiveLocked"),
        "host_scrambles" | "no_partial" | "host_wait" => t("native.archiveHostRefuses"),
        "page" | "folder" => t("native.archiveNotAFile"),
        "not_archive" => t("native.archiveUnknown"),
        "unreadable" => t("native.archiveUnreadable"),
        _ => t("native.archiveUnreachable"),
    }
}

/// How many archives an unpacked download still holds. `None`: unpacked before the engine counted them.
pub(crate) fn archives_inside(item: &DownloadItem, task: &Value) -> Option<Option<u64>> {
    crate::task_status::unpacked_folder(item, task)?;
    match &task["stage_detail"]["inner_archives"] {
        Value::Null => Some(None),
        count => count.as_u64().filter(|count| *count > 0).map(Some),
    }
}

/// The archive that these rows of Explore hold together.
pub(crate) fn node_archive(nodes: &[Arc<Node>]) -> Option<Vec<Arc<Node>>> {
    one_archive(nodes.iter().filter(|n| !n.url.is_empty()).cloned().collect(), |n| archive_name(&[&n.label, &n.url]))
}

impl MossdlAppView {
    /// The downloads to look into: the ticked ones, or one with the other parts of its package.
    pub(crate) fn previewed(&self, targets: &[&DownloadItem]) -> Option<Vec<DownloadItem>> {
        let first = targets.first()?;
        if targets.iter().any(|d| crate::task_status::unpacked_folder(d, self.raw_task(&d.id)).is_some()) {
            return None;
        }
        let name_of = |d: &DownloadItem| archive_name(&[&d.name]);
        if targets.len() > 1 {
            return one_archive(targets.iter().map(|d| (*d).clone()).collect(), name_of);
        }
        let own = name_of(first)?;
        let package = |id: &str| self.raw_task(id)["package_key"].as_str().filter(|key| !key.is_empty()).map(str::to_string);
        let key = package(&first.id);
        let siblings = self.model.downloads.iter().filter(|d| {
            d.id == first.id || (key.is_some() && package(&d.id) == key && name_of(d).is_some_and(|name| same_set(&name, &own)))
        });
        one_archive(siblings.cloned().collect(), name_of)
    }

    pub(crate) fn preview_downloads(&mut self, targets: &[&DownloadItem], cx: &mut Context<Self>) {
        let Some(parts) = self.previewed(targets) else { return };
        let first = &parts[0];
        let remote = parts.len() == 1 && first.normalized_status() != "completed" && first.url.starts_with("http") && first.name.to_ascii_lowercase().ends_with(".zip");
        let zip = remote.then(|| RemoteZip { url: first.url.clone(), task: Some(first.id.clone()) });
        let ids: Vec<&str> = parts.iter().map(|d| d.id.as_str()).collect();
        self.look_into(About::Contents { zip, add: vec![] }, first.name.clone(), "archive_preview", json!({ "task_ids": ids }), cx);
    }

    pub(crate) fn preview_nodes(&mut self, parts: Vec<Arc<Node>>, cx: &mut Context<Self>) {
        let crawls = &self.explore_ui.facts.crawls;
        let links: Vec<Value> = parts
            .iter()
            .map(|n| {
                let page = match &n.origin {
                    Origin::Matrix { crawl, .. } => crawls.iter().find(|c| c.id == *crawl).map(|c| c.url.as_str()),
                    _ => None,
                };
                json!({ "url": n.url, "referrer": page })
            })
            .collect();
        let Some(name) = parts.first().and_then(|n| archive_name(&[&n.label, &n.url])) else { return };
        self.look_into(About::Contents { zip: None, add: parts }, name, "archive_preview", json!({ "links": links }), cx);
    }

    pub(crate) fn look_inside(&mut self, item: &DownloadItem, cx: &mut Context<Self>) {
        let about = About::Inside { task: item.id.clone(), chosen: None };
        self.look_into(about, item.name.clone(), "archive_inner_list", json!({ "task_id": item.id }), cx);
    }

    fn look_into(&mut self, about: About, name: String, method: &'static str, params: Value, cx: &mut Context<Self>) {
        self.look_runs += 1;
        let run = self.look_runs;
        self.look_ui = Some(LookUi { about, name, answer: None, picked: BTreeSet::new(), busy: false, note: None, error: None, run });
        self.model.open_modal(ARCHIVE_LOOK);
        self.call(method, params, cx, move |this, answer, _| {
            let Some(ui) = this.look_ui.as_mut().filter(|ui| ui.run == run) else { return };
            match answer {
                Ok(found) => ui.answer = Some(found),
                Err(error) => ui.error = Some(error),
            }
            let whole = ui.archives().iter().find(|a| a["missing"].as_array().is_none_or(Vec::is_empty)).and_then(|a| a["path"].as_str()).map(str::to_string);
            if let About::Inside { chosen, .. } = &mut ui.about {
                *chosen = whole;
            }
        });
        cx.notify();
    }

    /// Closed with Esc or a click beside it.
    pub(crate) fn sync_look_inside(&mut self) {
        if self.look_ui.is_some() && !self.model.modal_stack.iter().any(|open| open == ARCHIVE_LOOK) {
            self.look_ui = None;
        }
    }

    pub(crate) fn take_from_zip(&mut self, cx: &mut Context<Self>) {
        let Some(ui) = self.look_ui.as_mut().filter(|ui| !ui.busy && !ui.picked.is_empty()) else { return };
        let About::Contents { zip: Some(zip), .. } = &ui.about else { return };
        let (run, zip, paths) = (ui.run, zip.clone(), ui.picked.clone());
        (ui.busy, ui.note, ui.error) = (true, None, None);
        self.work(
            cx,
            move |engine| {
                let Some(folder) = crate::folder_picker::pick_directory(None) else { return Ok(None) };
                let params = json!({ "url": zip.url, "task_id": zip.task, "target_dir": folder.to_string_lossy(), "selected_paths": paths });
                engine.request("archive_extract_remote_zip", params).map(Some)
            },
            move |this, answer, _| {
                let Some(ui) = this.look_ui.as_mut().filter(|ui| ui.run == run) else {
                    return match answer {
                        Ok(_) => {}
                        Err(error) => this.push_toast(error),
                    };
                };
                ui.busy = false;
                match answer {
                    Ok(Some(done)) => {
                        let count = done["extracted"].as_u64().unwrap_or_default() as usize;
                        let read = format_bytes(done["bytes_fetched"].as_u64().unwrap_or_default());
                        ui.note = Some(fill("native.tookFromZip", &[("files", &tn("common.fileCount", count)), ("size", &read)]));
                    }
                    Ok(None) => {}
                    Err(error) => ui.error = Some(error),
                }
            },
        );
        cx.notify();
    }

    pub(crate) fn unpack_inside(&mut self, cx: &mut Context<Self>) {
        let Some(ui) = self.look_ui.as_mut().filter(|ui| !ui.busy) else { return };
        let About::Inside { task, chosen: Some(path) } = &ui.about else { return };
        let (run, params) = (ui.run, json!({ "task_id": task, "path": path }));
        (ui.busy, ui.error) = (true, None);
        self.call("archive_inner_extract", params, cx, move |this, answer, cx| {
            let open = this.look_ui.as_mut().filter(|ui| ui.run == run);
            match (answer, open) {
                (Ok(_), Some(_)) => this.close_modal(ARCHIVE_LOOK),
                (Ok(_), None) => {}
                (Err(error), Some(ui)) => (ui.busy, ui.error) = (false, Some(error)),
                (Err(error), None) => this.push_toast(error),
            }
            this.refresh(cx);
        });
        cx.notify();
    }

    pub(crate) fn add_previewed(&mut self, cx: &mut Context<Self>) {
        let Some(LookUi { about: About::Contents { add, .. }, .. }) = self.look_ui.take() else { return };
        self.close_modal(ARCHIVE_LOOK);
        self.explore_download(add, How { pick_folder: false, links_too: true }, cx);
        cx.notify();
    }
}
