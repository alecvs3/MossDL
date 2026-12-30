//! Extractions the person asked for: another try with a password or folder, an archive on the disk, an archive
//! inside another. Rows whose id starts with `arc-` are run here, all others by the Python engine.

use super::ask::{self, Refused};
use super::{clean_windows_path, plan, sets, stage, ArchiveJobRequest, ArchiveOutcome, ArchiveSupervisor, Password, RUST_JOB_PREFIX};
use crate::control_plane::dev_log::DevLogSink;
use crate::control_plane::events::ControlPlaneEventHub;
use crate::control_plane::keychain::Keychain;
use crate::control_plane::secret_rpc;
use crate::control_plane::store::RustTaskStore;
use crate::control_plane::wave4_rpc::{new_uuid_v4, now_secs};
use crate::orchestrator::unpack::{Listed, Unpacking};
use rusqlite::params;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

const MOST_TRIED_PASSWORDS: usize = 5;
const REPAIR_LIMIT: Duration = Duration::from_secs(6 * 3600);

/// One extraction at a time: each uses every core and the whole drive.
static TURN: Mutex<()> = Mutex::new(());

#[derive(Clone)]
pub(crate) struct Jobs {
    pub store: Arc<RustTaskStore>,
    pub events: Arc<ControlPlaneEventHub>,
    pub dev_log: Arc<DevLogSink>,
    pub worker: PathBuf,
    pub keys: Arc<Keychain>,
    pub unpacking: Arc<Unpacking>,
}

pub(crate) struct NewJob<'a> {
    pub task_id: &'a str,
    pub input: &'a Path,
    pub output: &'a Path,
    pub format: Option<&'a str>,
    pub password_ref: Option<&'a str>,
    pub key: String,
    pub files: &'a [PathBuf],
    pub policy: Value,
}

/// A row as the calls answer it.
pub(crate) fn told(mut row: Value) -> Value {
    if let Some(fields) = row.as_object_mut() {
        for (stored, name, empty) in [("policy_json", "policy", json!({})), ("part_manifest_json", "part_manifest", json!([]))] {
            let raw = fields.remove(stored);
            let value = raw.as_ref().and_then(Value::as_str).and_then(|raw| serde_json::from_str(raw).ok()).unwrap_or(empty);
            fields.insert(name.into(), value);
        }
        for only_stored in ["created_at", "updated_at"] {
            fields.remove(only_stored);
        }
    }
    row
}

impl Jobs {
    pub fn log(&self, level: &str, message: &str, job: &Value, context: Value) {
        let context = json!({ "job_id": job["id"], "about": context });
        self.dev_log.record(level, "archive", "archive:jobs", message, None, job["task_id"].as_str().map(String::from), None, Some(context), None);
    }

    pub fn row(&self, id: &str) -> Result<Option<Value>, String> {
        Ok(self.store.rows("SELECT * FROM archive_jobs WHERE id=?1", id)?.into_iter().next())
    }

    /// The latest finished extraction of a download: its folder is the only place looked in.
    pub fn finished(&self, task_id: &str) -> Result<Value, String> {
        let sql = "SELECT * FROM archive_jobs WHERE task_id=?1 AND operation='extract' AND state='completed' ORDER BY updated_at DESC LIMIT 1";
        self.store.rows(sql, task_id)?.into_iter().next().ok_or_else(|| "this download has no finished extraction".into())
    }

    /// The row with this key: a new one, or the one an earlier call made.
    pub fn add(&self, new: &NewJob<'_>) -> Result<(Value, bool), String> {
        let id = format!("{RUST_JOB_PREFIX}{}", new_uuid_v4()?);
        let manifest: Vec<Value> = new.files.iter().zip(1..)
            .map(|(path, n)| json!({ "part_number": n, "path": path, "size": path.metadata().map(|m| m.len()).unwrap_or(0) })).collect();
        let size: Option<i64> = (!manifest.is_empty()).then(|| manifest.iter().filter_map(|m| m["size"].as_i64()).sum());
        self.store.with_conn(|conn| {
            conn.execute(
                "INSERT OR IGNORE INTO archive_jobs(id,task_id,input_path,output_directory,format,password_ref,policy_json,state,created_at,
                                                    updated_at,package_key,operation,part_manifest_json,expected_size)
                 VALUES (?1,?2,?3,?4,?5,?6,?7,'queued',?8,?8,?9,'extract',?10,?11)",
                params![id, new.task_id, new.input.to_string_lossy(), new.output.to_string_lossy(), new.format, new.password_ref,
                        new.policy.to_string(), now_secs(), new.key, json!(manifest).to_string(), size],
            ).map_err(|e| e.to_string())
        })?;
        let row = self.store.rows("SELECT * FROM archive_jobs WHERE package_key=?1", &new.key)?.into_iter().next().ok_or("archive job insert failed")?;
        let made = row["id"] == id.as_str();
        Ok((row, made))
    }

    /// Queue an ended job again. One that belonged to the engine, which sleeps, becomes one of ours.
    pub fn queue_again(&self, job: &Value, password_ref: Option<&str>, output: Option<&Path>, revision: i64) -> Result<Value, String> {
        let old = job["id"].as_str().unwrap_or_default();
        let id = if old.starts_with(RUST_JOB_PREFIX) { old.to_owned() } else { format!("{RUST_JOB_PREFIX}{old}") };
        let changed = self.store.with_conn(|conn| {
            conn.execute(
                "UPDATE archive_jobs SET id=?1, state='queued', error=NULL, recovery_reason='explicit_retry', staging_path=NULL,
                        password_ref=coalesce(?2,password_ref), output_directory=coalesce(?3,output_directory),
                        package_key=coalesce(package_key,?1), revision=revision+1, updated_at=?4
                 WHERE id=?5 AND revision=?6 AND state IN ('failed','canceled','needs_user')",
                params![id, password_ref, output.map(|o| o.to_string_lossy()), now_secs(), old, revision],
            ).map_err(|e| e.to_string())
        })?;
        if changed == 0 {
            let now = self.row(old)?.map_or(Value::Null, |row| row["revision"].clone());
            return Err(format!("archive job revision conflict: expected {revision}, got {now}"));
        }
        self.row(&id)?.ok_or_else(|| "archive job not found".into())
    }

    /// Run a queued job on its own thread. A cancel from now on reaches it.
    pub fn start(&self, job: &Value, remember: bool) {
        let id = job["id"].as_str().unwrap_or_default().to_owned();
        if self.unpacking.has_job(&id) {
            return;
        }
        let parts = job["part_manifest_json"].as_str().and_then(|raw| serde_json::from_str::<Vec<Value>>(raw).ok()).map_or(0, |all| all.len());
        self.show("ArchiveQueued", job, json!({ "parts": parts }));
        let listed = self.unpacking.list(job["task_id"].as_str().unwrap_or_default(), &id);
        let jobs = self.clone();
        std::thread::spawn(move || jobs.run(&id, &listed, remember));
    }

    /// Jobs that waited or ran when MossDL closed.
    pub fn resume(&self) -> Result<(), String> {
        for job in self.store.rows("SELECT * FROM archive_jobs WHERE id LIKE ?1 AND state='queued'", &format!("{RUST_JOB_PREFIX}%"))? {
            self.log("INFO", "[ARCHIVE_JOB_RESUMED] An extraction goes on after a restart", &job, json!({}));
            self.start(&job, false);
        }
        Ok(())
    }

    fn show(&self, event: &str, job: &Value, more: Value) {
        if let Err(e) = stage::show(&self.store, event, job, more) {
            self.log("WARN", "[ARCHIVE_STAGE_NOT_SHOWN] The download's row could not be changed", job, json!({ "event": event, "error": e }));
        }
    }

    fn run(&self, id: &str, listed: &Listed, remember: bool) {
        let _turn = TURN.lock().unwrap_or_else(|e| e.into_inner());
        let job = match self.row(id) {
            Ok(Some(job)) => job,
            Ok(None) => return, // Deleted with its download.
            Err(e) => return self.log("ERROR", "[ARCHIVE_JOB_LOST] The job could not be read", &json!({ "id": id }), json!({ "error": e })),
        };
        let supervisor = ArchiveSupervisor::new(self.worker.clone(), Arc::clone(&self.store), Arc::clone(&self.events), Some(Arc::clone(&self.dev_log)));
        let (request, outcome) = match self.request(&job, listed) {
            Ok(mut request) => {
                let outcome = if listed.stopped() { ArchiveOutcome::Canceled } else { self.extract(&supervisor, &job, &mut request) };
                (request, outcome)
            }
            Err(why) => (ArchiveJobRequest { job_id: id.into(), task_id: job["task_id"].as_str().map(String::from), ..Default::default() }, why),
        };
        if outcome == ArchiveOutcome::Canceled && self.unpacking.closing() {
            let again = "UPDATE archive_jobs SET state='queued', recovery_reason='application_restart', revision=revision+1 WHERE id=?1";
            if let Err(e) = self.store.with_conn(|c| c.execute(again, [id]).map(drop).map_err(|e| e.to_string())) {
                self.log("WARN", "[ARCHIVE_JOB_KEPT] The extraction will not go on by itself", &job, json!({ "error": e }));
            }
            return;
        }
        if let (true, ArchiveOutcome::Completed { .. }, Some(password)) = (remember, &outcome, &request.password.0) {
            let kept = secret_rpc::origin_of_task(&self.store, job["task_id"].as_str().unwrap_or_default())
                .and_then(|(origin, _)| origin.map_or(Ok(()), |origin| secret_rpc::remember(&self.store, &self.keys, &origin, password)));
            if let Err(e) = kept {
                self.log("WARN", "[ARCHIVE_PASSWORD_NOT_KEPT] The password was not saved for the site", &job, json!({ "error": e }));
            }
        }
        if let ArchiveOutcome::Failed(why) | ArchiveOutcome::NoSpace(why) | ArchiveOutcome::Stalled(why) = &outcome {
            self.log("WARN", "[ARCHIVE_FAILED] The archive stays packed", &job, json!({ "error": why }));
        }
        supervisor.settle(&request, &outcome);
    }

    fn request(&self, job: &Value, listed: &Listed) -> Result<ArchiveJobRequest, ArchiveOutcome> {
        let failed = |why: String| ArchiveOutcome::Failed(why);
        let input = PathBuf::from(job["input_path"].as_str().unwrap_or_default());
        let output = PathBuf::from(job["output_directory"].as_str().unwrap_or_default());
        if !input.is_file() {
            return Err(failed(format!("the archive is no longer there: {}", input.display())));
        }
        if !output.is_absolute() || output.is_symlink() {
            return Err(failed("archive output directory must be a full path and no link".into()));
        }
        let password = match job["password_ref"].as_str().filter(|r| !r.is_empty()) {
            None => None,
            Some(reference) => match self.keys.resolve(reference).map_err(failed)?.filter(|p| !p.is_empty()) {
                None => return Err(ArchiveOutcome::NeedsPassword { wrong_password: false, message: "archive password is required".into() }),
                found => found,
            },
        };
        let mut volumes = sets::all_files(&input).map_err(failed)?;
        let manifest: Vec<Value> = job["part_manifest_json"].as_str().and_then(|raw| serde_json::from_str(raw).ok()).unwrap_or_default();
        for path in manifest.iter().filter_map(|part| part["path"].as_str()).map(PathBuf::from) {
            if !volumes.contains(&path) {
                volumes.push(path);
            }
        }
        let task = job["task_id"].as_str().unwrap_or_default();
        Ok(ArchiveJobRequest {
            job_id: job["id"].as_str().unwrap_or_default().into(),
            task_id: Some(task).filter(|t| !t.is_empty()).map(String::from),
            input_path: input,
            output_directory: output,
            delete_after_extract: plan::deletes_archives(&self.store, task).map_err(failed)?,
            volumes,
            password: Password(password),
            policy: job["policy_json"].as_str().and_then(|raw| serde_json::from_str(raw).ok()).unwrap_or(Value::Null),
            cancel: Arc::clone(&listed.cancel),
            stall_timeout: Duration::from_secs(300),
        })
    }

    fn extract(&self, supervisor: &ArchiveSupervisor, job: &Value, request: &mut ArchiveJobRequest) -> ArchiveOutcome {
        self.show("ArchiveStarted", job, json!({ "state": "extracting" }));
        let mut outcome = supervisor.extract_archive(request);
        if matches!(outcome, ArchiveOutcome::NeedsPassword { .. }) {
            if let Some((reference, password)) = self.known_password(job, request) {
                let saved = "UPDATE archive_jobs SET password_ref=?2 WHERE id=?1";
                if let Err(e) = self.store.with_conn(|c| c.execute(saved, [&request.job_id, &reference]).map(drop).map_err(|e| e.to_string())) {
                    self.log("WARN", "[ARCHIVE_PASSWORD_NOT_NOTED] The password that fits is used only now", job, json!({ "error": e }));
                }
                request.password = Password(Some(password));
                outcome = supervisor.extract_archive(request);
            }
        }
        let ArchiveOutcome::Failed(damage) = &outcome else { return outcome };
        // PAR2 files beside the archive may repair it.
        let params = json!({ "path": clean_windows_path(&request.input_path), "job_id": request.job_id });
        let report = ask::ask(&self.worker, "repair", params, REPAIR_LIMIT).unwrap_or_else(|why| json!({ "status": "unusable", "reason": why.to_string() }));
        self.log("INFO", "[ARCHIVE_PAR2] Looked for PAR2 files after a failure", job, json!({ "damage": damage, "report": report }));
        match report["status"].as_str() {
            Some("unrepairable") => ArchiveOutcome::Failed(format!("{damage} (PAR2 repair: {})", report["reason"].as_str().unwrap_or("not enough files"))),
            Some("repaired") if !request.cancel.load(std::sync::atomic::Ordering::Acquire) => supervisor.extract_archive(request),
            _ => outcome,
        }
    }

    /// A password saved for the site or found on its page, when the settings allow trying them. Only archives that hide
    /// their file names can be checked without unpacking.
    fn known_password(&self, job: &Value, request: &ArchiveJobRequest) -> Option<(String, String)> {
        let looked = (|| -> Result<Option<(String, String)>, String> {
            if self.store.get_settings()?["general"]["autoTrySitePasswords"] != true || !self.keys.available() {
                return Ok(None);
            }
            let probe = |password: Option<&str>| {
                let mut params = json!({ "path": clean_windows_path(&request.input_path), "no_external": true });
                if let Some(password) = password {
                    params["password"] = json!(password);
                }
                ask::ask(&self.worker, "probe", params, Duration::from_secs(5))
            };
            if !matches!(probe(None), Err(Refused::Password { .. })) {
                return Ok(None);
            }
            let references = secret_rpc::known_references(&self.store, job["task_id"].as_str().unwrap_or_default())?;
            for reference in references.into_iter().filter(|r| job["password_ref"] != r.as_str()).take(MOST_TRIED_PASSWORDS) {
                match self.keys.resolve(&reference) {
                    Ok(Some(password)) if probe(Some(&password)).is_ok() => return Ok(Some((reference, password))),
                    Ok(_) => {}
                    Err(e) => self.log("DEBUG", "[ARCHIVE_AUTO_PW_CANDIDATE_ERROR] A saved password could not be read", job, json!({ "error": e })),
                }
            }
            Ok(None)
        })();
        looked.unwrap_or_else(|e| {
            self.log("WARN", "[ARCHIVE_AUTO_PW_PROBE_ABORTED] Saved passwords were not tried", job, json!({ "error": e }));
            None
        })
    }
}
