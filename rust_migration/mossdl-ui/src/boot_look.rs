//! The appearance of the last run, so that the first frame already has the right theme, language and font.
//!
//! The engine stays the source: its settings replace these with the first snapshot.

use std::path::PathBuf;

use mossdl_ui_model::shell::AppUiModel;
use serde_json::{json, Value};

use crate::kept_file::KeptFile;
use crate::shell_view::MossdlAppView;

const FILE: &str = "appearance.json";

/// Puts the kept appearance into a model that has not heard from the engine yet.
pub fn paint_like_last_time(model: &mut AppUiModel, folder: PathBuf) {
    let Some(kept) = KeptFile::new(folder, FILE).read() else { return };
    for (key, value) in kept.as_object().into_iter().flatten() {
        if let Err(error) = model.set_setting("appearance", key, value.clone()) {
            eprintln!("[mossdl-ui] ignored the kept appearance.{key}: {error}");
        }
    }
}

#[derive(Default)]
pub struct BootLook {
    file: Option<KeptFile>,
    saved: Value,
}

impl MossdlAppView {
    pub fn keep_look_in(&mut self, folder: PathBuf) {
        let file = KeptFile::new(folder, FILE);
        self.boot_look = BootLook { saved: file.read().unwrap_or_default(), file: Some(file) };
    }

    /// Called with the engine's settings.
    pub(crate) fn save_look(&mut self) {
        let Some(file) = &self.boot_look.file else { return };
        let now = json!(self.model.settings.values.get("appearance"));
        if now != self.boot_look.saved {
            file.write(&now);
            self.boot_look.saved = now;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{paint_like_last_time, KeptFile, FILE};
    use mossdl_ui_model::shell::AppUiModel;
    use serde_json::json;

    #[test]
    fn the_kept_theme_is_there_before_the_engine() {
        let folder = std::env::temp_dir().join(format!("mossdl-look-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let mut model = AppUiModel::default();
        paint_like_last_time(&mut model, folder.clone());
        assert_eq!(model.theme, "midnight");
        KeptFile::new(folder.clone(), FILE).write(&json!({ "themeName": "daylight", "language": "de", "gone": 1 }));
        paint_like_last_time(&mut model, folder.clone());
        assert_eq!((model.theme.as_str(), model.settings.get_str("appearance", "language")), ("daylight", Some("de")));
        std::fs::remove_dir_all(folder).unwrap();
    }
}
