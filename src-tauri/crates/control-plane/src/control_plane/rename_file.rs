//! A new name for a download of the Rust scheduler, whose `destination` is its folder.
//! A finished file is renamed at once. One that is not complete keeps the name it was started with, because its
//! part is found by that, and gets the new one when it is. The engine does this for its own downloads.

use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

use super::direct_transfer::direct_names::safe;
use super::store::RustTaskStore;

/// A name or a place in the queue for a download of the Rust scheduler. `None` leaves it to the usual way.
pub(super) fn change_own(store: &RustTaskStore, options: &Map<String, Value>) -> Result<Option<Value>, String> {
    let Some(id) = options.get("id").and_then(Value::as_str) else { return Ok(None) };
    let known = options.keys().all(|key| matches!(key.as_str(), "id" | "display_name" | "priority" | "expected_revision"));
    let Some(task) = store.get_task(id)?.filter(|task| known && task["backend"] == "rust-direct") else { return Ok(None) };
    if options.contains_key("display_name") {
        if let Some(renamed) = rename_finished(store, id, options)? {
            return Ok(Some(renamed));
        }
    }
    if task["state"] == "completed" {
        return Ok(None);
    }
    if options.get("expected_revision").is_some_and(|wanted| wanted.is_number() && *wanted != task["revision"]) {
        return Err(format!("task revision conflict: expected {}, got {}", options["expected_revision"], task["revision"]));
    }
    let mut changed = false;
    if let Some(priority) = options.get("priority").and_then(Value::as_i64) {
        let sql = "UPDATE tasks SET priority=?2,revision=revision+1 WHERE id=?1 AND (lease_id IS NULL OR lease_id LIKE 'rust:%')";
        changed = store.change(sql, &[&id, &priority])? == 1;
    }
    if let Some(name) = options.get("display_name").and_then(Value::as_str) {
        changed = rename_unfinished(store, id, name)?;
    }
    if changed { store.get_task(id) } else { Ok(None) }
}

/// The file on disk, when the folder and the name of the task lead to one.
fn finished_file(task: &Value) -> Option<PathBuf> {
    let (folder, name) = (task["destination"].as_str()?, task["display_name"].as_str()?);
    let file = Path::new(folder).join(name);
    (task["state"] == "completed" && safe(name) && Path::new(folder).is_dir() && file.is_file()).then_some(file)
}

/// `None` when there is no such file, so that only the name in the list is to change.
fn rename_finished(store: &RustTaskStore, id: &str, options: &Map<String, Value>) -> Result<Option<Value>, String> {
    let Some(task) = store.get_task(id)? else { return Ok(None) };
    let (Some(old), Some(name)) = (finished_file(&task), options.get("display_name").and_then(Value::as_str).map(str::trim)) else {
        return Ok(None);
    };
    if options.get("expected_revision").is_some_and(|wanted| wanted.is_number() && *wanted != task["revision"]) {
        return Err(format!("task revision conflict: expected {}, got {}", options["expected_revision"], task["revision"]));
    }
    if !safe(name) {
        return Err(format!("{name:?} cannot be the name of a file"));
    }
    let mut options = options.clone();
    options.insert("display_name".into(), name.into());
    let new = old.with_file_name(name);
    if new == old {
        return store.update_idle_task_options(id, &options).map(Some);
    }
    // Only in the case of its letters different: on Windows that is the same file.
    let same = new.exists() && matches!((new.canonicalize(), old.canonicalize()), (Ok(new), Ok(old)) if new == old);
    if new.exists() && !same {
        return Err(format!("a file named {name} already exists in this folder"));
    }
    std::fs::rename(&old, &new).map_err(|error| format!("could not rename file on disk: {error}"))?;
    let had = task["display_name"].as_str().unwrap_or_default();
    let saved = store
        .move_task_file(id, &old, &new)
        .and_then(|()| record_name(store, id, had, name))
        .and_then(|()| store.update_idle_task_options(id, &options));
    if saved.is_err() {
        if let Err(error) = std::fs::rename(&new, &old) {
            eprintln!("[ControlPlane] {} could not get its old name back: {error}", new.display());
        }
    }
    saved.map(Some)
}

/// What the file is called, which is what Delete and a second download go by.
fn record_name(store: &RustTaskStore, id: &str, old: &str, new: &str) -> Result<(), String> {
    store.change(
        "UPDATE tasks SET resolved_json=json_replace(resolved_json,'$[0].relative_path',?3,'$[0].display_name',?3)
         WHERE id=?1 AND json_valid(resolved_json) AND json_array_length(resolved_json)=1
           AND coalesce(json_extract(resolved_json,'$[0].relative_path'),json_extract(resolved_json,'$[0].display_name'))=?2",
        &[&id, &old, &new],
    ).map(drop)
}

/// Shows the new name of an unfinished download and notes it for [`give_new_name`].
/// False when this is not a download of the Rust scheduler, or it has finished meanwhile.
fn rename_unfinished(store: &RustTaskStore, id: &str, name: &str) -> Result<bool, String> {
    let name = name.trim();
    if !store.get_task(id)?.is_some_and(|task| task["backend"] == "rust-direct" && task["state"] != "completed") {
        return Ok(false);
    }
    if !safe(name) {
        return Err(format!("{name:?} cannot be the name of a file"));
    }
    store.change(
        "UPDATE tasks SET display_name=?2,revision=revision+1,
             browser_context_json=json_set(CASE WHEN json_valid(browser_context_json) THEN browser_context_json ELSE '{}' END,'$.new_name',?2)
         WHERE id=?1 AND state!='completed' AND (lease_id IS NULL OR lease_id LIKE 'rust:%')",
        &[&id, &name],
    ).map(|changed| changed == 1)
}

/// Gives a file that is now complete the name the user chose meanwhile, and returns what it is called.
/// The list goes back to the old name when the new one is taken.
pub(crate) fn give_new_name(store: &RustTaskStore, id: &str, dir: &Path, file: &str) -> Result<String, String> {
    let Some(name) = store.chosen_name(id)?.filter(|name| name != file) else { return Ok(file.into()) };
    let name = name.as_str();
    let (old, new) = (dir.join(file), dir.join(name));
    let done = if !safe(name) || new.symlink_metadata().is_ok() {
        Err(format!("a file named {name} already exists in this folder"))
    } else {
        std::fs::rename(&old, &new).map_err(|error| format!("could not rename file on disk: {error}"))
    };
    let called = if done.is_ok() { name } else { file };
    store.change(
        "UPDATE tasks SET display_name=?2,revision=revision+1,browser_context_json=json_remove(browser_context_json,'$.new_name') WHERE id=?1",
        &[&id, &called],
    )?;
    done?;
    store.move_task_file(id, &old, &new)?;
    record_name(store, id, file, name)?;
    Ok(name.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn the_file_and_the_list_change_together_or_not_at_all() {
        let dir = std::env::temp_dir().join(format!("mossdl_rename_{}", std::process::id()));
        let folder = dir.join("downloads");
        std::fs::create_dir_all(&folder).unwrap();
        let database = dir.join("downloads.sqlite3");
        let store = RustTaskStore::open_or_bootstrap(&database).unwrap();
        let db = rusqlite::Connection::open(&database).unwrap();
        db.execute(
            "INSERT INTO tasks (id, source_url, destination, display_name, provider, state, backend, resolved_json, created_at, updated_at) VALUES ('t', 'https://a.test/x', ?1, 'a.zip', 'direct', 'completed', 'rust-direct', '[{\"relative_path\":\"a.zip\"}]', 1, 1)",
            [folder.to_string_lossy().as_ref()],
        )
        .unwrap();
        let old = folder.join("a.zip").to_string_lossy().into_owned();
        db.execute("INSERT INTO task_files(task_id, path, created) VALUES ('t', ?1, 1)", [&old]).unwrap();
        for name in ["a.zip", "taken.zip"] {
            std::fs::write(folder.join(name), name).unwrap();
        }
        let rename = |options: Value| rename_finished(&store, "t", options.as_object().unwrap());
        let listed = || store.get_task("t").unwrap().unwrap()["display_name"].as_str().unwrap().to_string();
        let on_disk = || {
            let mut names: Vec<String> = std::fs::read_dir(&folder).unwrap().map(|f| f.unwrap().file_name().into_string().unwrap()).collect();
            names.sort();
            names
        };

        for refused in [
            json!({ "display_name": "taken.zip" }),
            json!({ "display_name": "..\\b.zip" }),
            json!({ "display_name": " " }),
            json!({ "display_name": "b.zip", "expected_revision": 99 }),
        ] {
            assert!(rename(refused.clone()).is_err(), "{refused}");
            assert_eq!((listed(), on_disk()), ("a.zip".into(), vec!["a.zip".into(), "taken.zip".into()]), "{refused}");
        }

        assert_eq!(rename(json!({ "display_name": " b.zip " })).unwrap().unwrap()["display_name"], "b.zip");
        assert_eq!((listed(), on_disk()), ("b.zip".into(), vec!["b.zip".into(), "taken.zip".into()]));
        assert_eq!(std::fs::read(folder.join("b.zip")).unwrap(), b"a.zip");
        assert_eq!(store.task_files("t").unwrap(), [(folder.join("b.zip"), true)]);
        assert_eq!(store.get_task("t").unwrap().unwrap()["resolved"][0]["relative_path"], "b.zip", "Delete goes by this");

        rename(json!({ "display_name": "B.zip" })).unwrap();
        assert_eq!((listed(), on_disk()[0].as_str()), ("B.zip".into(), "B.zip"), "only its letters changed");

        // Not complete yet: only the list changes, and the file when it is there.
        for (wanted, called) in [("late.zip", "late.zip"), ("taken.zip", "late.zip")] {
            let file = listed();
            assert!(!rename_unfinished(&store, "t", wanted).unwrap(), "it has finished");
            db.execute("UPDATE tasks SET state='paused'", []).unwrap();
            assert!(rename_unfinished(&store, "t", "..").is_err());
            assert!(rename_unfinished(&store, "t", wanted).unwrap());
            assert_eq!((listed().as_str(), folder.join(&file).is_file()), (wanted, true));
            db.execute("UPDATE tasks SET state='completed'", []).unwrap();
            assert_eq!(give_new_name(&store, "t", &folder, &file).is_ok(), wanted == called);
            assert_eq!((listed().as_str(), folder.join(called).is_file()), (called, true));
            assert_eq!(give_new_name(&store, "t", &folder, called).unwrap(), called, "only once");
        }
        assert_eq!(std::fs::read(folder.join("taken.zip")).unwrap(), b"taken.zip");

        // While Rust downloads it, the engine could not change it.
        db.execute("UPDATE tasks SET state='downloading',lease_id='rust:1:1'", []).unwrap();
        let change = |options: Value| change_own(&store, options.as_object().unwrap()).unwrap();
        assert_eq!(change(json!({ "id": "t", "priority": 100 })).unwrap()["priority"], 100);
        assert_eq!(change(json!({ "id": "t", "display_name": "run.zip" })).unwrap()["display_name"], "run.zip");
        assert_eq!(change(json!({ "id": "t", "queue_id": "q" })), None, "not one of these");
        db.execute("UPDATE tasks SET state='completed',lease_id=NULL,display_name='late.zip'", []).unwrap();

        std::fs::remove_file(folder.join("late.zip")).unwrap();
        assert!(rename(json!({ "display_name": "c.zip" })).unwrap().is_none(), "a file that is gone: only the list");
        drop((store, db));
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
