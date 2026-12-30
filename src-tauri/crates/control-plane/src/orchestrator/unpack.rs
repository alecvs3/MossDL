//! What follows a finished download: unpack it here, or give it to the Python engine.
//!
//! The mark `unpack_pending` stays on a download until its archive is unpacked or the user stopped that, so
//! closing MossDL in between loses nothing: the next start asks the engine (`resume_unpacking`).

use crate::archive::plan::{decide, Unpack};
use crate::archive::{ArchiveJobRequest, ArchiveOutcome, ArchiveSupervisor};
use crate::control_plane::direct_transfer::{ask_to_unpack, Stop};
use crate::control_plane::events::ProgressDeltaEvent;
use crate::orchestrator::route_gate::log;
use crate::orchestrator::runner::{now_ms, RunnerContext};
use serde_json::json;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::Duration;

#[derive(Default)]
struct Running {
    /// By job: its download, and the switch that stops it.
    jobs: HashMap<String, (String, Arc<AtomicBool>)>,
    closing: bool,
}

/// The archives being unpacked here.
#[derive(Default)]
pub struct Unpacking {
    running: Mutex<Running>,
    ended: Condvar,
}

/// Off the list when dropped, however unpacking ended.
pub(crate) struct Listed {
    all: Arc<Unpacking>,
    job_id: String,
    pub(crate) cancel: Arc<AtomicBool>,
}

impl Listed {
    pub(crate) fn stopped(&self) -> bool {
        self.cancel.load(Ordering::Acquire)
    }
}

impl Drop for Listed {
    fn drop(&mut self) {
        self.all.lock().jobs.remove(&self.job_id);
        self.all.ended.notify_all();
    }
}

impl Unpacking {
    fn lock(&self) -> MutexGuard<'_, Running> {
        self.running.lock().unwrap_or_else(|p| p.into_inner())
    }

    pub(crate) fn list(self: &Arc<Self>, task_id: &str, job_id: &str) -> Listed {
        let mut running = self.lock();
        let cancel = Arc::new(AtomicBool::new(running.closing));
        running.jobs.insert(job_id.to_owned(), (task_id.to_owned(), Arc::clone(&cancel)));
        Listed { all: Arc::clone(self), job_id: job_id.to_owned(), cancel }
    }

    pub(crate) fn has_job(&self, job_id: &str) -> bool {
        self.lock().jobs.contains_key(job_id)
    }

    pub(crate) fn closing(&self) -> bool {
        self.lock().closing
    }

    pub(super) fn has(&self, task_id: &str) -> bool {
        self.lock().jobs.values().any(|(task, _)| task == task_id)
    }

    /// Stop unpacking this download's archive. False when that is not going on.
    pub(super) fn stop(&self, task_id: &str) -> bool {
        let running = self.lock();
        let mut its = running.jobs.values().filter(|(task, _)| task == task_id).peekable();
        let any = its.peek().is_some();
        its.for_each(|(_, cancel)| cancel.store(true, Ordering::Release));
        any
    }

    pub(super) fn stop_job(&self, job_id: &str) -> bool {
        self.lock().jobs.get(job_id).map(|(_, cancel)| cancel.store(true, Ordering::Release)).is_some()
    }

    /// Stop, and wait until the worker is gone and its unfinished files with it.
    pub(super) fn stop_and_wait(&self, task_id: &str, timeout: Duration) -> bool {
        self.stop(task_id);
        self.wait(timeout, |running| running.jobs.values().any(|(task, _)| task == task_id))
    }

    pub(super) fn close(&self, timeout: Duration) -> bool {
        {
            let mut running = self.lock();
            running.closing = true;
            running.jobs.values().for_each(|(_, cancel)| cancel.store(true, Ordering::Release));
        }
        self.wait(timeout, |running| !running.jobs.is_empty())
    }

    fn wait(&self, timeout: Duration, busy: impl Fn(&Running) -> bool) -> bool {
        let (_running, waited) = self
            .ended
            .wait_timeout_while(self.lock(), timeout, |running| busy(running))
            .unwrap_or_else(|p| p.into_inner());
        !waited.timed_out()
    }
}

/// A download that has just been saved as completed.
pub(super) struct Finished<'a> {
    pub task_id: &'a str,
    pub attempt: i64,
    pub dir: &'a Path,
    pub file: &'a str,
    pub bytes: u64,
    /// The size the server or the lookup gave before the file was complete.
    pub expected: Option<u64>,
    pub stop: &'a Stop,
}

/// `release` ends the download's own run, which frees its slot and lets Delete go on.
pub(super) fn after_download(ctx: &RunnerContext, done: Finished<'_>, release: impl FnOnce()) {
    let (id, file) = (done.task_id, done.file);
    let mut plan = decide(ctx.db.store(), id, done.dir, file);
    if ctx.archive_worker_path.is_none() && matches!(plan, Ok(Unpack::Here { .. })) {
        plan = Ok(Unpack::Engine("no archive-worker here"));
    }
    match plan {
        Ok(Unpack::Nothing) => release(),
        Ok(Unpack::Off) => {
            log(ctx, "INFO", "[UNPACK_OFF] Unpacking is turned off for this download", id, json!({ "file": file }));
            release();
        }
        Err(e) => {
            log(ctx, "ERROR", "[UNPACK_NOT_ASKED] The archive stays packed", id, json!({ "file": file, "error": e }));
            release();
        }
        Ok(Unpack::Engine(why)) => {
            release();
            if !canceled(done.stop) {
                hand_over(ctx, &done, why);
            }
        }
        Ok(Unpack::Here { output, delete_after }) => here(ctx, &done, output, delete_after, release),
    }
}

fn canceled(stop: &Stop) -> bool {
    stop.asked.lock().unwrap_or_else(|p| p.into_inner()).as_deref() == Some("cancel")
}

fn here(ctx: &RunnerContext, done: &Finished<'_>, output: PathBuf, delete_after: bool, release: impl FnOnce()) {
    let (id, store) = (done.task_id, ctx.db.store());
    let Some(worker) = ctx.archive_worker_path.clone() else { return release() };
    let job_id = format!("{}{id}-{}", crate::archive::RUST_JOB_PREFIX, done.attempt);
    let listed = ctx.unpacking.list(id, &job_id);
    let cancel = Arc::clone(&listed.cancel);
    let marked = store.mark_unpack(id);
    // Listed before the run ends and only then asked, so a Cancel cannot fall in between.
    let stopped = canceled(done.stop);
    release();
    if let Err(e) = marked {
        log(ctx, "ERROR", "[UNPACK_NOT_MARKED] Closing MossDL now would leave the archive packed", id, json!({ "error": e }));
    }
    if stopped {
        log(ctx, "INFO", "[UNPACK_CANCELED] Canceled before unpacking began", id, json!({ "file": done.file }));
        return unmark(ctx, id);
    }
    let request = ArchiveJobRequest {
        job_id: job_id.clone(),
        task_id: Some(id.to_owned()),
        input_path: done.dir.join(done.file),
        output_directory: output,
        delete_after_extract: delete_after,
        stall_timeout: Duration::from_secs(90),
        cancel: Arc::clone(&cancel),
        ..Default::default()
    };
    let supervisor = ArchiveSupervisor::new(worker, Arc::clone(store), Arc::clone(&ctx.events), ctx.dev_log.clone());
    let outcome = supervisor.extract_archive(&request);
    let why = match &outcome {
        ArchiveOutcome::Canceled if ctx.unpacking.closing() => {
            log(ctx, "INFO", "[UNPACK_WAITS] MossDL is closing; the engine unpacks the archive at the next start", id, json!({ "job_id": job_id }));
            return forget_job(ctx, id, &job_id);
        }
        // The engine tries the saved and suggested passwords when the settings allow it, or asks the user.
        ArchiveOutcome::NeedsPassword { .. } => Some("needs a password"),
        // It can repair with PAR2 files and knows more formats, and tells the user when nothing helps.
        ArchiveOutcome::Failed(error) => Some(error.as_str()),
        ArchiveOutcome::Canceled => {
            log(ctx, "INFO", "[UNPACK_CANCELED] Unpacking was canceled; the archive is kept", id, json!({ "job_id": job_id }));
            None
        }
        ArchiveOutcome::NoSpace(error) | ArchiveOutcome::Stalled(error) => {
            log(ctx, "ERROR", "[UNPACK_FAILED] The archive stays packed", id, json!({ "job_id": job_id, "error": error }));
            None
        }
        ArchiveOutcome::Completed { .. } => None,
    }
    .filter(|_| !cancel.load(Ordering::Acquire));
    if let Some(why) = why {
        drop(listed);
        // The engine makes its own job; until it has the archive, this one still counts as running.
        if hand_over(ctx, done, why) {
            forget_job(ctx, id, &job_id);
        } else {
            supervisor.settle(&request, &outcome);
        }
        return;
    }
    supervisor.settle(&request, &outcome);
    unmark(ctx, id);
    say_done(ctx, done);
}

/// Unpacking reported its own progress; the row in the list goes back to "completed".
fn say_done(ctx: &RunnerContext, done: &Finished<'_>) {
    ctx.events.ingest_progress(ProgressDeltaEvent {
        task_id: done.task_id.to_owned(),
        bytes: done.bytes,
        total: Some(done.bytes),
        speed_bps: 0.0,
        state: Some("completed".into()),
        ts_ms: now_ms(),
    });
}

/// False when the engine could not be asked now.
fn hand_over(ctx: &RunnerContext, done: &Finished<'_>, why: &str) -> bool {
    let id = done.task_id;
    let size = std::fs::metadata(done.dir.join(done.file)).map(|meta| meta.len()).ok();
    let checked = size.is_some() && size == done.expected;
    log(ctx, "INFO", "[UNPACK_TO_ENGINE] The Python engine unpacks this download", id, json!({ "file": done.file, "reason": why, "size_checked": checked }));
    match ctx.db.store().hand_unpack(id, done.file, checked) {
        Ok(true) => ask_to_unpack(ctx.engine_caller.get(), ctx.dev_log.as_deref(), id),
        Ok(false) => {
            log(ctx, "INFO", "[UNPACK_DROPPED] The download was removed or started again", id, json!({}));
            true
        }
        Err(e) => {
            log(ctx, "ERROR", "[UNPACK_NOT_ASKED] The archive stays packed", id, json!({ "error": e }));
            false
        }
    }
}

fn unmark(ctx: &RunnerContext, id: &str) {
    if let Err(e) = ctx.db.store().clear_unpack(id) {
        log(ctx, "WARN", "[UNPACK_MARK_KEPT] The next start will ask for unpacking again", id, json!({ "error": e }));
    }
}

fn forget_job(ctx: &RunnerContext, id: &str, job_id: &str) {
    if let Err(e) = ctx.db.store().forget_archive_job(job_id) {
        log(ctx, "WARN", "[UNPACK_JOB_KEPT] An ended unpacking job stays in the list", id, json!({ "job_id": job_id, "error": e }));
    }
}
