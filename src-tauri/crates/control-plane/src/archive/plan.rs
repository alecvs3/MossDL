//! Who unpacks a finished download, and where to. Follows `on_download_completed` in
//! `engine/archive_service.py` and the folder rules of `engine/archive_policy.py`.

use crate::control_plane::direct_transfer::direct_names as names;
use crate::control_plane::store::RustTaskStore;
use rusqlite::OptionalExtension;
use serde_json::Value;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, PartialEq)]
pub(crate) enum Unpack {
    /// Not an archive.
    Nothing,
    /// The user turned it off.
    Off,
    /// The Python engine unpacks it, for this reason.
    Engine(&'static str),
    Here { output: PathBuf, delete_after: bool },
}

pub(crate) fn decide(store: &RustTaskStore, id: &str, dir: &Path, file: &str) -> Result<Unpack, String> {
    let row = store.with_conn(|conn| {
        conn.query_row(
            "SELECT password_ref, package_key, browser_context_json FROM tasks WHERE id=?1",
            [id],
            |r| Ok((r.get::<_, Option<String>>(0)?, r.get::<_, Option<String>>(1)?, r.get::<_, Option<String>>(2)?)),
        )
        .optional()
        .map_err(|e| e.to_string())
    })?;
    let Some((password, package, own)) = row else { return Ok(Unpack::Nothing) };
    // The engine counts the parts, asks when unpacking is off, repairs sets and unpacks each once.
    if names::is_volume(file) {
        return Ok(Unpack::Engine("part of a set"));
    }
    if package.is_some_and(|key| !key.is_empty()) {
        return Ok(Unpack::Engine("belongs to a package"));
    }
    if !names::is_archive(file) {
        return Ok(Unpack::Nothing);
    }
    if !store.wants_unpack(id)? {
        return Ok(Unpack::Off);
    }
    if has_volumes(store, dir, file)? {
        return Ok(Unpack::Engine("first volume of a set"));
    }
    if password.is_some_and(|p| !p.is_empty()) {
        return Ok(Unpack::Engine("has a password, which only the engine can read"));
    }
    let own: Value = own.and_then(|raw| serde_json::from_str(&raw).ok()).unwrap_or(Value::Null);
    let settings = store.get_settings()?;
    let choice = |own_key: &str, key: &str| own[own_key].as_bool().unwrap_or(settings["general"][key] != false);
    let root = [&own["extract_path"], &settings["general"]["extractPath"]]
        .into_iter()
        .filter_map(Value::as_str)
        .map(str::trim)
        .find(|path| !path.is_empty())
        .map(PathBuf::from);
    if root.as_ref().is_some_and(|root| !root.is_absolute()) {
        return Ok(Unpack::Engine("the folder to unpack into is not a full path"));
    }
    Ok(Unpack::Here {
        output: output_folder(dir, root, file, choice("package_subfolder", "packageSubfolder")),
        delete_after: choice("delete_archives_after_extract", "deleteArchivesAfterExtract"),
    })
}

/// Whether archives of this download go once they are unpacked: its own choice, or else the setting.
pub(crate) fn deletes_archives(store: &RustTaskStore, task_id: &str) -> Result<bool, String> {
    // From the row itself: `get_task` leaves out what a window need not know, and this choice with it.
    let row = store.rows("SELECT browser_context_json FROM tasks WHERE id=?1", task_id)?.into_iter().next();
    let context: Option<Value> = row.and_then(|row| serde_json::from_str(row["browser_context_json"].as_str()?).ok());
    let own = context.and_then(|context| context["delete_archives_after_extract"].as_bool());
    Ok(match own {
        Some(own) => own,
        None => store.get_settings()?["general"]["deleteArchivesAfterExtract"] != false,
    })
}

/// `name.rar` with `name.r00`, or `name.zip` with `name.z01`: on the disk, or in the list and still to come.
fn has_volumes(store: &RustTaskStore, dir: &Path, file: &str) -> Result<bool, String> {
    let name = file.to_lowercase();
    let start = match name.rsplit_once('.') {
        Some((stem, "rar")) => format!("{stem}.r"),
        Some((stem, "zip")) => format!("{stem}.z"),
        _ => return Ok(false),
    };
    let volume = |name: &str| {
        let name = name.to_lowercase();
        let name = name.strip_suffix(".part").unwrap_or(&name);
        name.strip_prefix(&start).is_some_and(|n| n.len() >= 2 && n.bytes().all(|b| b.is_ascii_digit()))
    };
    if fs::read_dir(dir).map_err(|e| e.to_string())?.flatten().any(|entry| volume(&entry.file_name().to_string_lossy())) {
        return Ok(true);
    }
    store.with_conn(|conn| {
        let mut rows = conn
            .prepare("SELECT display_name FROM tasks WHERE destination=?1 COLLATE NOCASE AND state!='canceled'")
            .map_err(|e| e.to_string())?;
        let mut listed = rows.query_map([dir.to_string_lossy()], |r| r.get::<_, Option<String>>(0)).map_err(|e| e.to_string())?;
        Ok(listed.any(|name| name.ok().flatten().is_some_and(|name| volume(&name))))
    })
}

fn output_folder(dir: &Path, root: Option<PathBuf>, file: &str, subfolder: bool) -> PathBuf {
    let name = folder_name(names::stem(file));
    let root = root.unwrap_or_else(|| dir.to_path_buf());
    if !subfolder || (root == dir && already_in(dir, &name)) {
        return root;
    }
    unused(root.join(name))
}

pub(super) fn folder_name(base: &str) -> String {
    let mut name = String::new();
    for c in names::stem(base).chars() {
        let c = if matches!(c, '\0' | '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|') { '_' } else { c };
        if c != '.' || !name.ends_with('.') {
            name.push(c);
        }
    }
    match name.trim_matches(['.', ' ']) {
        "" => "Package".into(),
        name => name.into(),
    }
}

/// The download folder is already the archive's own.
fn already_in(dir: &Path, name: &str) -> bool {
    let plain = |s: &str| s.to_lowercase().chars().filter(|c| c.is_ascii_alphanumeric()).collect::<String>();
    let leaf = dir.file_name().map(|leaf| leaf.to_string_lossy().trim().to_lowercase()).unwrap_or_default();
    let (short, long) = (plain(&leaf), plain(name));
    leaf == name.to_lowercase() || (!short.is_empty() && long.starts_with(&short))
}

/// A folder nothing is in yet, so that no file of the user is mixed with or stands in the way of the new ones.
fn unused(folder: PathBuf) -> PathBuf {
    let free = |path: &Path| !path.exists() || fs::read_dir(path).is_ok_and(|mut entries| entries.next().is_none());
    if free(&folder) {
        return folder;
    }
    let name = folder.file_name().unwrap_or_default().to_string_lossy().into_owned();
    (2..100).map(|n| folder.with_file_name(format!("{name} ({n})"))).find(|path| free(path)).unwrap_or(folder)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn folders_are_named_as_the_engine_names_them() {
        for (file, folder) in [("a.tar.gz", "a"), ("Game.v1..2.zip", "Game.v1.2"), ("Pack.7z.zip", "Pack"), ("....zip", "Package")] {
            assert_eq!(folder_name(names::stem(file)), folder, "{file}");
        }
        assert!(already_in(Path::new("/d/My Game"), "My.Game.v2"));
        assert!(!already_in(Path::new("/d/Downloads"), "My.Game"));
    }

    #[test]
    fn a_folder_in_use_is_left_alone() {
        let root = std::env::temp_dir().join(format!("mossdl-plan-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(root.join("a")).unwrap();
        assert_eq!(output_folder(&root, None, "a.zip", true), root.join("a"));
        fs::write(root.join("a/mine.txt"), b"x").unwrap();
        assert_eq!(output_folder(&root, None, "a.zip", true), root.join("a (2)"));
        assert_eq!(output_folder(&root, None, "a.zip", false), root);
        assert_eq!(output_folder(&root.join("a"), Some(root.clone()), "a.zip", true), root.join("a (2)"));
        fs::remove_dir_all(root).unwrap();
    }
}
