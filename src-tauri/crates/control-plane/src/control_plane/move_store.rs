//! What the list knows of a download that is being moved: `$.moving` in its `browser_context_json`, and the stage
//! `moving` with how far the copy got. `$.move_after` is a folder to go to once the file is complete.

use std::path::Path;

use rusqlite::OptionalExtension;
use serde_json::{json, Value};

use super::direct_transfer::direct_names::safe;
use super::move_files::{Move, Stopped};
use super::store::RustTaskStore;

/// The private notes of a download, also when it has none yet.
const NOTES: &str = "CASE WHEN json_valid(browser_context_json) THEN browser_context_json ELSE '{}' END";

impl RustTaskStore {
    fn note<T: rusqlite::types::FromSql>(&self, id: &str, key: &str) -> Result<Option<T>, String> {
        let conn = self.conn_for_moves()?;
        let sql = format!("SELECT json_extract({NOTES},'$.{key}') FROM tasks WHERE id=?1");
        conn.query_row(&sql, [id], |row| row.get::<_, Option<T>>(0)).optional().map(Option::flatten).map_err(|e| e.to_string())
    }

    pub(crate) fn unpack_pending(&self, id: &str) -> Result<bool, String> {
        Ok(self.note::<bool>(id, "unpack_pending")?.unwrap_or(false))
    }

    pub(crate) fn moving(&self, id: &str) -> Result<Option<Move>, String> {
        self.note::<String>(id, "moving")?.map(|text| serde_json::from_str(&text).map_err(|e| e.to_string())).transpose()
    }

    /// The downloads that have a note `key`.
    fn noted(&self, key: &str) -> Result<Vec<String>, String> {
        let conn = self.conn_for_moves()?;
        let sql = format!("SELECT id FROM tasks WHERE json_extract({NOTES},'$.{key}') IS NOT NULL");
        let mut rows = conn.prepare(&sql).map_err(|e| e.to_string())?;
        let ids = rows.query_map([], |row| row.get(0)).map_err(|e| e.to_string())?;
        ids.collect::<Result<_, _>>().map_err(|e| e.to_string())
    }

    /// `None` takes the wish back.
    pub(crate) fn move_after(&self, id: &str, folder: Option<&str>) -> Result<(), String> {
        let sql = match folder {
            Some(_) => format!("UPDATE tasks SET browser_context_json=json_set({NOTES},'$.move_after',?2),revision=revision+1 WHERE id=?1"),
            None => format!("UPDATE tasks SET browser_context_json=json_remove({NOTES},'$.move_after',?2),revision=revision+1 WHERE id=?1"),
        };
        self.change(&sql, &[&id, &folder.unwrap_or("$.move_after")]).map(drop)
    }

    pub(crate) fn wanted_after(&self, id: &str) -> Result<Option<String>, String> {
        self.note(id, "move_after")
    }

    /// False when the download was started or removed meanwhile.
    pub(crate) fn begin_move(&self, id: &str, moving: &Move) -> Result<bool, String> {
        let text = serde_json::to_string(moving).map_err(|e| e.to_string())?;
        let detail = json!({ "done": 0, "to": moving.to }).to_string();
        self.change(
            &format!("UPDATE tasks SET browser_context_json=json_set(json_remove({NOTES},'$.move_after','$.move_again'),'$.moving',json(?2)),
                          state=CASE state WHEN 'queued' THEN 'paused' ELSE state END,
                          stage='moving',stage_detail_json=?3,revision=revision+1
                      WHERE id=?1 AND lease_id IS NULL
                        AND state IN ('paused','queued','failed','canceled','needs_user','completed')"),
            &[&id, &text, &detail],
        ).map(|changed| changed == 1)
    }

    /// What the download does when it is moved; pressing Pause or Resume meanwhile changes that.
    pub(crate) fn after_move(&self, id: &str, then: &str) -> Result<(), String> {
        self.change(
            &format!("UPDATE tasks SET browser_context_json=json_set({NOTES},'$.moving.then',?2) WHERE id=?1 AND json_extract({NOTES},'$.moving') IS NOT NULL"),
            &[&id, &then],
        ).map(drop)
    }

    pub(crate) fn show_move(&self, id: &str, done: u64, total: u64, to: &str) -> Result<(), String> {
        let detail = json!({ "done": done, "total": total, "to": to }).to_string();
        self.change("UPDATE tasks SET stage_detail_json=?2,revision=revision+1 WHERE id=?1 AND stage='moving'", &[&id, &detail]).map(drop)
    }

    /// The list goes to the new folder, or back with `forward` false. `Ok(false)`: the download is not there any more.
    pub(crate) fn switch_folder(&self, id: &str, moving: &Move, forward: bool) -> Result<bool, String> {
        let place = |folder: &str| match moving.names.first().filter(|_| moving.to_file) {
            Some(name) => Path::new(folder).join(name).to_string_lossy().into_owned(),
            None => folder.to_owned(),
        };
        let (old, new) = if forward { (place(&moving.from), place(&moving.to)) } else { (place(&moving.to), place(&moving.from)) };
        self.change(
            &format!("UPDATE tasks SET destination=?2,folder_path=CASE folder_path WHEN ?3 THEN ?2 ELSE folder_path END,
                          browser_context_json=json_set({NOTES},'$.moving.switched',json(?4)),revision=revision+1
                      WHERE id=?1 AND json_extract({NOTES},'$.moving') IS NOT NULL"),
            &[&id, &new, &old, &if forward { "true" } else { "false" }],
        ).map(|changed| changed == 1)
    }

    /// The files are in the new folder: History and the record of files follow.
    pub(crate) fn follow_move(&self, id: &str, moving: &Move) -> Result<(), String> {
        for name in &moving.names {
            self.move_task_file(id, &moving.old(name), &moving.new_path(name))?;
        }
        self.change(
            "UPDATE download_history SET record_json=json_set(record_json,'$.destination',(SELECT destination FROM tasks WHERE id=?1))
             WHERE task_id=?1 AND json_valid(record_json) AND EXISTS (SELECT 1 FROM tasks WHERE id=?1)",
            &[&id],
        ).map(drop)
    }

    /// The move is over, one way or the other. Returns what the download does now.
    pub(crate) fn end_move(&self, id: &str) -> Result<String, String> {
        let Some(moving) = self.moving(id)? else { return Ok(String::new()) };
        let detail = if moving.detail.is_object() { moving.detail.to_string() } else { "{}".into() };
        self.change(
            &format!("UPDATE tasks SET browser_context_json=json_remove({NOTES},'$.moving'),stage=?2,stage_detail_json=?3,
                          state=CASE WHEN state='paused' AND ?4 THEN 'queued' ELSE state END,revision=revision+1 WHERE id=?1"),
            &[&id, &moving.stage.as_str(), &detail, &(moving.then == "queue")],
        )?;
        Ok(moving.then)
    }

    /// Another download that is not complete and wants the same name there.
    pub(crate) fn wants_name(&self, id: &str, folder: &str, name: &str) -> Result<bool, String> {
        let conn = self.conn_for_moves()?;
        let sql = "SELECT EXISTS(SELECT 1 FROM tasks WHERE id!=?1 AND state NOT IN ('completed','canceled') AND destination=?2 COLLATE NOCASE
                       AND (display_name=?3 COLLATE NOCASE
                            OR (json_valid(resolved_json) AND json_extract(resolved_json,'$[0].relative_path')=?3 COLLATE NOCASE)))";
        conn.query_row(sql, [id, folder, name], |row| row.get(0)).map_err(|e| e.to_string())
    }

    /// Tells the window. It asks for these, so nothing is lost while it is closed.
    pub(crate) fn tell_move(&self, id: &str, event: &str, about: &Value) -> Result<(), String> {
        self.change(
            "INSERT INTO event_outbox(event_type,task_id,payload_json,created_at) VALUES(?2,?1,?3,unixepoch('subsec'))",
            &[&id, &event, &about.to_string()],
        ).map(drop)
    }

    /// At the start, before anything looks at the files: ends what a crash interrupted. A move that had not
    /// reached the list is taken back and noted, for the scheduler to begin again.
    pub(crate) fn finish_moves(&self) -> Result<(), String> {
        for id in self.noted("moving")? {
            let moving = match self.moving(&id) {
                Ok(Some(moving)) => moving,
                Ok(None) => continue,
                Err(error) => {
                    eprintln!("[ControlPlane] [MOVE_UNREADABLE] {id}: {error}");
                    self.change(&format!("UPDATE tasks SET browser_context_json=json_remove({NOTES},'$.moving'),stage=NULL WHERE id=?1"), &[&id])?;
                    continue;
                }
            };
            // Nothing starts by itself after a start of MossDL.
            self.after_move(&id, "")?;
            let mut again = !moving.switched;
            if moving.switched {
                match moving.settle() {
                    Ok(true) => {
                        self.follow_move(&id, &moving)?;
                        left_behind(&id, &moving.remove_old());
                    }
                    // The new drive is not there, for example. While the old files are, they count.
                    other => {
                        eprintln!("[ControlPlane] [MOVE_NOT_FINISHED] {id}: {other:?}");
                        if moving.old_complete() {
                            self.switch_folder(&id, &moving, false)?;
                            again = true;
                        }
                    }
                }
            }
            left_behind(&id, &moving.remove_copies());
            self.end_move(&id)?;
            if again {
                self.change(&format!("UPDATE tasks SET browser_context_json=json_set({NOTES},'$.move_again',?2) WHERE id=?1"), &[&id, &moving.to])?;
            }
        }
        Ok(())
    }

    /// The moves to begin again, each told once.
    pub(crate) fn moves_to_repeat(&self) -> Result<Vec<(String, String)>, String> {
        let mut found = Vec::new();
        for id in self.noted("move_again")? {
            if let Some(folder) = self.note::<String>(&id, "move_again")? {
                self.change(&format!("UPDATE tasks SET browser_context_json=json_remove({NOTES},'$.move_again') WHERE id=?1"), &[&id])?;
                found.push((id, folder));
            }
        }
        Ok(found)
    }
}

pub(crate) fn left_behind(id: &str, files: &[String]) {
    for file in files {
        eprintln!("[ControlPlane] [MOVE_LEFT_BEHIND] {id}: {file}");
    }
}

/// Said of downloads the Python engine runs, whose unfinished files are not known here.
pub(crate) const NOT_NOW: &str = "this kind of download can be moved before it starts or when it is complete";

/// The files of `task` that go to `to`. The error is for the user.
pub(crate) fn plan(store: &RustTaskStore, task: &Value, to: &Path) -> Result<Move, String> {
    let text = |key: &str| task[key].as_str().unwrap_or_default();
    let (id, state, place) = (text("id"), text("state"), Path::new(text("destination")));
    let own = task["backend"] == "rust-direct";
    let recorded = &task["resolved"][0];
    let name = recorded["relative_path"].as_str().or(recorded["display_name"].as_str()).filter(|name| !name.is_empty()).unwrap_or(text("display_name"));
    let mut plan = Move {
        to: to.to_string_lossy().into_owned(),
        from: place.to_string_lossy().into_owned(),
        mark: id.chars().filter(char::is_ascii_alphanumeric).take(40).collect(),
        stage: task["stage"].clone(),
        detail: task["stage_detail"].clone(),
        ..Move::default()
    };
    if state == "completed" {
        let shown = text("display_name");
        let (folder, file) = if place.is_file() {
            plan.to_file = true;
            (place.parent().unwrap_or(place), place.file_name().and_then(|name| name.to_str()).unwrap_or_default())
        } else if place.join(shown).is_file() {
            (place, shown)
        } else {
            (place, name)
        };
        if !safe(file) || !folder.join(file).is_file() {
            return Err(format!("{shown} is not in its folder any more, or was unpacked"));
        }
        (plan.from, plan.names) = (folder.to_string_lossy().into_owned(), vec![file.to_owned()]);
    } else if task["completed_bytes"].as_u64().unwrap_or(0) > 0 && (!own || !safe(name)) {
        return Err(NOT_NOW.into());
    } else if safe(name) {
        let files = [super::move_files::PART, super::move_files::JOURNAL].map(|end| format!("{name}{end}"));
        plan.names = files.into_iter().filter(|file| place.join(file).is_file()).collect();
        // A record without its part says nothing.
        if plan.names.first().is_some_and(|first| !first.ends_with(super::move_files::PART)) {
            plan.names.clear();
        }
        if plan.names.is_empty() && task["completed_bytes"].as_u64().unwrap_or(0) > 0 {
            return Err(format!("what has arrived of {name} was not found in its folder"));
        }
    }
    let file = if state == "completed" { plan.names[0].as_str() } else { name };
    let there = |name: &str| to.join(name).symlink_metadata().is_ok();
    let waits = state != "completed" && [super::move_files::PART, super::move_files::JOURNAL].iter().any(|end| there(&format!("{file}{end}")));
    if Path::new(&plan.from) != to && !file.is_empty() && (there(file) || waits || store.wants_name(id, &plan.to, file)?) {
        return Err(format!("a file named {file} already exists in {}", plan.to));
    }
    Ok(plan)
}

pub(crate) fn said(stopped: Stopped) -> Option<String> {
    match stopped {
        Stopped::Canceled => None,
        Stopped::Failed(error) => Some(error),
    }
}
