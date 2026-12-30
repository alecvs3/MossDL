//! Where the helper binaries, provider folders and data live, shared by every MossDL shell.

use std::path::{Path, PathBuf};

/// Resolve a helper binary that ships as a bundle resource but is also compiled
/// into `src-tauri/target` during development.
///
/// `tauri dev` copies `bundle.resources` into the target directory once, and that
/// copy then goes stale: a debug run would keep launching a weeks-old binary long
/// after `cargo build` produced a fixed one, with no indication anything was
/// wrong. Debug builds therefore prefer the most recently compiled artifact and
/// fall back to the packaged copy; release builds keep the packaged copy first.
pub fn resolve_helper_binary(
    resource_dir: Option<&PathBuf>,
    workspace: &Path,
    dir_name: &str,
    file_name: &str,
) -> Option<PathBuf> {
    let packaged = || {
        let exe_dir = std::env::current_exe().ok().and_then(|p| p.parent().map(|d| d.to_path_buf()));
        resource_dir
            .map(|dir| dir.join("resources").join(dir_name).join(file_name))
            .filter(|path| path.is_file())
            .or_else(|| {
                resource_dir
                    .map(|dir| dir.join(file_name))
                    .filter(|path| path.is_file())
            })
            .or_else(|| {
                exe_dir
                    .map(|dir| dir.join(file_name))
                    .filter(|path| path.is_file())
            })
    };
    let compiled = || {
        let target = workspace.join("src-tauri").join("target");
        [
            target.join("release").join(file_name),
            target.join("debug").join(file_name),
        ]
        .into_iter()
        .filter(|path| path.is_file())
        .max_by_key(|path| path.metadata().and_then(|meta| meta.modified()).ok())
    };
    if cfg!(debug_assertions) {
        compiled().or_else(packaged)
    } else {
        packaged().or_else(compiled)
    }
}

/// Number of provider folders (subdirectories holding a `manifest.jsonc`).
pub fn provider_count(dir: &Path) -> usize {
    std::fs::read_dir(dir)
        .map(|entries| {
            entries
                .flatten()
                .filter(|entry| entry.path().join("manifest.jsonc").is_file())
                .count()
        })
        .unwrap_or(0)
}
