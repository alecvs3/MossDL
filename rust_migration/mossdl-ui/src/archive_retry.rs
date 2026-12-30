//! Unpacking that stopped: find it, start it again, or unpack into another folder.

use gpui_kit::*;
use serde_json::{json, Value};

use crate::i18n::{fill, t};
use crate::shell_view::MossdlAppView;

/// An unpacking that stopped and waits for the user.
#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Stopped {
    pub job: String,
    pub task: String,
    pub name: String,
    /// Set when it waits for a password: whether one was tried and wrong.
    pub password: Option<bool>,
}

pub(crate) fn stopped(task: &Value) -> Option<Stopped> {
    let detail = &task["stage_detail"];
    if task["stage"] != "archive_failed" && task["stage"] != "archive_needs_user" {
        return None;
    }
    // Older stages carry only the text of the error.
    let is = |reason: &str, error: &str| detail["recovery_reason"] == reason || detail["error"] == error;
    let wrong = is("wrong_password", "archive password is incorrect");
    let locked = task["stage"] == "archive_needs_user" && (wrong || is("password_required", "archive password is required"));
    let text = |value: &Value| value.as_str().map(String::from);
    let name = text(&task["display_name"]).filter(|name| !name.is_empty());
    Some(Stopped { job: text(&detail["job_id"])?, task: text(&task["id"])?, name: name.unwrap_or_else(|| t("native.archiveWord").into()), password: locked.then_some(wrong) })
}

/// The unpacking of a download, if a password is what it waits for.
pub(crate) fn locked(task: &Value) -> Option<Stopped> {
    stopped(task).filter(|archive| archive.password.is_some())
}

impl MossdlAppView {
    /// What stopped among these downloads. The part that holds the job may be another one of the package.
    pub(crate) fn stopped_archives(&self, ids: &[String]) -> Vec<Stopped> {
        let packages: Vec<&str> = ids.iter().filter_map(|id| self.raw_task(id)["package_key"].as_str()).filter(|key| !key.is_empty()).collect();
        let mut found: Vec<Stopped> = Vec::new();
        for item in &self.model.downloads {
            let task = self.raw_task(&item.id);
            let wanted = ids.contains(&item.id) || task["package_key"].as_str().is_some_and(|key| packages.contains(&key));
            if let Some(archive) = stopped(task).filter(|archive| wanted && found.iter().all(|known| known.job != archive.job)) {
                found.push(archive);
            }
        }
        found
    }

    /// Unpacks again; those that need a password are asked about. `folder` replaces the one it used before.
    pub fn unpack_again(&mut self, ids: &[String], folder: Option<String>, window: &mut Window, cx: &mut Context<Self>) {
        let (locked, ready): (Vec<_>, Vec<_>) = self.stopped_archives(ids).into_iter().partition(|archive| archive.password.is_some());
        if !locked.is_empty() {
            self.ask_password_for(locked, folder.clone(), window, cx);
        }
        if ready.is_empty() {
            return;
        }
        self.work(
            cx,
            move |engine| {
                let mut errors = Vec::new();
                for archive in ready {
                    let mut params = json!({ "job_id": archive.job });
                    if let Some(folder) = &folder {
                        params["output_directory"] = json!(folder);
                    }
                    if let Err(error) = engine.request("retry_archive_job", params) {
                        errors.push(format!("{}: {error}", archive.name));
                    }
                }
                Ok(errors)
            },
            |this, answer, cx| {
                match answer {
                    Ok(errors) if errors.is_empty() => {}
                    Ok(errors) => this.push_toast(fill("native.unpackFail", &[("error", &errors.join(" · "))])),
                    Err(error) => this.push_toast(error),
                }
                this.refresh(cx);
            },
        );
    }

    pub(crate) fn unpack_elsewhere(&mut self, ids: &[String], window: &mut Window, cx: &mut Context<Self>) {
        let start = ids.first().and_then(|id| self.raw_task(id)["destination"].as_str()).filter(|folder| !folder.is_empty()).map(Into::into);
        let (ids, handle) = (ids.to_vec(), window.window_handle());
        self.work(cx, move |_| Ok(crate::folder_picker::pick_directory(start)), move |this, answer, cx| match answer {
            Ok(Some(folder)) => {
                let folder = folder.to_string_lossy().into_owned();
                this.with_window(handle, cx, move |this, window, cx| this.unpack_again(&ids, Some(folder), window, cx));
            }
            Ok(None) => {}
            Err(error) => this.push_toast(error),
        });
    }
}

#[cfg(test)]
mod tests {
    use super::stopped;
    use serde_json::json;

    #[test]
    fn only_a_missing_or_wrong_password_is_asked_for() {
        let found = |stage: &str, detail| stopped(&json!({ "id": "t", "display_name": "a.rar", "stage": stage, "stage_detail": detail })).map(|s| s.password);
        assert_eq!(found("archive_needs_user", json!({ "job_id": "j", "recovery_reason": "password_required" })), Some(Some(false)));
        assert_eq!(found("archive_needs_user", json!({ "job_id": "j", "error": "archive password is incorrect" })), Some(Some(true)));
        assert_eq!(found("archive_needs_user", json!({ "job_id": "j", "recovery_reason": "low_space" })), Some(None));
        assert_eq!(found("archive_failed", json!({ "job_id": "j", "recovery_reason": "wrong_password" })), Some(None));
        assert_eq!(found("archive_failed", json!({})), None);
        assert_eq!(found("unraring_extracting", json!({ "job_id": "j" })), None);
    }
}
