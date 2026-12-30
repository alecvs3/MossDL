//! Native OS file/folder dialogs backed by `rfd`.

use std::path::PathBuf;

/// Open a native OS directory picker dialog, optionally seeded at `initial`.
pub fn pick_directory(initial: Option<PathBuf>) -> Option<PathBuf> {
    let mut dlg = rfd::FileDialog::new();
    if let Some(dir) = initial {
        if dir.is_dir() {
            dlg = dlg.set_directory(dir);
        }
    }
    dlg.pick_folder()
}

/// Open a native OS picker for one or more files. `name` describes the `extensions` offered first;
/// "All files" is always available too. Empty when cancelled.
pub fn pick_files(name: &str, extensions: &[&str]) -> Vec<PathBuf> {
    rfd::FileDialog::new()
        .add_filter(name, extensions)
        .add_filter("All files", &["*"])
        .pick_files()
        .unwrap_or_default()
}
