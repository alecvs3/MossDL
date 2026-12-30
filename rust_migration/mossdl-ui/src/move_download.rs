//! Another folder for downloads, also while they run. The engine moves the files; here is the question where to.

use gpui_kit::*;
use mossdl_ui_model::downloads::DownloadItem;
use serde_json::{json, Value};

use crate::i18n::t;
use crate::shell_view::MossdlAppView;

pub(crate) fn is_moving(item: &DownloadItem) -> bool {
    item.stage.as_deref() == Some("moving")
}

/// "Moving 34%", from what the engine has copied.
pub(crate) fn moving_label(task: &Value) -> String {
    let count = |key: &str| task["stage_detail"][key].as_u64();
    match (count("done"), count("total").filter(|total| *total > 0)) {
        (Some(done), Some(total)) => format!("{} {}%", t("native.moving"), (done.saturating_mul(100) / total).min(100)),
        _ => t("native.moving").into(),
    }
}

impl MossdlAppView {
    /// Asks for a folder, starting at the one of the first download, and sends everything there.
    pub(crate) fn move_downloads(&mut self, targets: &[DownloadItem], cx: &mut Context<Self>) {
        let start = targets.iter().find_map(|d| self.raw_task(&d.id)["destination"].as_str().filter(|folder| !folder.is_empty()).map(Into::into));
        let ids: Vec<String> = targets.iter().filter(|d| !is_moving(d)).map(|d| d.id.clone()).collect();
        self.work(
            cx,
            move |engine| {
                let Some(folder) = crate::folder_picker::pick_directory(start) else { return Ok((false, None)) };
                let (mut later, mut wrong) = (false, None);
                for id in ids {
                    match engine.request("move_task", json!({ "id": id, "destination": folder })) {
                        Ok(answer) => later |= answer["move"] == "after_download",
                        Err(error) => wrong = wrong.or(Some(error)),
                    }
                }
                Ok((later, wrong))
            },
            |this, answer: Result<(bool, Option<String>), String>, cx| {
                match answer {
                    Ok((_, Some(error))) | Err(error) => this.push_toast(error),
                    Ok((true, None)) => this.push_toast(t("native.movesAfter")),
                    Ok((false, None)) => {}
                }
                this.refresh(cx);
            },
        );
    }

    pub(crate) fn stop_moving(&mut self, targets: &[DownloadItem], cx: &mut Context<Self>) {
        for item in targets.iter().filter(|d| is_moving(d)) {
            self.command("cancel_move", json!({ "id": item.id }), "", cx);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::moving_label;
    use serde_json::json;

    #[test]
    fn the_label_says_how_far_the_copy_is() {
        assert_eq!(moving_label(&json!({ "stage_detail": { "done": 34, "total": 100 } })), "Moving 34%");
        assert_eq!(moving_label(&json!({ "stage_detail": { "done": 0 } })), "Moving");
    }
}
