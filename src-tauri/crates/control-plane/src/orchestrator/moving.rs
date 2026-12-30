//! Moves a download to another folder, also while it runs: it is paused, its files go over, and it goes on.
//! On one drive that is a moment. To another drive the files are copied, which can be watched and stopped.

use crate::control_plane::disk_ledger::DiskLedger;
use crate::control_plane::move_files::Move;
use crate::control_plane::move_store::{NOT_NOW, left_behind, plan, said};
use crate::control_plane::store::RustTaskStore;
use crate::control_plane::win_fs::volume_root_key;
use crate::orchestrator::pump::RustOrchestrator;
use crate::orchestrator::route_gate::log;
use crate::orchestrator::runner::RunnerContext;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

const SHOW_EVERY: Duration = Duration::from_millis(400);

/// The downloads being moved, each with the switch that stops it.
#[derive(Default)]
pub struct Moves {
    running: Mutex<HashMap<String, Arc<AtomicBool>>>,
    ended: Condvar,
    closing: AtomicBool,
    /// Copies as if every folder were on another drive, slowly enough to be stopped.
    #[cfg(test)]
    pub(super) other_drive: AtomicBool,
}

/// Off the list when dropped, however the move ended.
struct Listed {
    all: Arc<Moves>,
    id: String,
    cancel: Arc<AtomicBool>,
}

impl Drop for Listed {
    fn drop(&mut self) {
        self.all.lock().remove(&self.id);
        self.all.ended.notify_all();
    }
}

impl Moves {
    fn lock(&self) -> MutexGuard<'_, HashMap<String, Arc<AtomicBool>>> {
        self.running.lock().unwrap_or_else(|p| p.into_inner())
    }

    fn list(self: &Arc<Self>, id: &str) -> Result<Listed, String> {
        let mut running = self.lock();
        if self.closing.load(Ordering::Acquire) {
            return Err("MossDL is closing".into());
        }
        if running.contains_key(id) {
            return Err("this download is being moved already".into());
        }
        let cancel: Arc<AtomicBool> = Arc::default();
        running.insert(id.to_owned(), Arc::clone(&cancel));
        Ok(Listed { all: Arc::clone(self), id: id.to_owned(), cancel })
    }

    /// Whether the files have to be copied.
    fn copies(&self, moving: &Move) -> bool {
        #[cfg(test)]
        if self.other_drive.load(Ordering::Acquire) {
            return !moving.names.is_empty();
        }
        !moving.names.is_empty() && volume_root_key(Path::new(&moving.from)) != volume_root_key(Path::new(&moving.to))
    }

    pub(super) fn has(&self, id: &str) -> bool {
        self.lock().contains_key(id)
    }

    /// False when it is not being moved. Waits until its copies are gone.
    pub(super) fn stop(&self, id: &str, most: Duration) -> bool {
        let running = self.lock();
        let Some(cancel) = running.get(id) else { return false };
        cancel.store(true, Ordering::Release);
        drop(self.ended.wait_timeout_while(running, most, |running| running.contains_key(id)));
        true
    }

    pub(super) fn close(&self, most: Duration) -> bool {
        self.closing.store(true, Ordering::Release);
        let running = self.lock();
        running.values().for_each(|cancel| cancel.store(true, Ordering::Release));
        let (_running, waited) = self.ended.wait_timeout_while(running, most, |running| !running.is_empty()).unwrap_or_else(|p| p.into_inner());
        !waited.timed_out()
    }
}

/// What carries a move out.
pub(super) struct Mover {
    pub store: Arc<RustTaskStore>,
    pub ledger: Arc<DiskLedger>,
    pub closing: Arc<Moves>,
}

impl Mover {
    fn of(ctx: &RunnerContext) -> Self {
        Self { store: Arc::clone(ctx.db.store()), ledger: Arc::clone(&ctx.ledger), closing: Arc::clone(&ctx.moves) }
    }

    /// After `begin_move`. `Ok(false)`: stopped, and everything is as before.
    fn run(&self, id: &str, moving: &mut Move, size: u64, cancel: &AtomicBool) -> Result<bool, String> {
        if !moving.copied {
            if self.settle(id, moving)? {
                return Ok(true);
            }
            // The same letter can lead to several drives.
            moving.copied = true;
            self.store.begin_move(id, moving)?;
        }
        let copied = self.copy(id, moving, size, cancel);
        self.ledger.release(id);
        let result = match copied {
            Ok(true) => self.settle(id, moving).and_then(|done| if done { Ok(true) } else { Err("the files could not be put in place".into()) }),
            other => other,
        };
        left_behind(id, &if matches!(result, Ok(true)) { moving.remove_old() } else { moving.remove_copies() });
        result
    }

    fn copy(&self, id: &str, moving: &Move, size: u64, cancel: &AtomicBool) -> Result<bool, String> {
        let stopped = |stopped| said(stopped).map_or(Ok(false), Err);
        let total = match moving.bytes() {
            Ok(total) => total,
            Err(error) => return stopped(error),
        };
        self.ledger.reserve(id, Path::new(&moving.to), Some(size.max(total)), 0).map_err(|error| error.to_string())?;
        let mut shown = Instant::now();
        self.store.show_move(id, 0, total, &moving.to)?;
        let result = moving.copy(&mut |done| {
            #[cfg(test)]
            std::thread::sleep(Duration::from_millis(60));
            if shown.elapsed() >= SHOW_EVERY {
                shown = Instant::now();
                self.ledger.update_written(id, size.max(total), done);
                if let Err(error) = self.store.show_move(id, done, total, &moving.to) {
                    eprintln!("[Orchestrator] the progress of a move was not saved: {error}");
                }
            }
            !cancel.load(Ordering::Acquire)
        });
        result.map_or_else(stopped, |()| Ok(true))
    }

    /// The list first, then the files: a start after a crash can end that, but could not guess the opposite.
    fn settle(&self, id: &str, moving: &Move) -> Result<bool, String> {
        if !self.store.switch_folder(id, moving, true)? {
            return Err("the download was removed".into());
        }
        match moving.settle() {
            Ok(true) => {
                if let Err(error) = self.store.follow_move(id, moving) {
                    eprintln!("[Orchestrator] {id} was moved, but History was not told: {error}");
                }
                Ok(true)
            }
            other => {
                self.store.switch_folder(id, moving, false)?;
                other
            }
        }
    }
}

/// The folder the user chose, there and writable.
fn target(folder: &str) -> Result<PathBuf, String> {
    let folder = PathBuf::from(folder.trim());
    if !folder.is_absolute() {
        return Err("choose a folder with its full path".into());
    }
    let wrong = |error: std::io::Error| format!("{} cannot be used: {error}", folder.display());
    std::fs::create_dir_all(&folder).map_err(wrong)?;
    let trial = folder.join(format!("mossdl-{}.moving", uuid_like()));
    std::fs::write(&trial, b"").and_then(|()| std::fs::remove_file(&trial)).map_err(wrong)?;
    Ok(folder)
}

fn same_folder(a: &Path, b: &Path) -> bool {
    a == b || matches!((a.canonicalize(), b.canonicalize()), (Ok(a), Ok(b)) if a == b)
}

fn uuid_like() -> String {
    static NEXT: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    format!("{}-{}", std::process::id(), NEXT.fetch_add(1, Ordering::Relaxed))
}

impl RustOrchestrator {
    /// Answers with `move`: `done`, `copying`, or `after_download` when stopping it would lose what has arrived.
    pub fn move_task(self: &Arc<Self>, id: &str, folder: &str, engine_alive: bool) -> Result<Value, String> {
        let to = target(folder)?;
        let store = Arc::clone(self.db.store());
        let find = || store.get_task(id)?.ok_or_else(|| "task not found".to_string());
        let task = find()?;
        let answer = |how: &str| Ok::<_, String>(json!({ "move": how, "task": store.get_task(id)? }));
        if self.engine_has(id, engine_alive)? || task["lease_id"].as_str().is_some_and(|lease| !lease.starts_with("rust:")) {
            return Err(NOT_NOW.into());
        }
        let runs = self.is_active(id);
        if same_folder(Path::new(task["destination"].as_str().unwrap_or_default()), &to) {
            store.move_after(id, None)?;
            return answer("done");
        }
        // A taken name is no reason to stop a download.
        if runs {
            if task["accept_ranges"] != true {
                store.move_after(id, Some(&to.to_string_lossy()))?;
                return answer("after_download");
            }
            self.free_name(&task, &to)?;
        }
        let listed = self.moves.list(id)?;
        let was_queued = task["state"] == "queued";
        if runs {
            self.stop_task(id, "pause", None, engine_alive)?;
            if self.is_active(id) {
                return Err("the download did not stop in time; it stays where it is".into());
            }
        }
        let task = find()?;
        let result = self.begin(&task, &to, if runs && task["state"] == "paused" { "start" } else if was_queued { "queue" } else { "" });
        let mut moving = match result {
            Ok(moving) => moving,
            Err(error) => {
                drop(listed);
                if runs && task["state"] == "paused" {
                    self.enqueue(id, None, engine_alive)?;
                }
                return Err(error);
            }
        };
        let size = task["size"].as_u64().unwrap_or(0);
        let copies = moving.copied;
        let mover = Mover { store: Arc::clone(&store), ledger: Arc::clone(&self.ledger), closing: Arc::clone(&self.moves) };
        let (this, name) = (Arc::clone(self), task["display_name"].as_str().unwrap_or_default().to_owned());
        let owned = id.to_owned();
        let work = move || {
            let result = mover.run(&owned, &mut moving, size, &listed.cancel);
            this.end(&mover, listed, &name, &moving, result, copies)
        };
        if copies {
            self.runtime_handle.spawn_blocking(work);
            return answer("copying");
        }
        work()?;
        answer("done")
    }

    pub(super) fn is_active(&self, id: &str) -> bool {
        self.active.lock().unwrap_or_else(|p| p.into_inner()).contains_key(id)
    }

    fn free_name(&self, task: &Value, to: &Path) -> Result<(), String> {
        let mut unstarted = task.clone();
        unstarted["completed_bytes"] = json!(0);
        plan(self.db.store(), &unstarted, to).map(drop)
    }

    fn begin(&self, task: &Value, to: &Path, then: &str) -> Result<Move, String> {
        let (store, id) = (self.db.store(), task["id"].as_str().unwrap_or_default());
        if self.unpacking.has(id) || store.unpack_pending(id)? {
            return Err("its archive is being unpacked; move it when that is done".into());
        }
        let mut moving = plan(store, task, to)?;
        moving.then = then.into();
        moving.copied = self.moves.copies(&moving);
        if !store.begin_move(id, &moving)? {
            return Err("the download has just started or changed; try again".into());
        }
        Ok(moving)
    }

    /// `tell`: nobody waits for the answer any more, so the window gets a message.
    fn end(&self, mover: &Mover, listed: Listed, name: &str, moving: &Move, result: Result<bool, String>, tell: bool) -> Result<(), String> {
        let id = listed.id.clone();
        report(&mover.store, &id, name, moving, &result, tell);
        let closing = mover.closing.closing.load(Ordering::Acquire);
        // While MossDL closes the note stays, and the next start begins again.
        let then = if closing && !matches!(result, Ok(true)) { Ok(String::new()) } else { mover.store.end_move(&id) };
        self.log(if result.is_err() { "WARN" } else { "INFO" }, "[ORCH_MOVED] The move to another folder has ended", Some(&id),
            json!({ "to": moving.to, "copied": moving.copied, "result": format!("{result:?}") }));
        drop(listed);
        if then? == "start" && !closing {
            self.enqueue(&id, None, true)?;
        }
        self.wake();
        result.map(drop)
    }

    /// Stops the move; the download stays in its old folder and goes on there.
    pub fn cancel_move(&self, id: &str) -> bool {
        self.moves.stop(id, Duration::from_secs(10))
    }

    /// What the last run of MossDL did not get done.
    pub(super) fn repeat_moves(self: &Arc<Self>) {
        let moves = match self.db.store().moves_to_repeat() {
            Ok(moves) => moves,
            Err(error) => return self.log("ERROR", "[ORCH_MOVES_UNREAD] Moves of the last run are not begun again", None, json!({ "error": error })),
        };
        for (id, folder) in moves {
            let this = Arc::clone(self);
            self.runtime_handle.spawn_blocking(move || {
                if let Err(error) = this.move_task(&id, &folder, false) {
                    this.log("WARN", "[ORCH_MOVE_NOT_REPEATED] The download stays in its old folder", Some(&id), json!({ "to": folder, "error": error }));
                }
            });
        }
    }
}

fn report(store: &RustTaskStore, id: &str, name: &str, moving: &Move, result: &Result<bool, String>, tell: bool) {
    let told = match result {
        Ok(true) if tell => store.tell_move(id, "DownloadMoved", &json!({ "name": name, "folder": moving.to })),
        Err(error) if tell => store.tell_move(id, "DownloadNotMoved", &json!({ "name": name, "reason": error })),
        _ => Ok(()),
    };
    if let Err(error) = told {
        eprintln!("[Orchestrator] the window was not told of a move: {error}");
    }
}

/// A file that is complete goes to the folder chosen while it could not be stopped. Returns where it is now.
/// Its run has not ended yet, so it is not unpacked before.
pub(super) fn after_download(ctx: &RunnerContext, id: &str, dir: &Path) -> PathBuf {
    let store = ctx.db.store();
    let stay = dir.to_path_buf();
    let folder = match store.wanted_after(id) {
        Ok(Some(folder)) => folder,
        Ok(None) => return stay,
        Err(error) => {
            log(ctx, "ERROR", "[MOVE_AFTER_UNREAD] The file stays where it is", id, json!({ "error": error }));
            return stay;
        }
    };
    let result = (|| {
        let to = target(&folder)?;
        let listed = ctx.moves.list(id)?;
        let task = store.get_task(id)?.ok_or("the download was removed")?;
        let mut moving = plan(store, &task, &to)?;
        moving.copied = ctx.moves.copies(&moving);
        if !store.begin_move(id, &moving)? {
            return Err("the download was removed".into());
        }
        let result = Mover::of(ctx).run(id, &mut moving, 0, &listed.cancel);
        report(store, id, task["display_name"].as_str().unwrap_or_default(), &moving, &result, true);
        if ctx.moves.closing.load(Ordering::Acquire) && !matches!(result, Ok(true)) {
            return Ok(None);
        }
        store.end_move(id)?;
        Ok::<_, String>(result?.then_some(to))
    })();
    match result {
        Ok(moved) => moved.unwrap_or(stay),
        Err(error) => {
            log(ctx, "WARN", "[MOVE_AFTER_REFUSED] The file stays where it is", id, json!({ "to": folder, "error": error }));
            stay
        }
    }
}
